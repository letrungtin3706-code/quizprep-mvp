import asyncio
from io import BytesIO
import sys
import unittest
from pathlib import Path

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from docx.shared import RGBColor
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.auth_utils import ADMIN_ACTOR, hash_password  # noqa: E402
from app.database import Base, ensure_schema_migrations  # noqa: E402
from app.models import Exam, Question, User  # noqa: E402
from app.parser import parse_docx_bytes, parse_docx_bytes_preview, parse_text_preview  # noqa: E402
from app.routers.analytics import admin_list_exams  # noqa: E402
from app.routers.exams import (  # noqa: E402
    create_exam_from_preview,
    get_exam_detail,
    get_exam_study_materials,
    list_exams,
    parse_exam_preview,
    submit_exam,
    update_exam,
)
from app.schemas import (  # noqa: E402
    ExamSubmitRequest,
    ExamUpdateRequest,
    FromPreviewExamRequest,
    FromPreviewQuestionInput,
)


class PreviewAndVisibilityTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        ensure_schema_migrations(self.engine)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)

        db = self.SessionLocal()
        try:
            u1 = User(
                email="alice@example.com",
                full_name="Alice",
                password_hash=hash_password("secret123"),
                is_verified=True,
            )
            u2 = User(
                email="bob@example.com",
                full_name="Bob",
                password_hash=hash_password("secret123"),
                is_verified=True,
            )
            db.add_all([u1, u2])
            db.commit()
            db.refresh(u1)
            db.refresh(u2)
            self.user1 = u1
            self.user2 = u2
        finally:
            db.close()

    def tearDown(self):
        self.engine.dispose()

    def test_visibility_migration_adds_column_with_public_default(self):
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
                        CREATE TABLE exams (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            title VARCHAR(255) NOT NULL,
                            description TEXT,
                            total_questions INTEGER NOT NULL DEFAULT 0,
                            created_at DATETIME
                        )
                        """
                    )
                )
                conn.execute(
                    text("INSERT INTO exams (title, total_questions) VALUES ('Đề cũ v1.0', 10)")
                )

            ensure_schema_migrations(legacy_engine)

            cols = {c["name"] for c in inspect(legacy_engine).get_columns("exams")}
            self.assertIn("visibility", cols)
            with legacy_engine.connect() as conn:
                row = conn.execute(text("SELECT visibility FROM exams WHERE title = 'Đề cũ v1.0'")).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[0], "public")
        finally:
            legacy_engine.dispose()

    def test_parse_preview_flags_needs_review_and_does_not_persist(self):
        raw_text = """# Đề kiểm tra thử
Câu 1. Thủ đô của Việt Nam là gì?
*A. Hà Nội
B. Đà Nẵng
C. Cần Thơ
D. Huế

Câu 2. Câu này cố tình chưa đánh dấu đáp án đúng?
A. Lựa chọn 1
B. Lựa chọn 2
C. Lựa chọn 3
D. Lựa chọn 4
"""
        res = asyncio.run(parse_exam_preview(file=None, raw_text=raw_text, title=None))
        self.assertEqual(res.suggested_title, "Đề kiểm tra thử")
        self.assertEqual(len(res.questions), 2)

        self.assertFalse(res.questions[0].needs_review)
        self.assertEqual(res.questions[0].correct_answers, ["A"])

        self.assertTrue(res.questions[1].needs_review)
        self.assertEqual(res.questions[1].correct_answers, [])
        self.assertTrue(bool(res.questions[1].warning_reason))

        # Confirm NOTHING was saved to DB
        db = self.SessionLocal()
        try:
            self.assertEqual(db.query(Exam).count(), 0)
            self.assertEqual(db.query(Question).count(), 0)
        finally:
            db.close()

    def test_from_preview_saves_exam_and_blocks_guest_private(self):
        db = self.SessionLocal()
        try:
            private_req = FromPreviewExamRequest(
                title="Đề đã duyệt từ Preview",
                subject="Tin học",
                tags="Chương 1, Ôn tập",
                visibility="private",
                questions=[
                    FromPreviewQuestionInput(
                        content="1 + 1 bằng mấy?",
                        options={"A": "1", "B": "2", "C": "3", "D": "4"},
                        question_type="single",
                        correct_answers=["B"],
                        explanation="Phép cộng cơ bản.",
                    )
                ],
            )

            # Guest cannot create private exam
            with self.assertRaises(HTTPException) as ctx:
                create_exam_from_preview(payload=private_req, db=db, actor=None)
            self.assertEqual(ctx.exception.status_code, 400)

            # Guest CAN create unlisted exam
            unlisted_req = private_req.model_copy(update={"visibility": "unlisted"})
            guest_res = create_exam_from_preview(payload=unlisted_req, db=db, actor=None)
            self.assertEqual(guest_res.exams[0].visibility, "unlisted")

            # Logged-in user CAN create private exam
            user_res = create_exam_from_preview(payload=private_req, db=db, actor=self.user1)
            saved = db.query(Exam).filter(Exam.id == user_res.exam_id).first()
            self.assertIsNotNone(saved)
            self.assertEqual(saved.visibility, "private")
            self.assertEqual(saved.owner_id, self.user1.id)
            self.assertEqual(saved.total_questions, 1)
        finally:
            db.close()

    def test_visibility_access_rules_public_unlisted_private(self):
        db = self.SessionLocal()
        try:
            def make_exam(title: str, visibility: str) -> int:
                req = FromPreviewExamRequest(
                    title=title,
                    visibility=visibility,
                    questions=[
                        FromPreviewQuestionInput(
                            content=f"Câu hỏi của {title}",
                            options={"A": "Đúng", "B": "Sai"},
                            question_type="single",
                            correct_answers=["A"],
                        )
                    ],
                )
                return create_exam_from_preview(payload=req, db=db, actor=self.user1).exam_id

            pub_id = make_exam("Đề Public", "public")
            unlisted_id = make_exam("Đề Unlisted", "unlisted")
            priv_id = make_exam("Đề Private", "private")

            # 1. Guest list: only sees public
            guest_list = list_exams(q=None, subject=None, tag=None, mine=False, current_user=None, db=db)
            self.assertEqual([e.id for e in guest_list], [pub_id])

            # 2. Other user list: only sees public (never leaks user1's unlisted/private)
            user2_list = list_exams(q=None, subject=None, tag=None, mine=False, current_user=self.user2, db=db)
            self.assertEqual([e.id for e in user2_list], [pub_id])

            # 3. Owner list: sees public + own unlisted + own private
            user1_list = list_exams(q=None, subject=None, tag=None, mine=False, current_user=self.user1, db=db)
            self.assertEqual({e.id for e in user1_list}, {pub_id, unlisted_id, priv_id})

            # 4. Direct access to unlisted: allowed for guest
            self.assertEqual(get_exam_detail(exam_id=unlisted_id, db=db, actor=None).id, unlisted_id)
            self.assertEqual(
                get_exam_study_materials(exam_id=unlisted_id, limit=None, shuffle=False, db=db, actor=None).id,
                unlisted_id,
            )

            # 5. Direct access to private: blocked (403) for guest and user2
            for blocked_actor in (None, self.user2):
                with self.assertRaises(HTTPException) as ctx1:
                    get_exam_detail(exam_id=priv_id, db=db, actor=blocked_actor)
                self.assertEqual(ctx1.exception.status_code, 403)

                with self.assertRaises(HTTPException) as ctx2:
                    get_exam_study_materials(exam_id=priv_id, limit=None, shuffle=False, db=db, actor=blocked_actor)
                self.assertEqual(ctx2.exception.status_code, 403)

                with self.assertRaises(HTTPException) as ctx3:
                    submit_exam(
                        exam_id=priv_id,
                        payload=ExamSubmitRequest(user_answers_json={}),
                        db=db,
                        actor=blocked_actor,
                    )
                self.assertEqual(ctx3.exception.status_code, 403)

            # 6. Direct access to private: allowed for owner and Admin
            self.assertEqual(get_exam_detail(exam_id=priv_id, db=db, actor=self.user1).id, priv_id)
            self.assertEqual(get_exam_detail(exam_id=priv_id, db=db, actor=ADMIN_ACTOR).id, priv_id)

            # 7. Admin list shows all visibilities & Admin can change visibility
            admin_exams = admin_list_exams(_admin=True, db=db)
            vis_by_id = {e.id: e.visibility for e in admin_exams}
            self.assertEqual(vis_by_id[pub_id], "public")
            self.assertEqual(vis_by_id[unlisted_id], "unlisted")
            self.assertEqual(vis_by_id[priv_id], "private")

            updated = update_exam(
                exam_id=priv_id,
                payload=ExamUpdateRequest(visibility="public"),
                _current_user=ADMIN_ACTOR,
                db=db,
            )
            self.assertEqual(updated.visibility, "public")
            self.assertEqual(get_exam_detail(exam_id=priv_id, db=db, actor=None).id, priv_id)
        finally:
            db.close()

    def test_docx_word_table_lua_chon_with_styles_and_preview_fallback(self):
        doc = Document()
        doc.add_paragraph("CHƯƠNG 1")
        table = doc.add_table(rows=0, cols=3)

        def add_merged_row(text_val: str):
            row = table.add_row()
            cell = row.cells[0].merge(row.cells[2])
            cell.text = text_val

        def add_opt_row(label: str, text_val: str, *, bold_label=True, bold_text=False, red_text=False, shade_cell=False):
            row = table.add_row()
            c0 = row.cells[0]
            c0.text = ""
            r0 = c0.paragraphs[0].add_run(label)
            r0.bold = bold_label

            c1 = row.cells[1].merge(row.cells[2])
            c1.text = ""
            r1 = c1.paragraphs[0].add_run(text_val)
            r1.bold = bold_text
            if red_text:
                r1.font.color.rgb = RGBColor(0xDC, 0x26, 0x26)
            if shade_cell:
                shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="FEF08A"/>')
                c1._tc.get_or_add_tcPr().append(shd)

        # Q1: bold on option 4 content (all labels bold)
        add_merged_row("Theo nghĩa rộng, chủ nghĩa xã hội khoa học được hiểu là:")
        add_opt_row("Lựa chọn 1", "Phương án A")
        add_opt_row("Lựa chọn 2", "Phương án B")
        add_opt_row("Lựa chọn 3", "Phương án C")
        add_opt_row("Lựa chọn 4", "Phương án D đúng", bold_text=True)

        # Empty separator row
        table.add_row()

        # Q2: red font color on option 3
        add_merged_row("Chủ nghĩa Mác bao gồm các bộ phận lý luận nào?")
        add_opt_row("Lựa chọn 1", "Triết học, Chính trị học")
        add_opt_row("Lựa chọn 2", "Triết học, Luật học")
        add_opt_row("Lựa chọn 3", "Triết học, Kinh tế chính trị học, CNXHKH", red_text=True)
        add_opt_row("Lựa chọn 4", "Kinh tế học, Chính trị học")

        # Q3: cell background shading on option 2
        add_merged_row("Phong trào công nhân trước khi có học thuyết Mác mang tính chất:")
        add_opt_row("Lựa chọn 1", "Chính trị")
        add_opt_row("Lựa chọn 2", "Tự phát", shade_cell=True)
        add_opt_row("Lựa chọn 3", "Tự giác")
        add_opt_row("Lựa chọn 4", "Triệt để")

        # Q4: no answer mark at all (should be flagged needs_review in preview)
        add_merged_row("Tiền đề kinh tế cho sự hình thành tư tưởng XHCN là:")
        add_opt_row("Lựa chọn 1", "Chế độ tư hữu")
        add_opt_row("Lựa chọn 2", "Nhà nước")
        add_opt_row("Lựa chọn 3", "Giai cấp thống trị")
        add_opt_row("Lựa chọn 4", "Bóc lột")

        buf = BytesIO()
        doc.save(buf)
        payload = buf.getvalue()

        # Preview mode extracts all 4 questions (3 valid + 1 needs_review)
        preview_exams = parse_docx_bytes_preview(payload, default_title="CNXHKH Chương 1")
        self.assertEqual(len(preview_exams), 1)
        qs = preview_exams[0].questions
        self.assertEqual(len(qs), 4)
        self.assertEqual(qs[0].correct_answers, ["D"])
        self.assertFalse(qs[0].needs_review)
        self.assertEqual(qs[1].correct_answers, ["C"])
        self.assertFalse(qs[1].needs_review)
        self.assertEqual(qs[2].correct_answers, ["B"])
        self.assertFalse(qs[2].needs_review)
        self.assertEqual(qs[3].correct_answers, [])
        self.assertTrue(qs[3].needs_review)
        self.assertEqual(sorted(qs[3].options.keys()), ["A", "B", "C", "D"])

        # Direct parse keeps the 3 valid questions and warns about Q4
        direct_exams = parse_docx_bytes(payload, default_title="CNXHKH Chương 1")
        self.assertEqual(len(direct_exams), 1)
        self.assertEqual(len(direct_exams[0].questions), 3)
        self.assertEqual(len(direct_exams[0].warnings), 1)

    def test_pasted_markdown_table_lua_chon_preview(self):
        pasted = """CHƯƠNG 1
| Theo nghĩa rộng, chủ nghĩa xã hội khoa học được hiểu là:  <td colspan=3/> |
| Lựa chọn 1   | Nội dung 1   |
| Lựa chọn 2   | Nội dung 2   |
| Lựa chọn 3   | Nội dung 3   |
| *Lựa chọn 4   | Nội dung 4 đúng   |
| <td colspan=2/> | <td colspan=4/> |  |
| Tiền đề kinh tế cho sự hình thành tư tưởng xã hội chủ nghĩa là:  <td colspan=13/> |
| Lựa chọn 1  <td colspan=5/> | Sự xuất hiện chế độ tư hữu  <td colspan=7/> |
| Lựa chọn 2  <td colspan=5/> | Sự xuất hiện nhà nước  <td colspan=7/> |
| Lựa chọn 3  <td colspan=5/> | Sự xuất hiện giai cấp thống trị  <td colspan=7/> |
| Lựa chọn 4  <td colspan=5/> | Sự xuất hiện tình trạng người bóc lột người  <td colspan=7/> |
"""
        preview_exams = parse_text_preview(pasted, default_title="Chương 1")
        self.assertEqual(len(preview_exams), 1)
        qs = preview_exams[0].questions
        self.assertEqual(len(qs), 2)
        self.assertEqual(qs[0].correct_answers, ["D"])
        self.assertFalse(qs[0].needs_review)
        self.assertEqual(qs[1].correct_answers, [])
        self.assertTrue(qs[1].needs_review)


if __name__ == "__main__":
    unittest.main()
