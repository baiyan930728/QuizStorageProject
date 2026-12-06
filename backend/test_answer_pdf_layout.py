from pathlib import Path
import tempfile
import unittest

import pymupdf

from answer_pdf import build_html
from answer_pdf_layout import impose, typography, source_sections


class AnswerPdfLayoutTest(unittest.TestCase):
    def test_typography_keeps_choices_upright_and_math_and_svg_untouched(self):
        text=typography('<p>A. 选择；在ABC中，长5cm。变量n。</p><math><mi>x</mi><mn>12</mn></math>')
        self.assertIn('<span class="upright">A</span>.',text)
        self.assertIn('<span class="latin-variable">ABC</span>',text)
        self.assertIn('<span class="upright">cm</span>',text)
        self.assertIn('<math><mi>x</mi><mn>12</mn></math>',text)
        svg='<svg><text>A12</text></svg>'
        self.assertEqual(typography(svg),svg)

    def test_template_preserves_chapters_content_and_fraction_style(self):
        drafts=[{'number':1,'section':'一、填空题','stemHtml':'<p>1、求值。</p>','answerHtml':'<p>2</p>','analysisHtml':'<p>相加得到2。</p>'},
                {'number':2,'section':'一、填空题','stemHtml':'<p>再求值。</p>','answerHtml':'<p>3</p>','analysisHtml':'<p>相加得到3。</p>'}]
        with tempfile.TemporaryDirectory() as folder:
            text=build_html('例卷','YW',drafts,Path(folder))
        self.assertEqual(text.count('<h2 class="section">一、填空题</h2>'),1)
        self.assertEqual(text.count('<article>'),2)
        self.assertNotIn('1、</span><p>1、',text)
        self.assertIn('font-size:11.05pt',text)
        self.assertIn('line-height:14.6pt',text)
        self.assertIn('#1544a5',text)
        self.assertIn('#b02126',text)
        self.assertIn('math-depth:0',text)
        self.assertIn('text-transform:none',text)

    def test_two_up_output_preserves_searchable_text_and_odd_last_page(self):
        with tempfile.TemporaryDirectory() as folder:
            source,target=Path(folder)/'logical.pdf',Path(folder)/'final.pdf'
            with pymupdf.open() as doc:
                for n in range(3):
                    p=doc.new_page(width=595.276,height=841.89)
                    p.insert_text((48,60),'Question '+str(n+1),fontsize=11.05)
                doc.save(source)
            impose(source,target,'试卷')
            with pymupdf.open(target) as doc:
                self.assertEqual(len(doc),2)
                self.assertAlmostEqual(doc[0].rect.width,1190.551,places=2)
                self.assertAlmostEqual(doc[0].rect.height,841.89,places=2)
                for n in range(1,4):
                    page=doc[(n-1)//2]
                    self.assertIn('Question '+str(n),page.get_text())
                self.assertIn('共',doc[0].get_text())
                self.assertIn('逻辑页数：3',doc.metadata['subject'])

    def test_old_drafts_recover_only_explicit_source_headers(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)
            with pymupdf.open() as doc:
                p=doc.new_page()
                p.insert_text((48,80),'一、填空题',fontname='china-s')
                p.insert_text((48,110),'1、第一道题',fontname='china-s')
                p.insert_text((48,160),'二、计算题',fontname='china-s')
                p.insert_text((48,190),'2、第二道题',fontname='china-s')
                doc.save(path/'original.pdf')
            sections=source_sections(path)
            self.assertIn('填空题',sections[1])
            self.assertIn('计算题',sections[2])


if __name__=='__main__':unittest.main()
