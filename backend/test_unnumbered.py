import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from page_transcription import parse_page, rebuild_upload, prompt, SCHEMA
from paper_structure import finalize, identity_fields
import page_cache
from server import database, initialize


def question(stem='没有印刷题号的完整题目。', number=0, top=.1):
    return {'number': number, 'stemHtml': '<p>'+stem+'</p>', 'box': [.1,top,.9,top+.15],
            'figureBox': [], 'section': '', 'parentNumber': 0, 'subNumber': 0,
            'notes': '', 'confidence': 'high'}


class UnnumberedTest(unittest.TestCase):
    def test_zero_in_questions_is_independent_not_continuation(self):
        items = parse_page({'questions': [question()]})
        self.assertTrue(items[0]['unnumbered'])
        self.assertEqual(items[0]['printedNumber'], 0)
        self.assertEqual(items[0]['printedLabel'], '无印刷题号')
        self.assertEqual(identity_fields(items[0])['paperKey'], items[0]['paperKey'])
        self.assertNotIn('continuationNumber', items[0])

    def test_two_unnumbered_questions_have_stable_distinct_ids(self):
        items = parse_page({'questions': [question(), question('另一道没有题号的完整题目。', top=.4)]})
        finalize(items)
        self.assertEqual([q['number'] for q in items], [1,2])
        self.assertEqual(len({q['paperKey'] for q in items}), 2)
        self.assertTrue(all(q['printedNumber']==0 for q in items))
        before = [q['paperKey'] for q in items]
        finalize(items)
        self.assertEqual([q['paperKey'] for q in items], before)
        with self.assertRaises(ValueError):
            parse_page({'questions': [question(), question()]})

    def test_numbered_gaps_and_duplicates_remain_errors(self):
        items = parse_page({'questions': [question(number=1), question(top=.4), question(number=3,top=.7)]})
        with self.assertRaisesRegex(ValueError, '缺少题号'):
            finalize(items)
        with self.assertRaises(ValueError):
            parse_page({'questions': [question(number=1), question(number=1,top=.4)]})
        for number in (-1, True, '0', None, 1000):
            with self.subTest(number=number), self.assertRaises(ValueError):
                parse_page({'questions': [question(number=number)]})

    def test_page_continuation_and_unlabelled_question_remain_separate(self):
        data = {'questions': [question('第二道独立题目。',top=.4)],
                'continuationHtml': '<p>上一题的续页内容。</p>', 'continuationBox': [.1,.05,.9,.2]}
        items = parse_page(data)
        self.assertNotIn('unnumbered', items[0])
        self.assertTrue(items[1]['unnumbered'])

    def test_cached_unnumbered_pages_rebuild_locally_without_model_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); uid='f'*32
            work=root/'data/uploads'/uid/'codex-work';work.mkdir(parents=True)
            dbpath=root/'data/quiz.sqlite3'
            with database(dbpath) as db:
                initialize(db)
                db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) "
                           "VALUES (?, '无题号.pdf','.pdf','待审核',1,'admin','now')",(uid,))
                db.execute("INSERT INTO drafts VALUES (?,?,1,1,'待审核',?,'now')",
                           (uid+'-001',uid,json.dumps({'number':1,'page':1,'rawText':'OCR','reviewed':False})))
            with patch('server.ROOT',root), patch('page_transcription.subprocess.Popen',side_effect=AssertionError('不应调用模型')):
                for page in (1,2):
                    image=work.parent/f'page-{page:03}.png';Image.new('RGB',(400,500),'white').save(image)
                    payload={'questions':[question('独立完整题目'+str(page))]}
                    if page==2:
                        payload.update(continuationHtml='<p>第一题续页补充。</p>',continuationBox=[.1,.01,.9,.05])
                    key=page_cache.fingerprint(image,prompt(page,'OCR' if page==1 else ''),SCHEMA)
                    page_cache.save(work/f'page-transcription-{page:03}.cache.json',key,payload)
                self.assertEqual(rebuild_upload(dbpath,uid),2)
            with database(dbpath) as db:
                items=[json.loads(r[0]) for r in db.execute('SELECT data_json FROM drafts ORDER BY ordinal')]
                self.assertIn('第一题续页补充',items[0]['stemHtml'])
                self.assertNotIn('独立完整题目2',items[0]['stemHtml'])
                self.assertIn('独立完整题目2',items[1]['stemHtml'])
                self.assertEqual([q['number'] for q in items],[1,2])
                self.assertEqual(len({q['paperKey'] for q in items}),2)
                self.assertTrue(all(q['printedNumber']==0 for q in items))


if __name__=='__main__':
    unittest.main()
