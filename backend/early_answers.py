"""Speculative answers stay outside the DB until whole-paper validation succeeds."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import threading
from pathlib import Path

from simple_groups import eligible, group_drafts, check_group, check_simple_result, GroupRetryError
from paper_structure import early_id, identity_fields


def key(draft, folder, catalog=None):
    values = {k: draft.get(k) for k in ('stemHtml','answerReference','mode','answerPairConfidence')}
    values.update(identity_fields(draft))
    digest = hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode())
    from codex_assist import prompt_for, SCHEMA
    canonical = {**draft, 'number':draft.get('printedNumber',draft['number']), 'id': early_id(draft)}
    digest.update(prompt_for([canonical], draft.get('mode') == 'paired',catalog).encode())
    digest.update(SCHEMA.read_bytes())
    digest.update(Path(__file__).read_bytes())
    # Optional local drawing/selection rules can change while model prompts stay
    # the same. Do not reuse an earlier renderer's result after such a change.
    for helper in ('analysis_diagrams.py','solution_enhancements.py','skill_references.py','math_check.py'):
        digest.update(Path(__file__).with_name(helper).read_bytes())
    for name in ('questionCropImage','figureCropImage','answerCropImage'):
        value = draft.get(name)
        if value:
            path = folder / Path(value).name
            digest.update(path.read_bytes() if path.exists() else b'missing')
    return digest.hexdigest()


class EarlyAnswers:
    def __init__(self, folder, solve, gate, stop_event, catalog=None):
        self.catalog=catalog
        self.folder, self.solve, self.gate, self.stop = folder, solve, gate, stop_event
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='quiz-early-answer')
        self.early_gate = threading.Semaphore(1)
        self.cancel_pending = False
        self.futures = []
        self.results, self.errors, self.submitted = {}, {}, set()

    def submit(self, drafts):
        candidates = []
        for draft in drafts:
            if eligible(draft) and (draft.get('mode') != 'paired' or draft.get('answerPairConfidence') == 'high'):
                signature = key(draft, self.folder,self.catalog)
                if signature not in self.submitted:
                    self.submitted.add(signature)
                    candidates.append({**draft, 'id': early_id(draft)})
        for group in group_drafts(candidates):
            self.futures.append(self.pool.submit(self._solve, group))

    def _solve(self, group):
        with self.early_gate:
            if self.cancel_pending or self.stop.is_set():
                return
            self._solve_ready(group)

    def _solve_ready(self, group):
        signatures = [key(d, self.folder,self.catalog) for d in group]
        if self.stop.is_set():
            return
        try:
            cached = []
            from codex_assist import validate_response
            for draft, signature in zip(group, signatures):
                path = self.folder/'codex-work'/f'early-answer-{signature}.json'
                if not path.exists():
                    break
                try:
                    result = validate_response({'questions': [json.loads(path.read_text(encoding='utf-8'))]}, [draft],self.catalog)[0]
                    check_simple_result(result, draft)
                    cached.append(result)
                except (ValueError, KeyError, TypeError):
                    break
            if len(cached) == len(group):
                for signature, result in zip(signatures, cached):
                    self.results[signature] = result
                return
            with self.gate:
                if self.stop.is_set():
                    return
                results = self.solve(group)
            check_group(results, group)
            if {r['draftId'] for r in results} != {d['id'] for d in group}:
                raise GroupRetryError('提前解析题目数量不匹配')
            by_id = {r['draftId']: r for r in results}
            for draft, signature in zip(group, signatures):
                check_simple_result(by_id[draft['id']], draft)
                self.results[signature] = by_id[draft['id']]
        except Exception as error:
            for signature in signatures:
                self.errors[signature] = error

    def finish(self, cancel=False):
        self.cancel_pending = cancel or self.stop.is_set()
        # Pages are now finished: let both slots drain remaining simple groups.
        self.early_gate.release()
        self.pool.shutdown(wait=True, cancel_futures=cancel or self.stop.is_set())
        # Sidecar artifacts can be audited; no partial results are published here.
        for signature, result in self.results.items():
            try:
                (self.folder/'codex-work'/f'early-answer-{signature}.json').write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
            except OSError:
                pass  # An optional cache write must not invalidate recognized questions.

    def get(self, draft):
        signature = key(draft, self.folder,self.catalog)
        if signature in self.errors:
            raise GroupRetryError('提前合并调用失败，转单题后台复核：'+str(self.errors[signature]))
        if signature in self.results:
            return {**self.results[signature], 'draftId': draft['id']}
        return None
