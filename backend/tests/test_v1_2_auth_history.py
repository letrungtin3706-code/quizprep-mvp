from datetime import timedelta
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.auth_utils import decode_access_token, hash_password, send_otp_email, verify_password
from app.database import Base, ensure_schema_migrations
from app.models import Attempt, EmailOTP, Exam, Question, User, utc_now
from app.routers.auth import get_auth_config, get_me, google_login, login, register, resend_otp, verify_otp
from app.routers.exams import submit_exam
from app.routers.history import get_my_history, get_my_history_detail
from app.schemas import (
    ExamSubmitRequest,
    GoogleLoginRequest,
    LoginRequest,
    RegisterRequest,
    ResendOTPRequest,
    VerifyOTPRequest,
)


class TestV12AuthHistoryAndMigration(unittest.TestCase):
    def setUp(self):
        os.environ.pop("SMTP_EMAIL", None)
        os.environ.pop("SMTP_PASSWORD", None)
        os.environ["JWT_SECRET"] = "test-jwt-secret-v1-2"

        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test_v1_2.db"
        self.engine = create_engine(
            f"sqlite:///{self.db_path.as_posix()}",
            connect_args={"check_same_thread": False},
        )
        self.Session = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)

    def tearDown(self):
        self.engine.dispose()
        self.tmp_dir.cleanup()

    def test_safe_migration_on_v1_1_attempts_table(self):
        # Simulate an older v1.1 SQLite DB without user_id & duration_seconds in attempts
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE exams ("
                    "id INTEGER PRIMARY KEY, title VARCHAR(255) NOT NULL, "
                    "description TEXT, total_questions INTEGER NOT NULL, created_at DATETIME NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE attempts ("
                    "id INTEGER PRIMARY KEY, exam_id INTEGER NOT NULL, "
                    "user_answers_json TEXT NOT NULL, score NUMERIC(4,2) NOT NULL, "
                    "correct_count INTEGER NOT NULL, wrong_question_ids_json TEXT NOT NULL, "
                    "created_at DATETIME NOT NULL)"
                )
            )

        Base.metadata.create_all(bind=self.engine)
        ensure_schema_migrations(self.engine)
        # Calling twice must be idempotent
        ensure_schema_migrations(self.engine)

        cols = {c["name"] for c in inspect(self.engine).get_columns("attempts")}
        self.assertIn("user_id", cols)
        self.assertIn("duration_seconds", cols)

    def test_safe_migration_on_existing_users_table(self):
        # Simulate v1.2 phase-1 users table without google_id & avatar_url
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE users ("
                    "id INTEGER PRIMARY KEY, email VARCHAR(255) NOT NULL UNIQUE, "
                    "full_name VARCHAR(255) NOT NULL, password_hash VARCHAR(255) NOT NULL, "
                    "is_verified BOOLEAN NOT NULL DEFAULT 0, created_at DATETIME NOT NULL)"
                )
            )
        ensure_schema_migrations(self.engine)
        ensure_schema_migrations(self.engine)

        user_cols = {c["name"] for c in inspect(self.engine).get_columns("users")}
        self.assertIn("google_id", user_cols)
        self.assertIn("avatar_url", user_cols)

    def test_google_signin_config_linking_and_mime_otp_email(self):
        Base.metadata.create_all(bind=self.engine)
        ensure_schema_migrations(self.engine)
        db = self.Session()
        try:
            os.environ["GOOGLE_CLIENT_ID"] = "test-google-client-id.apps.googleusercontent.com"
            cfg = get_auth_config()
            self.assertEqual(cfg.google_client_id, "test-google-client-id.apps.googleusercontent.com")

            # 1. First-time Google user creation
            fake_payload_new = {
                "email": "googleuser@gmail.com",
                "sub": "google-sub-12345",
                "name": "Google Student",
                "picture": "https://lh3.googleusercontent.com/a/avatar1",
                "email_verified": True,
            }
            with patch("app.auth_utils.google_id_token.verify_oauth2_token", return_value=fake_payload_new):
                res1 = google_login(GoogleLoginRequest(credential="fake-google-id-token-12345"), db=db)

            self.assertTrue(res1.user.is_verified)
            self.assertEqual(res1.user.google_id, "google-sub-12345")
            self.assertEqual(res1.user.avatar_url, "https://lh3.googleusercontent.com/a/avatar1")
            self.assertEqual(decode_access_token(res1.access_token)["email"], "googleuser@gmail.com")

            # 2. Existing unverified email user links Google account & gets verified
            unverified = User(
                email="existing@gmail.com",
                full_name="Existing User",
                password_hash=hash_password("pw123456"),
                is_verified=False,
            )
            db.add(unverified)
            db.commit()

            fake_payload_existing = {
                "email": "existing@gmail.com",
                "sub": "google-sub-99999",
                "name": "Existing User",
                "picture": "https://lh3.googleusercontent.com/a/avatar2",
                "email_verified": True,
            }
            with patch("app.auth_utils.google_id_token.verify_oauth2_token", return_value=fake_payload_existing):
                res2 = google_login(GoogleLoginRequest(credential="fake-google-id-token-99999"), db=db)

            self.assertEqual(res2.user.id, unverified.id)
            self.assertTrue(res2.user.is_verified)
            self.assertEqual(res2.user.google_id, "google-sub-99999")

            # 3. Invalid Google token raises 401
            with patch("app.auth_utils.google_id_token.verify_oauth2_token", side_effect=ValueError("bad token")):
                with self.assertRaises(HTTPException) as ctx_bad:
                    google_login(GoogleLoginRequest(credential="invalid-google-id-token"), db=db)
                self.assertEqual(ctx_bad.exception.status_code, 401)

            # 4. Multipart alternative OTP email formatting
            os.environ["SMTP_EMAIL"] = "quizprep.noreply@gmail.com"
            os.environ["SMTP_PASSWORD"] = "abcd efgh ijkl mnop"
            mock_smtp_instance = MagicMock()
            mock_smtp_cm = MagicMock()
            mock_smtp_cm.__enter__.return_value = mock_smtp_instance
            with patch("app.auth_utils.smtplib.SMTP", return_value=mock_smtp_cm):
                send_otp_email("student@gmail.com", "654321", "Sinh Viên")

            mock_smtp_instance.starttls.assert_called_once()
            mock_smtp_instance.login.assert_called_once_with("quizprep.noreply@gmail.com", "abcdefghijklmnop")
            sent_msg = mock_smtp_instance.send_message.call_args[0][0]
            self.assertEqual(sent_msg["From"], "QuizPrep <quizprep.noreply@gmail.com>")
            self.assertEqual(sent_msg["Reply-To"], "quizprep.noreply@gmail.com")
            self.assertEqual(sent_msg.get_content_subtype(), "alternative")
            sub_types = [p.get_content_type() for p in sent_msg.get_payload()]
            self.assertEqual(sub_types, ["text/plain", "text/html"])
        finally:
            os.environ.pop("GOOGLE_CLIENT_ID", None)
            os.environ.pop("SMTP_EMAIL", None)
            os.environ.pop("SMTP_PASSWORD", None)
            db.close()

    def test_auth_otp_lifecycle_guest_submit_and_history(self):
        Base.metadata.create_all(bind=self.engine)
        ensure_schema_migrations(self.engine)
        db = self.Session()
        try:
            # Seed 1 exam + 2 questions
            exam = Exam(title="Đề test v1.2", description="Mô tả", total_questions=2)
            db.add(exam)
            db.flush()
            q1 = Question(
                exam_id=exam.id,
                order_index=1,
                content="Câu 1?",
                options_json={"A": "Đúng", "B": "Sai"},
                question_type="single",
                correct_answers_json=["A"],
                explanation="Giải thích câu 1",
            )
            q2 = Question(
                exam_id=exam.id,
                order_index=2,
                content="Câu 2?",
                options_json={"A": "1", "B": "2"},
                question_type="single",
                correct_answers_json=["B"],
            )
            db.add_all([q1, q2])
            db.commit()
            db.refresh(q1)
            db.refresh(q2)

            # 1. Guest submit works without login
            guest_res = submit_exam(
                exam.id,
                ExamSubmitRequest(user_answers_json={str(q1.id): ["A"]}, duration_seconds=45),
                current_user=None,
                db=db,
            )
            self.assertEqual(guest_res.correct_count, 1)
            self.assertEqual(guest_res.duration_seconds, 45)
            guest_attempt = db.query(Attempt).filter(Attempt.id == guest_res.id).first()
            self.assertIsNone(guest_attempt.user_id)

            # 2. Register + login blocked while unverified
            reg_res = register(
                RegisterRequest(email="sv@example.com", full_name="Sinh Viên A", password="secret123"),
                db=db,
            )
            self.assertEqual(reg_res.email, "sv@example.com")

            with self.assertRaises(HTTPException) as ctx_unverified:
                login(LoginRequest(email="sv@example.com", password="secret123"), db=db)
            self.assertEqual(ctx_unverified.exception.status_code, 403)

            # 3. Re-register unverified updates name & generates new OTP
            register(
                RegisterRequest(email="sv@example.com", full_name="Sinh Viên Mới", password="secret123"),
                db=db,
            )
            latest_otp = (
                db.query(EmailOTP)
                .filter(EmailOTP.email == "sv@example.com", EmailOTP.is_used.is_(False))
                .order_by(EmailOTP.id.desc())
                .first()
            )
            self.assertIsNotNone(latest_otp)
            self.assertEqual(len(latest_otp.otp_code), 6)

            # 4. Wrong OTP rejected
            with self.assertRaises(HTTPException) as ctx_bad_otp:
                verify_otp(VerifyOTPRequest(email="sv@example.com", otp_code="000000" if latest_otp.otp_code != "000000" else "999999"), db=db)
            self.assertEqual(ctx_bad_otp.exception.status_code, 400)

            # 5. Resend OTP & verify valid OTP -> JWT
            resend_otp(ResendOTPRequest(email="sv@example.com"), db=db)
            fresh_otp = (
                db.query(EmailOTP)
                .filter(EmailOTP.email == "sv@example.com", EmailOTP.is_used.is_(False))
                .order_by(EmailOTP.id.desc())
                .first()
            )
            auth_res = verify_otp(
                VerifyOTPRequest(email="sv@example.com", otp_code=fresh_otp.otp_code),
                db=db,
            )
            self.assertTrue(auth_res.user.is_verified)
            self.assertEqual(auth_res.user.full_name, "Sinh Viên Mới")
            decoded = decode_access_token(auth_res.access_token)
            self.assertEqual(decoded["email"], "sv@example.com")

            # 6. Duplicate verified register rejected
            with self.assertRaises(HTTPException) as ctx_dup:
                register(
                    RegisterRequest(email="sv@example.com", full_name="Other", password="secret123"),
                    db=db,
                )
            self.assertEqual(ctx_dup.exception.status_code, 400)

            # 7. Login succeeds & get_me returns user
            login_res = login(LoginRequest(email="sv@example.com", password="secret123"), db=db)
            self.assertEqual(login_res.user.id, auth_res.user.id)
            user_obj = db.query(User).filter(User.id == auth_res.user.id).first()
            self.assertEqual(get_me(current_user=user_obj).email, "sv@example.com")

            # 8. Authenticated submit -> appears in /api/me/history & /api/me/history/{attempt_id}
            user_res = submit_exam(
                exam.id,
                ExamSubmitRequest(
                    user_answers_json={str(q1.id): ["A"], str(q2.id): ["B"]},
                    duration_seconds=92,
                ),
                current_user=user_obj,
                db=db,
            )
            self.assertEqual(user_res.score, 10.0)

            history = get_my_history(current_user=user_obj, db=db)
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0].attempt_id, user_res.id)
            self.assertEqual(history[0].duration_seconds, 92)
            self.assertEqual(history[0].correct_count, 2)

            detail = get_my_history_detail(user_res.id, current_user=user_obj, db=db)
            self.assertEqual(len(detail.details), 2)
            self.assertEqual(detail.details[0].explanation, "Giải thích câu 1")

            # 9. Ownership check: another user cannot view user_res.id
            other = User(
                email="other@example.com",
                full_name="Other",
                password_hash=hash_password("pass123"),
                is_verified=True,
            )
            db.add(other)
            db.commit()
            db.refresh(other)

            with self.assertRaises(HTTPException) as ctx_forbidden:
                get_my_history_detail(user_res.id, current_user=other, db=db)
            self.assertEqual(ctx_forbidden.exception.status_code, 403)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
