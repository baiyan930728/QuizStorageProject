"""Small self-hosted quiz bank API using only Python's standard library."""
from __future__ import annotations

import argparse
import base64
import binascii
from contextlib import contextmanager, closing
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import sys
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
PROTOTYPE = ROOT / "prototype"
DEFAULT_DB = ROOT / "data" / "quiz.sqlite3"
FIELDS = ("id", "batchId", "number", "source", "topic", "difficulty", "stemHtml", "answerHtml", "analysisHtml")
EDITABLE = {"source", "topic", "difficulty", "stemHtml", "figureHtml", "answerHtml", "analysisHtml", "handwrittenMethod", "verification", "status"}
MAX_BODY = 5 * 1024 * 1024
SESSION_SECONDS = 7 * 24 * 3600
PRIMARY_TAGS = ('计算', '几何', '行程', '数论', '计数', '杂题', '应用题', '材料题')
SECONDARY_TAGS = {
    '计算': ('巧算与速算', '分数计算', '小数与百分数', '混合运算', '分数裂项', '数列规律'),
    '几何': ('三角形面积', '面积比', '割补法', '圆与扇形', '图形分割', '立体几何'),
    '行程': ('相遇问题', '追及问题', '多次相遇', '比例行程', '环形跑道', '流水行船'),
    '数论': ('整除', '余数', '质数与合数', '约数与倍数', '数字性质', '位值原理'),
    '计数': ('枚举法', '排列组合', '容斥原理', '抽屉原理', '概率', '图形计数'),
    '杂题': ('逻辑推理', '操作与策略', '最优化', '规律探索'),
    '应用题': ('和差倍问题', '盈亏问题', '工程问题', '浓度问题', '平均数', '分段计费', '配套问题'),
    '材料题': ('图表阅读', '信息提取', '综合材料'),
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
    return f"pbkdf2_sha256$310000${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, rounds, salt, expected = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(actual, bytes.fromhex(expected))
    except (ValueError, TypeError):
        return False


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(db_path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    return db


@contextmanager
def database(db_path: Path):
    with closing(connect(db_path)) as db:
        with db:
            yield db


def initialize(db: sqlite3.Connection) -> None:
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users (
      username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','teacher'))
    );
    CREATE TABLE IF NOT EXISTS batches (
      id TEXT PRIMARY KEY, title TEXT NOT NULL, source TEXT NOT NULL, created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS questions (
      id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES batches(id), number INTEGER NOT NULL,
      source TEXT NOT NULL, topic TEXT NOT NULL, difficulty TEXT NOT NULL,
      stem_html TEXT NOT NULL, figure_html TEXT NOT NULL, answer_html TEXT NOT NULL,
      analysis_html TEXT NOT NULL, handwritten_method TEXT NOT NULL, verification TEXT NOT NULL,
      paper_image TEXT NOT NULL, answer_image TEXT NOT NULL,
      status TEXT NOT NULL CHECK(status IN ('已入库','待审核')),
      version INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      UNIQUE(batch_id, number)
    );
    CREATE INDEX IF NOT EXISTS questions_batch_number ON questions(batch_id, number);
    CREATE TABLE IF NOT EXISTS revisions (
      id INTEGER PRIMARY KEY AUTOINCREMENT, question_id TEXT NOT NULL REFERENCES questions(id),
      version INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
      snapshot_json TEXT NOT NULL, created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS sessions (
      token_hash TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES users(username),
      csrf_token TEXT NOT NULL, expires_at INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
    CREATE TABLE IF NOT EXISTS tags (
      id INTEGER PRIMARY KEY AUTOINCREMENT, parent_id INTEGER REFERENCES tags(id),
      name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
    );
    CREATE UNIQUE INDEX IF NOT EXISTS tags_primary_unique ON tags(name) WHERE parent_id IS NULL;
    CREATE UNIQUE INDEX IF NOT EXISTS tags_secondary_unique ON tags(parent_id,name) WHERE parent_id IS NOT NULL;
    CREATE TABLE IF NOT EXISTS question_tags (
      question_id TEXT NOT NULL REFERENCES questions(id), tag_id INTEGER NOT NULL REFERENCES tags(id),
      is_primary INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(question_id,tag_id)
    );
    CREATE INDEX IF NOT EXISTS question_tags_tag ON question_tags(tag_id,question_id);
    CREATE UNIQUE INDEX IF NOT EXISTS one_primary_tag_per_question ON question_tags(question_id) WHERE is_primary=1;
    PRAGMA user_version=2;
    """)
    stamp = now()
    for primary in PRIMARY_TAGS:
        db.execute("INSERT OR IGNORE INTO tags(parent_id,name,created_at) VALUES (NULL,?,?)", (primary, stamp))
        parent_id = db.execute("SELECT id FROM tags WHERE parent_id IS NULL AND name=?", (primary,)).fetchone()[0]
        for secondary in SECONDARY_TAGS[primary]:
            db.execute("INSERT OR IGNORE INTO tags(parent_id,name,created_at) VALUES (?,?,?)", (parent_id, secondary, stamp))
    for row in db.execute("SELECT id,topic FROM questions WHERE NOT EXISTS (SELECT 1 FROM question_tags WHERE question_id=questions.id)").fetchall():
        import_topic_tags(db, row['id'], row['topic'])
    db.commit()


def tag_tree(db: sqlite3.Connection) -> list[dict]:
    rows = [dict(row) for row in db.execute("SELECT id,parent_id,name,active FROM tags ORDER BY id")]
    return [{**tag, 'children': [child for child in rows if child['parent_id'] == tag['id']]}
            for tag in rows if tag['parent_id'] is None]


def assign_tags(db: sqlite3.Connection, question_id: str, primary_id: int, secondary_ids: list[int]) -> None:
    parent = db.execute("SELECT id FROM tags WHERE id=? AND parent_id IS NULL AND active=1", (primary_id,)).fetchone()
    if not parent:
        raise ValueError("一级标签无效")
    ids = list(dict.fromkeys(secondary_ids))
    for tag_id in ids:
        child = db.execute("SELECT id FROM tags WHERE id=? AND parent_id=? AND active=1", (tag_id, primary_id)).fetchone()
        if not child:
            raise ValueError("二级标签必须属于所选一级标签")
    db.execute("DELETE FROM question_tags WHERE question_id=?", (question_id,))
    db.execute("INSERT INTO question_tags VALUES (?,?,1)", (question_id, primary_id))
    db.executemany("INSERT INTO question_tags VALUES (?,?,0)", [(question_id, tag_id) for tag_id in ids])


def import_topic_tags(db: sqlite3.Connection, question_id: str, topic: str) -> None:
    parts = [part.strip() for part in topic.split('·', 1)]
    aliases = {'计算模块': '计算', '数与计算': '计算', '几何模块': '几何', '应用题模块': '应用题',
               '计数模块': '计数', '数论模块': '数论', '平均数': '应用题'}
    primary_name = aliases.get(parts[0], parts[0])
    if primary_name not in PRIMARY_TAGS:
        primary_name = '杂题'
    secondary_name = parts[1] if len(parts) > 1 else ('' if parts[0] in PRIMARY_TAGS else parts[0])
    primary_id = db.execute("SELECT id FROM tags WHERE parent_id IS NULL AND name=?", (primary_name,)).fetchone()[0]
    if not secondary_name:
        assign_tags(db, question_id, primary_id, [])
        return
    db.execute("INSERT OR IGNORE INTO tags(parent_id,name,created_at) VALUES (?,?,?)", (primary_id, secondary_name, now()))
    secondary_id = db.execute("SELECT id FROM tags WHERE parent_id=? AND name=?", (primary_id, secondary_name)).fetchone()[0]
    assign_tags(db, question_id, primary_id, [secondary_id])


def row_record(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "batchId": row["batch_id"], "number": row["number"],
            "source": row["source"], "topic": row["topic"], "difficulty": row["difficulty"],
            "stemHtml": row["stem_html"], "figureHtml": row["figure_html"],
            "answerHtml": row["answer_html"], "analysisHtml": row["analysis_html"],
            "handwrittenMethod": row["handwritten_method"], "verification": row["verification"],
            "paperImage": row["paper_image"], "answerImage": row["answer_image"],
            "status": row["status"], "version": row["version"],
            "createdAt": row["created_at"], "updatedAt": row["updated_at"]}


def validate_record(item: object) -> dict:
    if not isinstance(item, dict):
        raise ValueError("每道题必须是对象")
    for field in FIELDS:
        value = item.get(field)
        if isinstance(value, bool) or (field == "number" and (not isinstance(value, int) or value < 1)) or (field != "number" and (not isinstance(value, str) or not value.strip())):
            raise ValueError(f"题目 {item.get('id', '?')} 缺少有效的 {field}")
    if len(item["id"]) > 160 or len(item["batchId"]) > 160:
        raise ValueError("题目或批次编号过长")
    if item.get("review") or item.get("status") not in (None, "已入库"):
        raise ValueError(f"题目 {item['id']} 仍需审核")
    return item


def make_handler(db_path: Path, control_token: str | None = None):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(PROTOTYPE), **kwargs)

        def respond(self, status: int, payload: dict | list, cookie: str | None = None):
            body = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            self.wfile.write(body)

        def authenticate(self, db: sqlite3.Connection):
            self.session = None
            try:
                cookies = SimpleCookie()
                cookies.load(self.headers.get("Cookie", ""))
                token = cookies["quiz_session"].value if "quiz_session" in cookies else ""
                if token:
                    session = db.execute("SELECT * FROM sessions WHERE token_hash=? AND expires_at>?", (hashlib.sha256(token.encode()).hexdigest(), int(time.time()))).fetchone()
                    if session:
                        row = db.execute("SELECT * FROM users WHERE username=?", (session["username"],)).fetchone()
                        if row:
                            self.session = session
                            return row
            except (ValueError, KeyError):
                pass
            header = self.headers.get("Authorization", "")
            try:
                scheme, encoded = header.split(" ", 1)
                if scheme.lower() != "basic":
                    raise ValueError
                username, password = base64.b64decode(encoded, validate=True).decode().split(":", 1)
                row = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
                if row and verify_password(password, row["password_hash"]):
                    return row
            except (ValueError, UnicodeError, binascii.Error):
                pass
            return None

        def csrf_ok(self) -> bool:
            return self.session is None or hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), self.session["csrf_token"])

        def body_json(self):
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                raise ValueError("请求体为空或超过 5 MB")
            return json.loads(self.rfile.read(length))

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/health":
                return self.respond(200, {"ok": True})
            if unquote(url.path) == "/登录.html":
                return super().do_GET()
            with database(db_path) as db:
                actor = self.authenticate(db)
                if not actor:
                    if url.path.startswith('/api/'):
                        return self.respond(401, {"error": "请先登录"})
                    self.send_response(302)
                    self.send_header("Location", "/" + quote("登录.html"))
                    self.end_headers()
                    return
                if url.path == "/api/me":
                    return self.respond(200, {"username": actor["username"], "role": actor["role"], "csrfToken": self.session["csrf_token"] if self.session else None})
                if url.path == "/api/tags":
                    return self.respond(200, tag_tree(db))
                if url.path == "/api/questions":
                    batch = parse_qs(url.query).get("batch_id", [None])[0]
                    sql = "SELECT * FROM questions" + (" WHERE batch_id=?" if batch else "") + " ORDER BY batch_id, number"
                    rows = db.execute(sql, (batch,) if batch else ()).fetchall()
                    return self.respond(200, [row_record(r) for r in rows])
                if url.path == "/api/batches":
                    return self.respond(200, [dict(r) for r in db.execute("SELECT * FROM batches ORDER BY created_at DESC")])
                if url.path.startswith("/api/questions/"):
                    rest = url.path[len("/api/questions/"):]
                    if rest.endswith("/tags"):
                        qid = unquote(rest[:-5])
                        rows = db.execute("SELECT t.id,t.parent_id,t.name,qt.is_primary FROM question_tags qt JOIN tags t ON t.id=qt.tag_id WHERE qt.question_id=? ORDER BY qt.is_primary DESC,t.id", (qid,)).fetchall()
                        return self.respond(200, [dict(r) for r in rows])
                    history = rest.endswith("/history")
                    qid = unquote(rest[:-8] if history else rest)
                    if history:
                        rows = db.execute("SELECT version,actor,action,snapshot_json,created_at FROM revisions WHERE question_id=? ORDER BY version", (qid,)).fetchall()
                        return self.respond(200, [{**dict(r), "snapshot": json.loads(r["snapshot_json"])} for r in rows])
                    row = db.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
                    return self.respond(200, row_record(row)) if row else self.respond(404, {"error": "题目不存在"})
                if url.path.startswith("/api/"):
                    return self.respond(404, {"error": "接口不存在"})
            if url.path == "/":
                self.send_response(302)
                self.send_header("Location", "/" + quote("YW-2手写答案融合样例.html"))
                self.end_headers()
                return
            return super().do_GET()

        def do_POST(self):
            if urlparse(self.path).path == "/api/internal/shutdown":
                import threading
                if self.client_address[0] not in ("127.0.0.1", "::1") or not control_token or not hmac.compare_digest(self.headers.get("X-Control-Token", ""), control_token):
                    return self.respond(403, {"error": "不允许关闭服务"})
                self.respond(200, {"stopping": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            path = urlparse(self.path).path
            if path == "/api/login":
                try:
                    body = self.body_json()
                    username, password = body.get("username"), body.get("password")
                    with database(db_path) as db:
                        row = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone() if isinstance(username, str) else None
                        if not row or not isinstance(password, str) or not verify_password(password, row["password_hash"]):
                            return self.respond(401, {"error": "用户名或密码错误"})
                        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                        db.execute("DELETE FROM sessions WHERE expires_at<=?", (int(time.time()),))
                        db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (hashlib.sha256(token.encode()).hexdigest(), username, csrf, int(time.time()) + SESSION_SECONDS))
                        db.commit()
                    cookie = f"quiz_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_SECONDS}"
                    if self.headers.get("X-Forwarded-Proto") == "https":
                        cookie += "; Secure"
                    return self.respond(200, {"username": username, "role": row["role"]}, cookie)
                except (ValueError, AttributeError, json.JSONDecodeError):
                    return self.respond(400, {"error": "登录请求无效"})
            if path == "/api/logout":
                with database(db_path) as db:
                    actor = self.authenticate(db)
                    if not actor:
                        return self.respond(401, {"error": "请先登录"})
                    if not self.csrf_ok():
                        return self.respond(403, {"error": "CSRF 校验失败"})
                    if self.session:
                        db.execute("DELETE FROM sessions WHERE token_hash=?", (self.session["token_hash"],))
                        db.commit()
                return self.respond(200, {"ok": True}, "quiz_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")
            if path == "/api/tags" or (path.startswith("/api/questions/") and path.endswith("/tags")):
                with database(db_path) as db:
                    actor = self.authenticate(db)
                    if not actor:
                        return self.respond(401, {"error": "请先登录"})
                    if actor["role"] != "admin" or not self.csrf_ok():
                        return self.respond(403, {"error": "需要管理员权限及有效登录"})
                    try:
                        body = self.body_json()
                        if path == "/api/tags":
                            name, parent_id = body.get("name"), body.get("parentId")
                            if not isinstance(name, str) or not name.strip() or len(name.strip()) > 60 or not isinstance(parent_id, int):
                                raise ValueError("需要二级标签名称和所属一级类")
                            parent = db.execute("SELECT 1 FROM tags WHERE id=? AND parent_id IS NULL AND active=1", (parent_id,)).fetchone()
                            if not parent:
                                raise ValueError("一级类不存在")
                            db.execute("INSERT INTO tags(parent_id,name,created_at) VALUES (?,?,?)", (parent_id, name.strip(), now()))
                            db.commit()
                            return self.respond(201, {"id": db.execute("SELECT last_insert_rowid()").fetchone()[0], "parentId": parent_id, "name": name.strip()})
                        qid = unquote(path[len("/api/questions/"):-5])
                        primary, secondary = body.get("primaryId"), body.get("secondaryIds", [])
                        if not isinstance(primary, int) or not isinstance(secondary, list) or any(not isinstance(x, int) for x in secondary):
                            raise ValueError("标签编号无效")
                        db.execute("BEGIN IMMEDIATE")
                        old = db.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
                        if not old:
                            db.rollback(); return self.respond(404, {"error": "题目不存在"})
                        if old["version"] != body.get("expectedVersion"):
                            db.rollback(); return self.respond(409, {"error": "题目已被其他人修改", "currentVersion": old["version"]})
                        assign_tags(db, qid, primary, secondary)
                        stamp = now()
                        db.execute("UPDATE questions SET version=?,updated_at=? WHERE id=?", (old["version"]+1, stamp, qid))
                        updated = row_record(db.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
                        updated["tags"] = [dict(r) for r in db.execute("SELECT tag_id,is_primary FROM question_tags WHERE question_id=?", (qid,))]
                        db.execute("INSERT INTO revisions(question_id,version,actor,action,snapshot_json,created_at) VALUES (?,?,?,?,?,?)", (qid,updated["version"],actor["username"],"tags",json.dumps(updated,ensure_ascii=False),stamp))
                        db.commit()
                        return self.respond(200, updated)
                    except (ValueError, AttributeError, json.JSONDecodeError, sqlite3.IntegrityError) as error:
                        db.rollback(); return self.respond(400, {"error": str(error)})
            if urlparse(self.path).path != "/api/batches/import":
                return self.respond(404, {"error": "接口不存在"})
            with database(db_path) as db:
                actor = self.authenticate(db)
                if not actor:
                    return self.respond(401, {"error": "请先登录"})
                if actor["role"] != "admin":
                    return self.respond(403, {"error": "需要管理员权限"})
                if not self.csrf_ok():
                    return self.respond(403, {"error": "CSRF 校验失败"})
                try:
                    body = self.body_json()
                    records = body.get("questions") if isinstance(body, dict) else None
                    if not isinstance(records, list) or not records or len(records) > 500:
                        raise ValueError("questions 必须是 1 至 500 道题的数组")
                    records = [validate_record(x) for x in records]
                    if len({x["id"] for x in records}) != len(records) or len({(x["batchId"], x["number"]) for x in records}) != len(records):
                        raise ValueError("批次内有重复题目 ID 或题号")
                    db.execute("BEGIN IMMEDIATE")
                    inserted = skipped = 0
                    stamp = now()
                    for q in records:
                        existing = db.execute("SELECT batch_id,number FROM questions WHERE id=?", (q["id"],)).fetchone()
                        if existing:
                            if (existing["batch_id"], existing["number"]) != (q["batchId"], q["number"]):
                                raise ValueError(f"题目 ID 冲突：{q['id']}")
                            skipped += 1
                            continue
                        db.execute("INSERT OR IGNORE INTO batches VALUES (?,?,?,?)", (q["batchId"], q.get("paperTitle", q["batchId"]), q["source"], stamp))
                        db.execute("""INSERT INTO questions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                   (q["id"], q["batchId"], q["number"], q["source"], q["topic"], q["difficulty"],
                                    q["stemHtml"], q.get("figureHtml", ""), q["answerHtml"], q["analysisHtml"],
                                    q.get("handwrittenMethod", ""), q.get("verification", ""),
                                    q.get("paperImage", ""), q.get("answerImage", ""), "已入库", 1, stamp, stamp))
                        snapshot = row_record(db.execute("SELECT * FROM questions WHERE id=?", (q["id"],)).fetchone())
                        import_topic_tags(db, q["id"], q["topic"])
                        db.execute("INSERT INTO revisions(question_id,version,actor,action,snapshot_json,created_at) VALUES (?,?,?,?,?,?)",
                                   (q["id"], 1, actor["username"], "import", json.dumps(snapshot, ensure_ascii=False), stamp))
                        inserted += 1
                    db.commit()
                    return self.respond(200, {"inserted": inserted, "skipped": skipped, "batchId": records[0]["batchId"]})
                except (ValueError, json.JSONDecodeError, sqlite3.IntegrityError) as error:
                    db.rollback()
                    return self.respond(400, {"error": str(error)})

        def do_PATCH(self):
            path = urlparse(self.path).path
            if not path.startswith("/api/questions/"):
                return self.respond(404, {"error": "接口不存在"})
            qid = unquote(path[len("/api/questions/"):])
            with database(db_path) as db:
                actor = self.authenticate(db)
                if not actor:
                    return self.respond(401, {"error": "请先登录"})
                if actor["role"] != "admin":
                    return self.respond(403, {"error": "需要管理员权限"})
                if not self.csrf_ok():
                    return self.respond(403, {"error": "CSRF 校验失败"})
                try:
                    body = self.body_json()
                    if not isinstance(body, dict) or not isinstance(body.get("expectedVersion"), int):
                        raise ValueError("需要 expectedVersion")
                    changes = {k: v for k, v in body.items() if k in EDITABLE}
                    if not changes or any(not isinstance(v, str) for v in changes.values()):
                        raise ValueError("没有可编辑字段或字段值无效")
                    if "status" in changes and changes["status"] not in ("已入库", "待审核"):
                        raise ValueError("状态无效")
                    if any(not changes[k].strip() for k in ("stemHtml", "answerHtml", "analysisHtml", "topic", "difficulty", "source") if k in changes):
                        raise ValueError("必填字段不能为空")
                    db.execute("BEGIN IMMEDIATE")
                    old = db.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
                    if not old:
                        return self.respond(404, {"error": "题目不存在"})
                    if old["version"] != body["expectedVersion"]:
                        return self.respond(409, {"error": "题目已被其他人修改，请刷新", "currentVersion": old["version"]})
                    columns = {"stemHtml":"stem_html","figureHtml":"figure_html","answerHtml":"answer_html","analysisHtml":"analysis_html",
                               "handwrittenMethod":"handwritten_method","paperImage":"paper_image","answerImage":"answer_image","verification":"verification"}
                    sets = ", ".join(f"{columns.get(k,k)}=?" for k in changes)
                    stamp = now()
                    db.execute(f"UPDATE questions SET {sets}, version=?, updated_at=? WHERE id=?",
                               (*changes.values(), old["version"] + 1, stamp, qid))
                    new = row_record(db.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
                    db.execute("INSERT INTO revisions(question_id,version,actor,action,snapshot_json,created_at) VALUES (?,?,?,?,?,?)",
                               (qid, new["version"], actor["username"], "edit", json.dumps(new, ensure_ascii=False), stamp))
                    db.commit()
                    return self.respond(200, new)
                except (ValueError, json.JSONDecodeError) as error:
                    db.rollback()
                    return self.respond(400, {"error": str(error)})

    return Handler


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("serve", "init-admin", "add-user", "set-password"))
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--user")
    parser.add_argument("--role", choices=("admin", "teacher"), default="teacher")
    parser.add_argument("--control-token")
    parser.add_argument("--password-stdin", action="store_true")
    args = parser.parse_args()
    with database(args.db) as db:
        initialize(db)
        if args.command != "serve":
            username = args.user or input("用户名: ").strip()
            if not username or ":" in username:
                raise SystemExit("用户名不能为空且不能含冒号")
            role = "admin" if args.command == "init-admin" else args.role
            if args.command == "add-user" and not db.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
                raise SystemExit("请先创建管理员")
            password = sys.stdin.readline().rstrip('\r\n') if args.password_stdin else getpass.getpass("密码: ")
            if len(password) < 12:
                raise SystemExit("密码至少 12 位")
            if args.command == "set-password":
                existing = db.execute("SELECT role FROM users WHERE username=?", (username,)).fetchone()
                if not existing:
                    raise SystemExit("用户不存在")
                db.execute("UPDATE users SET password_hash=? WHERE username=?", (password_hash(password), username))
                db.execute("DELETE FROM sessions WHERE username=?", (username,))
                role = existing['role']
            else:
                db.execute("INSERT INTO users VALUES (?,?,?)", (username, password_hash(password), role))
            db.commit()
            print(f"已设置 {role} 用户: {username}")
            return
        if not db.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
            raise SystemExit("先运行 init-admin 创建管理员")
    server = ThreadingHTTPServer((args.host, args.port), make_handler(args.db, args.control_token))
    print(f"QuizStorage: http://{args.host}:{args.port}/")
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
