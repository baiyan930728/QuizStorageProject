import base64
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import unquote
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

    def test_login_csrf_and_tag_taxonomy(self):
        base = f"http://127.0.0.1:{self.server.server_port}"
        with urlopen(base + "/") as public_login:
            self.assertIn("登录.html", unquote(public_login.url))
            self.assertIn(b"<!doctype html>", public_login.read(100).lower())
        def request(path, method="GET", payload=None, cookie=None, csrf=None):
            headers = {}
            if cookie:
                headers["Cookie"] = cookie
            if csrf:
                headers["X-CSRF-Token"] = csrf
            body = None if payload is None else json.dumps(payload).encode()
            if body is not None:
                headers["Content-Type"] = "application/json"
            req = Request(base + path, data=body, headers=headers, method=method)
            try:
                with urlopen(req) as resp:
                    return resp.status, json.load(resp), resp.headers.get("Set-Cookie")
            except HTTPError as err:
                return err.code, json.load(err), err.headers.get("Set-Cookie")

        self.assertEqual(request("/api/login", "POST", {"username": "admin", "password": "wrong"})[0], 401)
        status, _, set_cookie = request("/api/login", "POST", {"username": "admin", "password": "admin-password-123"})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", set_cookie)
        cookie = set_cookie.split(";", 1)[0]
        status, me, _ = request("/api/me", cookie=cookie)
        self.assertEqual((status, me["role"]), (200, "admin"))
        csrf = me["csrfToken"]
        status, tags, _ = request("/api/tags", cookie=cookie)
        self.assertEqual([x["name"] for x in tags], ["计算", "几何", "行程", "数论", "计数", "杂题", "应用题", "材料题"])
        travel = next(x for x in tags if x["name"] == "行程")
        self.assertIn("多次相遇", [x["name"] for x in travel["children"]])
        self.assertEqual(request("/api/tags", "POST", {"parentId": travel["id"], "name": "新标签"}, cookie=cookie)[0], 403)
        status, custom, _ = request("/api/tags", "POST", {"parentId": travel["id"], "name": "新标签"}, cookie=cookie, csrf=csrf)
        self.assertEqual((status, custom["name"]), (201, "新标签"))
        self.assertEqual(request("/api/batches/import", "POST", {"questions": [self.sample(1)]}, cookie=cookie)[0], 403)
        self.assertEqual(request("/api/batches/import", "POST", {"questions": [self.sample(1)]}, cookie=cookie, csrf=csrf)[0], 200)
        self.assertEqual(request("/api/questions/YW-2-1/tags", "POST", {"expectedVersion": 1, "primaryId": travel["id"], "secondaryIds": [custom["id"]]}, cookie=cookie, csrf=csrf)[0], 200)
        self.assertIn("新标签", [tag["name"] for tag in request("/api/questions/YW-2-1/tags", cookie=cookie)[1]])
        self.assertEqual(request("/api/logout", "POST", cookie=cookie, csrf=csrf)[0], 200)
        self.assertEqual(request("/api/me", cookie=cookie)[0], 401)


if __name__ == "__main__":
    unittest.main()
