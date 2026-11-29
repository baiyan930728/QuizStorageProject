import base64
import io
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
            db.execute("INSERT INTO users(username,password_hash,role) VALUES (?,?,?)", ("admin", password_hash("admin-password-123"), "admin"))
            db.execute("INSERT INTO users(username,password_hash,role) VALUES (?,?,?)", ("teacher", password_hash("teacher-password-123"), "teacher"))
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

    def test_docx_upload_review_publish_and_teacher_permissions(self):
        from docx import Document

        document = Document()
        document.add_paragraph("1、甲有 12 个苹果，乙有 5 个，甲比乙多多少个？")
        document.add_paragraph("2、计算 3 + 4 的值。")
        binary = io.BytesIO()
        document.save(binary)
        payload = {"filename": "sample.docx", "contentBase64": base64.b64encode(binary.getvalue()).decode()}
        self.assertEqual(self.call("/api/uploads", "POST", payload, user="teacher")[0], 403)
        status, upload = self.call("/api/uploads", "POST", payload)
        self.assertEqual((status, upload["questionCount"]), (201, 2))
        upload_id = upload["id"]
        drafts = self.call(f"/api/uploads/{upload_id}/drafts", user="teacher")[1]
        self.assertEqual([draft["number"] for draft in drafts], [1, 2])
        draft_id = drafts[0]["id"]
        self.assertEqual(self.call(f"/api/drafts/{draft_id}", "PATCH", {"expectedVersion": 1, "reviewed": True}, user="teacher")[0], 403)
        self.assertEqual(self.call(f"/api/drafts/{draft_id}/publish", "POST")[0], 400)
        status, updated = self.call(f"/api/drafts/{draft_id}", "PATCH", {"expectedVersion": 1, "reviewed": True,
            "answerHtml": "<math><mn>7</mn></math>", "analysisHtml": "<math><mrow><mn>12</mn><mo>-</mo><mn>5</mn><mo>=</mo><mn>7</mn></mrow></math>"})
        self.assertEqual((status, updated["version"]), (200, 2))
        self.assertEqual(self.call(f"/api/drafts/{draft_id}/publish", "POST")[1]["inserted"], 1)
        self.assertEqual(self.call(f"/api/uploads/{upload_id}/publish", "POST")[0], 400)
        self.assertEqual(self.call(f"/api/questions/{draft_id}", user="teacher")[1]["status"], "已入库")
        self.assertEqual(self.call("/api/users", user="teacher")[0], 403)
        status, user = self.call("/api/users", "POST", {"username": "17623308728", "password": "sample-six"})
        self.assertEqual((status, user["role"]), (201, "teacher"))
        self.assertEqual(self.call("/api/users/17623308728", "PATCH", {"active": False})[0], 200)
        self.assertEqual(self.call("/api/questions", user="17623308728", password="sample-six")[0], 401)

    def test_question_and_answer_upload_preserves_stems_and_pairs_by_number(self):
        from docx import Document

        def document_file(lines, name):
            document = Document()
            for line in lines:
                document.add_paragraph(line)
            binary = io.BytesIO()
            document.save(binary)
            return {"filename": name, "contentBase64": base64.b64encode(binary.getvalue()).decode()}

        questions = document_file(["1、甲有 12 个苹果，乙有 5 个，甲比乙多多少个？",
                                   "2、计算 3 + 4 的值。"], "题目.docx")
        answers = document_file(["1、先列出甲乙数量，12 减 5 等于 7 个。",
                                 "2、3 加 4 得 7。"], "答案.docx")
        status, upload = self.call("/api/uploads", "POST", {"questionFile": questions, "answerFile": answers})
        self.assertEqual((status, upload["mode"], upload["questionCount"]), (201, "paired", 2))
        drafts = self.call(f"/api/uploads/{upload['id']}/drafts")[1]
        self.assertIn("苹果", drafts[0]["stemHtml"])
        self.assertNotIn("12 减 5", drafts[0]["stemHtml"])
        self.assertIn("12 减 5", drafts[0]["answerReference"])
        self.assertEqual(drafts[0]["answerMatchStatus"], "按题号配对")
        self.assertFalse(drafts[0]["reviewed"])
        status, answer_only = self.call("/api/uploads", "POST", {"answerFile": answers})
        self.assertEqual((status, answer_only["mode"]), (201, "answer_only"))
        draft = self.call(f"/api/uploads/{answer_only['id']}/drafts")[1][0]
        self.assertEqual(draft["stemHtml"], "")
        self.assertIn("12 减 5", draft["answerReference"])
        self.assertEqual(self.call(f"/api/drafts/{draft['id']}/publish", "POST")[0], 400)

    def test_photo_upload_and_crop_stays_in_draft(self):
        from PIL import Image, ImageDraw, ImageFont

        image = Image.new("RGB", (1300, 320), "white")
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 46)
        draw.text((35, 55), "1、计算 3+4 的值。", font=font, fill="black")
        binary = io.BytesIO()
        image.save(binary, format="PNG")
        status, upload = self.call("/api/uploads", "POST", {"filename": "photo.png", "contentBase64": base64.b64encode(binary.getvalue()).decode()})
        self.assertEqual(status, 201)
        draft = self.call(f"/api/uploads/{upload['id']}/drafts")[1][0]
        self.assertTrue(draft["pageImage"].endswith("page-001.png"))
        status, cropped = self.call(f"/api/drafts/{draft['id']}/crop", "POST", {"left": .1, "top": .1, "width": .6, "height": .7})
        self.assertEqual(status, 200)
        self.assertIn("crop-", cropped["figureHtml"])
        self.assertFalse(cropped["reviewed"])


if __name__ == "__main__":
    unittest.main()
