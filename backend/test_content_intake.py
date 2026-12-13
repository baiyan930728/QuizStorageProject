import base64
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from PIL import Image
import page_cache
from content_intake import parse, prompt, clean_question
from page_transcription import rebuild_upload, parse_page, prompt as exam_prompt, SCHEMA
from server import database, initialize, make_handler, password_hash


def question(text='例题1：甲有十二个苹果，乙有五个，甲比乙多几个？', top=.1):
    return dict(number=1, section='例题', parentNumber=0, subNumber=0,
                stemHtml='<p>'+text+'</p>', box=[.1,top,.9,top+.15], figureBox=[],
                notes='',confidence='high')


class ContentIntakeTest(unittest.TestCase):
    def test_external_labels_removed_without_rewriting_body_or_math(self):
        body='（1）计算：<math><mfrac><mn>2</mn><mn>3</mn></mfrac></math>，参照例题2。'
        for prefix in ('<p>例题1</p>', '<p><strong>【练习２】</strong></p>',
                       '<p>习题三：</p>', '<p>课后练习（1）</p>',
                       '<p><span>例题</span><math><mn>1</mn></math></p>'):
            with self.subTest(prefix=prefix):
                item=dict(mode='content_only',stemHtml=prefix+'<p>'+body+'</p>',
                          paperKey='existing-position',answerHtml='answer',analysisHtml='analysis')
                cleaned=clean_question(item)
                self.assertEqual(cleaned['stemHtml'],'<p>'+body+'</p>')
                self.assertTrue(cleaned['originalQuestionLabel'])
                self.assertEqual(clean_question(cleaned),cleaned)
                self.assertEqual(cleaned['paperKey'],item['paperKey'])
                self.assertEqual(cleaned['analysisHtml'],item['analysisHtml'])
                self.assertEqual(clean_question({**item,'mode':'question_only'}),{**item,'mode':'question_only'})
        for text in ('（1）计算三加二。','练习1小时后到学校。','例题分析：求面积。','例题1'):
            item=dict(mode='content_only',stemHtml='<p>'+text+'</p>')
            self.assertEqual(clean_question(item),item)
        self.assertEqual(clean_question(dict(mode='content_only',stemHtml='<p>例题1：求面积。</p>'))['stemHtml'],
                         '<p>求面积。</p>')

    def test_cached_label_cleanup_preserves_source_and_positional_identity(self):
        raw=question('练习1：求面积。')
        expected=parse_page({'questions':[{**raw,'number':0}]})[0]
        cleaned=parse({'questions':[raw]})[0]
        self.assertEqual(cleaned['paperKey'],expected['paperKey'])
        self.assertEqual(cleaned['stemHtml'],'<p>求面积。</p>')
        self.assertEqual(cleaned['originalQuestionLabel'],'练习1')

    def test_duplicate_and_missing_printed_numbers_are_not_identity(self):
        data={'questions':[question(),question(top=.4)]}
        items=parse(data)
        self.assertEqual(len(items),2)
        self.assertTrue(all(q['unnumbered'] for q in items))
        self.assertNotEqual(items[0]['paperKey'],items[1]['paperKey'])
        self.assertEqual(data['questions'][0]['number'],1)
        with self.assertRaises(ValueError): parse_page(data)
        with self.assertRaises(ValueError): parse({'questions':[question(),question()]})

    def test_theory_page_only_valid_in_content_mode(self):
        self.assertEqual(parse({'questions':[]}),[])
        with self.assertRaises(ValueError): parse_page({'questions':[]})
        self.assertNotEqual(prompt(1,''),exam_prompt(1,''))
        image=Path(__file__)
        self.assertNotEqual(page_cache.fingerprint(image,prompt(1,''),SCHEMA),
                            page_cache.fingerprint(image,exam_prompt(1,''),SCHEMA))

    def test_cached_material_pages_continuation_theory_and_repeated_labels(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);uid='c'*32;work=root/'data/uploads'/uid/'codex-work';work.mkdir(parents=True)
            dbpath=root/'data/quiz.sqlite3'
            with database(dbpath) as db:
                initialize(db)
                db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at,mode) VALUES (?,'教材.pdf','.pdf','待审核',1,'admin','now','content_only')",(uid,))
                db.execute("INSERT INTO drafts VALUES (?,?,1,1,'待审核',?,'now')",(uid+'-001',uid,json.dumps({'number':1,'page':1,'rawText':'OCR','reviewed':False})))
            payloads=[{'questions':[question()]},
                      {'questions':[], 'continuationHtml':'<p>求两人相差的苹果数。</p>','continuationBox':[.1,.01,.9,.1]},
                      {'questions':[]},
                      {'questions':[question('例题1：一辆汽车每小时行驶六十千米，三小时行驶多远？')]}]
            for page,payload in enumerate(payloads,1):
                image=work.parent/f'page-{page:03}.png';Image.new('RGB',(400,500),'white').save(image)
                key=page_cache.fingerprint(image,prompt(page,'OCR' if page==1 else ''),SCHEMA)
                page_cache.save(work/f'page-transcription-{page:03}.cache.json',key,payload)
            with patch('server.ROOT',root),patch('page_transcription.subprocess.Popen',side_effect=AssertionError('不应调用模型')),patch('labelled_figures.attach_figures',side_effect=AssertionError('不能按重复题号补图')):
                self.assertEqual(rebuild_upload(dbpath,uid),2)
                self.assertEqual(rebuild_upload(dbpath,uid),2)
            with database(dbpath) as db:
                rows=[json.loads(r[0]) for r in db.execute('SELECT data_json FROM drafts ORDER BY ordinal')]
            self.assertEqual([r['number'] for r in rows],[1,2])
            self.assertEqual([r['mode'] for r in rows],['content_only']*2)
            self.assertIn('相差的苹果',rows[0]['stemHtml'])
            self.assertIn('汽车',rows[1]['stemHtml'])
            self.assertTrue(all('例题1' not in r['stemHtml'] for r in rows))
            self.assertTrue(all(r['originalQuestionLabel']=='例题1' for r in rows))
            self.assertTrue(all(not r['answerReference'] for r in rows))
            self.assertEqual(len({r['paperKey'] for r in rows}),2)

    def test_api_forces_no_exam_and_rejects_answers_or_non_pdf(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);dbpath=root/'bank.sqlite3'
            with database(dbpath) as db:
                initialize(db)
                db.execute('INSERT INTO users(username,password_hash,role) VALUES (?,?,?)',('admin',password_hash('test-password'),'admin'))
            server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(dbpath))
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            def call(body):
                req=Request(f'http://127.0.0.1:{server.server_port}/api/uploads',data=json.dumps(body).encode(),headers={'Content-Type':'application/json','Authorization':'Basic '+base64.b64encode(b'admin:test-password').decode()})
                try:
                    with urlopen(req) as r:return r.status,json.load(r)
                except HTTPError as e:return e.code,json.load(e)
            def extract(path,folder):
                Image.new('RGB',(400,500),'white').save(folder/'page-001.png')
                return []  # A scanned PDF can have rendered pages and no OCR draft.
            body={'entryMode':'content','questionFile':{'filename':'教材.pdf','contentBase64':base64.b64encode(b'pdf-fixture').decode()},'sourceLabel':'YW','createExamBatch':True}
            try:
                with patch('server.ROOT',root),patch('server.extract',side_effect=extract):
                    status,result=call(body)
                    self.assertEqual(status,201,result)
                    with database(dbpath) as db:
                        row=db.execute('SELECT * FROM uploads WHERE id=?',(result['id'],)).fetchone()
                        self.assertEqual((row['mode'],row['is_exam'],row['answer_filename']),('content_only',0,''))
                        self.assertEqual(db.execute('SELECT is_exam FROM batches WHERE id=?',(result['id'],)).fetchone()[0],0)
                    self.assertEqual(call({**body,'answerFile':body['questionFile']})[0],400)
                    self.assertEqual(call({**body,'questionFile':{**body['questionFile'],'filename':'教材.docx'}})[0],400)
                    self.assertEqual(call({**body,'entryMode':'unknown'})[0],400)
            finally:
                server.shutdown();server.server_close();thread.join()
