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
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
PROTOTYPE = ROOT / "prototype"
DEFAULT_DB = ROOT / "data" / "quiz.sqlite3"
FIELDS = ("id", "batchId", "number", "source", "topic", "difficulty", "stemHtml", "answerHtml", "analysisHtml")
EDITABLE = {"source", "topic", "difficulty", "stemHtml", "figureHtml", "answerHtml", "analysisHtml", "handwrittenMethod", "verification", "status"}
MAX_BODY = 5 * 1024 * 1024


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
    PRAGMA user_version=1;
    """)
    db.commit()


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

        def respond(self, status: int, payload: dict | list):
            body = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def authenticate(self, db: sqlite3.Connection):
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
            self.send_response(HTTPStatus.UNAUTHORIZED)
            self.send_header("WWW-Authenticate", 'Basic realm="QuizStorage"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None

        def body_json(self):
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                raise ValueError("请求体为空或超过 5 MB")
            return json.loads(self.rfile.read(length))

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/health":
                return self.respond(200, {"ok": True})
            with database(db_path) as db:
                actor = self.authenticate(db)
                if not actor:
                    return
                if url.path == "/api/me":
                    return self.respond(200, {"username": actor["username"], "role": actor["role"]})
                if url.path == "/api/questions":
                    batch = parse_qs(url.query).get("batch_id", [None])[0]
                    sql = "SELECT * FROM questions" + (" WHERE batch_id=?" if batch else "") + " ORDER BY batch_id, number"
                    rows = db.execute(sql, (batch,) if batch else ()).fetchall()
                    return self.respond(200, [row_record(r) for r in rows])
                if url.path == "/api/batches":
                    return self.respond(200, [dict(r) for r in db.execute("SELECT * FROM batches ORDER BY created_at DESC")])
                if url.path.startswith("/api/questions/"):
                    rest = url.path[len("/api/questions/"):]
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
            if urlparse(self.path).path != "/api/batches/import":
                return self.respond(404, {"error": "接口不存在"})
            with database(db_path) as db:
                actor = self.authenticate(db)
                if not actor:
                    return
                if actor["role"] != "admin":
                    return self.respond(403, {"error": "需要管理员权限"})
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
                    return
                if actor["role"] != "admin":
                    return self.respond(403, {"error": "需要管理员权限"})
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
    parser.add_argument("command", choices=("serve", "init-admin", "add-user"))
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--user")
    parser.add_argument("--role", choices=("admin", "teacher"), default="teacher")
    parser.add_argument("--control-token")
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
            password = getpass.getpass("密码: ")
            if len(password) < 12:
                raise SystemExit("密码至少 12 位")
            db.execute("INSERT INTO users VALUES (?,?,?)", (username, password_hash(password), role))
            db.commit()
            print(f"已创建 {role}: {username}")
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
