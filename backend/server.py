"""Small self-hosted quiz bank API using only Python's standard library."""
from __future__ import annotations

import argparse
import basket
import base64
import binascii
import mimetypes
from contextlib import contextmanager, closing
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse
from ingest import MAX_UPLOAD, extract
from pairing import prepare_drafts
import teaching
import inline_handwriting
from ai_assist import available as ai_available, suggest as ai_suggest
from codex_assist import Runner as CodexRunner, cli_available, initialize as initialize_codex, job_record as codex_job_record

ROOT = Path(__file__).resolve().parent.parent
PROTOTYPE = ROOT / "prototype"
DEFAULT_DB = ROOT / "data" / "quiz.sqlite3"
FIELDS = ("id", "batchId", "number", "source", "topic", "difficulty", "stemHtml", "answerHtml", "analysisHtml")
EDITABLE = {"source", "topic", "difficulty", "stemHtml", "figureHtml", "answerHtml", "analysisHtml", "handwrittenMethod", "verification", "status"}
MAX_BODY = 5 * 1024 * 1024
SESSION_SECONDS = 7 * 24 * 3600
from taxonomy import PRIMARY_TAGS, SECONDARY_TAGS
from taxonomy_migration import migrate_combination
from paper_structure import NUMBERING_FIELDS, identity_fields
from tag_catalog import load_catalog
from upload_visibility import deleted, hidden_resource
from pdf_naming import options as pdf_options, save as save_pdf_options


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def source_from_filename(filename: str) -> str:
    stem = Path(filename).stem
    match = re.search(r"-([A-Z]{1,5})-\d+(?:解析|答案)?$", stem, re.IGNORECASE)
    return match.group(1).upper() if match else stem[:80]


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
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_metadata'").fetchone():
        raise ValueError("本地服务不能使用云端教师库")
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
    CREATE INDEX IF NOT EXISTS questions_filter_source ON questions(source,difficulty,batch_id);
    CREATE INDEX IF NOT EXISTS questions_filter_difficulty ON questions(difficulty);
    CREATE TABLE IF NOT EXISTS question_numbering (
      question_id TEXT PRIMARY KEY REFERENCES questions(id), data_json TEXT NOT NULL
    );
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
    CREATE TABLE IF NOT EXISTS source_labels (
      name TEXT PRIMARY KEY, created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS uploads (
      id TEXT PRIMARY KEY, filename TEXT NOT NULL, file_ext TEXT NOT NULL,
      status TEXT NOT NULL, question_count INTEGER NOT NULL, actor TEXT NOT NULL,
      created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS drafts (
      id TEXT PRIMARY KEY, upload_id TEXT NOT NULL REFERENCES uploads(id),
      ordinal INTEGER NOT NULL, version INTEGER NOT NULL, status TEXT NOT NULL,
      data_json TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS drafts_upload ON drafts(upload_id,ordinal);
    CREATE TABLE IF NOT EXISTS upload_deletions (
      upload_id TEXT PRIMARY KEY REFERENCES uploads(id),
      deleted_at TEXT NOT NULL, deleted_by TEXT NOT NULL
    );
    PRAGMA user_version=3;
    """)
    basket.initialize(db)
    teaching.initialize(db)
    initialize_codex(db)
    from import_tag_reference import initialize as initialize_tag_reference
    initialize_tag_reference(db)
    if not any(row[1] == 'description' for row in db.execute('PRAGMA table_info(tags)')):
        db.execute("ALTER TABLE tags ADD COLUMN description TEXT NOT NULL DEFAULT ''")
    if not any(row[1] == "active" for row in db.execute("PRAGMA table_info(users)")):
        db.execute("ALTER TABLE users ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
    upload_columns = {row[1] for row in db.execute("PRAGMA table_info(uploads)")}
    for column, definition in (("answer_filename", "TEXT NOT NULL DEFAULT ''"),
                               ("answer_ext", "TEXT NOT NULL DEFAULT ''"),
                               ("mode", "TEXT NOT NULL DEFAULT 'question_only'"),
                               ("source_label", "TEXT NOT NULL DEFAULT ''"),
                               ("batch_name", "TEXT NOT NULL DEFAULT ''"),
                               ("is_exam", "INTEGER NOT NULL DEFAULT 1"),
                               ("auto_answer_pdf", "INTEGER NOT NULL DEFAULT 0"),
                               ("pdf_status", "TEXT NOT NULL DEFAULT ''"),
                               ("pdf_filename", "TEXT NOT NULL DEFAULT ''"),
                               ("pdf_title", "TEXT NOT NULL DEFAULT ''"),
                               ("pdf_numbering", "TEXT NOT NULL DEFAULT ''"),
                               ("pdf_start", "INTEGER NOT NULL DEFAULT 1"),
                               ("client_request_id", "TEXT")):
        if column not in upload_columns:
            db.execute(f"ALTER TABLE uploads ADD COLUMN {column} {definition}")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS upload_client_request ON uploads(actor,client_request_id) WHERE client_request_id IS NOT NULL")
    if not any(row[1] == "is_exam" for row in db.execute("PRAGMA table_info(batches)")):
        db.execute("ALTER TABLE batches ADD COLUMN is_exam INTEGER NOT NULL DEFAULT 1")
    migrate_combination(db)
    stamp = now()
    for label in ("YW", "BB", "GT"):
        db.execute("INSERT OR IGNORE INTO source_labels VALUES (?,?)", (label, stamp))
    for row in db.execute("SELECT DISTINCT source FROM questions WHERE source!=''"):
        db.execute("INSERT OR IGNORE INTO source_labels VALUES (?,?)", (row[0], stamp))
    for row in db.execute("SELECT id,filename,source_label,batch_name,is_exam FROM uploads"):
        label = row["source_label"] or source_from_filename(row["filename"])
        db.execute("INSERT OR IGNORE INTO source_labels VALUES (?,?)", (label, stamp))
        if not row["source_label"]:
            db.execute("UPDATE uploads SET source_label=? WHERE id=?", (label, row["id"]))
        if not row["batch_name"]:
            db.execute("UPDATE uploads SET batch_name=? WHERE id=?", (Path(row["filename"]).stem[:120], row["id"]))
        db.execute("INSERT OR IGNORE INTO batches(id,title,source,created_at,is_exam) VALUES (?,?,?,?,?)",
                   (row["id"], row["batch_name"] or Path(row["filename"]).stem[:120], label, stamp, row["is_exam"]))
        db.execute("UPDATE batches SET is_exam=? WHERE id=?", (row["is_exam"], row["id"]))
        db.execute("UPDATE batches SET title=? WHERE id=? AND title=?",
                   (row["batch_name"] or Path(row["filename"]).stem[:120], row["id"], row["filename"]))
    for primary in PRIMARY_TAGS:
        db.execute("INSERT OR IGNORE INTO tags(parent_id,name,created_at) VALUES (NULL,?,?)", (primary, stamp))
        parent_id = db.execute("SELECT id FROM tags WHERE parent_id IS NULL AND name=?", (primary,)).fetchone()[0]
        for secondary in SECONDARY_TAGS[primary]:
            db.execute("INSERT OR IGNORE INTO tags(parent_id,name,created_at) VALUES (?,?,?)", (parent_id, secondary, stamp))
    for row in db.execute("SELECT id,topic FROM questions WHERE NOT EXISTS (SELECT 1 FROM question_tags WHERE question_id=questions.id)").fetchall():
        import_topic_tags(db, row['id'], row['topic'])
    db.commit()


def tag_tree(db: sqlite3.Connection) -> list[dict]:
    rows = [dict(row) for row in db.execute("SELECT id,parent_id,name,active,description FROM tags WHERE active=1 ORDER BY id")]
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
    aliases = {'计算模块': '计算', '数与计算': '计算', '几何模块': '几何', '应用题模块': '应用题', '工程': '应用题',
               '计数模块': '计数', '数论模块': '数论', '平均数': '应用题', '杂题': '组合'}
    primary_name = aliases.get(parts[0], parts[0])
    if primary_name not in PRIMARY_TAGS:
        primary_name = '组合'
    secondary_name = ('工程问题' if parts[0] == '工程' else parts[1]) if len(parts) > 1 else ('' if parts[0] in PRIMARY_TAGS or parts[0] == '杂题' else parts[0])
    primary_id = db.execute("SELECT id FROM tags WHERE parent_id IS NULL AND name=?", (primary_name,)).fetchone()[0]
    if not secondary_name:
        assign_tags(db, question_id, primary_id, [])
        return
    db.execute("INSERT OR IGNORE INTO tags(parent_id,name,created_at) VALUES (?,?,?)", (primary_id, secondary_name, now()))
    secondary_id = db.execute("SELECT id FROM tags WHERE parent_id=? AND name=?", (primary_id, secondary_name)).fetchone()[0]
    assign_tags(db, question_id, primary_id, [secondary_id])


def save_numbering(db, record):
    if any(k in record for k in NUMBERING_FIELDS):
        printed = record.get('printedNumber',record['number'])
        unnumbered = record.get('unnumbered', False)
        if type(unnumbered) is not bool:
            raise ValueError('无题号标记无效')
        if type(printed) is not int or not (printed == 0 if unnumbered else 1 <= printed <= 999):
            raise ValueError('原卷题号无效')
        if unnumbered and (not isinstance(record.get('unnumberedKey'),str)
                or not re.fullmatch(r'page\d{1,5}:[0-9a-f]{20}',record['unnumberedKey'])
                or record.get('parentNumber',0) != 0 or record.get('subNumber',0) != 0):
            raise ValueError('无题号题目的内部定位标识无效')
        if not isinstance(record.get('section',''),str) or len(record.get('section',''))>100 or any(type(record.get(k,0)) is not int or not 0<=record.get(k,0)<=999 for k in ('parentNumber','subNumber')):
            raise ValueError('原卷编号层级无效')
        data=identity_fields(record)
        db.execute('INSERT OR REPLACE INTO question_numbering VALUES (?,?)',(record['id'],json.dumps(data,ensure_ascii=False)))


def row_record(row: sqlite3.Row, db=None) -> dict:
    record = {"id": row["id"], "batchId": row["batch_id"], "number": row["number"],
            "source": row["source"], "topic": row["topic"], "difficulty": row["difficulty"],
            "stemHtml": row["stem_html"], "figureHtml": row["figure_html"],
            "answerHtml": row["answer_html"], "analysisHtml": row["analysis_html"],
            "handwrittenMethod": row["handwritten_method"], "verification": row["verification"],
            "paperImage": row["paper_image"], "answerImage": row["answer_image"],
            "status": row["status"], "version": row["version"],
            "createdAt": row["created_at"], "updatedAt": row["updated_at"]}
    metadata=row['numbering_json'] if 'numbering_json' in row.keys() else None
    if metadata is None and db is not None:
        saved=db.execute('SELECT data_json FROM question_numbering WHERE question_id=?',(row['id'],)).fetchone()
        metadata=saved[0] if saved else None
    if metadata:
        record.update({k:v for k,v in json.loads(metadata).items() if k in NUMBERING_FIELDS})
    return record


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


def draft_record(row: sqlite3.Row) -> dict:
    from content_intake import clean_question
    return clean_question({"id": row["id"], "uploadId": row["upload_id"], "ordinal": row["ordinal"],
            "version": row["version"], "status": row["status"], **json.loads(row["data_json"])})


def suggest_draft(db: sqlite3.Connection, row: sqlite3.Row, *, only_untouched: bool = False) -> dict:
    if only_untouched and row["version"] != 1:
        return draft_record(row)
    draft = draft_record(row)
    folder = ROOT / "data" / "uploads" / row["upload_id"]
    image = folder / Path(draft["pageImage"]).name if draft.get("pageImage") else None
    answer_image = folder / Path(draft["answerPageImage"]).name if draft.get("answerPageImage") else None
    if draft.get('mode') == inline_handwriting.MODE:
        if draft.get('questionCropImage'):
            image = folder / Path(draft['questionCropImage']).name
        if draft.get('answerCropImage'):
            answer_image = folder / Path(draft['answerCropImage']).name
    names = [r[0] for r in db.execute("SELECT name FROM tags WHERE parent_id IS NOT NULL AND active=1 ORDER BY id")]
    snapshot=load_catalog(db_path=Path(db.execute('PRAGMA database_list').fetchone()[2]))
    suggestion = ai_suggest(draft, image, names, answer_image, tag_catalog=snapshot)
    if getattr(snapshot, 'trace', None):
        teaching.record(snapshot, row["upload_id"], [draft], "单题建议", snapshot.trace, db)
    data = json.loads(row["data_json"])
    data["aiSuggestion"] = suggestion
    if draft.get('mode') == inline_handwriting.MODE and not data.get('codexSuggestion'):
        inline_handwriting.result_status(data, suggestion)
    data["aiStatus"] = "已生成，待人工审核"
    for key in ("topic", "difficulty", "secondaryTags"):
        if suggestion.get(key):
            data[key] = suggestion[key]
    for key in ("answerHtml", "analysisHtml", "handwrittenMethod"):
        if suggestion.get(key) and not data.get(key):
            data[key] = suggestion[key]
    if draft.get("mode") == "answer_only" and suggestion.get("stemHtml") and not data.get("stemHtml"):
        data["stemHtml"] = suggestion["stemHtml"]
    data["reviewed"] = False
    condition = " AND version=1" if only_untouched else ""
    db.execute("UPDATE drafts SET data_json=?,version=version+1,updated_at=? WHERE id=?" + condition,
               (json.dumps(data, ensure_ascii=False), now(), row["id"]))
    db.commit()
    fresh = db.execute("SELECT * FROM drafts WHERE id=?", (row["id"],)).fetchone()
    return draft_record(fresh)


def generate_upload_answers(db_path: Path, upload_id: str) -> None:
    # Work outside the HTTP request; slow model calls never hold the upload response.
    with database(db_path) as db:
        ids = [r[0] for r in db.execute("SELECT id FROM drafts WHERE upload_id=? ORDER BY ordinal", (upload_id,))]
    for draft_id in ids:
        with database(db_path) as db:
            row = db.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
            if not row or row["version"] != 1:
                continue
            try:
                suggest_draft(db, row, only_untouched=True)
            except Exception as error:
                data = json.loads(row["data_json"])
                data["aiStatus"] = "生成失败，请重试：" + str(error)[:180]
                db.execute("UPDATE drafts SET data_json=?,updated_at=? WHERE id=? AND version=1",
                           (json.dumps(data, ensure_ascii=False), now(), draft_id))
                db.commit()


def publish_drafts(db: sqlite3.Connection, rows: list[sqlite3.Row], actor: str) -> dict:
    if not rows:
        raise ValueError("没有待入库题目")
    prepared = []
    for row in rows:
        draft = draft_record(row)
        if row["status"] == "已入库":
            continue
        if not draft.get("reviewed"):
            raise ValueError(f"第 {draft['number']} 题尚未确认题干与原卷")
        record = {"id": row["id"], "batchId": row["upload_id"], "number": draft.get("number"),
                  "source": draft.get("source", ""), "topic": draft.get("topic", ""),
                  "difficulty": draft.get("difficulty", ""), "stemHtml": draft.get("stemHtml", ""),
                  "figureHtml": draft.get("figureHtml", ""), "answerHtml": draft.get("answerHtml", ""),
                  "analysisHtml": draft.get("analysisHtml", ""), "paperImage": draft.get("pageImage", ""),
                  "answerImage": draft.get("answerPageImage", ""), "verification": "人工核对", "status": "已入库"}
        record.update({k:draft[k] for k in NUMBERING_FIELDS if k in draft})
        validate_record(record)
        prepared.append((row, record))
    if not prepared:
        return {"inserted": 0, "skipped": len(rows)}
    stamp = now()
    upload = db.execute("SELECT * FROM uploads WHERE id=?", (rows[0]["upload_id"],)).fetchone()
    db.execute("INSERT OR IGNORE INTO batches(id,title,source,created_at,is_exam) VALUES (?,?,?,?,?)", (upload["id"], upload["batch_name"] or Path(upload["filename"]).stem, prepared[0][1]["source"], stamp, upload["is_exam"]))
    for row, q in prepared:
        db.execute("""INSERT INTO questions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (q["id"], q["batchId"], q["number"], q["source"], q["topic"], q["difficulty"],
                    q["stemHtml"], q["figureHtml"], q["answerHtml"], q["analysisHtml"],
                    json.loads(row["data_json"]).get("handwrittenMethod", ""), "人工核对",
                    q["paperImage"], q["answerImage"], "已入库", 1, stamp, stamp))
        save_numbering(db,q)
        import_topic_tags(db, q["id"], q["topic"])
        selected = json.loads(row["data_json"]).get("secondaryTags", [])
        if isinstance(selected, list) and selected:
            primary = db.execute("SELECT t.id FROM question_tags qt JOIN tags t ON t.id=qt.tag_id WHERE qt.question_id=? AND qt.is_primary=1", (q["id"],)).fetchone()[0]
            names = [name for name in selected if isinstance(name, str) and len(name) <= 60][:10]
            tag_ids = []
            for name in names:
                tag = db.execute("SELECT id FROM tags WHERE parent_id=? AND name=? AND active=1", (primary, name)).fetchone()
                if not tag:
                    raise ValueError(f"二级标签“{name}”不属于当前一级类，请先在题库中创建或修改")
                tag_ids.append(tag[0])
            assign_tags(db, q["id"], primary, tag_ids)
        snapshot = row_record(db.execute("SELECT * FROM questions WHERE id=?", (q["id"],)).fetchone(),db)
        db.execute("INSERT INTO revisions(question_id,version,actor,action,snapshot_json,created_at) VALUES (?,?,?,?,?,?)",
                   (q["id"], 1, actor, "import", json.dumps(snapshot, ensure_ascii=False), stamp))
        db.execute("UPDATE drafts SET status='已入库',updated_at=? WHERE id=?", (stamp, row["id"]))
    remaining = db.execute("SELECT count(*) FROM drafts WHERE upload_id=? AND status!='已入库'", (upload["id"],)).fetchone()[0]
    db.execute("UPDATE uploads SET status=? WHERE id=?", ("已全部入库" if remaining == 0 else "部分入库", upload["id"]))
    return {"inserted": len(prepared), "skipped": len(rows) - len(prepared)}


def make_handler(db_path: Path, control_token: str | None = None, codex_runner: CodexRunner | None = None,
                 codex_enabled: bool = False, *, session_cookie="quiz_session",
                 allow_basic=True, worksheet_root=None):
    runner_lock = threading.Lock()

    def ensure_runner():
        nonlocal codex_runner
        if codex_runner is None and codex_enabled:
            with runner_lock:
                if codex_runner is None and cli_available():
                    candidate = CodexRunner(db_path)
                    candidate.start()
                    codex_runner = candidate
        return codex_runner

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
                token = cookies[session_cookie].value if session_cookie in cookies else ""
                if token:
                    session = db.execute("SELECT * FROM sessions WHERE token_hash=? AND expires_at>?", (hashlib.sha256(token.encode()).hexdigest(), int(time.time()))).fetchone()
                    if session:
                        row = db.execute("SELECT * FROM users WHERE username=?", (session["username"],)).fetchone()
                        if row and row["active"]:
                            self.session = session
                            return row
            except (ValueError, KeyError):
                pass
            if not allow_basic:
                return None
            header = self.headers.get("Authorization", "")
            try:
                scheme, encoded = header.split(" ", 1)
                if scheme.lower() != "basic":
                    raise ValueError
                username, password = base64.b64decode(encoded, validate=True).decode().split(":", 1)
                row = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
                if row and row["active"] and verify_password(password, row["password_hash"]):
                    return row
            except (ValueError, UnicodeError, binascii.Error):
                pass
            return None

        def csrf_ok(self) -> bool:
            return self.session is None or hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), self.session["csrf_token"])

        def body_json(self, limit=MAX_BODY):
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= limit:
                raise ValueError("请求体为空或超过大小限制")
            return json.loads(self.rfile.read(length))

        def send_asset(self, upload_id: str, filename: str):
            if not re.fullmatch(r"[0-9a-f]{32}", upload_id) or Path(filename).name != filename:
                return self.respond(404, {"error": "文件不存在"})
            target = ROOT / "data" / "uploads" / upload_id / filename
            if not target.is_file():
                return self.respond(404, {"error": "文件不存在"})
            body = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(filename)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if filename == 'answer-and-analysis.pdf':
                with database(db_path) as db:
                    upload = db.execute('SELECT * FROM uploads WHERE id=?', (upload_id,)).fetchone()
                name = pdf_options(upload)['pdfFilename']
                self.send_header('Content-Disposition', "attachment; filename=\"answer-and-analysis.pdf\"; filename*=UTF-8''" + quote(name, safe=''))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/health":
                return self.respond(200, {"ok": True, "codexAvailable": ensure_runner() is not None})
            if url.path == "/":
                self.send_response(302)
                self.send_header("Location", "/index.html")
                self.end_headers()
                return
            if unquote(url.path) in ("/index.html", "/登录.html"):
                content = (PROTOTYPE / "登录.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(content)
                return
            with database(db_path) as db:
                actor = self.authenticate(db)
                if not actor:
                    if url.path.startswith('/api/'):
                        return self.respond(401, {"error": "请先登录"})
                    self.send_response(302)
                    self.send_header("Location", "/index.html")
                    self.end_headers()
                    return
                if hidden_resource(db, url.path):
                    return self.respond(404, {"error": "记录不存在或已删除"})
                if url.path in ("/teaching.html", "/api/teaching") and actor["role"] != "admin":
                    return self.respond(403, {"error":"需要管理员权限"})
                if url.path == "/api/teaching":
                    params = parse_qs(url.query)
                    try:
                        if "source" in params:
                            result = teaching.source(db, params["source"][0])
                        elif "history" in params:
                            before = int(params.get("before", [2**63-1])[0])
                            if not 0 < before < 2**63:
                                raise ValueError("分页参数无效")
                            result = teaching.history(db, before)
                        else:
                            result = dict(settings=teaching.settings(db), items=teaching.entries(db), tags=tag_tree(db), structures=teaching.STRUCTURES)
                        return self.respond(200, result)
                    except ValueError as error:
                        return self.respond(400, {"error":str(error)})
                if url.path == "/api/cloud-sync":
                    if actor["role"] != "admin":
                        return self.respond(403, {"error": "需要管理员权限"})
                    import cloud_sync
                    return self.respond(200, cloud_sync.status(db))
                if url.path == "/api/model-queue":
                    if actor["role"] != "admin":
                        return self.respond(403, {"error": "需要管理员权限"})
                    if not codex_runner:
                        return self.respond(200, {"enabled": False})
                    return self.respond(200, {**codex_runner.call_gate.snapshot(),
                                              "enabled": True, "canResume": codex_runner.resume_ready.is_set()})
                if url.path == "/api/me":
                    return self.respond(200, {"username": actor["username"], "role": actor["role"], "csrfToken": self.session["csrf_token"] if self.session else None})
                if url.path == "/api/capabilities":
                    return self.respond(200, {"aiConfigured": ai_available(), "codexAvailable": ensure_runner() is not None,
                                              "formats": ["PDF", "DOCX", "PNG", "JPG", "WEBP", "TIFF"]})
                if url.path == "/api/users":
                    if actor["role"] != "admin":
                        return self.respond(403, {"error": "需要管理员权限"})
                    return self.respond(200, [dict(r) for r in db.execute("SELECT username,role,active FROM users ORDER BY role,username")])
                if url.path == "/api/uploads":
                    from job_timing import all_records
                    timings = all_records(db)
                    return self.respond(200, [{**dict(r), 'timing': timings.get(r['id']), 'pdfOptions': pdf_options(r)} for r in db.execute(
                        "SELECT u.*,j.status AS codex_status,j.stage AS codex_stage,j.done_count AS codex_done,j.total_count AS codex_total,j.error AS codex_error,j.results_ready AS codex_results_ready,j.retry_round AS codex_retry_round "
                        "FROM uploads u LEFT JOIN codex_jobs j ON j.upload_id=u.id WHERE NOT EXISTS "
                        "(SELECT 1 FROM upload_deletions d WHERE d.upload_id=u.id) ORDER BY u.created_at DESC")])
                if url.path.startswith("/api/uploads/"):
                    parts = url.path.split("/")
                    upload_id = parts[3] if len(parts) > 3 else ""
                    if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
                        return self.respond(404, {"error": "上传记录不存在"})
                    if not db.execute("SELECT 1 FROM uploads WHERE id=?", (upload_id,)).fetchone():
                        return self.respond(404, {"error": "上传记录不存在"})
                    if len(parts) == 6 and parts[4] == "files":
                        return self.send_asset(upload_id, unquote(parts[5]))
                    if len(parts) == 5 and parts[4] == "drafts":
                        return self.respond(200, [draft_record(r) for r in db.execute("SELECT * FROM drafts WHERE upload_id=? ORDER BY ordinal", (upload_id,))])
                    if len(parts) == 5 and parts[4] == "codex-job":
                        return self.respond(200, codex_job_record(db, upload_id) or {"status": "none", "done_count": 0, "total_count": 0})
                if url.path.startswith("/api/drafts/"):
                    draft_id = unquote(url.path[len("/api/drafts/"):])
                    row = db.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
                    return self.respond(200, draft_record(row)) if row else self.respond(404, {"error": "草稿不存在"})
                if url.path == "/api/basket":
                    db.execute("BEGIN")
                    return self.respond(200, basket.read(db, actor['username']))
                if url.path == "/api/tags":
                    return self.respond(200, tag_tree(db))
                if url.path == "/api/source-labels":
                    return self.respond(200, [r[0] for r in db.execute("SELECT name FROM source_labels ORDER BY name")])
                if url.path == "/api/question-page":
                    from question_queries import question_page
                    try:
                        return self.respond(200, question_page(db, url.query))
                    except ValueError as error:
                        return self.respond(400, {"error": str(error)})
                if url.path == "/api/questions":
                    filters = parse_qs(url.query)
                    conditions, values = ["NOT EXISTS (SELECT 1 FROM upload_deletions d WHERE d.upload_id=q.batch_id)"], []
                    for key, column in (("batch_id", "q.batch_id"), ("source", "q.source"), ("difficulty", "q.difficulty")):
                        if filters.get(key, [""])[0]:
                            conditions.append(f"{column}=?")
                            values.append(filters[key][0])
                    if filters.get("primary", [""])[0]:
                        conditions.append("EXISTS (SELECT 1 FROM question_tags qt JOIN tags t ON t.id=qt.tag_id WHERE qt.question_id=q.id AND qt.is_primary=1 AND t.name=?)")
                        values.append(filters["primary"][0])
                    if filters.get("tag_id", [""])[0]:
                        try:
                            tag_id = int(filters["tag_id"][0])
                        except ValueError:
                            return self.respond(400, {"error": "知识点标签无效"})
                        conditions.append("EXISTS (SELECT 1 FROM question_tags qt WHERE qt.question_id=q.id AND qt.tag_id=?)")
                        values.append(tag_id)
                    if filters.get("q", [""])[0].strip():
                        term = "%" + filters["q"][0].strip()[:100].replace("%", "\\%").replace("_", "\\_") + "%"
                        conditions.append("(q.stem_html LIKE ? ESCAPE '\\' OR q.source LIKE ? ESCAPE '\\' OR q.topic LIKE ? ESCAPE '\\')")
                        values.extend((term, term, term))
                    sql = "SELECT q.*, n.data_json AS numbering_json FROM questions q LEFT JOIN question_numbering n ON n.question_id=q.id" + (" WHERE " + " AND ".join(conditions) if conditions else "") + " ORDER BY q.batch_id,q.number"
                    records = [row_record(row) for row in db.execute(sql, values)]
                    if records:
                        tags_by_question = {}
                        for tagged in db.execute("SELECT question_id,tag_id FROM question_tags"):
                            tags_by_question.setdefault(tagged[0], []).append(tagged[1])
                        for record in records:
                            record["tagIds"] = tags_by_question.get(record["id"], [])
                    return self.respond(200, records)
                if url.path == "/api/batches":
                    return self.respond(200, [dict(r) for r in db.execute("SELECT * FROM batches WHERE is_exam=1 AND NOT EXISTS (SELECT 1 FROM upload_deletions d WHERE d.upload_id=batches.id) ORDER BY created_at DESC")])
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
                    return self.respond(200, row_record(row,db)) if row else self.respond(404, {"error": "题目不存在"})
                if url.path.startswith("/api/"):
                    return self.respond(404, {"error": "接口不存在"})
            return super().do_GET()

        def do_DELETE(self):
            path = urlparse(self.path).path
            match = re.fullmatch(r'/api/uploads/([0-9a-f]{32})', path)
            if not match:
                return self.respond(404, {"error": "上传记录不存在"})
            upload_id = match[1]
            with database(db_path) as db:
                actor = self.authenticate(db)
                if not actor:
                    return self.respond(401, {"error": "请先登录"})
                if actor['role'] != 'admin' or not self.csrf_ok():
                    return self.respond(403, {"error": "需要管理员权限及有效登录"})
                db.execute('BEGIN IMMEDIATE')
                if not db.execute('SELECT 1 FROM uploads WHERE id=?', (upload_id,)).fetchone():
                    return self.respond(404, {"error": "上传记录不存在"})
                if deleted(db, upload_id):
                    return self.respond(200, {"id": upload_id, "deleted": True, "alreadyDeleted": True})
                job = db.execute('SELECT status FROM codex_jobs WHERE upload_id=?', (upload_id,)).fetchone()
                if job and job['status'] in ('running', 'queued'):
                    return self.respond(409, {"error": "本批次正在处理或排队，请处理结束后再删除"})
                db.execute('INSERT INTO upload_deletions VALUES (?,?,?)', (upload_id, now(), actor['username']))
                db.commit()
                return self.respond(200, {"id": upload_id, "deleted": True, "alreadyDeleted": False})

        def do_POST(self):
            if urlparse(self.path).path == "/api/internal/shutdown":
                import threading
                if self.client_address[0] not in ("127.0.0.1", "::1") or not control_token or not hmac.compare_digest(self.headers.get("X-Control-Token", ""), control_token):
                    return self.respond(403, {"error": "不允许关闭服务"})
                self.respond(200, {"stopping": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            path = urlparse(self.path).path
            if path == "/api/cloud-sync/retry":
                import cloud_sync
                with database(db_path) as db:
                    actor = self.authenticate(db)
                    if not actor:
                        return self.respond(401, {"error": "请先登录"})
                    if actor["role"] != "admin" or not self.csrf_ok():
                        return self.respond(403, {"error": "需要管理员权限或重新登录"})
                    if cloud_sync.enabled(db):
                        db.execute("UPDATE cloud_outbox SET due=0,error='' WHERE sent<revision AND error!=''")
                        db.commit()
                    return self.respond(200, cloud_sync.status(db))
            if path in ("/api/teaching", "/api/teaching/preview"):
                try:
                    with database(db_path) as db:
                        actor = self.authenticate(db)
                        if not actor:
                            return self.respond(401, {"error":"请先登录"})
                        if actor["role"] != "admin" or not self.csrf_ok():
                            return self.respond(403, {"error":"需要管理员权限或重新登录"})
                        body = self.body_json()
                        if path.endswith("/preview"):
                            result = teaching.preview(db, body)
                        else:
                            result = teaching.save(db, body, actor["username"])
                            db.commit()
                    return self.respond(200, result)
                except ValueError as error:
                    return self.respond(400, {"error":str(error)})
            if path in ("/api/basket", "/api/basket/preview", "/api/basket/docx"):
                try:
                    with database(db_path) as db:
                        actor = self.authenticate(db)
                        if not actor:
                            return self.respond(401, {"error": "请先登录"})
                        if not self.csrf_ok():
                            return self.respond(403, {"error": "CSRF 校验失败"})
                        body = self.body_json()
                        if path == "/api/basket":
                            result = basket.save(db, actor['username'], body)
                            db.commit()
                            return self.respond(200, result)
                        db.execute("BEGIN")
                        state = basket.read(db, actor['username'], full=True)
                        basket.check_revision(state, body)
                    # Do not hold a SQLite transaction or write an upload asset while rendering.
                    result = basket.export(state, worksheet_root or ROOT, path.rsplit('/', 1)[1])
                except basket.Conflict as error:
                    return self.respond(409, {"error": str(error)})
                except (ValueError, RuntimeError) as error:
                    return self.respond(400, {"error": str(error)})
                except Exception as error:
                    self.log_error("Worksheet export: %r", error)
                    return self.respond(500, {"error": "资料排版失败，请检查题图和公式或查看服务日志"})
                if path.endswith('/docx'):
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')
                    self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(state['title']+'.docx', safe=''))
                    self.send_header('Content-Length', str(len(result)))
                    self.send_header('Cache-Control', 'no-store')
                    self.end_headers()
                    self.wfile.write(result)
                    return
                return self.respond(200, result)
            if path == "/api/login":
                try:
                    body = self.body_json()
                    username, password = body.get("username"), body.get("password")
                    with database(db_path) as db:
                        row = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone() if isinstance(username, str) else None
                        if not row or not row["active"] or not isinstance(password, str) or not verify_password(password, row["password_hash"]):
                            return self.respond(401, {"error": "用户名或密码错误"})
                        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                        db.execute("DELETE FROM sessions WHERE expires_at<=?", (int(time.time()),))
                        db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (hashlib.sha256(token.encode()).hexdigest(), username, csrf, int(time.time()) + SESSION_SECONDS))
                        db.commit()
                    cookie = f"{session_cookie}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_SECONDS}"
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
                return self.respond(200, {"ok": True}, f"{session_cookie}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")
            if path == "/api/users" or path == "/api/source-labels" or path == "/api/uploads" or path.endswith("/publish") or path.endswith("/suggest") or path.endswith("/crop") or path.endswith("/codex") or path.endswith("/answer-pdf") or path.endswith("/review-all") or path.endswith("/recheck") or path == "/api/model-queue/resume":
                with database(db_path) as db:
                    actor = self.authenticate(db)
                    if not actor:
                        return self.respond(401, {"error": "请先登录"})
                    if actor["role"] != "admin" or not self.csrf_ok():
                        return self.respond(403, {"error": "需要管理员权限及有效登录"})
                    if hidden_resource(db, path):
                        return self.respond(404, {"error": "记录不存在或已删除"})
                    try:
                        if path == "/api/model-queue/resume":
                            if not ensure_runner():
                                return self.respond(503, {"error": "本机 Codex 未启用"})
                            codex_runner.resume(db)
                            return self.respond(200, {"resumed": True})
                        if path.startswith("/api/uploads/") and path.endswith("/review-all"):
                            upload_id = path[len("/api/uploads/"):-len("/review-all")]
                            if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
                                return self.respond(404, {"error": "上传记录不存在"})
                            upload = db.execute("SELECT * FROM uploads WHERE id=?", (upload_id,)).fetchone()
                            if not upload:
                                return self.respond(404, {"error": "上传记录不存在"})
                            db.execute("BEGIN IMMEDIATE")
                            job = db.execute("SELECT status FROM codex_jobs WHERE upload_id=?", (upload_id,)).fetchone()
                            if job and job["status"] in ("queued", "running"):
                                raise ValueError("本批仍在生成中，请等待完成后再审核")
                            rows = db.execute("SELECT * FROM drafts WHERE upload_id=? ORDER BY ordinal", (upload_id,)).fetchall()
                            if not rows:
                                raise ValueError("本批没有可审核题目")
                            pending = [row for row in rows if row["status"] != "已入库"]
                            required = {"stemHtml": "题干", "answerHtml": "答案", "analysisHtml": "解析", "source": "来源", "topic": "分类", "difficulty": "难度"}
                            for row in pending:
                                draft = draft_record(row)
                                missing = [label for field, label in required.items() if not isinstance(draft.get(field), str) or not draft[field].strip()]
                                if missing:
                                    raise ValueError(f"第 {draft.get('number', row['ordinal'])} 题缺少{'、'.join(missing)}，请先补全")
                            stamp = now()
                            reviewed = 0
                            for row in pending:
                                data = json.loads(row["data_json"])
                                if data.get("reviewed"):
                                    continue
                                data["reviewed"] = True
                                db.execute("UPDATE drafts SET data_json=?,version=version+1,updated_at=? WHERE id=?",
                                           (json.dumps(data, ensure_ascii=False), stamp, row["id"]))
                                reviewed += 1
                            db.commit()
                            return self.respond(200, {"reviewed": reviewed, "alreadyReviewed": len(pending) - reviewed, "alreadyPublished": len(rows) - len(pending)})
                        if path == "/api/source-labels":
                            body = self.body_json()
                            label = body.get("name", "").strip() if isinstance(body, dict) and isinstance(body.get("name"), str) else ""
                            if not re.fullmatch(r"[A-Za-z0-9_\u4e00-\u9fff-]{1,40}", label):
                                raise ValueError("来源标签须为 1 至 40 位中英文、数字、下划线或短横线")
                            label = label.upper() if label.isascii() else label
                            db.execute("INSERT OR IGNORE INTO source_labels VALUES (?,?)", (label, now()))
                            db.commit()
                            return self.respond(201, {"name": label})
                        if path.startswith("/api/uploads/") and path.endswith("/answer-pdf"):
                            from answer_pdf import generate
                            upload_id = path[len("/api/uploads/"):-len("/answer-pdf")]
                            if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
                                return self.respond(404, {"error": "上传记录不存在"})
                            upload = db.execute("SELECT * FROM uploads WHERE id=?", (upload_id,)).fetchone()
                            if not upload:
                                return self.respond(404, {"error": "上传记录不存在"})
                            body = self.body_json() if int(self.headers.get('Content-Length', '0')) else {}
                            if not isinstance(body, dict):
                                raise ValueError('PDF 设置无效')
                            settings = pdf_options(upload, body)
                            drafts = [draft_record(row) for row in db.execute("SELECT * FROM drafts WHERE upload_id=? ORDER BY ordinal", (upload_id,))]
                            if any(not draft.get("reviewed") for draft in drafts):
                                raise ValueError("请先审核本批全部题目，再生成配套答案 PDF")
                            folder = ROOT / "data" / "uploads" / upload_id
                            generate(settings['pdfTitle'], upload["source_label"], drafts, folder, heading=settings['pdfTitle'], numbering=settings['pdfNumbering'], start=settings['pdfStart'])
                            save_pdf_options(db, upload_id, settings)
                            db.execute("UPDATE uploads SET pdf_status='已生成' WHERE id=?", (upload_id,))
                            db.commit()
                            return self.respond(200, {"url": f"/api/uploads/{upload_id}/files/answer-and-analysis.pdf", "questionCount": len(drafts), **settings})
                        if path == "/api/users":
                            body = self.body_json()
                            username, password = body.get("username"), body.get("password")
                            if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_@.-]{3,40}", username) or not isinstance(password, str) or len(password) < 6:
                                raise ValueError("账号需 3 至 40 位，密码至少 6 位")
                            db.execute("INSERT INTO users(username,password_hash,role) VALUES (?,?,?)", (username, password_hash(password), "teacher"))
                            db.commit()
                            return self.respond(201, {"username": username, "role": "teacher", "active": 1})
                        if path == "/api/uploads":
                            body = self.body_json(limit=MAX_UPLOAD * 3)
                            request_id = body.get("clientRequestId")
                            if request_id is not None and (not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{16,80}", request_id)):
                                raise ValueError("上传请求标识无效")
                            if request_id:
                                saved = db.execute("SELECT id,filename,question_count,mode,status FROM uploads WHERE actor=? AND client_request_id=?", (actor["username"], request_id)).fetchone()
                                if saved:
                                    if deleted(db, saved['id']):
                                        return self.respond(409, {"error": "该上传记录已删除；重新选择文件可创建新批次"})
                                    return self.respond(200, {"id": saved["id"], "filename": saved["filename"], "questionCount": saved["question_count"], "mode": saved["mode"], "status": saved["status"], "reused": True})
                            if codex_enabled and not ensure_runner():
                                return self.respond(503, {"error": "服务未找到 Codex 命令，请检查启动环境后重试；原件尚未保存"})
                            question_file = body.get("questionFile")
                            answer_file = body.get("answerFile")
                            if question_file is None and answer_file is None and body.get("filename"):
                                question_file = body  # Compatible with existing single-file clients.
                            if not question_file and not answer_file:
                                raise ValueError("请选择题目卷或答案卷")
                            def decode_file(item):
                                if item is None:
                                    return None
                                filename, encoded = item.get("filename"), item.get("contentBase64")
                                if not isinstance(filename, str) or not filename.strip() or not isinstance(encoded, str):
                                    raise ValueError("文件名称或内容无效")
                                filename = Path(filename).name[:180]
                                ext = Path(filename).suffix.lower()
                                if ext not in {".pdf", ".docx", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}:
                                    raise ValueError("支持 PDF、DOCX 和常见照片格式")
                                try:
                                    content = base64.b64decode(encoded, validate=True)
                                except binascii.Error:
                                    raise ValueError("文件编码无效")
                                if not content or len(content) > MAX_UPLOAD:
                                    raise ValueError("单个文件不能超过 30 MB")
                                return filename, ext, content
                            question_input, answer_input = decode_file(question_file), decode_file(answer_file)
                            mode = "paired" if question_input and answer_input else "question_only" if question_input else "answer_only"
                            entry_mode = body.get("entryMode", "exam")
                            if entry_mode not in ("exam", "content", inline_handwriting.MODE):
                                raise ValueError("录入模式无效")
                            content_mode = entry_mode == "content"
                            handwritten = entry_mode == inline_handwriting.MODE
                            if handwritten:
                                if not question_input or answer_input or question_input[1] == ".docx":
                                    raise ValueError("同卷手写模式只接受题目 PDF 或图片，请勿另传答案卷")
                                if not ensure_runner():
                                    return self.respond(503, {"error": "同卷手写识别需要启用 Codex，尚未保存文件"})
                                mode = inline_handwriting.MODE
                            if content_mode:
                                if not question_input or answer_input:
                                    raise ValueError("资料录题只上传题目PDF，不接受答案卷")
                                if question_input[1] != ".pdf":
                                    raise ValueError("资料录题目前支持PDF")
                                mode = "content_only"
                            filename, ext = (question_input or answer_input)[:2]
                            batch_name = body.get("batchName", Path(filename).stem)
                            if not isinstance(batch_name, str) or not 1 <= len(batch_name.strip()) <= 120:
                                raise ValueError("试卷批次名称须为 1 至 120 个字符")
                            batch_name = batch_name.strip()
                            is_exam = body.get("createExamBatch", True)
                            if not isinstance(is_exam, bool):
                                raise ValueError("考试批次选项无效")
                            if content_mode:
                                is_exam = False
                            if not is_exam and not question_input:
                                raise ValueError("普通题库资料需要题目文件")
                            source_label = body.get("sourceLabel") or source_from_filename(filename)
                            if not body.get("sourceLabel"):
                                db.execute("INSERT OR IGNORE INTO source_labels VALUES (?,?)", (source_label, now()))
                            if not isinstance(source_label, str) or not db.execute("SELECT 1 FROM source_labels WHERE name=?", (source_label,)).fetchone():
                                raise ValueError("请选择已保存的题目来源标签")
                            auto_pdf = body.get("autoAnswerPdf", False)
                            if not isinstance(auto_pdf, bool):
                                raise ValueError("自动生成 PDF 选项无效")
                            upload_id = secrets.token_hex(16)
                            folder = ROOT / "data" / "uploads" / upload_id
                            folder.mkdir(parents=True)
                            try:
                                question_drafts, answer_drafts = [], []
                                if question_input:
                                    original = folder / ("original" + question_input[1])
                                    original.write_bytes(question_input[2])
                                    question_drafts = extract(original, folder)
                                if answer_input:
                                    answer_folder = folder / "answer"
                                    answer_folder.mkdir()
                                    answer_original = answer_folder / ("original" + answer_input[1])
                                    answer_original.write_bytes(answer_input[2])
                                    answer_drafts = extract(answer_original, answer_folder)
                                    shutil.copyfile(answer_original, folder / ("answer-original" + answer_input[1]))
                                drafts = prepare_drafts(question_drafts, answer_drafts, folder, upload_id, "question_only" if content_mode or handwritten else mode)
                                if content_mode:
                                    for draft in drafts:
                                        draft["mode"] = mode
                                        draft["warnings"] = [w for w in draft.get("warnings", []) if "题号重复" not in w]
                                if handwritten:
                                    if not any(folder.glob("page-*.png")):
                                        raise ValueError("同卷手写识别需要可读取的原页图")
                                    for draft in drafts:
                                        draft.update(mode=mode, answerMatchStatus="同卷手写，待识别")
                                if (content_mode or handwritten) and not drafts and list(folder.glob("page-*.png")):
                                    drafts = [{"number":1,"page":1,"rawText":"","stemHtml":"","figureHtml":"","answerHtml":"","analysisHtml":"","topic":"组合","difficulty":"中档","image":"page-001.png","warnings":[],"mode":mode}]
                                if not drafts:
                                    raise ValueError("没有提取到可读题目，请检查文件")
                            except Exception as error:
                                shutil.rmtree(folder)
                                raise ValueError("文件读取失败：" + str(error)[:200]) from error
                            stamp = now()
                            db.execute("""INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at,answer_filename,answer_ext,mode,source_label,batch_name,is_exam,auto_answer_pdf,client_request_id)
                                          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                       (upload_id, filename, ext, "待审核", len(drafts), actor["username"], stamp,
                                        answer_input[0] if answer_input else "", answer_input[1] if answer_input else "", mode, source_label, batch_name, int(is_exam), int(auto_pdf), request_id))
                            db.execute("INSERT INTO batches(id,title,source,created_at,is_exam) VALUES (?,?,?,?,?)", (upload_id, batch_name, source_label, stamp, int(is_exam)))
                            for ordinal, draft in enumerate(drafts, 1):
                                draft["source"] = source_label
                                draft["reviewed"] = False
                                draft["pageImage"] = f"/api/uploads/{upload_id}/files/{draft['image']}" if draft["image"] and question_input else ""
                                draft.pop("image", None)
                                db.execute("INSERT INTO drafts VALUES (?,?,?,?,?,?,?)", (f"{upload_id}-{ordinal:03}", upload_id, ordinal, 1, "待审核", json.dumps(draft, ensure_ascii=False), stamp))
                            db.commit()
                            if codex_enabled:
                                ensure_runner().enqueue(db, upload_id)
                            elif codex_runner:
                                codex_runner.enqueue(db, upload_id)
                            elif ai_available():
                                threading.Thread(target=generate_upload_answers, args=(db_path, upload_id), daemon=True).start()
                            return self.respond(201, {"id": upload_id, "filename": filename, "questionCount": len(drafts), "mode": mode, "status": "待审核",
                                                       "codexQueued": codex_runner is not None})
                        if path.startswith("/api/uploads/") and path.endswith("/codex"):
                            upload_id = path[len("/api/uploads/"):-len("/codex")]
                            if not re.fullmatch(r"[0-9a-f]{32}", upload_id) or not db.execute("SELECT 1 FROM uploads WHERE id=?", (upload_id,)).fetchone():
                                return self.respond(404, {"error": "上传记录不存在"})
                            if not ensure_runner():
                                return self.respond(503, {"error": "本机 Codex 尚未登录或未启用"})
                            return self.respond(202, codex_runner.enqueue(db, upload_id))
                        if path.startswith("/api/drafts/") and path.endswith("/recheck"):
                            draft_id = unquote(path[len("/api/drafts/"):-len("/recheck")])
                            body = self.body_json()
                            runner = ensure_runner()
                            if not runner:
                                return self.respond(503, {"error": "Codex 当前不可用"})
                            db.execute("BEGIN IMMEDIATE")
                            row = db.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
                            if not row:
                                return self.respond(404, {"error": "题目不存在"})
                            data = json.loads(row["data_json"])
                            if row["status"] == "已入库" or data.get("reviewed"):
                                raise ValueError("已审核或入库题目不会被覆盖，请先取消草稿审核")
                            if body.get("expectedVersion") != row["version"]:
                                return self.respond(409, {"error": "题目版本已变化，请刷新后重试"})
                            job = db.execute("SELECT status FROM codex_jobs WHERE upload_id=?", (row["upload_id"],)).fetchone()
                            if job and job[0] in ("queued", "running"):
                                return self.respond(409, {"error": "本批任务正在运行，请待本轮结束后单题复核"})
                            data.update(timeoutRetryPending=True, codexNeedsRegeneration=True,
                                        singleRetryReason="管理员要求单题复核", codexStatus="等待后台单题复核（10分钟）")
                            db.execute("UPDATE drafts SET data_json=?,version=version+1,updated_at=? WHERE id=?",
                                       (json.dumps(data,ensure_ascii=False),now(),draft_id))
                            db.execute("""INSERT INTO codex_jobs(upload_id,status,stage,created_at,updated_at,retry_round,results_ready)
                                VALUES (?,'queued','后台单题复核排队中',?,?,1,1) ON CONFLICT(upload_id) DO UPDATE SET
                                status='queued',stage='后台单题复核排队中',retry_round=1,results_ready=1,error='',updated_at=excluded.updated_at""",
                                (row["upload_id"],now(),now()))
                            from job_timing import reset as reset_timing
                            reset_timing(db, row['upload_id'])
                            db.commit()
                            runner.wakeup.set()
                            return self.respond(202, {"queued": True, "draftId": draft_id, "timeoutSeconds": 600})
                        if path.startswith("/api/drafts/") and path.endswith("/crop"):
                            from PIL import Image
                            draft_id = unquote(path[len("/api/drafts/"):-len("/crop")])
                            row = db.execute("SELECT * FROM drafts WHERE id=? AND status!='已入库'", (draft_id,)).fetchone()
                            if not row:
                                return self.respond(404, {"error": "待审草稿不存在"})
                            body = self.body_json()
                            values = [body.get(k) for k in ("left", "top", "width", "height")]
                            if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
                                raise ValueError("裁剪范围无效")
                            left, top, width, height = values
                            if min(left, top) < 0 or min(width, height) < .01 or left + width > 1 or top + height > 1:
                                raise ValueError("裁剪范围超出页面")
                            data = json.loads(row["data_json"])
                            source = ROOT / "data" / "uploads" / row["upload_id"] / Path(data.get("pageImage", "")).name
                            if not source.is_file():
                                raise ValueError("没有可裁剪的原页图像")
                            name = f"crop-{draft_id}.png"
                            with Image.open(source) as image:
                                box = (round(left * image.width), round(top * image.height),
                                       round((left + width) * image.width), round((top + height) * image.height))
                                image.crop(box).save(source.parent / name)
                            data["figureHtml"] = f'<img src="/api/uploads/{row["upload_id"]}/files/{name}" alt="第{data["number"]}题原图裁剪">'
                            data["reviewed"] = False
                            db.execute("UPDATE drafts SET data_json=?,version=version+1,updated_at=? WHERE id=?", (json.dumps(data, ensure_ascii=False), now(), draft_id))
                            db.commit()
                            return self.respond(200, draft_record(db.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()))
                        if path.startswith("/api/drafts/") and path.endswith("/suggest"):
                            draft_id = unquote(path[len("/api/drafts/"):-len("/suggest")])
                            row = db.execute("SELECT * FROM drafts WHERE id=? AND status!='已入库'", (draft_id,)).fetchone()
                            if not row:
                                return self.respond(404, {"error": "待审草稿不存在"})
                            if not ai_available():
                                return self.respond(503, {"error": "服务器尚未配置 AI 模型和 API 密钥"})
                            return self.respond(200, suggest_draft(db, row))
                        if path.startswith("/api/uploads/") and path.endswith("/publish"):
                            upload_id = path[len("/api/uploads/"):-len("/publish")]
                            rows = db.execute("SELECT * FROM drafts WHERE upload_id=? ORDER BY ordinal", (upload_id,)).fetchall()
                        elif path.startswith("/api/drafts/") and path.endswith("/publish"):
                            draft_id = unquote(path[len("/api/drafts/"):-len("/publish")])
                            rows = db.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchall()
                        else:
                            return self.respond(404, {"error": "接口不存在"})
                        db.execute("BEGIN IMMEDIATE")
                        result = publish_drafts(db, rows, actor["username"])
                        db.commit()
                        return self.respond(200, result)
                    except (ValueError, AttributeError, json.JSONDecodeError, sqlite3.IntegrityError, FileNotFoundError, TimeoutError) as error:
                        db.rollback()
                        return self.respond(400, {"error": str(error)})
            if path == "/api/tags" or (path.startswith("/api/questions/") and path.endswith("/tags")):
                with database(db_path) as db:
                    actor = self.authenticate(db)
                    if not actor:
                        return self.respond(401, {"error": "请先登录"})
                    if actor["role"] != "admin" or not self.csrf_ok():
                        return self.respond(403, {"error": "需要管理员权限及有效登录"})
                    try:
                        if hidden_resource(db, path):
                            return self.respond(404, {"error": "记录不存在或已删除"})
                        body = self.body_json()
                        if path == "/api/tags":
                            name, parent_id = body.get("name"), body.get("parentId")
                            description=body.get('description','')
                            if not isinstance(name, str) or not name.strip() or len(name.strip()) > 60 or type(parent_id) is not int or re.search(r'[\x00-\x1f\x7f]',name):
                                raise ValueError("需要二级标签名称和所属一级类")
                            if not isinstance(description,str) or len(description.strip())>300:
                                raise ValueError('识别说明最多300字')
                            db.execute('BEGIN IMMEDIATE')
                            parent = db.execute("SELECT 1 FROM tags WHERE id=? AND parent_id IS NULL AND active=1", (parent_id,)).fetchone()
                            if not parent:
                                raise ValueError("一级类不存在")
                            existing=db.execute('SELECT id,name,description,active FROM tags WHERE parent_id=? AND name=?',(parent_id,name.strip())).fetchone()
                            if existing:
                                if not existing['active']:
                                    raise ValueError('同名标签已停用，请联系管理员处理')
                                return self.respond(200,{'id':existing['id'],'parentId':parent_id,'name':existing['name'],'description':existing['description'],'created':False})
                            db.execute("INSERT INTO tags(parent_id,name,created_at,description) VALUES (?,?,?,?)", (parent_id, name.strip(), now(),description.strip()))
                            tag_id=db.execute('SELECT last_insert_rowid()').fetchone()[0]
                            db.commit()
                            return self.respond(201, {"id":tag_id, "parentId": parent_id, "name": name.strip(),'description':description.strip(),'created':True})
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
                        updated = row_record(db.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone(),db)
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
                        if deleted(db, q['batchId']):
                            raise ValueError('导入批次已删除，不能向其中追加题目')
                        existing = db.execute("SELECT batch_id,number FROM questions WHERE id=?", (q["id"],)).fetchone()
                        if existing:
                            if (existing["batch_id"], existing["number"]) != (q["batchId"], q["number"]):
                                raise ValueError(f"题目 ID 冲突：{q['id']}")
                            skipped += 1
                            continue
                        db.execute("INSERT OR IGNORE INTO batches(id,title,source,created_at) VALUES (?,?,?,?)", (q["batchId"], q.get("paperTitle", q["batchId"]), q["source"], stamp))
                        db.execute("""INSERT INTO questions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                   (q["id"], q["batchId"], q["number"], q["source"], q["topic"], q["difficulty"],
                                    q["stemHtml"], q.get("figureHtml", ""), q["answerHtml"], q["analysisHtml"],
                                    q.get("handwrittenMethod", ""), q.get("verification", ""),
                                    q.get("paperImage", ""), q.get("answerImage", ""), "已入库", 1, stamp, stamp))
                        save_numbering(db,q)
                        snapshot = row_record(db.execute("SELECT * FROM questions WHERE id=?", (q["id"],)).fetchone(),db)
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
            if path.startswith("/api/drafts/") or path.startswith("/api/users/") or path.startswith("/api/uploads/"):
                with database(db_path) as db:
                    actor = self.authenticate(db)
                    if not actor:
                        return self.respond(401, {"error": "请先登录"})
                    if actor["role"] != "admin" or not self.csrf_ok():
                        return self.respond(403, {"error": "需要管理员权限及有效登录"})
                    try:
                        if hidden_resource(db, path):
                            return self.respond(404, {"error": "记录不存在或已删除"})
                        body = self.body_json()
                        if not isinstance(body, dict):
                            raise ValueError("请求无效")
                        if path.startswith("/api/uploads/"):
                            upload_id = unquote(path[len("/api/uploads/"):])
                            upload = db.execute("SELECT * FROM uploads WHERE id=?", (upload_id,)).fetchone()
                            if not upload:
                                return self.respond(404, {"error": "上传记录不存在"})
                            if not any(key in body for key in ('batchName', 'pdfFilename', 'pdfTitle', 'pdfNumbering', 'pdfStart')):
                                raise ValueError('请提供批次名称或 PDF 设置')
                            settings = pdf_options(upload, body)
                            if 'batchName' in body:
                                batch_name = body['batchName']
                                if not isinstance(batch_name, str) or not 1 <= len(batch_name.strip()) <= 120:
                                    raise ValueError("试卷批次名称须为 1 至 120 个字符")
                                batch_name = batch_name.strip()
                                db.execute("UPDATE uploads SET batch_name=? WHERE id=?", (batch_name, upload_id))
                                db.execute("UPDATE batches SET title=? WHERE id=?", (batch_name, upload_id))
                            if any(key in body for key in ('pdfFilename', 'pdfTitle', 'pdfNumbering', 'pdfStart')):
                                save_pdf_options(db, upload_id, settings)
                                if settings != pdf_options(upload) and (ROOT/'data/uploads'/upload_id/'answer-and-analysis.pdf').is_file():
                                    db.execute("UPDATE uploads SET pdf_status='设置已修改，请重新生成 PDF' WHERE id=?", (upload_id,))
                            db.commit()
                            return self.respond(200, {**dict(db.execute("SELECT * FROM uploads WHERE id=?", (upload_id,)).fetchone()), 'pdfOptions': settings})
                        if path.startswith("/api/users/"):
                            username = unquote(path[len("/api/users/"):])
                            user = db.execute("SELECT * FROM users WHERE username=? AND role='teacher'", (username,)).fetchone()
                            if not user:
                                return self.respond(404, {"error": "教师不存在"})
                            if "active" in body:
                                if not isinstance(body["active"], bool):
                                    raise ValueError("账号状态无效")
                                db.execute("UPDATE users SET active=? WHERE username=?", (int(body["active"]), username))
                            if "password" in body:
                                if not isinstance(body["password"], str) or len(body["password"]) < 6:
                                    raise ValueError("密码至少 6 位")
                                db.execute("UPDATE users SET password_hash=? WHERE username=?", (password_hash(body["password"]), username))
                            if not ({"active", "password"} & body.keys()):
                                raise ValueError("没有可修改字段")
                            db.execute("DELETE FROM sessions WHERE username=?", (username,))
                            db.commit()
                            return self.respond(200, {"username": username, "role": "teacher", "active": bool(db.execute("SELECT active FROM users WHERE username=?", (username,)).fetchone()[0])})
                        draft_id = unquote(path[len("/api/drafts/"):])
                        row = db.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
                        if not row:
                            return self.respond(404, {"error": "草稿不存在"})
                        if row["status"] == "已入库":
                            return self.respond(409, {"error": "已入库题目请在题库中编辑"})
                        if body.get("expectedVersion") != row["version"]:
                            return self.respond(409, {"error": "草稿已被修改，请刷新"})
                        allowed = {"number", "source", "topic", "secondaryTags", "difficulty", "stemHtml", "figureHtml", "answerHtml", "analysisHtml", "reviewed"}
                        changes = {k: v for k, v in body.items() if k in allowed}
                        if not changes or any((not isinstance(v, bool) if k == "reviewed" else not isinstance(v, int) if k == "number" else not isinstance(v, list) or any(not isinstance(t, str) or len(t) > 60 for t in v) if k == "secondaryTags" else not isinstance(v, str)) for k, v in changes.items()):
                            raise ValueError("草稿字段无效")
                        data = json.loads(row["data_json"])
                        data.update(changes)
                        if data.get("topic") not in PRIMARY_TAGS:
                            raise ValueError("一级分类必须属于八大类")
                        if not isinstance(data.get("number"), int) or not 1 <= data["number"] <= 999:
                            raise ValueError("题号必须在 1 至 999 之间")
                        if not data.get("stemHtml", "").strip() or not data.get("source", "").strip():
                            raise ValueError("题干与来源不能为空")
                        db.execute("UPDATE drafts SET data_json=?,version=version+1,updated_at=? WHERE id=?", (json.dumps(data, ensure_ascii=False), now(), draft_id))
                        db.commit()
                        return self.respond(200, draft_record(db.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()))
                    except (ValueError, json.JSONDecodeError, sqlite3.IntegrityError) as error:
                        db.rollback()
                        return self.respond(400, {"error": str(error)})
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
                    if hidden_resource(db, path):
                        return self.respond(404, {"error": "记录不存在或已删除"})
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
                    new = row_record(db.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone(),db)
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
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--user")
    parser.add_argument("--role", choices=("admin", "teacher"), default="teacher")
    parser.add_argument("--control-token")
    parser.add_argument("--codex-assist", action="store_true")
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
            if args.command == "set-password":
                existing = db.execute("SELECT role FROM users WHERE username=?", (username,)).fetchone()
                if not existing:
                    raise SystemExit("用户不存在")
                if len(password) < (12 if existing['role'] == 'admin' else 6):
                    raise SystemExit("密码长度不足")
                db.execute("UPDATE users SET password_hash=? WHERE username=?", (password_hash(password), username))
                db.execute("DELETE FROM sessions WHERE username=?", (username,))
                role = existing['role']
            else:
                if len(password) < (12 if role == 'admin' else 6):
                    raise SystemExit("密码长度不足")
                db.execute("INSERT INTO users(username,password_hash,role) VALUES (?,?,?)", (username, password_hash(password), role))
            db.commit()
            print(f"已设置 {role} 用户: {username}")
            return
        if not db.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
            raise SystemExit("先运行 init-admin 创建管理员")
    codex_runner = CodexRunner(args.db) if args.codex_assist and cli_available() else None
    if codex_runner:
        codex_runner.start()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(args.db, args.control_token, codex_runner,
                                                               codex_enabled=args.codex_assist))
    import cloud_sync
    stop_sync = cloud_sync.start(args.db)
    print(f"QuizStorage: http://{args.host}:{args.port}/")
    try:
        server.serve_forever()
    finally:
        if stop_sync is not None:
            stop_sync.set()
        server.server_close()
        if codex_runner:
            codex_runner.stop()


if __name__ == "__main__":
    main()
