import base64
import io
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import quote

import cloud_server as cloud
import server


BATCH = 'a' * 32
ASSET = 'b' * 64 + '.png'


def fixture(state):
    cloud.initialize(state)
    with server.database(cloud.database_path(state)) as db:
        db.execute("INSERT INTO batches VALUES (?,?,?,?,1)", (BATCH, '五年级测试', 'YW', 'now'))
        db.execute("INSERT INTO tags(id,name) VALUES (1,'计算')")
        db.execute("INSERT INTO tags(id,parent_id,name) VALUES (2,1,'分数计算')")
        db.execute("""INSERT INTO questions(id,batch_id,number,source,topic,difficulty,stem_html,
                   answer_html,analysis_html,status,version) VALUES ('q1',?,1,'YW','计算','易',
                   '<p>计算 2 + 3</p>','5','<p>相加得 5。</p>','已入库',1)""", (BATCH,))
        db.execute("INSERT INTO question_tags VALUES ('q1',1,1),('q1',2,0)")
        db.execute("INSERT INTO question_assets VALUES ('q1',?)", (ASSET,))
    folder = state / 'data/uploads' / BATCH
    folder.mkdir(parents=True)
    (folder / ASSET).write_bytes(b'asset')
    (folder / ('c'*64+'.png')).write_bytes(b'unlisted')
    (folder / 'original.pdf').write_bytes(b'private')


class CloudTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        fixture(self.root)
        self.path = cloud.database_path(self.root)
        cloud.teacher(self.root, 'add-teacher', 'alice', 'test-password-only')
        handler = cloud.make_handler(self.root)
        handler.log_message = lambda *args: None
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.port = httpd.server_port
        threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval':0.02}, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.headers = {}

    def call(self, path, method='GET', data=None, status=200):
        conn = HTTPConnection('127.0.0.1', self.port, timeout=15)
        try:
            conn.request(method, quote(path, safe='/?&=%'), json.dumps(data) if data is not None else None,
                         {'Content-Type':'application/json', **self.headers})
            response = conn.getresponse()
            raw = response.read()
            self.assertEqual(response.status, status, (method, path, raw[:100]))
            if response.getheader('Set-Cookie'):
                self.headers['Cookie'] = response.getheader('Set-Cookie').split(';')[0]
            if raw and 'application/json' in response.getheader('Content-Type', ''):
                return json.loads(raw)
            return raw
        finally:
            conn.close()

    def login(self, name='alice'):
        self.call('/api/login','POST', {'username':name, 'password':'test-password-only'})
        self.assertTrue(self.headers['Cookie'].startswith('quiz_cloud_session='))
        info = self.call('/api/me')
        self.assertEqual(info['role'], 'teacher')
        self.headers['X-CSRF-Token'] = info['csrfToken']

    def test_closed_routes_and_no_runner(self):
        with patch('server.CodexRunner', side_effect=AssertionError), patch('server.cli_available', side_effect=AssertionError):
            self.assertFalse(self.call('/health')['codexAvailable'])
            self.call('/api/question-page', status=401)
            self.call('/题库管理.html', status=302)
            self.headers['Authorization'] = 'Basic '+base64.b64encode(b'alice:test-password-only').decode()
            self.call('/api/me', status=401)
            self.login()
            for route in ['/资料上传.html','/权限管理.html','/teaching.html','/questions.json',
                          '/new/', '/api/teaching','/api/users','/api/uploads','/api/drafts/q1','/api/cloud-sync',
                          '/api/questions','/api/questions/q1/history','/api/model-queue']:
                self.call(route, status=404)
            for route in ['/api/uploads', '/api/batches/import','/api/tags','/api/teaching','/api/cloud-sync/retry',
                          '/api/users','/api/internal/shutdown','/api/model-queue/resume',
                          '/api/uploads/'+BATCH+'/codex', '/api/drafts/q1/publish']:
                self.call(route,'POST',{},404)
            for method in ['DELETE','PUT','PATCH']:
                self.call('/api/questions/q1', method, {},404)
            self.call('/questions.json', 'HEAD', status=405)

    def test_query_and_media_visibility(self):
        base = '/api/uploads/'+BATCH+'/files/'
        self.call(base+ASSET, status=401)
        self.login()
        self.assertIn('云端题库', self.call('/').decode())
        self.assertIn('云端教师工作台', self.call('/题库管理.html').decode())
        for asset in cloud.STATIC:
            self.assertTrue(self.call(asset))
        self.assertEqual(self.call('/api/source-labels'), ['YW'])
        self.assertEqual(self.call('/api/batches')[0]['title'], '五年级测试')
        self.assertEqual(self.call('/api/tags')[0]['children'][0]['id'], 2)
        page = self.call('/api/question-page?q=计算&primary=计算&difficulty=易&tag_id=2&source=YW')
        self.assertEqual((page['total'], page['pageSize']), (1,25))
        self.assertEqual(page['items'][0]['answerHtml'], '5')
        self.assertEqual(page['items'][0]['paperImage'], '')
        self.assertEqual(self.call('/api/questions/q1'), {'id':'q1','analysisHtml':'<p>相加得 5。</p>'})
        self.assertEqual(self.call(base+ASSET), b'asset')
        for file in ['original.pdf','c'*64+'.png','..%2Foriginal.pdf']:
            self.call(base+file, status=404)
        with server.database(self.path) as db:
            db.execute("INSERT INTO upload_deletions VALUES (?,'now')", (BATCH,))
        self.assertEqual(self.call('/api/question-page')['libraryTotal'],0)
        self.assertEqual(self.call('/api/source-labels'),[])
        self.assertEqual(self.call('/api/batches'),[])
        self.call('/api/questions/q1',status=404)
        self.call(base+ASSET,status=404)

    def test_basket_and_sessions(self):
        self.login()
        request = dict(revision=0,title='测试',teacher=True,showSource=False,
                       items=[dict(id='q1',studentLines=0,teacherLines=1)])
        csrf = self.headers.pop('X-CSRF-Token')
        self.call('/api/basket','POST',request,403)
        self.headers['X-CSRF-Token'] = csrf
        self.assertEqual(self.call('/api/basket','POST',request)['revision'],1)
        self.call('/api/basket','POST',request,409)
        with patch('basket.export', return_value=b'word') as export:
            self.call('/api/basket/docx','POST',{'revision':1})
            self.assertEqual(export.call_args.args[1], self.root)
        from docx import Document
        word = self.call('/api/basket/docx','POST',{'revision':1})
        self.assertIn('相加得 5', ''.join(p.text for p in Document(io.BytesIO(word)).paragraphs))
        cloud.teacher(self.root, 'add-teacher','bob','test-password-only')
        self.login('bob')
        self.assertEqual(self.call('/api/basket')['items'],[])
        cloud.teacher(self.root, 'set-password','bob','another-password')
        self.call('/api/me', status=401)
        self.login()
        self.assertEqual(self.call('/api/basket')['items'][0]['id'],'q1')
        self.call('/api/logout','POST',{})
        self.call('/api/me',status=401)

    def test_database_separation(self):
        cloud.initialize(self.root)
        with server.database(self.path) as db:
            with self.assertRaises(ValueError):
                server.initialize(db)
            names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertFalse({'uploads','drafts','revisions','codex_jobs'} & names)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE questions SET status='待审核'")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE users SET role='admin'")
        other = self.root / 'other'
        with server.database(cloud.database_path(other)) as db:
            server.initialize(db)
        for action in (cloud.initialize,cloud.make_handler):
            with self.assertRaises(ValueError):
                action(other)
        with self.assertRaises(ValueError):
            cloud.database_path(server.ROOT)
