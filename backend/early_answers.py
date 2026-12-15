"""Speculative answers stay outside the DB until whole-paper validation succeeds."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import re
from model_queue import QuotaExhausted, mark
import json
from pathlib import Path

from simple_groups import eligible, group_drafts, check_group, check_simple_result, GroupRetryError
from paper_structure import early_id, identity_fields


def complete_text(draft):
    """Only standalone plain-text questions. Page tails are withheld by the caller."""
    stem = draft.get('stemHtml', '')
    return (draft.get('mode') in ('question_only', 'content_only')
            and draft.get('transcriptionConfidence') == 'high'
            and not any(draft.get(k) for k in ('figureHtml', 'continuationPageImage',
                        'answerReference', 'transcriptionNotes', 'subNumber', 'singleRetryReason'))
            and all(w.startswith('原卷无印刷题号') for w in draft.get('warnings', []))
            and not re.search('如图|图中|下图|上图|下表|下页|材料|<img|<table|□|�', stem)
            and bool(re.search('[。？?！!][”）)]?$', re.sub('<[^>]*>', '', stem).strip()))
            and not eligible(draft))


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
    def __init__(self, folder, solve, gate, stop_event, catalog=None, *, resume=False):
        self.resume = resume
        self.catalog=catalog
        self.folder, self.solve, self.gate, self.stop = folder, solve, gate, stop_event
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='quiz-early-answer')
        self.cancel_pending = False
        self.futures = {}
        self.results, self.errors, self.submitted = {}, {}, set()

    def submit(self, drafts):
        candidates = []
        for draft in drafts:
            if eligible(draft) or complete_text(draft):
                signature = key(draft, self.folder,self.catalog)
                if signature not in self.submitted:
                    self.submitted.add(signature)
                    candidates.append({**draft, 'id': early_id(draft)})
        for group in group_drafts(candidates):
            future = self.pool.submit(self._solve_ready, group)
            for draft in group:
                self.futures[draft['id']] = future

    def _cached(self, draft, signature):
        from codex_assist import validate_response
        path = self.folder/'codex-work'/f'early-answer-{signature}.json'
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
            result = validate_response({'questions': [raw]}, [draft], self.catalog)[0]
            if eligible(draft):
                check_simple_result(result, draft)
            elif result['confidence'] != 'high' or result['symbolicCheck'] is not True:
                return None
            return result
        except (OSError, ValueError, KeyError, TypeError, GroupRetryError):
            return None

    def _solve_ready(self, group):
        signatures = [key(d, self.folder,self.catalog) for d in group]
        if self.stop.is_set():
            return
        try:
            cached = [self._cached(d, k) for d, k in zip(group, signatures)]
            if all(cached):
                for signature, result in zip(signatures, cached):
                    self.results[signature] = result
                return
            with self.gate.call('early', self.folder/'codex-work', [d['number'] for d in group]):
                if self.cancel_pending or self.stop.is_set():
                    mark("skipped")
                    return
                results = self.solve(group)
            check_group(results, group)
            if {r['draftId'] for r in results} != {d['id'] for d in group}:
                raise GroupRetryError('提前解析题目数量不匹配')
            by_id = {r['draftId']: r for r in results}
            for draft, signature in zip(group, signatures):
                if eligible(draft):
                    check_simple_result(by_id[draft['id']], draft)
                self.results[signature] = by_id[draft['id']]
        except QuotaExhausted:
            return
        except Exception as error:
            for signature in signatures:
                self.errors[signature] = error

    def stop_submissions(self):
        # Only an already running call may overlap the regular answer pool.
        self.cancel_pending = True
        self.pool.shutdown(wait=False, cancel_futures=True)

    def finish(self):
        self.pool.shutdown(wait=True, cancel_futures=True)
        # Sidecar artifacts can be audited; no partial results are published here.
        for signature, result in self.results.items():
            try:
                (self.folder/'codex-work'/f'early-answer-{signature}.json').write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
            except OSError:
                pass  # An optional cache write must not invalidate recognized questions.

    def get(self, draft):
        if not (eligible(draft) or complete_text(draft)):
            return None
        future = self.futures.get(early_id(draft))
        if not future and not self.resume:
            return None
        signature = key(draft, self.folder,self.catalog)
        if future and not future.cancelled():
            try:
                future.result()
            except Exception:
                return None
        if signature in self.errors:
            raise GroupRetryError('提前解析失败，转单题后台复核：'+str(self.errors[signature]))
        result = self.results.get(signature)
        if not result and (self.resume or future):
            result = self._cached({**draft, 'id':early_id(draft)}, signature)
        if result:
            return {**result, 'draftId': draft['id']}
        return None
