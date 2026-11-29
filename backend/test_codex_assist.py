import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from codex_assist import enqueue, job_record, safe_markup, validate_response
from server import database, initialize


class CodexAssistTest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
