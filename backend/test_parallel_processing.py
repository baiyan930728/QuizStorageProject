import json
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from PIL import Image

import page_transcription as pages
from codex_assist import Runner, enqueue, job_record, run_group, prompt_for, QuestionTimeoutError, TransientModelError
from server import database, initialize
from task_pool import completed_tasks, worker_count


def question(number):
    return {"number": number, "stemHtml": f"<p>计算第{number}道题</p>", "box": [.1, .2, .9, .6],
            "figureBox": [], "notes": "", "confidence": "high"}


def answer(draft):
    return {"draftId": draft["id"], "stemHtml": draft["stemHtml"],
            "answerHtml": f"<p>{draft['number']}</p>", "analysisHtml": "<p>核对得到答案。</p>",
            "topic": "计算", "difficulty": "易", "secondaryTags": [],
            "handwrittenMethod": "", "methodUsed": "independent", "methodDecision": "独立核验",
            "notes": "", "confidence": "high", "symbolicCheck": True}


class ParallelProcessingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / 'data' / 'quiz.db'
        self.uid = 'f' * 32
        self.folder = self.root / 'data' / 'uploads' / self.uid
        self.folder.mkdir(parents=True)
        self.work = self.folder / 'codex-work'
        self.work.mkdir()
        with database(self.db) as db:
            initialize(db)
            db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) VALUES (?,?,'.pdf','待审核',1,'admin','now')", (self.uid, 'test.pdf'))
        self.addCleanup(patch.stopall)
        patch('server.ROOT', self.root).start()
        patch('codex_assist.ROOT', self.root).start()
        # Tests must never invoke a real model, even if cache verification fails.
        self.model = patch('page_transcription.subprocess.Popen', side_effect=self.fake_popen).start()
        patch('page_transcription.shutil.which', return_value='fake-codex').start()
        patch.dict('os.environ', {'QUIZ_CODEX_PAGE_WORKERS': '2', 'QUIZ_CODEX_ANSWER_WORKERS': '2',
                                 'QUIZ_CODEX_PAGE_CACHE': '1'}).start()
        self.fail_pages = set()
        self.calls = []
        self.payloads = {}

    def seed(self, count=1, transcribed=False, page_count=0):
        for index in range(1, page_count + 1):
            Image.new('RGB', (400, 500), 'white').save(self.folder / f'page-{index:03}.png')
        with database(self.db) as db:
            for number in range(1, count + 1):
                data = {'number': number, 'page': 1, 'rawText': 'OCR原文',
                        'stemHtml': '<p>原始题干</p>', 'answerHtml': '', 'analysisHtml': '', 'reviewed': False}
                if transcribed:
                    data['transcriptionVersion'] = 1
                db.execute('INSERT INTO drafts VALUES (?,?,?,1,\'待审核\',?,\'now\')',
                           (f'{self.uid}-{number:03}', self.uid, number, json.dumps(data, ensure_ascii=False)))
            enqueue(db, self.uid, 'now')

    def fake_popen(self, command, **kwargs):
        test = self
        image = Path(command[command.index('--image') + 1])
        number = int(image.stem.split('-')[-1])
        target = Path(command[command.index('--output-last-message') + 1])
        self.assertIn('--sandbox', command)
        self.assertEqual(command[command.index('--sandbox') + 1], 'read-only')
        self.assertIn('model_reasoning_effort="high"', command)
        for option in ('--ephemeral', '--ignore-user-config', '--ignore-rules', '--output-schema'):
            self.assertIn(option, command)

        class Process:
            returncode = 0

            def poll(self):
                return self.returncode

            def communicate(self, prompt=None, timeout=None):
                test.calls.append(number)
                if number in test.fail_pages:
                    self.returncode = 1
                    return 'simulated routing failure', ''
                payload = test.payloads.get(number, {'questions': [question(number)],
                    'continuationHtml': '', 'continuationBox': []})
                target.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
                return '', ''
        return Process()

    def test_quota_stops_dispatch_and_resume_keeps_completed_work(self):
        from model_queue import PAUSED, QuotaExhausted
        self.seed(count=6, transcribed=True)
        runner = Runner(self.db)
        barrier = threading.Barrier(2)
        calls = []

        def first(ds,*args,**kwargs):
            n = ds[0]['number']
            calls.append(n)
            barrier.wait(3)
            if n == 1:
                raise QuotaExhausted(PAUSED)
            self.assertTrue(runner.call_gate.paused.wait(3))
            return [answer(ds[0])]

        with patch('codex_assist.run_group',side_effect=first):
            runner._process(self.uid)
        self.assertEqual(sorted(calls), [1,2])
        self.assertTrue(runner.resume_ready.is_set())
        with database(self.db) as db:
            job = job_record(db,self.uid)
            self.assertEqual((job['stage'],job['done_count'],job['status']), (PAUSED,1,'queued'))
            self.assertFalse(job['timing']['running'])
        # Restart must not send any more requests until an administrator resumes.
        other = Runner(self.db)
        other.start()
        try:
            self.assertTrue(other.call_gate.paused.is_set())
            completed = threading.Event()
            def finish(ds,*args,**kwargs):
                calls.append(ds[0]['number'])
                if len(calls)==7:
                    completed.set()
                return [answer(ds[0])]
            with patch('codex_assist.run_group',side_effect=finish):
                with database(self.db) as db:
                    other.resume(db)
                self.assertTrue(completed.wait(5))
                for _ in range(100):
                    with database(self.db) as db:
                        if job_record(db,self.uid)['status']=='completed':
                            break
                    time.sleep(.02)
                else:
                    self.fail('queue did not finish')
        finally:
            other.stop()
        self.assertEqual(sorted(calls[2:]), [1,3,4,5,6])

    def test_quota_during_recognition_keeps_verified_page(self):
        from model_queue import PAUSED
        self.seed(page_count=4)
        runner=Runner(self.db)
        with patch.dict('os.environ',{'QUIZ_CODEX_PAGE_WORKERS':'1'}):
            def launch(command, **kwargs):
                if 'page-002.png' in str(command):
                    return Mock(returncode=1, communicate=Mock(return_value=('usage_limit_reached','')),poll=Mock(return_value=1))
                return self.fake_popen(command,**kwargs)
            self.model.side_effect=launch
            runner._process(self.uid)
        self.assertEqual(self.model.call_count,2)
        self.assertTrue((self.work/'page-transcription-001.cache.json').exists())
        with database(self.db) as db:
            self.assertEqual(job_record(db,self.uid)['stage'],PAUSED)
        events=[json.loads(line) for line in (self.work/'timings.jsonl').read_text().splitlines()]
        self.assertEqual(events[-1]['outcome'],'QuotaExhausted')
        self.assertIn('cli', events[0]['phases'])
        self.assertNotIn('OCR原文',str(events))

    def test_text_overlap_holds_page_tail_and_never_solves_twice(self):
        self.seed(page_count=2)
        started=threading.Event()
        calls=[]
        def recognize(image,ocr,n,*args):
            if n==1:
                return [dict(question(k),stemHtml='<p>小明还有多少元？</p>') for k in (1,2)]
            self.assertTrue(started.wait(4))
            return [dict(question(0),stemHtml='<p>还需要计算第二种情况。</p>'), question(3)]
        def solve(ds,*args,**kwargs):
            d=ds[0]
            calls.append(d)
            if d['id'].startswith('early-'):
                started.set()
            return [answer(d)]
        with patch('page_transcription.transcribe',side_effect=recognize),patch('codex_assist.run_group',side_effect=solve):
            Runner(self.db)._process(self.uid)
        self.assertTrue(started.is_set())
        self.assertEqual(sorted(d['number'] for d in calls),[1,2,3])
        self.assertIn('第二种情况',next(d for d in calls if d['number']==2)['stemHtml'])

    def test_three_active_lanes_and_per_call_diagnostics(self):
        from model_queue import mark
        self.seed(count=7,transcribed=True)
        runner=Runner(self.db)
        barrier=threading.Barrier(3)
        active=[]
        def solve(ds,*args,**kwargs):
            mark("cli")
            if ds[0]['number'] in (5,6,7):
                barrier.wait(4)
                active.append(runner.call_gate.snapshot()['active'])
                barrier.wait(4)
            return [answer(ds[0])]
        with patch.dict('os.environ',{'QUIZ_CODEX_ANSWER_WORKERS':'3'}),patch('codex_assist.run_group',side_effect=solve):
            runner._process(self.uid)
        self.assertEqual(active,[3,3,3])
        events=[json.loads(line) for line in (self.work/'timings.jsonl').read_text().splitlines()]
        self.assertEqual(len(events),7)
        self.assertEqual(events[-1]['capacity'],3)
        self.assertIn('cli',events[-1]['phases'])

    def test_quota_from_answer_index_must_not_trigger_fallback(self):
        from answer_index import prepare_index
        from model_queue import QuotaExhausted
        folder=self.folder/'answer'
        folder.mkdir()
        (folder/'page-001.png').write_bytes(b'fake')
        runner=Runner(self.db)
        self.model.side_effect=None
        self.model.return_value=Mock(returncode=1,communicate=Mock(return_value=('insufficient_quota','')))
        with self.assertRaises(QuotaExhausted):
            prepare_index(self.folder,gate=runner.call_gate)
        self.assertTrue(runner.call_gate.paused.is_set())

    def test_capacity_and_timeout_policy(self):
        from model_queue import ModelGate, budget, Throttled, QuotaExhausted
        from codex_assist import model_failure
        from early_answers import complete_text
        gate=ModelGate(threading.Event())
        for _ in range(3):
            gate.adjust(None,140,'page')
        self.assertEqual(gate.limit,3)
        gate.adjust(None,178,'answer')
        self.assertEqual(gate.limit,2)
        gate.adjust(Throttled(),20,'answer')
        self.assertEqual(gate.limit,1)
        for _ in range(3):
            gate.adjust(None,140,'answer')
        self.assertEqual(gate.limit,2)
        self.assertIsInstance(model_failure('429 rate limit',1),Throttled)
        self.assertIsInstance(model_failure("You've hit your usage limit",1),QuotaExhausted)
        text=dict(stemHtml='<p>小明买了一些苹果和一些香蕉，一共用了多少钱？</p>',
                  mode='content_only',transcriptionConfidence='high')
        self.assertTrue(complete_text(text))
        for change in (dict(continuationPageImage='img'),dict(figureHtml='img'),
                       dict(mode='paired'),dict(warnings=['公式缺失']),dict(stemHtml='<p>如下图。</p>')):
            self.assertFalse(complete_text({**text,**change}))
        self.assertEqual(budget([text],180),210)
        self.assertEqual(budget([dict(text,figureHtml='img')],180),240)
        self.assertEqual(budget([{'stemHtml':'<p>计算</p>'}],180),180)
        with patch.dict('os.environ',{'QUIZ_CODEX_QUESTION_TIMEOUT_SECONDS':'130'}):
            self.assertEqual(budget([text],130),130)

    def test_cache_reuses_only_valid_unchanged_inputs(self):
        self.seed(page_count=1)
        image = self.folder / 'page-001.png'
        first = pages.transcribe(image, 'OCR原文', 1, self.work)
        self.assertEqual(first, pages.transcribe(image, 'OCR原文', 1, self.work))
        self.assertEqual(len(self.calls), 1)
        pages.transcribe(image, 'OCR已变化', 1, self.work)
        self.assertEqual(len(self.calls), 2)
        Image.new('RGB', (400, 500), 'black').save(image)
        pages.transcribe(image, 'OCR已变化', 1, self.work)
        self.assertEqual(len(self.calls), 3)
        schema = self.root / 'schema.json'
        schema.write_bytes(pages.SCHEMA.read_bytes() + b'\n')
        with patch('page_transcription.SCHEMA', schema):
            pages.transcribe(image, 'OCR已变化', 1, self.work)
        self.assertEqual(len(self.calls), 4)
        cache = self.work / 'page-transcription-001.cache.json'
        cache.write_text('{broken', encoding='utf-8')
        pages.transcribe(image, 'OCR已变化', 1, self.work)
        self.assertEqual(len(self.calls), 5)
        original_prompt = pages.prompt
        with patch('page_transcription.prompt', side_effect=lambda *a: original_prompt(*a) + '新版规则'):
            pages.transcribe(image, 'OCR已变化', 1, self.work)
        self.assertEqual(len(self.calls), 6)
        with patch.dict('os.environ', {'QUIZ_CODEX_PAGE_CACHE': '0'}):
            pages.transcribe(image, 'OCR已变化', 1, self.work)
            pages.transcribe(image, 'OCR已变化', 1, self.work)
        self.assertEqual(len(self.calls), 8)

    def test_invalid_coordinates_are_never_cached(self):
        self.seed(page_count=1)
        invalid = question(1)
        invalid['figureBox'] = [0, 0, 2, 1]
        self.payloads[1] = {'questions': [invalid]}
        with self.assertRaises(ValueError):
            pages.transcribe(self.folder / 'page-001.png', '', 1, self.work)
        self.assertFalse((self.work / 'page-transcription-001.cache.json').exists())

    def test_answer_call_keeps_high_effort_images_prompt_and_math_check(self):
        for name in ('question.png', 'figure.png', 'answer-crop.png'):
            Image.new('RGB', (200, 200), 'white').save(self.folder / name)
        (self.folder / 'answer').mkdir()
        Image.new('RGB', (300, 500), 'white').save(self.folder / 'answer' / 'page-001.png')
        draft = {'id': self.uid + '-001', 'number': 1, 'page': 1, 'stemHtml': '<p>计算三加四</p>',
                 'questionCropImage': '/question.png', 'figureCropImage': '/figure.png',
                 'answerCropImage': '/answer-crop.png'}
        payload = answer(draft)
        payload.update(checkExpression='3+4', checkResult='7')
        expected_prompt = prompt_for([draft], True)
        captured = []

        def popen(command, **kwargs):
            target = Path(command[command.index('--output-last-message') + 1])
            self.assertIn('model_reasoning_effort="high"', command)
            self.assertEqual(command.count('--image'), 4)
            for flag in ('--ephemeral', '--ignore-user-config', '--ignore-rules', '--output-schema'):
                self.assertIn(flag, command)
            self.assertEqual(command[command.index('--sandbox') + 1], 'read-only')

            def communicate(text, timeout):
                captured.append(text)
                target.write_text(json.dumps({'questions': [payload]}), encoding='utf-8')
                return '', ''
            return Mock(returncode=0, communicate=communicate)

        with patch('codex_assist.subprocess.Popen', side_effect=popen):
            results = run_group([draft], self.folder, True)
        self.assertEqual(captured, [expected_prompt])
        self.assertTrue(results[0]['symbolicCheck'])

    def test_timeout_terminates_only_its_process_and_clears_registration(self):
        draft = {'id': self.uid + '-001', 'number': 1, 'stemHtml': '<p>原题</p>'}
        process = Mock(returncode=0)
        process.communicate.side_effect = [subprocess.TimeoutExpired('codex', 180), ('', '')]
        callbacks = []
        with patch('codex_assist.subprocess.Popen', return_value=process), \
             patch('codex_assist.terminate_process') as kill:
            with self.assertRaisesRegex(RuntimeError, '单题解析超过'):
                run_group([draft], self.folder, False, callbacks.append)
        kill.assert_called_once_with(process)
        self.assertEqual(callbacks, [process, None])

    def test_page_failure_keeps_successes_and_retry_calls_only_failed_page(self):
        self.seed(page_count=3)
        self.fail_pages.add(2)
        with self.assertRaisesRegex(ValueError, '2 页成功结果已保留'):
            pages.rebuild_upload(self.db, self.uid)
        self.assertEqual(sorted(self.calls), [1, 2, 3])
        with database(self.db) as db:
            data = json.loads(db.execute('SELECT data_json FROM drafts').fetchone()[0])
            self.assertEqual(data['stemHtml'], '<p>原始题干</p>')
        self.fail_pages.clear()
        self.assertEqual(pages.rebuild_upload(self.db, self.uid), 3)
        self.assertEqual(sorted(self.calls), [1, 2, 2, 3])

    def test_out_of_order_pages_still_join_continuation_in_page_order(self):
        self.seed(page_count=2)
        barrier = threading.Barrier(2)

        def transcribe(image, ocr, number, *args):
            barrier.wait(timeout=3)
            if number == 1:
                time.sleep(.04)
                return [question(1)]
            return [{'number': 0, 'stemHtml': '<p>第二页接上题</p>', 'box': [.1, .1, .9, .2],
                     'figureBox': [], 'confidence': 'medium', 'notes': ''}, question(2)]

        with patch('page_transcription.transcribe', side_effect=transcribe):
            self.assertEqual(pages.rebuild_upload(self.db, self.uid), 2)
        with database(self.db) as db:
            items = [json.loads(row[0]) for row in db.execute('SELECT data_json FROM drafts ORDER BY ordinal')]
            self.assertIn('第二页接上题', items[0]['stemHtml'])
            self.assertNotIn('第二页接上题', items[1]['stemHtml'])

    def test_parallel_answers_isolate_failure_and_retry_only_failed_question(self):
        self.seed(count=3, transcribed=True)
        third_started = threading.Event()
        first_pair_started = threading.Barrier(2)
        lock = threading.Lock()
        active, peak = 0, 0

        def generate(drafts, *args, **kwargs):
            nonlocal active, peak
            number = drafts[0]['number']
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                if number in (1, 2):
                    first_pair_started.wait(timeout=3)
                if number == 1:
                    self.assertTrue(third_started.wait(3), 'slow first task blocked subsequent questions')
                    raise RuntimeError('单题超时')
                if number == 3:
                    third_started.set()
                return [answer(drafts[0])]
            finally:
                with lock:
                    active -= 1

        with patch('page_transcription.rebuild_upload', return_value=3), patch('codex_assist.run_group', side_effect=generate):
            Runner(self.db)._process(self.uid)
        self.assertEqual(peak, 2)
        with database(self.db) as db:
            rows = db.execute('SELECT data_json,version FROM drafts ORDER BY ordinal').fetchall()
            self.assertIn('人工完成', json.loads(rows[0][0])['codexStatus'])
            self.assertEqual(json.loads(rows[1][0])['answerHtml'], '<p>2</p>')
            self.assertEqual(json.loads(rows[2][0])['answerHtml'], '<p>3</p>')
            versions = [r[1] for r in rows]
            enqueue(db, self.uid, 'retry')
        with patch('page_transcription.rebuild_upload', return_value=3), patch('codex_assist.run_group', side_effect=lambda ds, *a, **kw: [answer(ds[0])]) as model:
            Runner(self.db)._process(self.uid)
            self.assertEqual(model.call_count, 1)
            self.assertEqual(model.call_args.args[0][0]['number'], 1)
        with database(self.db) as db:
            after = [r[0] for r in db.execute('SELECT version FROM drafts ORDER BY ordinal')]
            self.assertEqual(after[1:], versions[1:])
            self.assertEqual(db.execute('SELECT status FROM codex_jobs').fetchone()[0], 'completed')

    def test_concurrent_admin_edit_is_not_overwritten(self):
        self.seed(transcribed=True)

        def edit_then_answer(drafts, *args, **kwargs):
            with database(self.db) as db:
                row = db.execute('SELECT data_json FROM drafts').fetchone()
                data = json.loads(row[0])
                data['analysisHtml'] = '<p>人工解析</p>'
                db.execute('UPDATE drafts SET version=version+1,data_json=?', (json.dumps(data),))
            return [answer(drafts[0])]

        with patch('page_transcription.rebuild_upload', return_value=1), patch('codex_assist.run_group', side_effect=edit_then_answer):
            Runner(self.db)._process(self.uid)
        with database(self.db) as db:
            self.assertEqual(json.loads(db.execute('SELECT data_json FROM drafts').fetchone()[0])['analysisHtml'], '<p>人工解析</p>')
            self.assertEqual(db.execute('SELECT status FROM codex_jobs').fetchone()[0], 'partial')

    def test_first_round_publishes_results_then_retries_timeouts_with_600_seconds(self):
        self.seed(count=2, transcribed=True)
        def first(drafts, *args, **kwargs):
            if drafts[0]['number'] == 1:
                raise QuestionTimeoutError('单题解析超过 180 秒')
            return [answer(drafts[0])]
        runner = Runner(self.db)
        with patch('page_transcription.rebuild_upload', return_value=2), patch('codex_assist.run_group', side_effect=first):
            runner._process(self.uid)
        with database(self.db) as db:
            job = db.execute('SELECT * FROM codex_jobs').fetchone()
            self.assertEqual((job['status'], job['retry_round'], job['results_ready'], job['done_count']), ('queued', 1, 1, 1))
            stable = db.execute("SELECT version FROM drafts WHERE ordinal=2").fetchone()[0]
            timer = db.execute('SELECT * FROM codex_job_timing WHERE upload_id=?',(self.uid,)).fetchone()
            timing_start = timer['started_at']
            self.assertIsNotNone(timing_start)
            self.assertIsNone(timer['finished_at'])
        with patch('page_transcription.rebuild_upload', side_effect=AssertionError('补算不应重新切题')), \
             patch('codex_assist.run_group', side_effect=lambda ds, *args, **kwargs: [answer(ds[0])]) as model:
            runner._process(self.uid)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(model.call_args.kwargs['timeout_seconds'], 600)
        with database(self.db) as db:
            self.assertEqual(db.execute('SELECT status FROM codex_jobs').fetchone()[0], 'completed')
            self.assertEqual(db.execute('SELECT done_count FROM codex_jobs').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT version FROM drafts WHERE ordinal=2').fetchone()[0], stable)
            timer = db.execute('SELECT * FROM codex_job_timing WHERE upload_id=?',(self.uid,)).fetchone()
            self.assertEqual(timer['started_at'],timing_start)
            self.assertIsNotNone(timer['finished_at'])

    def test_background_timeout_stops_after_one_long_attempt(self):
        self.seed(transcribed=True)
        with database(self.db) as db:
            data = json.loads(db.execute('SELECT data_json FROM drafts').fetchone()[0])
            data['timeoutRetryPending'] = True
            db.execute('UPDATE drafts SET data_json=?', (json.dumps(data),))
            db.execute('UPDATE codex_jobs SET retry_round=1,results_ready=1')
        with patch('codex_assist.run_group', side_effect=QuestionTimeoutError('单题解析超过 600 秒')):
            Runner(self.db)._process(self.uid)
        with database(self.db) as db:
            self.assertEqual(db.execute('SELECT status FROM codex_jobs').fetchone()[0], 'partial')
            data = json.loads(db.execute('SELECT data_json FROM drafts').fetchone()[0])
            self.assertFalse(data['timeoutRetryPending'])
            self.assertTrue(data['timeoutRetryAttempted'])
            self.assertIn('人工完成', data['codexStatus'])

    def test_first_round_network_failure_retries_only_affected_draft(self):
        self.seed(count=2, transcribed=True)
        def first(drafts, *args, **kwargs):
            if drafts[0]['number'] == 1:
                raise TransientModelError('Codex 服务暂时无法访问')
            return [answer(drafts[0])]
        runner = Runner(self.db)
        with patch('page_transcription.rebuild_upload', return_value=2), \
             patch('codex_assist.run_group', side_effect=first):
            runner._process(self.uid)
        with database(self.db) as db:
            job = db.execute('SELECT * FROM codex_jobs').fetchone()
            self.assertEqual((job['status'], job['results_ready'], job['done_count']), ('queued', 1, 1))
            stable = db.execute('SELECT version FROM drafts WHERE ordinal=2').fetchone()[0]
        with patch('codex_assist.run_group', side_effect=lambda ds, *a, **kw: [answer(ds[0])]) as model:
            runner._process(self.uid)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(model.call_args.args[0][0]['number'], 1)
        with database(self.db) as db:
            self.assertEqual(db.execute('SELECT version FROM drafts WHERE ordinal=2').fetchone()[0], stable)

    def test_successful_retry_replaces_stale_model_warnings_not_original_warnings(self):
        self.seed(transcribed=True)
        with database(self.db) as db:
            row = db.execute('SELECT data_json FROM drafts').fetchone()
            data = json.loads(row[0])
            data.update(timeoutRetryPending=True, warnings=['原卷图形须核对',
                'Codex 识别把握度低，需人工核对', '该题未完成自动符号核算，请人工核对答案'])
            db.execute('UPDATE drafts SET data_json=?', (json.dumps(data, ensure_ascii=False),))
            db.execute('UPDATE codex_jobs SET retry_round=1,results_ready=1')
        with patch('codex_assist.run_group', side_effect=lambda ds, *a, **kw: [{**answer(ds[0]), 'confidence': 'high'}]):
            Runner(self.db)._process(self.uid)
        with database(self.db) as db:
            data = json.loads(db.execute('SELECT data_json FROM drafts').fetchone()[0])
            self.assertEqual(data['warnings'], ['原卷图形须核对'])

    def test_background_retry_skips_reviewed_drafts(self):
        self.seed(transcribed=True)
        with database(self.db) as db:
            data = json.loads(db.execute('SELECT data_json FROM drafts').fetchone()[0])
            data.update(timeoutRetryPending=True, reviewed=True, answerHtml='<p>人工答案</p>', analysisHtml='<p>人工解析</p>')
            db.execute('UPDATE drafts SET data_json=?', (json.dumps(data),))
            db.execute('UPDATE codex_jobs SET retry_round=1,results_ready=1')
        with patch('codex_assist.run_group') as model:
            Runner(self.db)._process(self.uid)
        model.assert_not_called()
        with database(self.db) as db:
            self.assertEqual(json.loads(db.execute('SELECT data_json FROM drafts').fetchone()[0])['answerHtml'], '<p>人工答案</p>')

    def test_stop_tracks_all_processes_and_registration_race(self):
        runner = Runner(self.db)
        registered = threading.Barrier(3)
        release = threading.Event()
        processes = [Mock(), Mock()]

        def track(process):
            runner._track_process(process)
            registered.wait(timeout=3)
            release.wait(3)
            runner._track_process(None)

        threads = [threading.Thread(target=track, args=(p,)) for p in processes]
        for thread in threads:
            thread.start()
        registered.wait(timeout=3)
        with patch('codex_assist.terminate_process') as kill:
            runner.stop()
            self.assertCountEqual([call.args[0] for call in kill.call_args_list], processes)
            late = Mock()
            runner._track_process(late)
            kill.assert_called_with(late)
            runner._track_process(None)
        release.set()
        for thread in threads:
            thread.join(3)
        self.assertEqual(runner.processes, {})

    def test_worker_limits_and_stop_does_not_launch_more_work(self):
        with patch.dict('os.environ', {'QUIZ_CODEX_PAGE_WORKERS': '100', 'QUIZ_CODEX_ANSWER_WORKERS': '1'}):
            self.assertEqual(worker_count('PAGE'), 2)
            self.assertEqual(worker_count('ANSWER'), 1)
        stop = threading.Event()
        barrier = threading.Barrier(2)
        calls = []

        def work(item):
            calls.append(item)
            barrier.wait(timeout=3)
            stop.set()
            return item

        self.assertEqual(len(list(completed_tasks(range(10), work, 2, stop))), 2)
        self.assertEqual(sorted(calls), [0, 1])
