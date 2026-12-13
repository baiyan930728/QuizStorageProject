import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from server import database, initialize
from codex_assist import Runner, enqueue
from job_timing import begin


class TaskRecoveryTest(unittest.TestCase):
    def test_restart_pauses_running_and_queued_without_touching_saved_work(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'quiz.sqlite3'
            with database(path) as db:
                initialize(db)
                for uid,status in [('run','running'),('queue','queued'),('done','completed'),('partial','partial')]:
                    db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) VALUES (?,'test.pdf','.pdf','待审核',2,'admin','start')",(uid,))
                    db.execute("INSERT INTO codex_jobs(upload_id,status,stage,done_count,total_count,results_ready,created_at,updated_at) VALUES (?,?,'old',1,2,1,'2026-12-06T00:00:00+00:00','2026-12-06T00:01:00+00:00')",(uid,status))
                    for i in (1,2):
                        data={'number':i,'stemHtml':'题干','answerHtml':'已保存答案' if i==1 else '', 'analysisHtml':'已保存解析' if i==1 else '', 'codexSuggestion':{'ok':True} if i==1 else None,'codexNeedsRegeneration':i!=1,'codexStatus':'旧状态','transcriptionVersion':1,'timeoutRetryPending':i==2}
                        db.execute("INSERT INTO drafts VALUES (?,?,?,3,'待审核',?,'old')",(uid+str(i),uid,i,json.dumps(data)))
                begin(db,'run','2026-12-06T00:00:00+00:00')
                saved=db.execute("SELECT data_json FROM drafts WHERE id='run1'").fetchone()[0]
            runner=Runner(path)
            with patch.object(runner.thread,'start') as start,patch('codex_assist.run_group') as model:
                runner.start();start.assert_called_once();model.assert_not_called()
            with database(path) as db:
                jobs={r['upload_id']:dict(r) for r in db.execute('SELECT * FROM codex_jobs')}
                self.assertEqual(jobs['run']['status'],'partial')
                self.assertEqual(jobs['queue']['status'],'partial')
                self.assertIn('手动',jobs['run']['stage'])
                self.assertEqual(jobs['done']['status'],'completed')
                self.assertEqual(jobs['partial']['stage'],'old')
                self.assertEqual(jobs['run']['done_count'],1)
                self.assertEqual(db.execute("SELECT data_json FROM drafts WHERE id='run1'").fetchone()[0],saved)
                data=json.loads(db.execute("SELECT data_json FROM drafts WHERE id='run2'").fetchone()[0])
                self.assertIn('手动',data['codexStatus'])
                timing=db.execute("SELECT * FROM codex_job_timing WHERE upload_id='run'").fetchone()
                self.assertIsNone(timing['segment_started_at']);self.assertEqual(timing['elapsed_seconds'],60)
                self.assertEqual(enqueue(db,'run','now')['status'],'queued')
                self.assertEqual(db.execute("SELECT data_json FROM drafts WHERE id='run1'").fetchone()[0],saved)

    def test_graceful_interruption_never_requeues_itself(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'quiz.sqlite3'
            with database(path) as db:
                initialize(db)
                db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) VALUES ('job','test.pdf','.pdf','待审核',0,'admin','now')")
                db.execute("INSERT INTO codex_jobs(upload_id,status,created_at,updated_at) VALUES ('job','running','now','now')")
            runner=Runner(path);runner.stopping.set();runner._record_unexpected_failure('job','interrupted')
            with database(path) as db:
                self.assertEqual(db.execute("SELECT status FROM codex_jobs").fetchone()[0],'partial')
                self.assertIn('手动',db.execute("SELECT stage FROM codex_jobs").fetchone()[0])
