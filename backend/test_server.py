import base64
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from server import database, initialize, make_handler, password_hash


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "bank.sqlite3"
        with database(self.db_path) as db:
            initialize(db)
            db.execute("INSERT INTO users VALUES (?,?,?)", ("admin", password_hash("admin-password-123"), "admin"))
            db.execute("INSERT INTO users VALUES (?,?,?)", ("teacher", password_hash("teacher-password-123"), "teacher"))
            db.commit()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.db_path))
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join()
        self.tmp.cleanup()

    def call(self, path, method="GET", payload=None, user="admin", password=None):
        headers = {}
        if user:
            token = base64.b64encode(f"{user}:{password or user+'-password-123'}".encode()).decode()
            headers["Authorization"] = "Basic " + token
        body = None if payload is None else json.dumps(payload).encode()
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = Request(f"http://127.0.0.1:{self.server.server_port}{path}", data=body, headers=headers, method=method)
        try:
            with urlopen(req) as resp:
                return resp.status, json.load(resp)
        except HTTPError as err:
            return err.code, json.load(err) if err.headers.get("Content-Type", "").startswith("application/json") else None

    def sample(self, number):
        return {"id": f"YW-2-{number}", "batchId": "YW-2", "number": number,
                "source": "YW", "topic": "应用题", "difficulty": "中档", "stemHtml": "题干",
                "figureHtml": "", "answerHtml": "<math><mn>42</mn></math>",
                "analysisHtml": "解析", "handwrittenMethod": "算术法", "verification": "复核通过"}

    def test_batch_dedup_edit_and_history(self):
        self.assertEqual(self.call("/api/questions", user=None)[0], 401)
        self.assertEqual(self.call("/api/batches/import", "POST", {"questions": [self.sample(1)]}, user="teacher")[0], 403)
        status, result = self.call("/api/batches/import", "POST", {"questions": [self.sample(1), self.sample(2)]})
        self.assertEqual((status, result["inserted"]), (200, 2))
        self.assertEqual(self.call("/api/batches/import", "POST", {"questions": [self.sample(1), self.sample(2)]})[1]["skipped"], 2)
        self.assertEqual(len(self.call("/api/questions?batch_id=YW-2", user="teacher")[1]), 2)
        status, updated = self.call("/api/questions/YW-2-1", "PATCH", {"expectedVersion": 1, "answerHtml": "新答案"})
        self.assertEqual((status, updated["version"], updated["answerHtml"]), (200, 2, "新答案"))
        self.assertEqual(self.call("/api/questions/YW-2-1", "PATCH", {"expectedVersion": 1, "answerHtml": "旧写入"})[0], 409)
        history = self.call("/api/questions/YW-2-1/history")[1]
        self.assertEqual([(h["version"], h["action"]) for h in history], [(1, "import"), (2, "edit")])

    def test_invalid_batch_is_atomic(self):
        bad = self.sample(2)
        bad["answerHtml"] = ""
        self.assertEqual(self.call("/api/batches/import", "POST", {"questions": [self.sample(1), bad]})[0], 400)
        self.assertEqual(self.call("/api/questions")[1], [])

    def test_home_redirect_serves_chinese_filename(self):
        token = base64.b64encode(b"admin:admin-password-123").decode()
        req = Request(f"http://127.0.0.1:{self.server.server_port}/", headers={"Authorization": "Basic " + token})
        with urlopen(req) as response:
            self.assertEqual(response.status, 200)
            self.assertIn("%E6%89%8B", response.url)
            self.assertIn(b"<!doctype html>", response.read(100).lower())


if __name__ == "__main__":
    unittest.main()
