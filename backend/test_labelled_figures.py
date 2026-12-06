import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pymupdf as fitz
from PIL import Image

from labelled_figures import attach_figures, find_figures, repair_upload


def paper(path, duplicate=False):
    with fitz.open() as doc:
        for _ in range(3):
            doc.new_page(width=600, height=800)
        page = doc[1]
        for number, center in [(6, 100), (10, 250), (16, 450)]:
            page.draw_rect(fitz.Rect(center-40, 250, center+40, 330))
            page.draw_line((center-40, 250), (center+40, 330))
            page.insert_text((center-28, 350), f'第{number}题图', fontname='china-s', fontsize=12)
        if duplicate:
            page = doc[0]
            page.draw_rect((410, 250, 490, 330))
            page.insert_text((422, 350), '第16题图', fontname='china-s', fontsize=12)
        doc.save(path)


class LabelledFiguresTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        paper(self.folder / 'original.pdf')
        for n in range(1, 4):
            Image.new('RGB', (600, 800), 'white').save(self.folder / f'page-{n:03}.png')

    def draft(self):
        return {'number': 16, 'printedNumber': 16, 'page': 3,
                'stemHtml': '<p>如图，求不同的涂法。</p>', 'warnings': [],
                'answerHtml': '', 'analysisHtml': '', 'figureHtml': '', 'reviewed': False}

    def test_precise_caption_links_previous_page_without_neighbor_graphics(self):
        found = find_figures(self.folder / 'original.pdf', {16})
        self.assertEqual(found[16]['page'], 2)
        self.assertGreater(found[16]['box'][0], .6)
        draft = self.draft()
        changed = attach_figures([draft], self.folder, 'upload')
        self.assertEqual(changed, [draft])
        self.assertEqual(draft['stemHtml'], '<p>如图，求不同的涂法。</p>')
        self.assertEqual(draft['figureSources'][0]['page'], 2)
        self.assertTrue((self.folder / Path(draft['figureCropImage']).name).is_file())
        self.assertEqual(attach_figures([draft], self.folder, 'upload'), [])

    def test_ambiguous_caption_or_duplicate_question_stays_manual(self):
        self.assertEqual(attach_figures([self.draft(), self.draft()], self.folder, 'upload'), [])
        path = self.folder / 'duplicate.pdf'
        paper(path, duplicate=True)
        self.assertEqual(find_figures(path, {16}), {})

    def test_missing_or_invalid_pdf_does_not_interrupt_recognition(self):
        self.assertEqual(find_figures(self.folder / 'missing.pdf', {16}), {})
        self.assertEqual(attach_figures([self.draft()], self.folder / 'missing', 'upload'), [])
        self.assertEqual(find_figures(self.folder / 'original.pdf', {99}), {})
        self.assertEqual(find_figures(self.folder / 'original.pdf', {16}, rendered_pages=6), {})

    def test_existing_and_far_away_figures_are_not_overwritten(self):
        draft = self.draft(); draft['figureHtml'] = '<img src="reviewed.png">'
        self.assertEqual(attach_figures([draft], self.folder, 'upload'), [])
        draft = self.draft(); draft['page'] = 8
        self.assertEqual(attach_figures([draft], self.folder, 'upload'), [])

    def test_db_repair_preserves_reviewed_data_and_updates_only_missing_figure(self):
        from server import database, initialize
        root = self.folder / 'repo'; folder = root / 'data/uploads/upload'; folder.mkdir(parents=True)
        import shutil
        for path in self.folder.glob('*.pdf'):
            shutil.copyfile(path, folder / path.name)
        for path in self.folder.glob('page-*.png'):
            shutil.copyfile(path, folder / path.name)
        dbpath = root / 'data/quiz.sqlite3'
        with database(dbpath) as db:
            initialize(db)
            db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) "
                       "VALUES ('upload','test.pdf','.pdf','待审核',1,'admin','now')")
            data = self.draft(); data['reviewed'] = True
            db.execute("INSERT INTO drafts VALUES ('q','upload',1,1,'待审核',?,'now')",
                       (json.dumps(data, ensure_ascii=False),))
        with patch('server.ROOT', root):
            self.assertEqual(repair_upload(dbpath, 'upload'), 0)
            with database(dbpath) as db:
                data['reviewed'] = False
                db.execute("UPDATE drafts SET data_json=? WHERE id='q'", (json.dumps(data, ensure_ascii=False),))
            self.assertEqual(repair_upload(dbpath, 'upload'), 1)
            self.assertEqual(repair_upload(dbpath, 'upload'), 0)
        with database(dbpath) as db:
            row = db.execute("SELECT * FROM drafts WHERE id='q'").fetchone()
            saved = json.loads(row['data_json'])
            self.assertEqual(saved['stemHtml'], data['stemHtml'])
            self.assertTrue(saved['codexNeedsRegeneration'])
            self.assertEqual(row['version'], 2)


if __name__ == '__main__':
    unittest.main()
