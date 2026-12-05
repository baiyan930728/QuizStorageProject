import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codex_assist import Runner, enqueue, job_record, question_timeout_seconds, safe_markup, validate_response
from server import database, initialize


class CodexAssistTest(unittest.TestCase):
    def test_question_timeout_configuration(self):
        with patch.dict("os.environ", {"QUIZ_CODEX_QUESTION_TIMEOUT_SECONDS": "120"}):
            self.assertEqual(question_timeout_seconds(), 120)
        with patch.dict("os.environ", {"QUIZ_CODEX_QUESTION_TIMEOUT_SECONDS": "1"}):
            self.assertEqual(question_timeout_seconds(), 30)

    def test_queue_is_reusable_and_never_publishes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "test.sqlite3"
            with database(path) as db:
                initialize(db)
                db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) VALUES (?,?,?,?,?,?,?)",
                           ("a" * 32, "test.pdf", ".pdf", "待审核", 1, "admin", "now"))
                data = {"number": 1, "stemHtml": "原题", "reviewed": False}
                db.execute("INSERT INTO drafts VALUES (?,?,?,?,?,?,?)",
                           ("draft-1", "a" * 32, 1, 1, "待审核", json.dumps(data), "now"))
                db.commit()
                self.assertEqual(enqueue(db, "a" * 32, "now")["status"], "queued")
                self.assertEqual(enqueue(db, "a" * 32, "now")["total_count"], 1)
                self.assertEqual(job_record(db, "a" * 32)["done_count"], 0)
                row = db.execute("SELECT status,data_json FROM drafts").fetchone()
                self.assertEqual(row["status"], "待审核")
                self.assertFalse(json.loads(row["data_json"])["reviewed"])

    def test_model_html_cannot_execute_script(self):
        self.assertEqual(safe_markup('<p>x<script>alert(1)</script><math><mfrac><mn>1</mn><mn>2</mn></mfrac></math></p>'),
                         '<p>x<math><mfrac><mn>1</mn><mn>2</mn></mfrac></math></p>')

    def test_model_must_return_all_draft_ids(self):
        with self.assertRaises(ValueError):
            validate_response({"questions": []}, [{"id": "draft-1"}])

    def test_worker_keeps_generated_answer_in_review(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "data" / "test.sqlite3"
            upload_id = "b" * 32
            (root / "data" / "uploads" / upload_id).mkdir(parents=True)
            with database(path) as db:
                initialize(db)
                db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) VALUES (?,?,?,?,?,?,?)",
                           (upload_id, "test.pdf", ".pdf", "待审核", 1, "admin", "now"))
                data = {"number": 1, "page": 1, "stemHtml": "<p>计算</p>", "answerHtml": "",
                        "analysisHtml": "", "reviewed": False, "transcriptionVersion": 1}
                db.execute("INSERT INTO drafts VALUES (?,?,?,?,?,?,?)",
                           (upload_id + "-001", upload_id, 1, 1, "待审核", json.dumps(data), "now"))
                enqueue(db, upload_id, "now")
            result = {"draftId": upload_id + "-001", "stemHtml": "<p>计算</p>",
                      "answerHtml": "<math><mn>7</mn></math>", "analysisHtml": "<p>算得七。</p>",
                      "topic": "计算", "difficulty": "易", "secondaryTags": [],
                      "handwrittenMethod": "", "methodUsed": "independent", "methodDecision": "独立计算",
                      "notes": "", "confidence": "high", "checkExpression": "3+4", "checkResult": "7", "symbolicCheck": True}
            with patch("server.ROOT", root), patch("codex_assist.ROOT", root), \
                 patch("page_transcription.rebuild_upload", return_value=1), \
                 patch("codex_assist.run_group", return_value=[result]):
                Runner(path)._process(upload_id)
            with database(path) as db:
                row = db.execute("SELECT status,data_json FROM drafts").fetchone()
                self.assertEqual(row["status"], "待审核")
                saved = json.loads(row["data_json"])
                self.assertEqual(saved["answerHtml"], result["answerHtml"])
                self.assertFalse(saved["reviewed"])
                self.assertEqual(job_record(db, upload_id)["status"], "completed")

    def test_failed_question_does_not_block_next_question(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "data" / "test.sqlite3"
            upload_id = "c" * 32
            (root / "data" / "uploads" / upload_id).mkdir(parents=True)
            with database(path) as db:
                initialize(db)
                db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) VALUES (?,?,?,?,?,?,?)",
                           (upload_id, "test.pdf", ".pdf", "待审核", 2, "admin", "now"))
                for number in (1, 2):
                    data = {"number": number, "page": 1, "stemHtml": f"<p>第{number}题</p>",
                            "answerHtml": "", "analysisHtml": "", "reviewed": False,
                            "transcriptionVersion": 1}
                    db.execute("INSERT INTO drafts VALUES (?,?,?,?,?,?,?)",
                               (f"{upload_id}-{number:03}", upload_id, number, 1, "待审核", json.dumps(data), "now"))
                enqueue(db, upload_id, "now")
            result = {"draftId": upload_id + "-002", "stemHtml": "<p>第2题</p>",
                      "answerHtml": "<math><mn>7</mn></math>", "analysisHtml": "<p>算得七。</p>",
                      "topic": "计算", "difficulty": "易", "secondaryTags": [],
                      "handwrittenMethod": "", "methodUsed": "independent", "methodDecision": "独立计算",
                      "notes": "", "confidence": "high", "checkExpression": "3+4", "checkResult": "7", "symbolicCheck": True}
            def generate(drafts, *args, **kwargs):
                if drafts[0]["number"] == 1:
                    raise RuntimeError("单题解析超时")
                return [result]

            with patch("server.ROOT", root), patch("codex_assist.ROOT", root), \
                 patch("page_transcription.rebuild_upload", return_value=2), \
                 patch("codex_assist.run_group", side_effect=generate) as model:
                Runner(path)._process(upload_id)
            self.assertEqual(model.call_count, 2)
            self.assertTrue(all(len(call.args[0]) == 1 for call in model.call_args_list))
            with database(path) as db:
                rows = db.execute("SELECT data_json FROM drafts ORDER BY ordinal").fetchall()
                failed, succeeded = (json.loads(row[0]) for row in rows)
                self.assertEqual(failed["answerHtml"], "")
                self.assertIn("人工完成", failed["codexStatus"])
                self.assertEqual(succeeded["answerHtml"], result["answerHtml"])
                self.assertEqual(job_record(db, upload_id)["status"], "partial")


if __name__ == "__main__":
    unittest.main()
