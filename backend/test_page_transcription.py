import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from page_transcription import _box, _render_pdf_crop, clean_top_fragment, rebuild_upload
from server import database, initialize


class PageTranscriptionTest(unittest.TestCase):
    def test_cleans_clipped_header_but_keeps_figure_label(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "figure.png"
            image = Image.new("RGB", (300, 160), "white")
            draw = ImageDraw.Draw(image)
            draw.rectangle((4, 0, 110, 3), fill="black")
            draw.line((50, 23, 50, 35), fill="black", width=2)
            draw.ellipse((30, 50, 220, 145), outline="black", width=2)
            image.save(path)
            self.assertTrue(clean_top_fragment(path))
            with Image.open(path) as cleaned:
                self.assertLess(cleaned.height, 160)
                self.assertEqual(cleaned.getpixel((50, 15)), (0, 0, 0))
            self.assertFalse(clean_top_fragment(path))

    def test_boxes_reject_outside_page(self):
        self.assertEqual(_box([0.1, 0.2, 0.5, 0.8], True), [0.1, 0.2, 0.5, 0.8])
        with self.assertRaises(ValueError):
            _box([0.5, 0.2, 0.1, 0.8], True)

    def test_pdf_spread_crop_retains_resolution(self):
        import pymupdf

        with tempfile.TemporaryDirectory() as temp:
            pdf = Path(temp) / "spread.pdf"
            output = Path(temp) / "crop.png"
            document = pymupdf.open()
            for _ in range(2):
                page = document.new_page(width=1200, height=800)
                page.insert_text((100, 100), "A", fontsize=24)
            document.save(pdf)
            document.close()
            self.assertTrue(_render_pdf_crop(pdf, 1, 4, [0.1, 0.1, 0.4, 0.3], output))
            with Image.open(output) as image:
                self.assertGreater(image.width, 500)

    def test_rebuild_splits_merged_draft_and_keeps_backup(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db_path = root / "data" / "quiz.sqlite3"
            upload_id = "a" * 32
            folder = root / "data" / "uploads" / upload_id
            folder.mkdir(parents=True)
            Image.new("RGB", (500, 500), "white").save(folder / "page-001.png")
            with database(db_path) as db:
                initialize(db)
                db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) VALUES (?,?,?,?,?,?,?)",
                           (upload_id, "试卷.pdf", ".pdf", "待审核", 1, "admin", "now"))
                db.execute("INSERT INTO drafts VALUES (?,?,?,?,?,?,?)",
                           (upload_id + "-001", upload_id, 1, 1, "待审核",
                            json.dumps({"number": 1, "page": 1, "rawText": "1、计算 2、计算", "reviewed": False}, ensure_ascii=False), "now"))
                db.commit()
            extracted = [{"number": 1, "stemHtml": "<p>计算一</p>", "box": [0.1, 0.1, 0.4, 0.3],
                          "figureBox": [], "notes": "", "confidence": "high"},
                         {"number": 2, "stemHtml": "<p>计算二</p>", "box": [0.5, 0.1, 0.9, 0.3],
                          "figureBox": [], "notes": "", "confidence": "high"}]
            with patch("server.ROOT", root), patch("page_transcription.transcribe", return_value=extracted):
                count = rebuild_upload(db_path, upload_id)
            self.assertEqual(count, 2)
            with database(db_path) as db:
                rows = db.execute("SELECT * FROM drafts WHERE upload_id=? ORDER BY ordinal", (upload_id,)).fetchall()
                self.assertEqual([json.loads(r["data_json"])["number"] for r in rows], [1, 2])
                self.assertEqual(db.execute("SELECT question_count FROM uploads").fetchone()[0], 2)
            self.assertTrue((folder / "question-001.png").is_file())
            self.assertEqual(len(list((folder / "codex-work").glob("draft-backup-*.json"))), 1)


if __name__ == "__main__":
    unittest.main()
