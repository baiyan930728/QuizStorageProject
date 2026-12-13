import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from server import database, initialize
from codex_assist import generate_optional_pdf, prompt_for
from taxonomy import SECONDARY_TAGS


class TaxonomyTest(unittest.TestCase):
    def test_legacy_category_rename_preserves_ids_and_draft_contents(self):
        with tempfile.TemporaryDirectory() as temp:
            with database(Path(temp) / 'quiz.db') as db:
                initialize(db)
                parent = db.execute("SELECT id FROM tags WHERE name='组合' AND parent_id IS NULL").fetchone()[0]
                db.execute("UPDATE tags SET name='杂题' WHERE id=?", (parent,))
                db.execute('DELETE FROM app_migrations')
                db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) VALUES ('u','a.pdf','.pdf','待审核',1,'admin','now')")
                data = {'topic': '杂题', 'stemHtml': '<p>杂题原文不得改动</p>', 'codexSuggestion': {'topic': '杂题'}}
                db.execute("INSERT INTO drafts VALUES ('d','u',1,7,'待审核',?,'now')", (json.dumps(data, ensure_ascii=False),))
                initialize(db)
                initialize(db)
                self.assertEqual(db.execute("SELECT id FROM tags WHERE name='组合' AND parent_id IS NULL").fetchone()[0], parent)
                self.assertIsNone(db.execute("SELECT id FROM tags WHERE name='杂题'").fetchone())
                row = db.execute('SELECT data_json,version FROM drafts').fetchone()
                actual = json.loads(row[0])
                self.assertEqual(actual['topic'], '组合')
                self.assertEqual(actual['codexSuggestion']['topic'], '组合')
                self.assertEqual(actual['stemHtml'], data['stemHtml'])
                self.assertEqual(row[1], 7)

    def test_optional_pdf_skips_by_default_and_isolates_export_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'quiz.db'
            with database(path) as db:
                initialize(db)
                db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) VALUES ('u','a.pdf','.pdf','待审核',0,'admin','now')")
            with patch('answer_pdf.generate') as generate:
                generate_optional_pdf(path, 'u', Path(temp))
                generate.assert_not_called()
                with database(path) as db:
                    db.execute("UPDATE uploads SET auto_answer_pdf=1 WHERE id='u'")
                generate_optional_pdf(path, 'u', Path(temp))
                self.assertEqual(generate.call_args.kwargs['heading'], 'a答案与解析')
                with database(path) as db:
                    db.execute("UPDATE uploads SET pdf_title='自定义讲评标题',pdf_filename='讲评.pdf' WHERE id='u'")
                generate_optional_pdf(path, 'u', Path(temp))
                self.assertEqual(generate.call_args.kwargs['heading'],'自定义讲评标题')
                generate.side_effect = RuntimeError('export failed')
                generate_optional_pdf(path, 'u', Path(temp))
                with database(path) as db:
                    self.assertIn('export failed', db.execute('SELECT pdf_status FROM uploads').fetchone()[0])

    def test_counting_is_distinct_from_combination(self):
        self.assertIn('排列组合', SECONDARY_TAGS['计数'])
        self.assertNotIn('排列组合', SECONDARY_TAGS['组合'])
        self.assertIn('不变量', SECONDARY_TAGS['组合'])
        self.assertIn('排列组合、枚举、容斥', prompt_for([], False))
