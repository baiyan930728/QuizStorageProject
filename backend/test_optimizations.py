import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from server import initialize, database
from codex_assist import Runner, enqueue, run_group
from simple_groups import expression, group_drafts, check_group, GroupRetryError
from answer_index import prepare_index, attach_reference, text_regions

STEM = '<p>计算：<math><mn>3</mn><mo>+</mo><mn>4</mn></math></p>'


def result(draft, value=7):
    return dict(draftId=draft['id'], stemHtml=draft['stemHtml'], answerHtml=f'<math><mn>{value}</mn></math>',
                analysisHtml='<p>相加得到答案。</p>', topic='计算', difficulty='易', secondaryTags=[],
                confidence='high', symbolicCheck=True, checkExpression='3+4', checkResult=str(value),
                handwrittenMethod='', methodUsed='independent', methodDecision='独立核算', notes='')


class OptimizationsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name);self.db = self.root/'data'/'test.db';self.uid='a'*32
        self.folder = self.root/'data'/'uploads'/self.uid;self.folder.mkdir(parents=True)
        with database(self.db) as db:
            initialize(db)
            db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) VALUES (?, 'test.pdf','.pdf','待审核',1,'admin','now')", (self.uid,))
            db.execute("INSERT INTO drafts VALUES (?,?,1,1,'待审核',?,'now')", (self.uid+'-001',self.uid,json.dumps({'number':1,'page':1,'rawText':'OCR','reviewed':False})))
            enqueue(db,self.uid,'now')
        self.addCleanup(patch.stopall)
        patch('server.ROOT',self.root).start();patch('codex_assist.ROOT',self.root).start()
        patch('subprocess.Popen',side_effect=AssertionError('Tests must never call a real model')).start()
        patch.dict('os.environ', {'QUIZ_CODEX_OVERLAP':'1','QUIZ_CODEX_SIMPLE_GROUP_SIZE':'2'}).start()

    def pages(self, count):
        for n in range(1,count+1):
            Image.new('RGB',(300,500),'white').save(self.folder/f'page-{n:03}.png')

    def item(self,n):
        return dict(number=n,stemHtml=STEM,box=[.1,.1,.9,.3],figureBox=[],notes='',confidence='high')

    def test_math_parser_and_group_boundary(self):
        self.assertEqual(expression(STEM),'3+4')
        from math_check import verify
        mixed = '<math><mn>2</mn><mo>×</mo><mn>1</mn><mfrac><mn>1</mn><mn>2</mn></mfrac></math>'
        self.assertTrue(verify(expression(mixed), '3'))
        self.assertIsNone(expression('<p>应用题：'+STEM+'</p>'))
        a={'id':'a','stemHtml':STEM,'page':1,'transcriptionConfidence':'high','warnings':[]}
        b={**a,'id':'b'}
        self.assertEqual([len(x) for x in group_drafts([a,b])],[2])
        self.assertEqual([len(x) for x in group_drafts([a,{**b,'page':2}])],[1,1])
        self.assertEqual([len(x) for x in group_drafts([a,{**b,'continuationPageImage':'page2'}])],[1,1])
        with self.assertRaises(GroupRetryError):
            check_group([result(a,8),result(b)], [a,b])
        changed=result(a)
        changed['stemHtml']='<math><mn>1</mn><mo>+</mo><mn>6</mn></math>'
        with self.assertRaises(GroupRetryError):
            check_group([changed,result(b)],[a,b])

    def test_bad_batch_is_deferred_and_retried_as_individual_questions(self):
        self.pages(1)
        with patch.dict('os.environ',{'QUIZ_CODEX_OVERLAP':'0'}), \
             patch('page_transcription.transcribe',return_value=[self.item(1),self.item(2)]), \
             patch('codex_assist.run_group',side_effect=lambda ds,*args,**kw:[result(d,8) for d in ds]) as model:
            Runner(self.db)._process(self.uid)
            self.assertEqual(len(model.call_args.args[0]),2)
            self.assertEqual(model.call_count,1)
        with database(self.db) as db:
            job=db.execute('SELECT * FROM codex_jobs').fetchone()
            self.assertEqual((job['status'],job['retry_round'],job['results_ready']),('queued',1,1))
            self.assertTrue(all(json.loads(r[0])['timeoutRetryPending'] for r in db.execute('SELECT data_json FROM drafts')))
        with patch('codex_assist.run_group',side_effect=lambda ds,*args,**kw:[result(d) for d in ds]) as model:
            Runner(self.db)._process(self.uid)
            self.assertEqual(model.call_count,2)
            self.assertTrue(all(len(call.args[0])==1 and call.kwargs['timeout_seconds']==600 for call in model.call_args_list))
        with database(self.db) as db:
            self.assertEqual(db.execute('SELECT status FROM codex_jobs').fetchone()[0],'completed')

    def test_answers_begin_before_remaining_pages_complete_and_stay_out_of_db(self):
        self.pages(2);answer_started=threading.Event();second_started=threading.Event()
        lock=threading.Lock();active=0;peak=0
        def enter():
            nonlocal active,peak
            with lock:active+=1;peak=max(peak,active)
        def leave():
            nonlocal active
            with lock:active-=1
        def transcribe(image,ocr,n,*args):
            enter()
            try:
                if n==1:
                    self.assertTrue(second_started.wait(3))
                    return [self.item(1),self.item(2)]
                second_started.set()
                self.assertTrue(answer_started.wait(4),'early answers did not overlap page recognition')
                with database(self.db) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM drafts').fetchone()[0],1)
                    self.assertNotIn('answerHtml',json.loads(db.execute('SELECT data_json FROM drafts').fetchone()[0]))
                return [self.item(3)]
            finally:leave()
        def generate(ds,*args,**kw):
            enter()
            try:
                answer_started.set()
                return [result(d) for d in ds]
            finally:leave()
        with patch('page_transcription.transcribe',side_effect=transcribe),patch('codex_assist.run_group',side_effect=generate):
            Runner(self.db)._process(self.uid)
        self.assertLessEqual(peak,2)
        with database(self.db) as db:
            self.assertEqual(db.execute('SELECT status FROM codex_jobs').fetchone()[0],'completed')
            self.assertEqual(db.execute('SELECT done_count FROM codex_jobs').fetchone()[0],3)

    def test_failed_page_never_publishes_speculative_answers(self):
        self.pages(2)
        def transcribe(image,ocr,n,*args):
            if n==2:raise RuntimeError('page failed')
            return [self.item(1),self.item(2)]
        with patch('page_transcription.transcribe',side_effect=transcribe),patch('codex_assist.run_group',side_effect=lambda ds,*args,**kw:[result(d) for d in ds]):
            Runner(self.db)._process(self.uid)
        with database(self.db) as db:
            self.assertEqual(db.execute('SELECT status FROM codex_jobs').fetchone()[0],'partial')
            self.assertEqual(db.execute('SELECT count(*) FROM drafts').fetchone()[0],1)
            self.assertNotIn('answerHtml',json.loads(db.execute('SELECT data_json FROM drafts').fetchone()[0]))

    def test_unique_answer_number_on_a_different_page_is_cropped_and_duplicates_fall_back(self):
        folder=self.folder/'answer';folder.mkdir()
        for n in (1,2):Image.new('RGB',(300,500),'white').save(folder/f'page-{n:03}.png')
        payloads={1:{'answers':[{'number':9,'box':[.1,.2,.8,.6],'confidence':'high','preview':'9. reference'}], 'continuationBox':[]},
                  2:{'answers':[{'number':1,'box':[.1,.2,.8,.6],'confidence':'high','preview':'1. reference'}], 'continuationBox':[]}}
        with patch('answer_index.visual_regions',side_effect=lambda image,work,n,*args:payloads[n]):
            index=prepare_index(self.folder)
        draft={'number':1,'page':1}
        self.assertTrue(attach_reference(draft,index,self.folder,self.uid))
        self.assertIn('answer-page-002.png',draft['answerPageImage'])
        self.assertTrue((self.folder/Path(draft['answerCropImage']).name).exists())
        payloads[1]['answers'][0]['number']=1
        with patch('answer_index.visual_regions',side_effect=lambda image,work,n,*args:payloads[n]):
            self.assertNotIn(1,prepare_index(self.folder))

    def test_clean_pdf_answer_index_needs_no_model(self):
        import pymupdf
        pdf=self.root/'answers.pdf';doc=pymupdf.open();pg=doc.new_page()
        pg.insert_text((40,60),'1. Answer seven');pg.insert_text((40,180),'2. Answer nine')
        doc.save(pdf);doc.close()
        indexed=text_regions(pdf,1)
        self.assertEqual([a['number'] for a in indexed[1]['answers']],[1,2])

    def test_text_layer_cannot_hide_handwritten_continuation_before_first_anchor(self):
        import pymupdf
        pdf=self.root/'continued.pdf';doc=pymupdf.open();pg=doc.new_page()
        pg.insert_text((40,75),'2. Answer nine')
        pg.draw_line((40,20),(150,30))  # Previous answer's non-text working.
        doc.save(pdf);doc.close()
        self.assertEqual(text_regions(pdf,1),{})

    def test_precise_pair_sends_only_crop_and_fallback_restores_full_pages(self):
        folder=self.folder/'answer';folder.mkdir()
        for name in ('question.png','answer-crop.png'):
            Image.new('RGB',(300,400),'white').save(self.folder/name)
        for n in (1,2):Image.new('RGB',(300,500),'white').save(folder/f'page-{n:03}.png')
        draft=dict(id='q1',number=1,page=1,mode='paired',stemHtml=STEM,questionCropImage='/question.png',
                   answerCropImage='/answer-crop.png',answerPairConfidence='high')
        class Process:
            returncode=0
            def __init__(self,command):self.command=command
            def communicate(self,*args,**kwargs):
                Path(self.command[self.command.index('--output-last-message')+1]).write_text(json.dumps({'questions':[result(draft)]}),encoding='utf-8')
                return '',''
        commands=[]
        def start(command,**kwargs):commands.append(command);return Process(command)
        with patch('codex_assist.shutil.which',return_value='fake-codex'),patch('codex_assist.subprocess.Popen',side_effect=start):
            run_group([draft],self.folder,True)
            run_group([{**draft,'expandAnswerContext':True}],self.folder,True,timeout_seconds=600)
        self.assertEqual(commands[0].count('--image'),2)
        self.assertEqual(commands[1].count('--image'),4)

    def test_group_size_one_disables_batching(self):
        d=dict(id='a',stemHtml=STEM,page=1,transcriptionConfidence='high',warnings=[])
        with patch.dict('os.environ',{'QUIZ_CODEX_SIMPLE_GROUP_SIZE':'1'}):
            self.assertEqual([len(g) for g in group_drafts([d,{**d,'id':'b'}])],[1,1])

    def test_speculative_success_is_reused_after_a_page_failure(self):
        self.pages(2);generated=threading.Event();counts={};fail=True
        def transcribe(image,ocr,n,*args):
            if n==1:return [self.item(1),self.item(2)]
            if fail:
                self.assertTrue(generated.wait(3))
                raise RuntimeError('late page failed')
            return [self.item(3)]
        def generate(ds,*args,**kw):
            for d in ds:counts[d['number']]=counts.get(d['number'],0)+1
            generated.set()
            return [result(d) for d in ds]
        with patch('page_transcription.transcribe',side_effect=transcribe),patch('codex_assist.run_group',side_effect=generate):
            Runner(self.db)._process(self.uid)
            self.assertEqual(counts.get(1),1)
            fail=False
            with database(self.db) as db:enqueue(db,self.uid,'retry')
            Runner(self.db)._process(self.uid)
        self.assertEqual(counts[1],1)
        with database(self.db) as db:self.assertEqual(db.execute('SELECT status FROM codex_jobs').fetchone()[0],'completed')

    def test_answer_index_failure_keeps_full_page_fallback_available(self):
        folder=self.folder/'answer';folder.mkdir()
        Image.new('RGB',(300,500),'white').save(folder/'page-001.png')
        with patch('answer_index.visual_regions',side_effect=RuntimeError('index unavailable')):
            self.assertEqual(prepare_index(self.folder),{})
        self.assertTrue((folder/'page-001.png').exists())

    def test_answer_continuation_is_included_in_precise_crop(self):
        folder=self.folder/'answer';folder.mkdir()
        for n in (1,2):Image.new('RGB',(300,500),'white').save(folder/f'page-{n:03}.png')
        payloads={1:{'answers':[{'number':1,'box':[.1,.2,.8,.9],'confidence':'high'}], 'continuationBox':[]},
                  2:{'answers':[],'continuationBox':[.1,.1,.8,.3],'continuationConfidence':'high'}}
        with patch('answer_index.visual_regions',side_effect=lambda image,work,n,*a:payloads[n]):index=prepare_index(self.folder)
        self.assertEqual(len(index[1]['segments']),2)
        draft={'number':1};attach_reference(draft,index,self.folder,self.uid)
        self.assertEqual(len(draft['answerPairPages']),2)
