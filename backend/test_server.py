import base64
import io
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import unquote, urlencode
from urllib.request import Request, urlopen

from server import database, initialize, make_handler, password_hash


class ServerTest(unittest.TestCase):
    def test_sync_only_for_local_admin(self):
        import cloud_sync
        with database(self.db_path) as db:
            cloud_sync.enable(db)
        self.assertEqual(self.call('/api/cloud-sync', user='teacher')[0], 403)
        self.assertEqual(self.call('/api/cloud-sync/retry','POST',user='teacher')[0], 403)
        self.assertEqual(self.call('/api/cloud-sync/retry','POST',user=None)[0], 401)
        self.assertEqual(self.call('/api/batches/import','POST',{'questions':[self.sample(3)]})[0], 200)
        with database(self.db_path) as db:
            db.execute("UPDATE cloud_outbox SET error='offline',due=500")
        self.assertEqual(self.call('/api/cloud-sync')[1]['failed'], 1)
        self.assertEqual(self.call('/api/cloud-sync/retry','POST')[1]['failed'], 0)

    def test_batch_timing_is_exposed_without_using_upload_age(self):
        from job_timing import begin, end
        with patch('server.ROOT',Path(self.tmp.name)):
            uid,_=self.deletion_upload()
            self.assertIsNone(next(u for u in self.call('/api/uploads')[1] if u['id']==uid)['timing'])
            with database(self.db_path) as db:
                db.execute("INSERT INTO codex_jobs(upload_id,status,created_at,updated_at) VALUES (?,'completed','old','old')",(uid,))
                begin(db,uid,'2026-12-06T00:00:00+00:00')
                end(db,uid,'2026-12-06T00:02:05+00:00')
            listed=next(u for u in self.call('/api/uploads')[1] if u['id']==uid)
            self.assertEqual(listed['timing']['elapsedSeconds'],125)
            job=self.call(f'/api/uploads/{uid}/codex-job')[1]
            self.assertEqual(job['timing'],listed['timing'])

    def deletion_upload(self):
        from docx import Document
        document = Document(); document.add_paragraph('1、计算3加4等于多少？')
        binary = io.BytesIO(); document.save(binary)
        body = {'questionFile': {'filename': '删除测试.docx',
                'contentBase64': base64.b64encode(binary.getvalue()).decode()},
                'clientRequestId': 'soft-delete-request-001'}
        uploaded = self.call('/api/uploads', 'POST', body)[1]
        return uploaded['id'], body

    def test_upload_soft_delete_hides_related_records_and_keeps_data_and_files(self):
        with patch('server.ROOT', Path(self.tmp.name)):
            uid, body = self.deletion_upload()
            other = self.call('/api/uploads','POST',{**body,'clientRequestId':'soft-delete-request-002'})[1]['id']
            draft = self.call(f'/api/uploads/{uid}/drafts')[1][0]
            self.call('/api/drafts/'+draft['id'], 'PATCH', {
                'expectedVersion': draft['version'], 'reviewed': True,
                'answerHtml': '<p>7</p>', 'analysisHtml': '<p>3加4得7。</p>'})
            self.assertEqual(self.call('/api/uploads/'+uid+'/publish','POST')[0],200)
            original = Path(self.tmp.name)/'data/uploads'/uid/'original.docx'
            before = original.read_bytes()
            with database(self.db_path) as db:
                counts = {t:db.execute('SELECT count(*) FROM '+t).fetchone()[0]
                          for t in ('uploads','batches','drafts','questions','revisions','tags')}
            self.assertEqual(self.call('/api/uploads/'+uid,'DELETE',user=None)[0],401)
            self.assertEqual(self.call('/api/uploads/'+uid,'DELETE',user='teacher')[0],403)
            self.assertEqual(self.call('/api/uploads/'+uid,'DELETE')[0],200)
            self.assertTrue(self.call('/api/uploads/'+uid,'DELETE')[1]['alreadyDeleted'])
            self.assertNotIn(uid,[r['id'] for r in self.call('/api/uploads')[1]])
            self.assertIn(other,[r['id'] for r in self.call('/api/uploads')[1]])
            self.assertNotIn(uid,[r['id'] for r in self.call('/api/batches')[1]])
            self.assertEqual(self.call('/api/questions?batch_id='+uid)[1],[])
            for path in (f'/api/uploads/{uid}/drafts',f'/api/uploads/{uid}/codex-job',
                         f'/api/uploads/{uid}/files/original.docx',f'/api/drafts/{draft["id"]}',
                         f'/api/questions/{draft["id"]}',f'/api/questions/{draft["id"]}/history'):
                self.assertEqual(self.call(path)[0],404,path)
            self.assertEqual(self.call('/api/uploads/'+uid+'/codex','POST')[0],404)
            self.assertEqual(self.call('/api/uploads/'+uid,'PATCH',{'batchName':'hidden'})[0],404)
            self.assertEqual(self.call('/api/drafts/'+draft['id'],'PATCH',{'expectedVersion':2})[0],404)
            self.assertEqual(self.call('/api/uploads','POST',body)[0],409)
            self.assertEqual(original.read_bytes(),before)
            with database(self.db_path) as db:
                initialize(db)
                for table,count in counts.items():
                    self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0],count,table)
                tombstone=db.execute('SELECT * FROM upload_deletions WHERE upload_id=?',(uid,)).fetchone()
                self.assertEqual(tombstone['deleted_by'],'admin')
                # Removing only the tombstone restores the preserved records.
                db.execute('DELETE FROM upload_deletions WHERE upload_id=?',(uid,))
            self.assertIn(uid,[r['id'] for r in self.call('/api/uploads')[1]])
            self.assertEqual(self.call('/api/questions?batch_id='+uid)[1][0]['id'],draft['id'])

    def test_busy_upload_cannot_be_hidden(self):
        with patch('server.ROOT',Path(self.tmp.name)):
            uid,_=self.deletion_upload()
            with database(self.db_path) as db:
                db.execute("INSERT INTO codex_jobs(upload_id,status,created_at,updated_at) VALUES (?,'queued','now','now')",(uid,))
            self.assertEqual(self.call('/api/uploads/'+uid,'DELETE')[0],409)
            with database(self.db_path) as db:
                db.execute("UPDATE codex_jobs SET status='running' WHERE upload_id=?",(uid,))
            self.assertEqual(self.call('/api/uploads/'+uid,'DELETE')[0],409)
            self.assertIn(uid,[r['id'] for r in self.call('/api/uploads')[1]])
            self.assertEqual(self.call('/api/uploads/'+'0'*32,'DELETE')[0],404)

    def test_session_delete_requires_csrf(self):
        with patch('server.ROOT',Path(self.tmp.name)):
            uid,_=self.deletion_upload()
            base=f'http://127.0.0.1:{self.server.server_port}'
            login=Request(base+'/api/login',data=json.dumps({'username':'admin','password':'admin-password-123'}).encode(),
                          headers={'Content-Type':'application/json'},method='POST')
            with urlopen(login) as response:
                cookie=response.headers['Set-Cookie'].split(';',1)[0]
            with self.assertRaises(HTTPError) as error:
                urlopen(Request(base+'/api/uploads/'+uid,method='DELETE',headers={'Cookie':cookie}))
            self.assertEqual(error.exception.code,403)
            with urlopen(Request(base+'/api/me',headers={'Cookie':cookie})) as response:
                csrf=json.load(response)['csrfToken']
            with urlopen(Request(base+'/api/uploads/'+uid,method='DELETE',headers={'Cookie':cookie,'X-CSRF-Token':csrf})) as response:
                self.assertTrue(json.load(response)['deleted'])

    def test_solution_diagram_persists_through_publish_edit_history_and_pdf(self):
        from docx import Document
        from analysis_diagrams import render_diagram
        from answer_pdf import build_html
        document=Document();document.add_paragraph('1、甲比乙多几个苹果？')
        binary=io.BytesIO();document.save(binary)
        status,upload=self.call('/api/uploads','POST',{'sourceLabel':'YW','questionFile':{
            'filename':'解析配图.docx','contentBase64':base64.b64encode(binary.getvalue()).decode()}})
        self.assertEqual(status,201)
        draft=self.call('/api/uploads/'+upload['id']+'/drafts')[1][0]
        drawing=render_diagram(dict(caption='数量关系',basis='用两条线段比较数量。',
            points=[dict(id='p1',x=60,y=100,label='甲'),dict(id='p2',x=300,y=100,label=''),
                    dict(id='p3',x=60,y=180,label='乙'),dict(id='p4',x=200,y=180,label='')],
            lines=[{'from':'p1','to':'p2','label':'12个','arrow':False,'dashed':False},
                   {'from':'p3','to':'p4','label':'5个','arrow':False,'dashed':False}],
            polygons=[],circles=[],constraints=[]))
        analysis='<p>基础解法：比较两个数量。</p>'+drawing
        self.assertEqual(self.call('/api/drafts/'+draft['id'],'PATCH',{
            'expectedVersion':draft['version'],'source':'YW','topic':'应用题','difficulty':'易',
            'answerHtml':'<math><mn>7</mn></math>','analysisHtml':analysis,'reviewed':True})[0],200)
        self.assertEqual(self.call('/api/drafts/'+draft['id']+'/publish','POST')[0],200)
        saved=self.call('/api/questions/'+draft['id'],user='teacher')[1]
        self.assertEqual(saved['analysisHtml'],analysis)
        updated=self.call('/api/questions/'+draft['id'],'PATCH',{
            'expectedVersion':saved['version'],'analysisHtml':analysis+'<p>补充说明。</p>'})[1]
        history=self.call('/api/questions/'+draft['id']+'/history')[1]
        self.assertTrue(any('data-quiz-diagram' in json.dumps(row) for row in history))
        with tempfile.TemporaryDirectory() as folder:
            output=build_html('测试','YW',[updated],Path(folder))
        self.assertIn('data-quiz-diagram="1"',output)
        self.assertIn('补充说明',output)

    def test_single_question_recheck_is_async_admin_only_and_keeps_answers(self):
        from docx import Document
        from unittest.mock import Mock
        document=Document();document.add_paragraph('1、计算3加4等于多少？')
        binary=io.BytesIO();document.save(binary)
        uid=self.call('/api/uploads','POST',{'questionFile':{'filename':'复核.docx','contentBase64':base64.b64encode(binary.getvalue()).decode()}})[1]['id']
        draft=self.call(f'/api/uploads/{uid}/drafts')[1][0]
        path=f'/api/drafts/{draft["id"]}/recheck'
        self.assertEqual(self.call(path,'POST',{'expectedVersion':draft['version']},user='teacher')[0],403)
        runner=Mock()
        self.server.RequestHandlerClass=make_handler(self.db_path,codex_runner=runner)
        status,queued=self.call(path,'POST',{'expectedVersion':draft['version']})
        self.assertEqual(status,202)
        self.assertEqual(queued['timeoutSeconds'],600)
        with database(self.db_path) as db:
            job=db.execute('SELECT * FROM codex_jobs WHERE upload_id=?',(uid,)).fetchone()
            self.assertEqual((job['status'],job['retry_round'],job['results_ready']),('queued',1,1))
            saved=json.loads(db.execute('SELECT data_json FROM drafts WHERE id=?',(draft['id'],)).fetchone()[0])
            self.assertTrue(saved['timeoutRetryPending'])
            self.assertEqual(saved['stemHtml'],draft['stemHtml'])
        self.assertEqual(self.call(path,'POST',{'expectedVersion':draft['version']})[0],409)

    def test_upload_failure_isolated_retry_is_idempotent_and_material_can_have_reference(self):
        from docx import Document
        document = Document()
        document.add_paragraph('1、计算3加4等于多少？')
        binary = io.BytesIO()
        document.save(binary)
        def file(name):
            return {'filename': name, 'contentBase64': base64.b64encode(binary.getvalue()).decode()}
        first = {'questionFile': file('试卷甲.docx'), 'sourceLabel': 'YW',
                 'clientRequestId': 'upload-request-file-01'}
        status, saved = self.call('/api/uploads', 'POST', first)
        self.assertEqual(status, 201)
        self.assertEqual(saved['mode'], 'question_only')
        self.assertEqual(self.call('/api/uploads', 'POST', {'questionFile': {
            'filename': '坏文件.pdf', 'contentBase64': 'bad-base64'}})[0], 400)
        status, second = self.call('/api/uploads', 'POST', {'questionFile': file('试卷乙.docx'),
            'answerFile': file('试卷乙答案.docx'), 'sourceLabel': 'YW', 'createExamBatch': False,
            'clientRequestId': 'upload-request-file-02'})
        self.assertEqual((status, second['mode']), (201, 'paired'))
        with patch('server.extract', side_effect=AssertionError('重复请求不应再次提取')):
            status, reused = self.call('/api/uploads', 'POST', first)
        self.assertEqual(status, 200)
        self.assertEqual(reused['id'], saved['id'])
        self.assertTrue(reused['reused'])
        with database(self.db_path) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM uploads').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT is_exam FROM uploads WHERE id=?', (second['id'],)).fetchone()[0], 0)
        self.assertEqual(self.call('/api/uploads', 'POST', {**first, 'clientRequestId': '../unsafe'})[0], 400)

    def test_regular_pdf_uploads_share_source_without_exam_batches(self):
        import pymupdf

        document = pymupdf.open()
        page = document.new_page()
        page.insert_text((60, 80), "1. Calculate 3 + 4", fontsize=14)
        pdf = base64.b64encode(document.tobytes()).decode()
        document.close()
        uploads = []
        for name in ("资料甲.pdf", "资料乙.pdf"):
            status, item = self.call("/api/uploads", "POST", {"questionFile": {"filename": name, "contentBase64": pdf},
                                                               "sourceLabel": "YW", "createExamBatch": False})
            self.assertEqual(status, 201)
            uploads.append(item["id"])
        self.assertNotEqual(*uploads)
        with database(self.db_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM batches WHERE id IN (?,?) AND is_exam=0", uploads).fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM uploads WHERE id IN (?,?) AND source_label='YW'", uploads).fetchone()[0], 2)
        listed = self.call("/api/batches")[1]
        self.assertFalse(any(row["id"] in uploads for row in listed))
        self.assertEqual(self.call("/api/uploads", "POST", {"questionFile": {"filename": "照片.png", "contentBase64": pdf},
                                                          "sourceLabel": "YW", "createExamBatch": False})[0], 400)

    def test_review_all_is_atomic_and_admin_only(self):
        from docx import Document

        document = Document()
        document.add_paragraph("1、甲有12个苹果，乙有5个，甲比乙多几个？")
        document.add_paragraph("2、计算3加4等于多少？")
        binary = io.BytesIO()
        document.save(binary)
        file = {"filename": "两题.docx", "contentBase64": base64.b64encode(binary.getvalue()).decode()}
        upload_id = self.call("/api/uploads", "POST", {"questionFile": file})[1]["id"]
        path = f"/api/uploads/{upload_id}/review-all"
        self.assertEqual(self.call(path, "POST", user="teacher")[0], 403)
        self.assertEqual(self.call(path, "POST")[0], 400)
        drafts = self.call(f"/api/uploads/{upload_id}/drafts")[1]
        self.assertTrue(all(not draft["reviewed"] for draft in drafts))
        for draft in drafts:
            self.assertEqual(self.call(f"/api/drafts/{draft['id']}", "PATCH", {
                "expectedVersion": draft["version"], "answerHtml": "<math><mn>7</mn></math>",
                "analysisHtml": "<p>计算后得到7。</p>"})[0], 200)
        status, result = self.call(path, "POST")
        self.assertEqual((status, result["reviewed"]), (200, 2))
        self.assertTrue(all(draft["reviewed"] for draft in self.call(f"/api/uploads/{upload_id}/drafts")[1]))
        self.assertEqual(self.call(path, "POST")[1]["reviewed"], 0)
        self.assertEqual(self.call(f"/api/uploads/{upload_id}/publish", "POST")[1]["inserted"], 2)

    def test_source_label_persists_and_answer_pdf_requires_review(self):
        from docx import Document

        self.assertTrue({"YW", "BB", "GT"} <= set(self.call("/api/source-labels")[1]))
        self.assertEqual(self.call("/api/source-labels", "POST", {"name": "YY"}, user="teacher")[0], 403)
        self.assertEqual(self.call("/api/source-labels", "POST", {"name": "YY"})[1]["name"], "YY")
        document = Document()
        document.add_paragraph("1、甲有12个苹果，乙有5个，甲比乙多几个？")
        binary = io.BytesIO()
        document.save(binary)
        file = {"filename": "test.docx", "contentBase64": base64.b64encode(binary.getvalue()).decode()}
        status, uploaded = self.call("/api/uploads", "POST", {"questionFile": file, "sourceLabel": "YY", "batchName": "秋季测试批次", "autoAnswerPdf": True})
        self.assertEqual(status, 201)
        upload_id = uploaded["id"]
        self.assertEqual(self.call("/api/uploads")[1][0]["source_label"], "YY")
        self.assertEqual(self.call("/api/uploads")[1][0]["auto_answer_pdf"], 1)
        self.assertEqual(self.call("/api/uploads")[1][0]["batch_name"], "秋季测试批次")
        self.assertEqual(self.call(f"/api/uploads/{upload_id}", "PATCH", {"batchName": "无效"}, user="teacher")[0], 403)
        self.assertEqual(self.call(f"/api/uploads/{upload_id}", "PATCH", {"batchName": " "})[0], 400)
        self.assertEqual(self.call(f"/api/uploads/{upload_id}", "PATCH", {"batchName": "修改后的批次"})[1]["batch_name"], "修改后的批次")
        with database(self.db_path) as db:
            self.assertEqual(db.execute("SELECT title FROM batches WHERE id=?", (upload_id,)).fetchone()[0], "修改后的批次")
        draft = self.call(f"/api/uploads/{upload_id}/drafts")[1][0]
        self.assertEqual(draft["source"], "YY")
        self.assertEqual(self.call(f"/api/uploads/{upload_id}/answer-pdf", "POST")[0], 400)
        with patch("answer_pdf.generate", return_value=Path("answer-and-analysis.pdf")) as generate:
            self.call(f"/api/drafts/{draft['id']}", "PATCH", {"expectedVersion": draft["version"],
                      "reviewed": True, "answerHtml": "<math><mn>7</mn></math>", "analysisHtml": "<p>12减5得7。</p>"})
            status, result = self.call(f"/api/uploads/{upload_id}/answer-pdf", "POST")
            self.assertEqual((status, result["questionCount"]), (200, 1))
            self.assertEqual(generate.call_args.args[0], "test答案与解析")
            self.assertEqual(result['pdfFilename'], 'test解析.pdf')
            self.assertEqual(generate.call_args.kwargs['heading'], 'test答案与解析')
            self.assertEqual(generate.call_args.args[1], "YY")
        with database(self.db_path) as db:
            initialize(db)
            self.assertTrue(db.execute("SELECT 1 FROM source_labels WHERE name='YY'").fetchone())

    def test_pdf_names_are_editable_persistent_and_used_for_export_and_download(self):
        from urllib.parse import quote
        uid='a'*32
        folder=Path(self.tmp.name)/'data/uploads'/uid
        folder.mkdir(parents=True)
        with database(self.db_path) as db:
            db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at,batch_name) VALUES (?,'原卷.pdf','.pdf','待审核',1,'admin','now','考试批次别名')",(uid,))
            draft={**self.sample(1),'reviewed':True}
            db.execute("INSERT INTO drafts VALUES (?,?,1,1,'待审核',?,'now')",(uid+'-001',uid,json.dumps(draft)))
        path='/api/uploads/'+uid
        defaults={'pdfFilename':'原卷解析.pdf','pdfTitle':'原卷答案与解析','pdfNumbering':'original','pdfStart':1}
        self.assertEqual(self.call('/api/uploads')[1][0]['pdfOptions'], defaults)
        values={'pdfFilename':'教师自选版本','pdfTitle':'熊家数学讲评','pdfNumbering':'sequence','pdfStart':3}
        self.assertEqual(self.call(path,'PATCH',values,user='teacher')[0],403)
        self.assertEqual(self.call(path,'PATCH',{'pdfFilename':'bad\r\nname'})[0],400)
        self.assertEqual(self.call(path,'PATCH',{'pdfFilename':'../x.pdf'})[0],400)
        updated=self.call(path,'PATCH',values)[1]
        expected={**values,'pdfFilename':'教师自选版本.pdf'}
        self.assertEqual(updated['pdfOptions'],expected)
        self.assertEqual(updated['batch_name'],'考试批次别名')
        with database(self.db_path) as db:initialize(db)
        self.assertEqual(self.call('/api/uploads')[1][0]['pdfOptions'],expected)
        def render(*args,**kwargs):
            target=args[3]/'answer-and-analysis.pdf';target.write_bytes(b'%PDF-fixture');return target
        with patch('server.ROOT',Path(self.tmp.name)),patch('answer_pdf.generate',side_effect=render) as generate:
            result=self.call(path+'/answer-pdf','POST')[1]
            self.assertEqual(result['pdfFilename'],expected['pdfFilename'])
            self.assertEqual(generate.call_args.kwargs['heading'],values['pdfTitle'])
            self.assertEqual(generate.call_args.kwargs['numbering'],'sequence')
            self.assertEqual(generate.call_args.kwargs['start'],3)
            req=Request(f'http://127.0.0.1:{self.server.server_port}'+result['url'],headers={
                'Authorization':'Basic '+base64.b64encode(b'teacher:teacher-password-123').decode()})
            with urlopen(req) as response:
                self.assertIn("filename*=UTF-8''"+quote(expected['pdfFilename'],safe=''),response.headers['Content-Disposition'])
                self.assertEqual(response.read(),b'%PDF-fixture')
            changed=self.call(path,'PATCH',{'pdfTitle':'另一个标题'})[1]
            self.assertIn('重新生成',changed['pdf_status'])
            self.assertEqual(changed['pdfOptions']['pdfFilename'],expected['pdfFilename'])
            custom={'pdfFilename':'直接生成.pdf','pdfTitle':'自定义首行，不加后缀'}
            result=self.call(path+'/answer-pdf','POST',custom)[1]
            self.assertEqual(result['pdfTitle'],custom['pdfTitle'])
            self.assertEqual(generate.call_args.kwargs['heading'],custom['pdfTitle'])
        reset=self.call(path,'PATCH',{'pdfFilename':'','pdfTitle':'','pdfNumbering':'original','pdfStart':1})[1]
        self.assertEqual(reset['pdfOptions'],defaults)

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

    def test_teaching_admin_preview_and_examples(self):
        base = '/api/teaching'
        self.assertEqual(self.call(base,user=None)[0],401)
        self.assertEqual(self.call(base,user='teacher')[0],403)
        for route in (base,base+'/preview'):
            self.assertEqual(self.call(route,'POST',{},user='teacher')[0],403)
        self.call('/api/batches/import','POST',{'questions':[self.sample(1)]})
        src = self.call(base+'?source=YW-2-1')[1]
        self.assertEqual(src['text'],'解析')
        sample = dict(kind='example',title='结构',sourceId=src['id'],stem=src['stem'],
                      text=src['text'],keywords='题干',version=0)
        self.assertEqual(self.call(base,'POST',sample)[0],200)
        self.assertEqual(self.call(base,'POST',sample)[0],400)
        self.assertFalse(self.call(base+'/preview','POST',{'id':src['id']})[1]['matches'])
        self.assertTrue(self.call(base+'/preview','POST',{'stem':'另一个题干'})[1]['matches'])
        item = self.call(base)[1]['items'][0]
        self.assertEqual(self.call(base,'POST',{**item,'enabled':False})[0],200)
        self.assertEqual(self.call(base,'POST',item)[0],400)
        trial = {'stem':'另一个题干','trialId':item['id']}
        self.assertTrue(self.call(base+'/preview','POST',trial)[1]['matches'])
        self.assertFalse(self.call(base+'/preview','POST',{'stem':trial['stem']})[1]['matches'])
        self.assertEqual(self.call(base+'?history=1')[1],[])

    def test_queue_resume_admin_only(self):
        from codex_assist import Runner
        runner = Runner(self.db_path)
        runner.call_gate.paused.set()
        self.server.RequestHandlerClass=make_handler(self.db_path,codex_runner=runner)
        self.assertEqual(self.call('/api/model-queue',user='teacher')[0],403)
        self.assertEqual(self.call('/api/model-queue/resume','POST',user='teacher')[0],403)
        self.assertTrue(self.call('/api/model-queue')[1]['paused'])
        self.assertEqual(self.call('/api/model-queue/resume','POST')[0],400)
        runner.resume_ready.set()
        self.assertEqual(self.call('/api/model-queue/resume','POST')[0],200)
        self.assertFalse(self.call('/api/model-queue')[1]['paused'])

    def test_teacher_can_manage_only_own_basket(self):
        self.call('/api/batches/import','POST',{'questions':[self.sample(1)]})
        self.assertEqual(self.call('/api/basket',user=None)[0],401)
        state=self.call('/api/basket',user='teacher')[1]
        state.update(owner='admin',items=[dict(id='YW-2-1',studentLines=4,teacherLines=0)])
        self.assertEqual(self.call('/api/basket','POST',state,user='teacher')[0],200)
        self.assertEqual(self.call('/api/basket','POST',state,user='teacher')[0],409)
        self.assertFalse(self.call('/api/basket')[1]['items'])
        self.assertEqual(self.call('/api/basket',user='teacher')[1]['items'][0]['studentLines'],4)
        self.assertEqual(self.call('/api/basket/preview','POST',{'revision':0},user='teacher')[0],409)
        self.assertEqual(self.call('/api/basket/docx','POST',{'revision':0})[0],400)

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

    def test_unnumbered_material_can_review_publish_and_republish_without_duplicates(self):
        uid='9'*32
        with database(self.db_path) as db:
            db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at,mode,batch_name,is_exam) VALUES (?,'资料.pdf','.pdf','待审核',2,'admin','now','content_only','资料录题',0)",(uid,))
            for n in (1,2):
                data={**self.sample(n),'id':uid+f'-{n:03}','batchId':uid,'mode':'content_only',
                      'stemHtml':'<p>例题1</p>'+self.sample(n)['stemHtml'],
                      'reviewed':False,'printedNumber':0,'unnumbered':True,
                      'unnumberedKey':'page1:'+str(n)*20,'section':'第一讲 · 例题',
                      'parentNumber':0,'subNumber':0,'secondaryTags':[]}
                db.execute("INSERT INTO drafts VALUES (?,?,?,1,'待审核',?,'now')",(data['id'],uid,n,json.dumps(data,ensure_ascii=False)))
        self.assertEqual(self.call('/api/uploads/'+uid+'/review-all','POST')[0],200)
        status,result=self.call('/api/drafts/'+uid+'-001/publish','POST')
        self.assertEqual((status,result.get('inserted')),(200,1),result)
        status,result=self.call('/api/uploads/'+uid+'/publish','POST')
        self.assertEqual((status,result.get('inserted')),(200,1),result)
        again=self.call('/api/uploads/'+uid+'/publish','POST')
        self.assertEqual((again[0],again[1]['inserted'],again[1]['skipped']),(200,0,2))
        listed=self.call('/api/questions?batch_id='+uid)[1]
        self.assertEqual(len(listed),2)
        self.assertEqual([q['printedNumber'] for q in listed],[0,0])
        self.assertNotEqual(listed[0]['paperKey'],listed[1]['paperKey'])
        self.assertTrue(all(q['unnumbered'] for q in listed))
        self.assertTrue(all(q['originalQuestionLabel']=='例题1' for q in listed))
        self.assertEqual(listed[0]['stemHtml'],self.sample(1)['stemHtml'])
        detail=self.call('/api/questions/'+uid+'-001')[1]
        self.assertEqual(detail['answerHtml'],self.sample(1)['answerHtml'])
        self.assertEqual(detail['analysisHtml'],self.sample(1)['analysisHtml'])
        with database(self.db_path) as db:
            self.assertEqual(db.execute('SELECT is_exam FROM batches WHERE id=?',(uid,)).fetchone()[0],0)
            self.assertEqual(json.loads(db.execute('SELECT data_json FROM question_numbering WHERE question_id=?',(uid+'-001',)).fetchone()[0])['printedNumber'],0)

    def test_invalid_printed_and_positional_ids_still_fail_atomically(self):
        record={**self.sample(1),'printedNumber':0}
        invalid=[record,{**record,'unnumbered':1},
                 {**record,'unnumbered':True,'unnumberedKey':''},
                 {**record,'unnumbered':True,'unnumberedKey':'untrusted'},
                 {**record,'unnumbered':True,'unnumberedKey':'page1:'+'a'*20,'printedNumber':1},
                 {**record,'unnumbered':True,'unnumberedKey':'page1:'+'a'*20,'subNumber':1},
                 {**record,'unnumbered':True,'unnumberedKey':'page1:'+'a'*20,'printedNumber':False},
                 {**record,'unnumbered':True,'unnumberedKey':'page1:'+'a'*20,'number':0}]
        for item in invalid:
            with self.subTest(item=item):
                self.assertEqual(self.call('/api/batches/import','POST',{'questions':[item]})[0],400)
                self.assertEqual(self.call('/api/questions')[1],[])
        self.assertEqual(self.call('/api/batches/import','POST',{'questions':[self.sample(1)]})[0],200)

    def test_paged_bank_returns_25_answers_but_no_analysis_and_searches_only_stems(self):
        data=[{**self.sample(n),'stemHtml':f'<p>苹果题目{n}</p>' if n<=30 else '<p>香蕉题目</p>',
               'analysisHtml':'只在解析出现的秘密词','source':'YW' if n<=30 else 'BB'} for n in range(1,61)]
        self.assertEqual(self.call('/api/batches/import','POST',{'questions':data})[0],200)
        self.assertEqual(self.call('/api/question-page',user=None)[0],401)
        status,first=self.call('/api/question-page',user='teacher')
        self.assertEqual((status,first['total'],first['pageSize'],first['totalPages']),(200,60,25,3))
        self.assertEqual([q['number'] for q in first['items']],list(range(1,26)))
        self.assertTrue(all(q['answerHtml'] and 'analysisHtml' not in q for q in first['items']))
        second=self.call('/api/question-page?page=2')[1]
        self.assertEqual([q['number'] for q in second['items']],list(range(26,51)))
        last=self.call('/api/question-page?page=999')[1]
        self.assertEqual((last['page'],len(last['items'])),(3,10))
        from urllib.parse import urlencode
        self.assertEqual(self.call('/api/question-page?'+urlencode({'q':'秘密词'}))[1]['total'],0)
        filtered=self.call('/api/question-page?'+urlencode({'source':'YW','difficulty':'中档','primary':'应用题','q':'苹果','page':2}))[1]
        self.assertEqual((filtered['total'],len(filtered['items'])),(30,5))
        detail=self.call('/api/questions/'+first['items'][0]['id'])[1]
        self.assertEqual(detail['analysisHtml'],'只在解析出现的秘密词')
        self.assertEqual(len(self.call('/api/questions')[1]),60)  # Legacy consumers unchanged.
        for query in ['page=0','page=-1','page=x','page_size=101','page_size=0','tag_id=nope']:
            self.assertEqual(self.call('/api/question-page?'+query)[0],400,query)

    def test_paged_bank_hides_soft_deleted_rows_and_fetches_only_current_page_tags(self):
        uid,_=self.deletion_upload()
        self.assertEqual(self.call('/api/batches/import','POST',{'questions':[{**self.sample(1),'id':uid+'-q','batchId':uid,'stemHtml':'包含100%和下划线_及反斜线\\的题干'}]})[0],200)
        from urllib.parse import urlencode
        listed=self.call('/api/question-page?'+urlencode({'q':'100%'}))[1]
        self.assertEqual(listed['total'],1)
        self.assertTrue(listed['items'][0]['tagIds'])
        tag=listed['items'][0]['tagIds'][0]
        self.assertEqual(self.call('/api/question-page?tag_id='+str(tag))[1]['total'],1)
        self.assertEqual(self.call('/api/uploads/'+uid,'DELETE')[0],200)
        hidden=self.call('/api/question-page')[1]
        self.assertEqual((hidden['libraryTotal'],hidden['total'],hidden['items']),(0,0,[]))

    def test_printed_identity_survives_import_list_detail_and_history(self):
        first=self.sample(1)
        second={**self.sample(16),'printedNumber':1,'section':'二、计算题','parentNumber':0,'subNumber':1}
        status,result=self.call('/api/batches/import','POST',{'questions':[first,second]})
        self.assertEqual((status,result['inserted']),(200,2))
        listed=self.call('/api/questions?batch_id=YW-2')[1]
        self.assertEqual([q['number'] for q in listed],[1,16])
        self.assertEqual(listed[1]['printedLabel'],'二、计算题 · （1）')
        detail=self.call('/api/questions/YW-2-16')[1]
        self.assertEqual(detail['paperKey'],listed[1]['paperKey'])
        self.call('/api/questions/YW-2-16','PATCH',{'expectedVersion':1,'answerHtml':'新答案'})
        history=self.call('/api/questions/YW-2-16/history')[1]
        self.assertTrue(all(h['snapshot']['printedLabel']==listed[1]['printedLabel'] for h in history))

    def test_administrator_creates_persistent_secondary_label_with_description(self):
        parent=next(g for g in self.call('/api/tags')[1] if g['name']=='行程')
        body={'parentId':parent['id'],'name':' 自建行程类型 ','description':'通过多次相遇的路程关系判断。'}
        self.assertEqual(self.call('/api/tags','POST',body,user='teacher')[0],403)
        self.assertEqual(self.call('/api/tags','POST',{**body,'parentId':True})[0],400)
        status,saved=self.call('/api/tags','POST',body)
        self.assertEqual((status,saved['created'],saved['name']),(201,True,'自建行程类型'))
        duplicate=self.call('/api/tags','POST',body)
        self.assertEqual((duplicate[0],duplicate[1]['id'],duplicate[1]['created']),(200,saved['id'],False))
        self.assertEqual(self.call('/api/tags','POST',{**body,'parentId':saved['id']})[0],400)
        self.assertEqual(self.call('/api/tags','POST',{**body,'description':'字'*301})[0],400)
        with database(self.db_path) as db:initialize(db)
        reloaded=next(g for g in self.call('/api/tags')[1] if g['id']==parent['id'])
        self.assertEqual([t['description'] for t in reloaded['children'] if t['id']==saved['id']],[body['description']])

    def test_question_filters_use_assigned_tags(self):
        self.call("/api/batches/import", "POST", {"questions": [self.sample(1), self.sample(2)]})
        tags = self.call("/api/tags")[1]
        primary = next(tag for tag in tags if tag["name"] == "应用题")
        secondary = next(tag for tag in primary["children"] if tag["name"] == "工程问题")
        first = self.call("/api/questions")[1][0]
        self.call(f"/api/questions/{first['id']}/tags", "POST", {
            "expectedVersion": first["version"], "primaryId": primary["id"], "secondaryIds": [secondary["id"]]})
        url = "/api/questions?" + urlencode({"source": "YW", "difficulty": "中档", "primary": "应用题", "tag_id": secondary["id"]})
        self.assertEqual([row["id"] for row in self.call(url)[1]], [first["id"]])
        self.assertEqual(self.call("/api/questions?" + urlencode({"difficulty": "难"}))[1], [])
        self.assertEqual(self.call("/api/questions?tag_id=abc")[0], 400)

    def test_invalid_batch_is_atomic(self):
        bad = self.sample(2)
        bad["answerHtml"] = ""
        self.assertEqual(self.call("/api/batches/import", "POST", {"questions": [self.sample(1), bad]})[0], 400)
        self.assertEqual(self.call("/api/questions")[1], [])

    def test_home_and_index_serve_login_even_when_authenticated(self):
        token = base64.b64encode(b"admin:admin-password-123").decode()
        req = Request(f"http://127.0.0.1:{self.server.server_port}/", headers={"Authorization": "Basic " + token})
        with urlopen(req) as response:
            self.assertEqual(response.status, 200)
            self.assertTrue(response.url.endswith("/index.html"))
            self.assertIn(b"<!doctype html>", response.read(100).lower())

    def test_index_is_public_login_and_old_login_alias_still_works(self):
        base = f"http://127.0.0.1:{self.server.server_port}"
        for path in ('/index.html', '/%E7%99%BB%E5%BD%95.html'):
            with urlopen(base + path) as response:
                self.assertEqual(response.status, 200)
                self.assertIn('登录老师后台', response.read().decode('utf-8'))
                self.assertEqual(response.headers.get('Cache-Control'), 'no-store')
        self.assertEqual(self.call('/api/questions', user=None)[0], 401)

    def test_login_csrf_and_tag_taxonomy(self):
        base = f"http://127.0.0.1:{self.server.server_port}"
        with urlopen(base + "/") as public_login:
            self.assertTrue(public_login.url.endswith("/index.html"))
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
        self.assertEqual([x["name"] for x in tags], ["计算", "几何", "行程", "数论", "计数", "组合", "应用题", "材料题"])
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
