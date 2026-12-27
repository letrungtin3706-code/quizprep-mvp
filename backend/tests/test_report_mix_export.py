from io import BytesIO
import sys
import unittest
from pathlib import Path

from docx import Document
from fastapi import HTTPException
import fitz
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.auth_utils import ADMIN_ACTOR, hash_password  # noqa: E402
from app.database import Base, ensure_schema_migrations  # noqa: E402
from app.models import Exam, Question, QuestionReport, User  # noqa: E402
from app.routers.exams import export_exam, mix_exams  # noqa: E402
from app.routers.reports import (  # noqa: E402
    _REPORT_IP_TIMESTAMPS,
    admin_approve_report,
    admin_dismiss_report,
    admin_list_reports,
    create_question_report,
)
from app.schemas import (  # noqa: E402
    AdminReportApproveRequest,
    MixExamRequest,
    MixSourceItem,
    QuestionReportCreateRequest,
)


class ReportMixExportTestCase(unittest.TestCase):
    def setUp(self):
        _REPORT_IP_TIMESTAMPS.clear()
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

        db = self.SessionLocal()
        try:
            u1 = User(
                email="owner@example.com",
                full_name="Nguyễn Văn A",
                password_hash=hash_password("secret123"),
                is_verified=True,
            )
            u2 = User(
                email="other@example.com",
                full_name="Trần Thị B",
                password_hash=hash_password("secret123"),
                is_verified=True,
            )
            db.add_all([u1, u2])
            db.commit()
            db.refresh(u1)
            db.refresh(u2)
            self.user1 = u1
            self.user2 = u2

            # Create 3 exams: 2 public (with 1 overlapping duplicate question) + 1 private owned by user1
            ex1 = Exam(
                title="Chương 1: Chủ nghĩa xã hội khoa học",
                subject="CNXHKH",
                owner_id=u1.id,
                visibility="public",
                total_questions=3,
            )
            ex2 = Exam(
                title="Chương 2: Sứ mệnh lịch sử của giai cấp công nhân",
                subject="CNXHKH",
                owner_id=u1.id,
                visibility="public",
                total_questions=3,
            )
            ex_priv = Exam(
                title="Đề Riêng Tư Nội Bộ",
                subject="CNXHKH",
                owner_id=u1.id,
                visibility="private",
                total_questions=2,
            )
            db.add_all([ex1, ex2, ex_priv])
            db.flush()

            q1_1 = Question(
                exam_id=ex1.id,
                order_index=1,
                content="Tác phẩm nào đánh dấu sự ra đời của chủ nghĩa xã hội khoa học?",
                options_json={
                    "A": "Tuyên ngôn của Đảng Cộng sản",
                    "B": "Hệ tư tưởng Đức",
                    "C": "Gia đình thần thánh",
                    "D": "Tư bản",
                },
                question_type="single",
                correct_answers_json=["B"],  # Intentionally wrong for report test!
                explanation="Xuất bản tháng 2 năm 1848.",
            )
            q1_2 = Question(
                exam_id=ex1.id,
                order_index=2,
                content="Câu hỏi trùng lặp giữa hai chương về giai cấp công nhân?",
                options_json={"A": "Đúng", "B": "Sai"},
                question_type="single",
                correct_answers_json=["A"],
            )
            q1_3 = Question(
                exam_id=ex1.id,
                order_index=3,
                content="Phạm trù cơ bản nhất của chủ nghĩa xã hội khoa học là gì?",
                options_json={"A": "Chuyên chính vô sản", "B": "Sứ mệnh lịch sử của giai cấp công nhân"},
                question_type="single",
                correct_answers_json=["B"],
            )

            q2_1 = Question(
                exam_id=ex2.id,
                order_index=1,
                content="Câu hỏi trùng lặp giữa hai chương về giai cấp công nhân?",
                options_json={"A": "Đúng", "B": "Sai"},
                question_type="single",
                correct_answers_json=["A"],
            )
            q2_2 = Question(
                exam_id=ex2.id,
                order_index=2,
                content="Giai cấp công nhân là sản phẩm của nền sản xuất nào?",
                options_json={"A": "Đại công nghiệp", "B": "Nông nghiệp"},
                question_type="single",
                correct_answers_json=["A"],
            )
            q2_3 = Question(
                exam_id=ex2.id,
                order_index=3,
                content="Nhân tố chủ quan quan trọng nhất để giai cấp công nhân hoàn thành sứ mệnh?",
                options_json={"A": "Đảng Cộng sản lãnh đạo", "B": "Số lượng đông đảo"},
                question_type="single",
                correct_answers_json=["A"],
            )

            qp_1 = Question(
                exam_id=ex_priv.id,
                order_index=1,
                content="Câu hỏi riêng tư số 1?",
                options_json={"A": "Có", "B": "Không"},
                question_type="single",
                correct_answers_json=["A"],
            )
            qp_2 = Question(
                exam_id=ex_priv.id,
                order_index=2,
                content="Câu hỏi riêng tư số 2?",
                options_json={"A": "Có", "B": "Không"},
                question_type="single",
                correct_answers_json=["B"],
            )

            db.add_all([q1_1, q1_2, q1_3, q2_1, q2_2, q2_3, qp_1, qp_2])
            db.commit()

            self.ex1_id = ex1.id
            self.ex2_id = ex2.id
            self.ex_priv_id = ex_priv.id
            self.q1_1_id = q1_1.id
            self.q1_3_id = q1_3.id
        finally:
            db.close()

    def tearDown(self):
        _REPORT_IP_TIMESTAMPS.clear()
        self.engine.dispose()

    def test_report_create_rate_limit_approve_and_dismiss(self):
        db = self.SessionLocal()
        try:
            # 1. Guest reports wrong answer on q1_1
            rep1 = create_question_report(
                payload=QuestionReportCreateRequest(
                    exam_id=self.ex1_id,
                    question_id=self.q1_1_id,
                    suggested_answers=["A"],
                    reason="Theo giáo trình, Tuyên ngôn của Đảng Cộng sản (A) mới là đáp án đúng.",
                    reporter_name="Sinh viên K65",
                ),
                request=None,
                actor=None,
                db=db,
            )
            self.assertEqual(rep1.status, "pending")
            self.assertEqual(rep1.suggested_answers, ["A"])

            # 2. Duplicate report on same question q1_1 + another report on q1_3
            rep_dup = create_question_report(
                payload=QuestionReportCreateRequest(
                    exam_id=self.ex1_id,
                    question_id=self.q1_1_id,
                    suggested_answers=["A"],
                    reason="Xác nhận lại câu này đáp án A mới đúng.",
                ),
                request=None,
                actor=self.user2,
                db=db,
            )
            rep_dismiss = create_question_report(
                payload=QuestionReportCreateRequest(
                    exam_id=self.ex1_id,
                    question_id=self.q1_3_id,
                    suggested_answers=["A"],
                    reason="Thử báo lỗi để test nút bỏ qua.",
                ),
                request=None,
                actor=None,
                db=db,
            )

            # 3. Admin lists pending reports
            listed = admin_list_reports(report_status="pending", _admin=True, db=db)
            self.assertEqual(len(listed), 3)

            # 4. Admin 1-click approves rep1 -> updates Question.correct_answers_json in DB & resolves duplicate
            approved = admin_approve_report(
                report_id=rep1.id,
                payload=AdminReportApproveRequest(
                    correct_answers=["A"],
                    explanation="Đã hiệu đính: Tuyên ngôn của Đảng Cộng sản (2/1848).",
                ),
                _admin=True,
                db=db,
            )
            self.assertEqual(approved.status, "resolved")
            self.assertEqual(approved.current_correct_answers, ["A"])

            q_after = db.query(Question).filter(Question.id == self.q1_1_id).first()
            self.assertEqual(q_after.correct_answers_json, ["A"])
            self.assertEqual(q_after.explanation, "Đã hiệu đính: Tuyên ngôn của Đảng Cộng sản (2/1848).")

            dup_after = db.query(QuestionReport).filter(QuestionReport.id == rep_dup.id).first()
            self.assertEqual(dup_after.status, "resolved")

            # 5. Admin dismisses rep_dismiss -> does NOT modify q1_3
            dismissed = admin_dismiss_report(report_id=rep_dismiss.id, _admin=True, db=db)
            self.assertEqual(dismissed.status, "dismissed")
            q3_after = db.query(Question).filter(Question.id == self.q1_3_id).first()
            self.assertEqual(q3_after.correct_answers_json, ["B"])

            # 6. Rate limiter triggers HTTP 429 after 10 reports from same IP
            _REPORT_IP_TIMESTAMPS.clear()
            for idx in range(10):
                create_question_report(
                    payload=QuestionReportCreateRequest(
                        exam_id=self.ex1_id,
                        question_id=self.q1_3_id,
                        reason=f"Báo lỗi test lần {idx + 1}",
                    ),
                    request=None,
                    actor=None,
                    db=db,
                )
            with self.assertRaises(HTTPException) as ctx_429:
                create_question_report(
                    payload=QuestionReportCreateRequest(
                        exam_id=self.ex1_id,
                        question_id=self.q1_3_id,
                        reason="Báo lỗi thứ 11 phải bị chặn 429",
                    ),
                    request=None,
                    actor=None,
                    db=db,
                )
            self.assertEqual(ctx_429.exception.status_code, 429)
        finally:
            db.close()

    def test_mix_exams_deduplication_and_private_visibility_protection(self):
        db = self.SessionLocal()
        try:
            # 1. Guest/user2 CANNOT mix user1's private exam -> 403
            with self.assertRaises(HTTPException) as ctx_priv:
                mix_exams(
                    payload=MixExamRequest(
                        title="Trộn lén đề riêng tư",
                        visibility="unlisted",
                        sources=[
                            MixSourceItem(exam_id=self.ex1_id, count=1),
                            MixSourceItem(exam_id=self.ex_priv_id, count=1),
                        ],
                    ),
                    actor=self.user2,
                    db=db,
                )
            self.assertEqual(ctx_priv.exception.status_code, 403)

            # 2. Mix all 3 from ex1 + all 3 from ex2 with deduplicate=True -> 5 unique questions + 1 deduplicated
            mixed = mix_exams(
                payload=MixExamRequest(
                    title="Đề tổng hợp Chương 1 + 2",
                    subject="CNXHKH",
                    visibility="unlisted",
                    sources=[
                        MixSourceItem(exam_id=self.ex1_id, count=3),
                        MixSourceItem(exam_id=self.ex2_id, count=3),
                    ],
                    deduplicate=True,
                    save_as_exam=True,
                ),
                actor=self.user2,
                db=db,
            )
            self.assertTrue(mixed.saved)
            self.assertIsNotNone(mixed.exam_id)
            self.assertEqual(mixed.total_questions, 5)
            self.assertEqual(mixed.deduplicated_count, 1)
            self.assertEqual(mixed.visibility, "unlisted")

            saved_exam = db.query(Exam).filter(Exam.id == mixed.exam_id).first()
            self.assertIsNotNone(saved_exam)
            self.assertEqual(saved_exam.total_questions, 5)
            self.assertEqual(saved_exam.owner_id, self.user2.id)

            # 3. Mix exact count (2 + 1 = 3) with save_as_exam=False
            unsaved = mix_exams(
                payload=MixExamRequest(
                    title="Đề trộn nhanh không lưu",
                    visibility="public",
                    sources=[
                        MixSourceItem(exam_id=self.ex1_id, count=2),
                        MixSourceItem(exam_id=self.ex2_id, count=1),
                    ],
                    deduplicate=False,
                    save_as_exam=False,
                ),
                actor=None,
                db=db,
            )
            self.assertFalse(unsaved.saved)
            self.assertIsNone(unsaved.exam_id)
            self.assertEqual(unsaved.total_questions, 3)
        finally:
            db.close()

    def test_export_docx_and_pdf_vietnamese_and_visibility(self):
        db = self.SessionLocal()
        try:
            # 1. Export .docx WITH answers
            resp_docx = export_exam(
                exam_id=self.ex1_id,
                format="docx",
                include_answers=True,
                actor=None,
                db=db,
            )
            self.assertEqual(resp_docx.status_code, 200)
            self.assertEqual(
                resp_docx.media_type,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
            doc = Document(BytesIO(resp_docx.body))
            docx_text = "\n".join(p.text for p in doc.paragraphs)
            self.assertIn("Chủ nghĩa xã hội khoa học", docx_text)
            self.assertIn("BẢNG ĐÁP ÁN TỔNG HỢP", docx_text)
            self.assertIn("GIẢI THÍCH CHI TIẾT", docx_text)
            self.assertIn("Xuất bản tháng 2 năm 1848.", docx_text)
            self.assertEqual(len(doc.tables), 1)

            # 2. Export .pdf WITH answers — verify valid PDF & 100% intact Vietnamese diacritics
            resp_pdf = export_exam(
                exam_id=self.ex1_id,
                format="pdf",
                include_answers=True,
                actor=None,
                db=db,
            )
            self.assertEqual(resp_pdf.status_code, 200)
            self.assertEqual(resp_pdf.media_type, "application/pdf")
            self.assertTrue(resp_pdf.body.startswith(b"%PDF"))

            pdf_doc = fitz.open(stream=resp_pdf.body, filetype="pdf")
            try:
                self.assertGreaterEqual(len(pdf_doc), 2)
                pdf_text = "\n".join(page.get_text("text") for page in pdf_doc)
            finally:
                pdf_doc.close()

            self.assertIn("Chủ nghĩa xã hội khoa học", pdf_text)
            self.assertIn("Tuyên ngôn của Đảng Cộng sản", pdf_text)
            self.assertIn("BẢNG ĐÁP ÁN TỔNG HỢP", pdf_text)
            self.assertIn("GIẢI THÍCH CHI TIẾT", pdf_text)
            self.assertIn("Xuất bản tháng 2 năm 1848.", pdf_text)

            # 3. Export .pdf WITHOUT answers -> must NOT include answer key table
            resp_pdf_no_ans = export_exam(
                exam_id=self.ex1_id,
                format="pdf",
                include_answers=False,
                actor=None,
                db=db,
            )
            pdf_no_ans = fitz.open(stream=resp_pdf_no_ans.body, filetype="pdf")
            try:
                no_ans_text = "\n".join(page.get_text("text") for page in pdf_no_ans)
            finally:
                pdf_no_ans.close()
            self.assertNotIn("BẢNG ĐÁP ÁN TỔNG HỢP", no_ans_text)

            # 4. Private exam export: blocked (403) for guest, allowed (200) for owner & Admin
            with self.assertRaises(HTTPException) as ctx_exp:
                export_exam(
                    exam_id=self.ex_priv_id,
                    format="pdf",
                    include_answers=False,
                    actor=None,
                    db=db,
                )
            self.assertEqual(ctx_exp.exception.status_code, 403)

            owner_exp = export_exam(
                exam_id=self.ex_priv_id,
                format="docx",
                include_answers=True,
                actor=self.user1,
                db=db,
            )
            self.assertEqual(owner_exp.status_code, 200)

            admin_exp = export_exam(
                exam_id=self.ex_priv_id,
                format="pdf",
                include_answers=True,
                actor=ADMIN_ACTOR,
                db=db,
            )
            self.assertEqual(admin_exp.status_code, 200)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
