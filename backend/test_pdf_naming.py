from pathlib import Path
import tempfile
import unittest

from answer_pdf import build_html
from pdf_naming import options


class PdfNamingTest(unittest.TestCase):
    def test_defaults_are_based_on_uploaded_filename_and_overrides_are_independent(self):
        upload={'filename':'练习卷.pdf','batch_name':'完全不同的考试批次'}
        self.assertEqual(options(upload),{'pdfFilename':'练习卷解析.pdf','pdfTitle':'练习卷答案与解析','pdfNumbering':'original','pdfStart':1})
        self.assertEqual(options(upload,{'pdfFilename':'下载版本.PDF'})['pdfFilename'],'下载版本.PDF')
        self.assertEqual(options(upload,{'pdfTitle':'自选标题'})['pdfFilename'],'练习卷解析.pdf')
        self.assertEqual(options({'filename':'练习卷答案与解析.pdf'})['pdfTitle'],'练习卷答案与解析')
        for changes in ({'pdfStart':0},{'pdfStart':True},{'pdfNumbering':'unknown'},{'pdfFilename':None},{'pdfTitle':123},{'pdfTitle':'x\ny'},
                        {'pdfFilename':'x/y'},{'pdfFilename':'x\\y'},{'pdfFilename':'x'*180},
                        {'pdfTitle':'字'*201}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):options(upload,changes)

    def test_custom_heading_is_exact_and_html_escaped(self):
        drafts=[dict(number=1,stemHtml='<p>计算。</p>',answerHtml='<p>2</p>',analysisHtml='<p>相加得2。</p>')]
        with tempfile.TemporaryDirectory() as folder:
            result=build_html('原卷','YW',drafts,Path(folder),heading='讲评 <A> & B')
        self.assertIn('<h1>讲评 &lt;A&gt; &amp; B</h1>',result)
        self.assertNotIn('讲评 &lt;A&gt; &amp; B答案与解析',result)
