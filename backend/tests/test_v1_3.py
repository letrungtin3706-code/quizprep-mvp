from datetime import timedelta
import os
from pathlib import Path
import tempfile
import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.auth_utils import hash_password
from app.database import Base, ensure_schema_migrations
from app.models import EmailOTP, Exam, Question, User, utc_now
from app.routers.auth import forgot_password, login, reset_password
from app.routers.exams import (
    delete_exam,
    delete_question,
    list_exams,
    update_exam,
    update_question,
)
from app.schemas import (
    ExamUpdateRequest,
    ForgotPasswordRequest,
    LoginRequest,
    QuestionUpdateRequest,
    ResetPasswordRequest,
)
from app.seed import save_parsed_exams
from app.parser import parse_text


class TestV13Features(unittest.TestCase):
    def setUp(self):
        os.environ.pop("SMTP_EMAIL", None)
        os.environ.pop("SMTP_PASSWORD", None)
        os.environ["JWT_SECRET"] = "test-jwt-secret-v1-3-long-enough-key"

        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test_v1_3.db"
        self.engine = create_engine(
            f"sqlite:///{self.db_path.as_posix()}",
            connect_args={"check_same_thread": False},
        )
        self.Session = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)

    def tearDown(self):
        self.engine.dispose()
        self.tmp_dir.cleanup()

    def test_safe_migration_on_older_exams_table(self):
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE exams ("
                    "id INTEGER PRIMARY KEY, title VARCHAR(255) NOT NULL, "
                    "description TEXT, total_questions INTEGER NOT NULL, created_at DATETIME NOT NULL)"
                )
            )
        ensure_schema_migrations(self.engine)
        ensure_schema_migrations(self.engine)

        cols = {c["name"] for c in inspect(self.engine).get_columns("exams")}
        self.assertIn("subject", cols)
        self.assertIn("tags", cols)
        self.assertIn("owner_id", cols)

    def test_forgot_and_reset_password_flow(self):
        Base.metadata.create_all(bind=self.engine)
        ensure_schema_migrations(self.engine)
        db = self.Session()
        try:
            user = User(
                email="resetme@example.com",
                full_name="Reset User",
                password_hash=hash_password("oldpass123"),
                is_verified=True,
            )
            db.add(user)
            db.commit()

            # Unknown email -> 404
            with self.assertRaises(HTTPException) as ctx_404:
                forgot_password(ForgotPasswordRequest(email="missing@example.com"), db=db)
            self.assertEqual(ctx_404.exception.status_code, 404)

            # Valid email -> generates 6-digit OTP
            res = forgot_password(ForgotPasswordRequest(email="resetme@example.com"), db=db)
            self.assertEqual(res.email, "resetme@example.com")

            otp_row = (
                db.query(EmailOTP)
                .filter(EmailOTP.email == "resetme@example.com", EmailOTP.is_used.is_(False))
                .order_by(EmailOTP.id.desc())
                .first()
            )
            self.assertIsNotNone(otp_row)

            # Wrong OTP -> 400
            bad_code = "000000" if otp_row.otp_code != "000000" else "999999"
            with self.assertRaises(HTTPException) as ctx_bad:
                reset_password(
                    ResetPasswordRequest(
                        email="resetme@example.com",
                        otp_code=bad_code,
                        new_password="newpass456",
                    ),
                    db=db,
                )
            self.assertEqual(ctx_bad.exception.status_code, 400)

            # Valid OTP -> resets password
            msg = reset_password(
                ResetPasswordRequest(
                    email="resetme@example.com",
                    otp_code=otp_row.otp_code,
                    new_password="newpass456",
                ),
                db=db,
            )
            self.assertIn("thành công", msg.message)

            # Old password fails, new password succeeds
            with self.assertRaises(HTTPException):
                login(LoginRequest(email="resetme@example.com", password="oldpass123"), db=db)
            login_res = login(LoginRequest(email="resetme@example.com", password="newpass456"), db=db)
            self.assertEqual(login_res.user.email, "resetme@example.com")
        finally:
            db.close()

    def test_exam_filtering_and_exam_question_crud(self):
        Base.metadata.create_all(bind=self.engine)
        ensure_schema_migrations(self.engine)
        db = self.Session()
        try:
            user = User(
                email="editor@example.com",
                full_name="Editor",
                password_hash=hash_password("editor123"),
                is_verified=True,
            )
            db.add(user)
            db.commit()
            db.refresh(user)

            raw1 = "Câu 1. Q1?\n*A. True\nB. False\nCâu 2. Q2?\nA. 1\n*B. 2\n"
            raw2 = "Câu 1. SQL?\n*A. SELECT\nB. DROP\n"
            e1 = save_parsed_exams(
                db,
                parse_text(raw1, default_title="Đề PHP"),
                subject="Lập trình Web",
                tags="PHP, Cơ bản",
                owner_id=user.id,
            )[0]
            e2 = save_parsed_exams(
                db,
                parse_text(raw2, default_title="Đề MySQL"),
                subject="Cơ sở dữ liệu",
                tags="SQL, MySQL",
                owner_id=user.id,
            )[0]

            self.assertEqual(len(list_exams(q="PHP", subject=None, tag=None, db=db)), 1)
            self.assertEqual(len(list_exams(q=None, subject="Cơ sở dữ liệu", tag=None, db=db)), 1)
            self.assertEqual(len(list_exams(q=None, subject=None, tag="MySQL", db=db)), 1)

            # Update exam metadata
            updated_exam = update_exam(
                e1.id,
                ExamUpdateRequest(title="Đề PHP Nâng cao", subject="Web", tags="PHP, OOP"),
                _current_user=user,
                db=db,
            )
            self.assertEqual(updated_exam.title, "Đề PHP Nâng cao")
            self.assertEqual(updated_exam.subject, "Web")
            self.assertEqual(updated_exam.tags, "PHP, OOP")

            # Update question (single -> multiple)
            q1 = db.query(Question).filter(Question.exam_id == e1.id, Question.order_index == 1).first()
            updated_q = update_question(
                q1.id,
                QuestionUpdateRequest(
                    content="Câu 1 đã sửa?",
                    options_json={"A": "Đúng 1", "B": "Đúng 2", "C": "Sai"},
                    correct_answers_json=["A", "B"],
                    explanation="Giải thích mới",
                ),
                _current_user=user,
                db=db,
            )
            self.assertEqual(updated_q.question_type, "multiple")
            self.assertEqual(updated_q.correct_answers, ["A", "B"])
            self.assertEqual(updated_q.explanation, "Giải thích mới")

            # Delete 1 question -> total_questions decrements 2 -> 1
            del_q_res = delete_question(q1.id, _current_user=user, db=db)
            self.assertEqual(del_q_res["total_questions"], 1)
            db.refresh(e1)
            self.assertEqual(e1.total_questions, 1)

            # Delete exam -> cascades cleanly
            delete_exam(e2.id, _current_user=user, db=db)
            self.assertIsNone(db.query(Exam).filter(Exam.id == e2.id).first())
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
