from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from codex_assist import Runner
from server import database, initialize


class WorkerRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / 'quiz.sqlite3'
        with database(self.db) as db:
            initialize(db)
        self.runner = Runner(self.db)
        self.first, self.second = 'a' * 32, 'b' * 32
        self.addCleanup(self.runner.stop)

    def seed(self, uid, count=1, saved=False, raw=False):
        (self.root / 'data' / 'uploads' / uid).mkdir(parents=True)
        with database(self.db) as db:
            db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) "
                       "VALUES (?,? ,'.pdf','待审核',?,'admin',?)", (uid, uid + '.pdf', count, uid))
            db.execute("INSERT INTO codex_jobs(upload_id,status,total_count,created_at,updated_at) "
                       "VALUES (?,'queued',?,?,?)", (uid, count, uid, uid))
            for n in range(1, count + 1):
                data = dict(number=n, page=1, stemHtml='<p>原题</p>',
                            answerHtml='', analysisHtml='', reviewed=False)
                if not raw:
                    data['transcriptionVersion'] = 1
                if saved and n == 1:
                    data.update(answerHtml='<p>人工已确认的答案</p>', analysisHtml='<p>保留原解析。</p>',
                                reviewed=True, codexSuggestion={'confidence': 'high'},
                                codexNeedsRegeneration=False)
                db.execute('INSERT INTO drafts VALUES (?,?,?,7,\'待审核\',?,?)',
                           (f'{uid}-{n:03}', uid, n, json.dumps(data, ensure_ascii=False), uid))

    def job(self, uid):
        with database(self.db) as db:
            return dict(db.execute('SELECT * FROM codex_jobs WHERE upload_id=?', (uid,)).fetchone())

    def finish_second(self, uid):
        self.assertEqual(uid, self.second)
        with database(self.db) as db:
            db.execute("UPDATE codex_jobs SET status='completed' WHERE upload_id=?", (uid,))
        self.runner.stopping.set()

    def test_unexpected_batch_failure_preserves_edits_and_continues_next_pdf(self):
        self.seed(self.first, count=2, saved=True)
        self.seed(self.second)
        with database(self.db) as db:
            before = [tuple(r) for r in db.execute('SELECT * FROM drafts ORDER BY id')]
        calls = []

        def process(uid):
            calls.append(uid)
            if uid == self.first:
                with database(self.db) as db:
                    db.execute("UPDATE codex_jobs SET status='running' WHERE upload_id=?", (uid,))
                raise OSError('测试意外读写错误')
            self.finish_second(uid)

        with patch.object(self.runner, '_process', side_effect=process), self.assertLogs('codex_assist', 'ERROR') as logs:
            self.runner._loop()
        self.assertEqual(calls, [self.first, self.second])
        failed = self.job(self.first)
        self.assertEqual((failed['status'], failed['done_count'], failed['total_count'], failed['results_ready']),
                         ('partial', 1, 2, 1))
        self.assertIn('OSError', failed['error'])
        self.assertIn(self.first, '\n'.join(logs.output))
        self.assertEqual(self.job(self.second)['status'], 'completed')
        with database(self.db) as db:
            self.assertEqual(before, [tuple(r) for r in db.execute('SELECT * FROM drafts ORDER BY id')])

    def test_corrupt_draft_in_real_process_is_isolated_without_model_call(self):
        self.seed(self.first)
        self.seed(self.second)
        with database(self.db) as db:
            db.execute('UPDATE drafts SET data_json=? WHERE upload_id=?', ('{broken', self.first))
        original = self.runner._process

        def process(uid):
            if uid == self.first:
                original(uid)
            else:
                self.finish_second(uid)

        with patch('codex_assist.ROOT', self.root), patch.dict('os.environ', {'QUIZ_CODEX_OVERLAP': '0'}), \
             patch('page_transcription.rebuild_upload', return_value=1), \
             patch('codex_assist.run_group', side_effect=AssertionError('禁止真实调用')) as model, \
             patch.object(self.runner, '_process', side_effect=process), self.assertLogs('codex_assist', 'ERROR'):
            self.runner._loop()
        model.assert_not_called()
        failed = self.job(self.first)
        self.assertEqual(failed['status'], 'partial')
        self.assertEqual(failed['results_ready'], 0)
        self.assertIn('JSONDecodeError', failed['error'])
        self.assertEqual(self.job(self.second)['status'], 'completed')
        with database(self.db) as db:
            self.assertEqual(db.execute('SELECT data_json FROM drafts WHERE upload_id=?', (self.first,)).fetchone()[0], '{broken')

    def test_queue_database_error_waits_and_then_resumes(self):
        self.seed(self.second)
        attempts = 0

        @contextmanager
        def flaky_database(path):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise sqlite3.OperationalError('database is locked')
            with database(path) as db:
                yield db

        with patch('server.database', flaky_database), \
             patch.object(self.runner, '_process', side_effect=self.finish_second), \
             patch.object(self.runner.stopping, 'wait', return_value=False) as backoff, \
             self.assertLogs('codex_assist', 'ERROR'):
            self.runner._loop()
        backoff.assert_called_once_with(5)
        self.assertEqual(self.job(self.second)['status'], 'completed')

    def test_failed_error_write_retries_status_without_rerunning_pdf(self):
        self.seed(self.first)
        self.seed(self.second)
        original = self.runner._record_unexpected_failure
        writes = 0

        def report(uid, detail):
            nonlocal writes
            writes += 1
            if writes == 1:
                raise sqlite3.OperationalError('database is locked')
            original(uid, detail)

        def process(uid):
            if uid == self.first:
                raise RuntimeError('批次异常')
            self.finish_second(uid)

        with patch.object(self.runner, '_process', side_effect=process) as work, \
             patch.object(self.runner, '_record_unexpected_failure', side_effect=report), \
             patch.object(self.runner.stopping, 'wait', return_value=False) as backoff, \
             self.assertLogs('codex_assist', 'ERROR'):
            self.runner._loop()
        self.assertEqual([c.args[0] for c in work.call_args_list], [self.first, self.second])
        self.assertEqual(writes, 2)
        self.assertFalse(self.runner.pending_failures)
        backoff.assert_called_once_with(5)
        self.assertEqual(self.job(self.first)['status'], 'partial')

    def test_ocr_only_failure_is_not_presented_as_ready_results(self):
        self.seed(self.first, raw=True)
        self.runner._record_unexpected_failure(self.first, 'OSError: 原页不可读')
        self.assertEqual(self.job(self.first)['results_ready'], 0)

    def test_completed_job_is_not_downgraded_and_stop_pauses_interrupted_job(self):
        self.seed(self.first)
        self.seed(self.second)
        with database(self.db) as db:
            db.execute("UPDATE codex_jobs SET status='completed' WHERE upload_id=?", (self.first,))
        self.runner._record_unexpected_failure(self.first, 'late error')
        self.assertEqual(self.job(self.first)['status'], 'completed')
        self.runner.stopping.set()
        self.runner._record_unexpected_failure(self.second, 'interrupted')
        self.assertEqual(self.job(self.second)['status'], 'partial')

    def test_restart_recovers_running_job_without_discarding_saved_data(self):
        self.seed(self.second, saved=True)
        with database(self.db) as db:
            db.execute("UPDATE codex_jobs SET status='running' WHERE upload_id=?", (self.second,))
            before = tuple(db.execute('SELECT * FROM drafts').fetchone())
        observed = []

        def process(uid):
            observed.append(self.job(uid)['status'])
            self.finish_second(uid)

        with patch.object(self.runner, '_process', side_effect=process):
            self.runner.start()
            self.runner.stopping.wait(.1)
            self.runner.stop()
        self.assertFalse(self.runner.thread.is_alive())
        self.assertEqual(observed, [])
        self.assertEqual(self.job(self.second)['status'], 'partial')
        self.assertIn('手动', self.job(self.second)['stage'])
        with database(self.db) as db:
            self.assertEqual(tuple(db.execute('SELECT * FROM drafts').fetchone()), before)

    def test_unfinished_cli_is_terminated_when_call_unregisters(self):
        process = Mock()
        process.poll.return_value = None
        self.runner._track_process(process)
        with patch('codex_assist.terminate_process') as terminate:
            self.runner._track_process(None)
        terminate.assert_called_once_with(process)
        self.assertFalse(self.runner.processes)

    def test_stop_attempts_all_children_even_if_one_termination_fails(self):
        first, second = Mock(), Mock()
        self.runner.processes = {1: first, 2: second}
        with patch('codex_assist.terminate_process', side_effect=[OSError('kill failed'), None]) as terminate, \
             self.assertLogs('codex_assist', 'ERROR'):
            self.runner.stop()
        self.assertEqual([c.args[0] for c in terminate.call_args_list], [first, second])
        self.runner.processes.clear()


if __name__ == '__main__':
    unittest.main()
