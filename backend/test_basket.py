import io
import base64
import tempfile
from pathlib import Path
from zipfile import ZipFile
import unittest

import pymupdf
from docx import Document
from lxml import etree

import answer_pdf
import basket
import content_intake
import worksheet
import worksheet_word
from server import database, initialize


class BasketTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'test.sqlite3'
        with database(self.path) as db:
            initialize(db)
            db.execute("INSERT INTO users(username,password_hash,role) VALUES ('alice','x','teacher'),('bob','x','teacher')")
            db.execute("INSERT INTO batches(id,title,source,created_at) VALUES('a','例题','YW','now'),('b','题','BB','now')")
            for i, batch in enumerate('ab', 1):
                db.execute("""INSERT INTO questions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                           (str(i), batch, i+2, 'YW', '计算','中档', f'<p>题干{i}求值<math><mfrac><mn>1</mn><mn>2</mn></mfrac></math></p>',
                            '', '<p>标准答案</p>', '<p>解析内容</p>', '', '', '', '', '已入库', 1, 'now', 'now'))
        self.state = dict(title='五年级练习', teacher=False, showSource=False, revision=0,
                          items=[dict(id='2', studentLines=0, teacherLines=2), dict(id='1', studentLines=3, teacherLines=0)])

    def save(self, state):
        with database(self.path) as db:
            return basket.save(db, 'alice', state)

    def read(self, owner='alice'):
        with database(self.path) as db:
            return basket.read(db, owner, full=True)

    def test_persistent_independent_order_and_conflict(self):
        result = self.save(self.state)
        self.assertEqual(result['revision'],1)
        self.assertFalse(self.read('bob')['items'])
        with self.assertRaises(basket.Conflict):
            self.save(self.state)
        result['items'].reverse()
        self.save(result)
        with database(self.path) as db:
            initialize(db)
            self.assertEqual([q['id'] for q in basket.read(db,'alice')['items']], ['1','2'])
            db.execute("UPDATE questions SET status='待审核' WHERE id='1'")
            self.assertEqual([q['id'] for q in basket.read(db,'alice')['items']], ['2'])
        self.assertNotIn('answer_html', self.read()['items'][0])

    def test_soft_deleted_batch_does_not_leak_into_worksheet(self):
        result = self.save(self.state)
        with database(self.path) as db:
            db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) VALUES ('b','旧批次.pdf','.pdf','已入库',1,'alice','now')")
            db.execute("INSERT INTO upload_deletions VALUES ('b','now','alice')")
        self.assertEqual([q['id'] for q in self.read()['items']], ['1'])
        with self.assertRaises(basket.Conflict):
            self.save(result)

    def test_bad_changes_do_not_replace_saved_list(self):
        saved = self.save(self.state)
        for changes in [dict(title='../x'), dict(items=saved['items']*2), dict(teacher=1),
                        dict(items=[dict(id='2',studentLines=31,teacherLines=0)]),
                        dict(items=[dict(id='deleted',studentLines=0,teacherLines=0)])]:
            with self.assertRaises(ValueError):
                self.save({**saved, **changes})
        self.assertEqual(len(self.read()['items']),2)

    def test_different_versions_word_and_html(self):
        saved = self.save(self.state)
        for teacher in (False,True):
            if teacher:
                self.save({**saved,'teacher':True,'showSource':True})
            state = self.read()
            questions = worksheet.prepare(state, self.path.parent)
            docx = worksheet_word.document(state['title'],questions)
            doc = Document(io.BytesIO(docx))
            self.assertEqual(doc.paragraphs[0].text,state['title'])
            self.assertTrue(doc.paragraphs[1].text.startswith('1. '))
            if teacher:
                self.assertTrue(doc.paragraphs[1].paragraph_format.keep_with_next)
                self.assertTrue(doc.paragraphs[2].paragraph_format.keep_with_next)
                self.assertFalse(doc.paragraphs[3].paragraph_format.keep_with_next)
            self.assertEqual(sum(not p.text for p in doc.paragraphs), 2 if teacher else 3)
            xml = ZipFile(io.BytesIO(docx)).read('word/document.xml').decode()
            self.assertEqual(xml.count('<m:f>'),2)
            page = worksheet.build_html(state['title'],questions)
            self.assertEqual(page.count('class="blank"'),2 if teacher else 3)
            for text in (xml,page):
                self.assertLess(text.index('题干2'),text.index('题干1'))
                for word in ('标准答案','解析内容','（YW）'):
                    self.assertEqual(word in text,teacher)

    def test_preview_pdf_student(self):
        try:
            answer_pdf.browser_executable()
        except RuntimeError:
            self.skipTest('No local print browser')
        self.save(self.state)
        result=basket.export(self.read(),self.path.parent,'preview')
        with pymupdf.open(stream=base64.b64decode(result['pdf']), filetype='pdf') as doc:
            self.assertEqual(len(doc),len(result['pages']))
            self.assertEqual(result['positions'],{'1':1,'2':1})
            self.assertNotIn('标准答案',doc[0].get_text())
            self.assertFalse(doc[0].get_links())
            self.assertLess(result['offsets']['1'],result['offsets']['2'])

    def test_untrusted_images(self):
        for fragment in ['<img src="../x.png">','<img src="https://example.org/f.png">',
                         '<svg><script>bad</script></svg>', '<img src="/api/uploads/'+('a'*32)+'/files/x.png">']:
            with self.assertRaises(ValueError):
                worksheet.clean(fragment, self.path.parent, 'b'*32)

    def test_material_number_is_not_identity(self):
        item = dict(number=3,section='',parentNumber=0,subNumber=0,stemHtml='<p>计算三加四。</p>',
                    box=[0,.1,1,.2],figureBox=[],notes='',confidence='high')
        items = content_intake.parse(dict(questions=[item,{**item,'number':20,'box':[0,.5,1,.7]}]))
        self.assertEqual([q['printedLabel'] for q in items], ['第3题','第20题'])
        for i, q in enumerate(items,1):
            self.assertTrue(q['unnumbered'])
            self.assertEqual(q['printedNumber'],0)
            q.update(number=i,answerHtml='七',analysisHtml='相加')
        for mode, labels in [('original',['3、','20、']),('sequence',['1. ','2. ']),('none',['',''])]:
            html=answer_pdf.build_html('测试','',items,self.path.parent,numbering=mode)
            self.assertEqual([e.text or '' for e in etree.HTML(html).xpath('//span[@class="question-number"]')], labels)


    def test_material_continuation_and_printed_labels(self):
        raw = dict(number=3,section='',parentNumber=0,subNumber=0,stemHtml='<p>3. 3.2与3.5的差是？</p>',
                   box=[0,.1,1,.2],figureBox=[],notes='',confidence='high')
        rest, first, second = content_intake.parse(dict(continuationHtml='<p>上页续题。</p>',
            continuationBox=[0,0,1,.09], questions=[raw,{**raw, 'number':0,'section':'第一讲 例题2',
            'stemHtml':'<p>第二题</p>', 'box':[0,.4,1,.5]}]))
        self.assertNotIn('originalQuestionLabel', rest)
        self.assertEqual(first['stemHtml'],'<p>3.2与3.5的差是？</p>')
        self.assertEqual(second['originalQuestionLabel'],'例题2')
        html = answer_pdf.build_html('练习', '', [dict(first,number=1,answerHtml='答案',analysisHtml='解析')],
                                     self.path.parent, numbering='sequence', start=8)
        self.assertIn('question-number">8. ',html)

    def test_word_formula_types_and_svg_thumbnail(self):
        from mathml_to_omml import equation
        from lxml import html
        formula = html.fragment_fromstring('<math><msqrt><mn>4</mn></msqrt><msup><mi>x</mi><mn>2</mn></msup>'
                                         '<msub><mi>S</mi><mn>1</mn></msub>'
                                         '<mover><mrow><mi>a</mi><mi>b</mi></mrow><mo>¯</mo></mover></math>')
        result = etree.tostring(equation(formula,'000000'))
        for tag in (b'<m:rad>',b'<m:sSup>',b'<m:sSub>',b'<m:bar>'):
            self.assertIn(tag,result)
        root = self.path.parent
        (root/'prototype').mkdir()
        (root/'prototype/题图.svg').write_text('<svg viewBox="0 0 20 20"><text x="2" y="15">A</text></svg>',encoding='utf8')
        cleaned = worksheet.clean('<img src="题图.svg">', root, 'batch')
        self.assertIn('data:image/svg+xml;base64,', cleaned)
