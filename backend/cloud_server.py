"""Loopback-only teacher service. Never use the local intake database here."""
from __future__ import annotations

import argparse
from contextlib import closing
import getpass
import mimetypes
from pathlib import Path
import re
import secrets
import sqlite3
import sys
from http.server import ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

import basket
import server

STATIC = frozenset({
    '/题库管理.html', '/bank-layout.js', '/bank-layout.css', '/basket.js', '/basket.css',
    '/question-card.js', '/question-card.css', '/question-typography.js',
})
SHARED_GET = frozenset({'/api/me', '/api/tags', '/api/question-page', '/api/basket'})
SHARED_POST = frozenset({'/api/login', '/api/logout', '/api/basket', '/api/basket/preview', '/api/basket/docx'})
ASSET = re.compile(r'/api/uploads/([0-9a-f]{32})/files/([0-9a-f]{64}\.(?:png|jpg|jpeg|webp))')
VISIBLE = """q.status='已入库' AND NOT EXISTS
    (SELECT 1 FROM upload_deletions d WHERE d.upload_id=q.batch_id)"""


def database_path(state: Path) -> Path:
    data = (state / 'data').resolve()
    path = data / 'cloud.sqlite3'
    if data == server.DEFAULT_DB.parent.resolve() or (data / 'quiz.sqlite3').exists() or path.is_symlink():
        raise ValueError('云端必须使用独立的数据目录，不能指向本地题库')
    return path


def require_cloud(path: Path):
    if not path.is_file():
        raise ValueError('未找到云端数据库，请先运行 init')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if ('cloud_metadata' not in tables or tables.intersection({'uploads', 'drafts', 'codex_jobs'})
                or db.execute('SELECT version FROM cloud_metadata').fetchall() != [(1,)]):
            raise ValueError('数据库不是已初始化的云端教师库，已停止')


def initialize(state: Path):
    path = database_path(state)
    if path.exists():
        require_cloud(path)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    schema = Path(__file__).with_name('cloud_schema.sql').read_text(encoding='utf8')
    path.touch(mode=0o600, exist_ok=False)
    with server.database(path) as db:
        db.executescript(schema)
        basket.initialize(db)
        db.execute('INSERT INTO cloud_metadata VALUES (1)')


def teacher(state, action, username, password):
    path = database_path(state)
    require_cloud(path)
    if not username or len(username) > 64 or ':' in username or len(password) < 12:
        raise ValueError('教师账号限 1 至 64 字，不能含冒号，密码至少 12 位')
    with server.database(path) as db:
        hashed = server.password_hash(password)
        if action == 'add-teacher':
            db.execute('INSERT INTO users(username,password_hash) VALUES (?,?)', (username, hashed))
        elif action == 'set-password':
            if not db.execute('UPDATE users SET password_hash=? WHERE username=?', (hashed, username)).rowcount:
                raise ValueError('教师账号不存在')
            db.execute('DELETE FROM sessions WHERE username=?', (username,))
        else:
            raise ValueError('操作无效')


def make_handler(state: Path):
    path = database_path(state)
    require_cloud(path)
    base = server.make_handler(path, session_cookie='quiz_cloud_session', allow_basic=False,
                               worksheet_root=state.resolve())

    class TeacherHandler(base):
        # Do not fall through to the local static file server, including inherited HEAD.
        def unavailable(self):
            # Consume small denied form bodies so closing the Windows test socket
            # does not reset the connection before the HTTP response arrives.
            if self.command in ('POST', 'PATCH', 'PUT', 'DELETE'):
                length = self.headers.get('Content-Length', '')
                if re.fullmatch('[0-9]{1,4}', length):
                    self.connection.settimeout(3)
                    self.rfile.read(int(length))
            return self.respond(404, {'error': '云端未开放此功能或内容不存在'})

        do_PATCH = do_DELETE = do_PUT = unavailable

        def do_HEAD(self):
            self.send_response(405)
            self.send_header('Allow', 'GET, POST')
            self.end_headers()

        def send_bytes(self, data, mime):
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'private, no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            if mime.startswith('text/html'):
                self.send_header('Content-Security-Policy',
                    f"default-src 'none'; script-src 'self' 'nonce-{self.nonce}'; "
                    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(data)

        def page(self, name):
            self.nonce = secrets.token_urlsafe(24)
            html = (server.PROTOTYPE / name).read_text(encoding='utf8')
            # Trusted templates only. Keep the shared classic frontend unchanged on disk.
            extra = Path(__file__).with_name('cloud_teacher_head.html').read_text(encoding='utf8')
            html = html.replace('</head>', extra + '</head>', 1)
            html = html.replace('<script>', f'<script nonce="{self.nonce}">')
            return self.send_bytes(html.encode(), 'text/html; charset=utf-8')

        def asset(self, db, batch, filename):
            found = db.execute(f"""SELECT 1 FROM question_assets a JOIN questions q ON q.id=a.question_id
                WHERE a.filename=? AND q.batch_id=? AND {VISIBLE} LIMIT 1""", (filename, batch)).fetchone()
            folder = path.parent / 'uploads' / batch
            target = folder / filename
            if (not found or target.resolve() != target or not target.is_file()
                    or target.stat().st_size > 15 * 1024 * 1024):
                return self.unavailable()
            return self.send_bytes(target.read_bytes(), mimetypes.guess_type(filename)[0])

        def do_GET(self):
            route = urlsplit(self.path).path
            if route == '/favicon.ico':
                self.send_response(204)
                self.end_headers()
                return
            if route == '/health':
                return self.respond(200, {'ok': True, 'mode': 'cloud', 'codexAvailable': False})
            if route in ('/', '/index.html') or unquote(route) == '/登录.html':
                return self.page('登录.html')
            if route in SHARED_GET:
                return super().do_GET()
            static = unquote(route)
            with server.database(path) as db:
                actor = self.authenticate(db)
                if not actor:
                    if route.startswith('/api/'):
                        return self.respond(401, {'error': '请先登录'})
                    self.send_response(302)
                    self.send_header('Location', '/index.html')
                    self.end_headers()
                    return
                if static in STATIC:
                    if static == '/题库管理.html':
                        return self.page('题库管理.html')
                    mime = 'text/css' if static.endswith('.css') else 'text/javascript'
                    return self.send_bytes((server.PROTOTYPE / static[1:]).read_bytes(), mime+'; charset=utf-8')
                if route == '/api/batches':
                    rows = db.execute(f"""SELECT b.* FROM batches b WHERE b.is_exam=1
                        AND EXISTS (SELECT 1 FROM questions q WHERE q.batch_id=b.id AND {VISIBLE})
                        ORDER BY b.created_at DESC""")
                    return self.respond(200, [dict(r) for r in rows])
                if route == '/api/source-labels':
                    rows = db.execute(f"SELECT DISTINCT q.source FROM questions q WHERE q.source!='' AND {VISIBLE} ORDER BY q.source")
                    return self.respond(200, [r[0] for r in rows])
                if match := ASSET.fullmatch(route):
                    return self.asset(db, *match.groups())
                if match := re.fullmatch(r'/api/questions/([^/]+)', route):
                    row = db.execute(f"SELECT q.id,q.analysis_html FROM questions q WHERE q.id=? AND {VISIBLE}",
                                     (unquote(match[1]),)).fetchone()
                    if row:
                        return self.respond(200, {'id': row['id'], 'analysisHtml': row['analysis_html']})
                return self.unavailable()

        def do_POST(self):
            route = urlsplit(self.path).path
            if route not in SHARED_POST:
                return self.unavailable()
            if route == '/api/login' and self.headers.get_content_type() != 'application/json':
                return self.respond(415, {'error': '请使用 JSON 登录'})
            return super().do_POST()

    return TeacherHandler


def main():
    parser = argparse.ArgumentParser(description='云端教师题库，独立于本地录题服务')
    parser.add_argument('action', choices=('init', 'add-teacher', 'set-password', 'serve'))
    parser.add_argument('--state', type=Path, required=True, help='独立运行目录，数据库位于 data/cloud.sqlite3')
    parser.add_argument('--user')
    parser.add_argument('--password-stdin', action='store_true')
    parser.add_argument('--port', type=int, default=8081)
    args = parser.parse_args()
    state = args.state.resolve()
    if args.action == 'init':
        initialize(state)
        print('云端教师库已就绪')
    elif args.action == 'serve':
        with ThreadingHTTPServer(('127.0.0.1', args.port), make_handler(state)) as httpd:
            print(f'云端教师端 http://127.0.0.1:{httpd.server_port}/', flush=True)
            httpd.serve_forever()
    else:
        name = (args.user or input('教师账号：')).strip()
        password = sys.stdin.readline().rstrip('\r\n') if args.password_stdin else getpass.getpass('教师密码：')
        teacher(state, args.action, name, password)
        print('教师账号已更新')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, sqlite3.Error, OSError) as exc:
        sys.exit(str(exc))
