import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import pymupdf

from paper_structure import PaperLayout, finalize, identity_fields, paper_key, early_id
from page_transcription import rebuild_upload, parse_page
from server import initialize, database, publish_drafts, row_record
from answer_index import prepare_index, attach_reference
from watermarks import clean_text

MATH='<math><mn>3</mn><mo>+</mo><mn>4</mn></math>'


def item(n, **extra):
    return dict(number=n,stemHtml='<p>'+MATH+'</p>',box=[.1,.18,.85,.24],figureBox=[],confidence='high',notes='',**extra)


class PaperStructureTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.uid='e'*32
        self.folder=self.root/'data'/'uploads'/self.uid;self.folder.mkdir(parents=True)
        self.db=self.root/'data'/'quiz.sqlite3'
        with database(self.db) as db:
            initialize(db)
            db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) VALUES (?,'mixed.pdf','.pdf','待审核',1,'admin','now')",(self.uid,))
            db.execute("INSERT INTO drafts VALUES (?,?,1,1,'待审核',?,'now')",(self.uid+'-001',self.uid,json.dumps({'number':1,'page':1,'reviewed':False,'rawText':'original'})))
        self.patcher=patch('server.ROOT',self.root);self.patcher.start();self.addCleanup(self.patcher.stop)
        self.no_model=patch('subprocess.Popen',side_effect=AssertionError('No real model calls in tests'))
        self.no_model.start();self.addCleanup(self.no_model.stop)

    def pdf(self):
        doc=pymupdf.open()
        for n in (1,2,3):
            page=doc.new_page(width=600,height=800)
            if n==1:
                page.insert_text((60,80),'一、填空题',fontname='china-s')
            elif n==2:
                page.insert_text((60,80),'二、计算题',fontname='china-s')
                page.insert_text((60,160),'(1)3+4');page.insert_text((330,160),'(2)3+4')
            else:
                page.insert_text((60,80),'(3)3+4');page.insert_text((330,80),'(4)3+4')
                page.insert_text((60,330),'三、应用题',fontname='china-s')
            Image.new('RGB',(600,800),'white').save(self.folder/f'page-{n:03}.png')
        doc.save(self.folder/'original.pdf');doc.close()

    def test_sectioned_numbering_cross_page_calculations_publish_and_pdf_keep_labels(self):
        self.pdf()
        payloads={1:[item(1)],2:[item(1,subNumber=1),{**item(2,subNumber=2),'box':[.54,.18,.9,.24]}],
                  3:[dict(number=0,stemHtml='<p>（3）'+MATH+'</p><p>（4）'+MATH+'</p>',box=[.09,.07,.9,.15],figureBox=[],notes='',confidence='medium'),
                     {**item(2),'box':[.1,.46,.85,.52]}]}
        with patch('page_transcription.transcribe',side_effect=lambda image,ocr,n,*args:payloads[n]):
            self.assertEqual(rebuild_upload(self.db,self.uid),6)
        with database(self.db) as db:
            rows=db.execute('SELECT * FROM drafts ORDER BY ordinal').fetchall()
            data=[json.loads(r['data_json']) for r in rows]
            self.assertEqual([d['number'] for d in data],[1,2,3,4,5,6])
            self.assertEqual([d['printedNumber'] for d in data],[1,1,2,3,4,2])
            self.assertEqual([d['subNumber'] for d in data],[0,1,2,3,4,0])
            self.assertEqual(data[3]['printedLabel'],'二、计算题 · （3）')
            self.assertNotIn('continuationPageImage',data[2])
            for r,d in zip(rows,data):
                d.update(reviewed=True,answerHtml='<p>7</p>',analysisHtml='<p>相加得7。</p>')
                db.execute('UPDATE drafts SET data_json=? WHERE id=?',(json.dumps(d,ensure_ascii=False),r['id']))
            rows=db.execute('SELECT * FROM drafts ORDER BY ordinal').fetchall()
            self.assertEqual(publish_drafts(db,rows,'admin')['inserted'],6)
            published=[row_record(r,db) for r in db.execute('SELECT * FROM questions ORDER BY number')]
            self.assertEqual(published[3]['printedLabel'],data[3]['printedLabel'])
            self.assertEqual(len({d['paperKey'] for d in published}),6)
        from answer_pdf import build_html
        rendered=build_html('试卷','Y8',data,self.folder)
        self.assertLess(rendered.index('填空题'),rendered.index('计算题'))
        self.assertLess(rendered.index('（4）'),rendered.index('应用题'))

    def test_duplicate_in_same_section_and_missing_subquestion_still_block(self):
        with self.assertRaisesRegex(ValueError,'重复'):
            finalize([item(1,section='一、填空题'),item(1,section='一、填空题')])
        with self.assertRaisesRegex(ValueError,'缺少题号：2'):
            finalize([item(1,section='二、计算题',subNumber=1),item(3,section='二、计算题',subNumber=3)])
        with self.assertRaisesRegex(ValueError,'缺少题号：2'):
            finalize([item(1),item(3)])
        with self.assertRaisesRegex(ValueError,'缺少题号：2'):
            finalize([item(1,section='一、填空题'),item(3,section='三、应用题')])

    def test_parser_accepts_section_local_numbers_but_rejects_duplicate_identity(self):
        q=[item(1,section='一、填空题'),item(1,section='二、计算题',subNumber=1)]
        self.assertEqual(len(parse_page({'questions':q})),2)
        with self.assertRaisesRegex(ValueError,'重复'):
            parse_page({'questions':[q[0],q[0]]})

    def test_known_continuation_target_mismatch_does_not_join(self):
        for n in (1,2):Image.new('RGB',(600,800),'white').save(self.folder/f'page-{n:03}.png')
        data={1:[item(1)],2:[dict(number=0,continuationNumber=2,stemHtml='<p>实际是另一题的续文</p>',box=[.1,.1,.8,.3],figureBox=[],notes='',confidence='medium')]}
        with patch('page_transcription.transcribe',side_effect=lambda image,ocr,n,*args:data[n]):
            with self.assertRaisesRegex(ValueError,'目标题号'):
                rebuild_upload(self.db,self.uid)
        with database(self.db) as db:
            self.assertEqual(json.loads(db.execute('SELECT data_json FROM drafts').fetchone()[0])['rawText'],'original')

    def test_answer_pairing_uses_section_and_does_not_fall_back_to_wrong_global_number(self):
        answer=self.folder/'answer';answer.mkdir()
        for n in (1,2):Image.new('RGB',(600,800),'white').save(answer/f'page-{n:03}.png')
        def payload(image,work,n,*args):
            return {'answers':[dict(number=1,section='一、填空题' if n==1 else '二、计算题',parentNumber=0,subNumber=0 if n==1 else 1,
                                    box=[.1,.2,.8,.4],confidence='high',preview='')],'continuationBox':[]}
        with patch('answer_index.visual_regions',side_effect=payload):indexed=prepare_index(self.folder)
        first=dict(number=1,printedNumber=1,section='一、填空题')
        calc=dict(number=16,printedNumber=1,section='二、计算题',subNumber=1)
        self.assertTrue(attach_reference(first,indexed,self.folder,self.uid))
        self.assertTrue(attach_reference(calc,indexed,self.folder,self.uid))
        self.assertIn('answer-page-001',first['answerPageImage'])
        self.assertIn('answer-page-002',calc['answerPageImage'])
        self.assertNotEqual(first['answerCropImage'],calc['answerCropImage'])
        self.assertFalse(attach_reference(dict(number=1,section='三、解答题'),indexed,self.folder,self.uid))

    def test_speculative_identity_survives_internal_renumbering(self):
        from early_answers import key
        d=dict(number=1,printedNumber=1,section='二、计算题',subNumber=1,stemHtml='<p>'+MATH+'</p>')
        d.update(identity_fields(d))
        self.assertEqual(key(d,self.folder),key({**d,'number':16},self.folder))
        self.assertEqual(early_id(d),early_id({**d,'number':16}))
        other={**d,'section':'三、计算题'}
        self.assertNotEqual(early_id(d),early_id(other))

    def test_promotion_cleanup_preserves_normal_parentheses_and_math(self):
        raw='已知（香菇资料&推考 嘉威 shanchen158）'+MATH+'（每题3分）'
        cleaned=clean_text(raw)
        self.assertNotIn('shanchen',cleaned)
        self.assertIn(MATH,cleaned)
        self.assertIn('（每题3分）',cleaned)
        escaped=raw.replace('&','&amp;')
        self.assertNotIn('shanchen',clean_text(escaped))
        self.assertEqual(clean_text('红色礼盒5元，已知（x+3）与微信支付的比例'), '红色礼盒5元，已知（x+3）与微信支付的比例')


if __name__=='__main__':
    unittest.main()
