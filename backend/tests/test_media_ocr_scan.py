import asyncio
import base64
from io import BytesIO
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document
from docx.shared import Inches
from fastapi import HTTPException, UploadFile
import pymupdf as fitz
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.database import Base, ensure_schema_migrations  # noqa: E402
from app.media_utils import (  # noqa: E402
    MAX_COMPRESSED_BYTES,
    MAX_IMAGE_WIDTH,
    compress_image_bytes_to_data_uri,
)
from app.models import Question  # noqa: E402
from app.parser import is_scanned_pdf, parse_pdf_bytes_preview  # noqa: E402
from app.routers.exams import (  # noqa: E402
    create_exam_from_preview,
    get_exam_detail,
    get_exam_study_materials,
    parse_exam_preview,
)
from app.schemas import FromPreviewExamRequest, FromPreviewQuestionInput  # noqa: E402
from app.vision_ocr import SCAN_OCR_WARNING  # noqa: E402


def _make_sample_png_bytes(width: int = 1600, height: int = 900) -> bytes:
    """Create a synthetic PNG image of arbitrary dimensions using PyMuPDF (no Pillow needed)."""
    doc = fitz.open()
    try:
        page = doc.new_page(width=float(width), height=float(height))
        page.draw_rect(fitz.Rect(0, 0, width, height), color=(0.15, 0.39, 0.92), fill=(0.94, 0.96, 1.0))
        page.draw_circle(fitz.Point(width / 2, height / 2), min(width, height) * 0.25, color=(0.06, 0.72, 0.50), fill=(0.06, 0.72, 0.50))
        pix = page.get_pixmap(dpi=72, alpha=False)
        return pix.tobytes("png")
    finally:
        doc.close()


class MediaAndOcrScanTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        ensure_schema_migrations(self.engine)
        self.SessionLocal = sessionmaker(
            autocommit=False, autoflush=False, expire_on_commit=False, bind=self.engine
        )

    def tearDown(self):
        self.engine.dispose()

    def test_image_compression_resizes_to_1000px_and_enforces_size_limit(self):
        big_png = _make_sample_png_bytes(1600, 900)
        data_uri = compress_image_bytes_to_data_uri(big_png)
        self.assertIsNotNone(data_uri)
        self.assertTrue(data_uri.startswith("data:image/jpeg;base64,"))

        raw_jpeg = base64.b64decode(data_uri.split(",", 1)[1])
        self.assertLessEqual(len(raw_jpeg), MAX_COMPRESSED_BYTES)

        pix = fitz.Pixmap(raw_jpeg)
        self.assertLessEqual(pix.width, MAX_IMAGE_WIDTH)
        self.assertEqual(pix.width, 1000)

        # Rejects when compressed image still exceeds tight max_bytes limit
        with self.assertRaises(ValueError):
            compress_image_bytes_to_data_uri(big_png, max_bytes=100)

    def test_safe_migration_adds_image_data_column_to_questions(self):
        legacy_engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        try:
            with legacy_engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        CREATE TABLE questions (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            exam_id INTEGER NOT NULL,
                            order_index INTEGER NOT NULL,
                            content TEXT NOT NULL,
                            options_json TEXT NOT NULL,
                            question_type VARCHAR(20) NOT NULL DEFAULT 'single',
                            correct_answers_json TEXT NOT NULL,
                            explanation TEXT
                        )
                        """
                    )
                )
            ensure_schema_migrations(legacy_engine)
            cols = {c["name"] for c in inspect(legacy_engine).get_columns("questions")}
            self.assertIn("image_data", cols)
        finally:
            legacy_engine.dispose()

    def test_docx_embedded_image_extracts_into_parse_preview_and_persists(self):
        png_bytes = _make_sample_png_bytes(1200, 600)
        doc = Document()
        doc.add_paragraph("Câu 1. Quan sát biểu đồ bên dưới và chọn phương án đúng:")
        img_para = doc.add_paragraph()
        img_para.add_run().add_picture(BytesIO(png_bytes), width=Inches(3.0))
        doc.add_paragraph("*A. Hình tròn màu xanh lá")
        doc.add_paragraph("B. Hình vuông màu đỏ")
        doc.add_paragraph("C. Hình tam giác màu vàng")
        doc.add_paragraph("D. Không có hình nào")

        buf = BytesIO()
        doc.save(buf)
        docx_bytes = buf.getvalue()

        upload = UploadFile(filename="de_co_anh.docx", file=BytesIO(docx_bytes))
        preview = asyncio.run(parse_exam_preview(file=upload, raw_text=None, title="Đề có hình"))
        self.assertEqual(len(preview.questions), 1)
        q0 = preview.questions[0]
        self.assertIsNotNone(q0.image_data)
        self.assertTrue(q0.image_data.startswith("data:image/jpeg;base64,"))
        self.assertEqual(q0.correct_answers, ["A"])

        # Persist via from-preview and verify returned in exam detail & study endpoints
        db = self.SessionLocal()
        try:
            saved = create_exam_from_preview(
                payload=FromPreviewExamRequest(
                    title="Đề có hình",
                    visibility="public",
                    questions=[
                        FromPreviewQuestionInput(
                            content=q0.content,
                            options=q0.options,
                            correct_answers=q0.correct_answers,
                            image_data=q0.image_data,
                        )
                    ],
                ),
                actor=None,
                db=db,
            )
            detail = get_exam_detail(exam_id=saved.exam_id, actor=None, db=db)
            self.assertEqual(detail.questions[0].image_data, q0.image_data)
            study = get_exam_study_materials(exam_id=saved.exam_id, limit=None, shuffle=False, actor=None, db=db)
            self.assertEqual(study.questions[0].image_data, q0.image_data)
            db_q = db.query(Question).filter(Question.exam_id == saved.exam_id).first()
            self.assertEqual(db_q.image_data, q0.image_data)
        finally:
            db.close()

    def test_text_based_pdf_embedded_image_extracts_by_y_position(self):
        png_bytes = _make_sample_png_bytes(400, 200)
        pdf = fitz.open()
        try:
            page = pdf.new_page(width=595, height=842)
            page.insert_text((50, 60), "Cau 1. Hinh anh nay mo ta gi?", fontsize=12)
            page.insert_image(fitz.Rect(50, 80, 250, 180), stream=png_bytes)
            page.insert_text((50, 210), "*A. Bieu do mau", fontsize=11)
            page.insert_text((50, 230), "B. Van ban thuan", fontsize=11)
            pdf_bytes = pdf.tobytes()
        finally:
            pdf.close()

        scanned, page_cnt, avg_chars = is_scanned_pdf(pdf_bytes)
        self.assertFalse(scanned)
        self.assertEqual(page_cnt, 1)
        self.assertGreaterEqual(avg_chars, 30.0)

        parts = parse_pdf_bytes_preview(pdf_bytes, default_title="PDF co hinh")
        self.assertEqual(len(parts), 1)
        self.assertEqual(len(parts[0].questions), 1)
        self.assertIsNotNone(parts[0].questions[0].image_data)
        self.assertTrue(parts[0].questions[0].image_data.startswith("data:image/jpeg;base64,"))

    def test_scanned_pdf_routes_to_vision_ai_and_reports_missing_key(self):
        # Create an image-only PDF (0 text characters)
        page_img = _make_sample_png_bytes(600, 800)
        scan_pdf = fitz.open()
        try:
            p = scan_pdf.new_page(width=595, height=842)
            p.insert_image(fitz.Rect(20, 20, 575, 822), stream=page_img)
            scan_bytes = scan_pdf.tobytes()
        finally:
            scan_pdf.close()

        scanned, page_cnt, avg_chars = is_scanned_pdf(scan_bytes)
        self.assertTrue(scanned)
        self.assertEqual(page_cnt, 1)
        self.assertLess(avg_chars, 30.0)

        # 1. Without GEMINI_API_KEY -> clear Vietnamese 400 error
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
            up1 = UploadFile(filename="de_scan.pdf", file=BytesIO(scan_bytes))
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(parse_exam_preview(file=up1, raw_text=None, title=None))
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertIn("GEMINI_API_KEY", str(ctx.exception.detail))

        # 2. With GEMINI_API_KEY + mocked Gemini Vision response -> returns structured preview + OCR warning
        mock_vision_payload = {
            "suggested_title": "Đề Toán Cao Cấp (Ảnh chụp)",
            "questions": [
                {
                    "content": "Tính tích phân $\\int_0^1 x^2 dx$:",
                    "options": {
                        "A": "$\\frac{1}{2}$",
                        "B": "$\\frac{1}{3}$",
                        "C": "$\\frac{1}{4}$",
                        "D": "$1$",
                    },
                    "correct_answers": ["B"],
                    "explanation": "Nguyên hàm của $x^2$ là $\\frac{x^3}{3}$.",
                }
            ],
        }
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-test-key"}, clear=False):
            with patch("app.vision_ocr.call_gemini_vision_batch", return_value=mock_vision_payload) as mock_call:
                up2 = UploadFile(filename="de_scan.pdf", file=BytesIO(scan_bytes))
                res = asyncio.run(parse_exam_preview(file=up2, raw_text=None, title=None))

        mock_call.assert_called_once()
        self.assertEqual(res.suggested_title, "Đề Toán Cao Cấp (Ảnh chụp)")
        self.assertEqual(len(res.questions), 1)
        self.assertEqual(res.questions[0].correct_answers, ["B"])
        self.assertIn("$\\int_0^1 x^2 dx$", res.questions[0].content)
        self.assertIn(SCAN_OCR_WARNING, res.warnings)


if __name__ == "__main__":
    unittest.main()
