from datetime import datetime, timezone
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.auth_utils import require_admin_or_user
from app.database import Base
from app.models import Attempt, EmailOTP, Exam, Question, User, utc_now
from app.parser import parse_text
from app.routers.analytics import (
    AnalyticsPingRequest,
    VN_TZ,
    _require_admin_header,
    admin_delete_user,
    admin_list_exams,
    admin_list_recent_attempts,
    admin_list_users,
    analytics_ping,
    clear_online_sessions,
    count_online_sessions,
    get_admin_stats,
    record_session_ping,
)
from app.routers.exams import delete_exam, delete_question, update_exam, update_question
from app.schemas import ExamUpdateRequest, QuestionUpdateRequest
from app.seed import save_parsed_exams


class TestAdminAnalyticsAndStats(unittest.TestCase):
    def setUp(self):
        clear_online_sessions()
        self.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=self.engine)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)

    def tearDown(self):
        clear_online_sessions()
        self.engine.dispose()

    def test_realtime_ping_and_60_second_expiry_pruning(self):
        res = analytics_ping(AnalyticsPingRequest(session_id="sid-live-1"))
        self.assertTrue(res.ok)
        self.assertEqual(count_online_sessions(), 1)

        clear_online_sessions()
        base_ts = 1_700_000_000.0
        self.assertEqual(record_session_ping("user-a", now_ts=base_ts), 1)
        self.assertEqual(record_session_ping("user-b", now_ts=base_ts + 25.0), 2)
        self.assertEqual(record_session_ping("user-a", now_ts=base_ts + 40.0), 2)

        self.assertEqual(count_online_sessions(now_ts=base_ts + 90.0), 1)
        self.assertEqual(count_online_sessions(now_ts=base_ts + 105.0), 0)

    def test_admin_stats_auth_protection_and_vietnam_timezone_counts(self):
        db = self.SessionLocal()
        try:
            u1 = User(email="a@example.com", full_name="User A", password_hash="h", is_verified=True)
            u2 = User(email="b@example.com", full_name="User B", password_hash="h", is_verified=False)
            e1 = Exam(title="Exam 1", total_questions=10)
            e2 = Exam(title="Exam 2", total_questions=20)
            db.add_all([u1, u2, e1, e2])
            db.flush()

            ref_vn = datetime(2026, 12, 25, 10, 0, 0, tzinfo=VN_TZ)
            ref_utc = ref_vn.astimezone(timezone.utc)

            yesterday_vn_utc = datetime(2026, 12, 24, 23, 50, 0, tzinfo=VN_TZ).astimezone(timezone.utc)
            today_early_vn_utc = datetime(2026, 12, 25, 0, 15, 0, tzinfo=VN_TZ).astimezone(timezone.utc)
            today_morning_vn_utc = datetime(2026, 12, 25, 9, 30, 0, tzinfo=VN_TZ).astimezone(timezone.utc)

            db.add_all([
                Attempt(
                    exam_id=e1.id,
                    user_answers_json={},
                    score=7.5,
                    correct_count=3,
                    wrong_question_ids_json=[],
                    created_at=yesterday_vn_utc,
                ),
                Attempt(
                    exam_id=e1.id,
                    user_answers_json={},
                    score=9.0,
                    correct_count=9,
                    wrong_question_ids_json=[],
                    created_at=today_early_vn_utc,
                ),
                Attempt(
                    exam_id=e2.id,
                    user_answers_json={},
                    score=10.0,
                    correct_count=20,
                    wrong_question_ids_json=[],
                    created_at=today_morning_vn_utc,
                ),
            ])
            db.commit()

            analytics_ping(AnalyticsPingRequest(session_id="visitor-1"))
            analytics_ping(AnalyticsPingRequest(session_id="visitor-2"))

            with self.assertRaises(HTTPException) as ctx_missing:
                get_admin_stats(x_admin_key=None, x_admin_secret=None, key=None, admin_key=None, db=db)
            self.assertEqual(ctx_missing.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_wrong:
                get_admin_stats(x_admin_key="wrong-secret", x_admin_secret=None, key=None, admin_key=None, db=db)
            self.assertEqual(ctx_wrong.exception.status_code, 403)

            with patch.dict(os.environ, {"ADMIN_SECRET": "", "ADMIN_KEY": ""}, clear=False):
                stats = get_admin_stats(
                    x_admin_key="tindeptrai",
                    x_admin_secret=None,
                    key=None,
                    admin_key=None,
                    db=db,
                    _now_utc=ref_utc,
                )
            self.assertEqual(stats.online_users, 2)
            self.assertEqual(stats.total_exams, 2)
            self.assertEqual(stats.total_attempts_all_time, 3)
            self.assertEqual(stats.total_attempts_today, 2)
            self.assertEqual(stats.total_users, 2)

            with patch.dict(os.environ, {"ADMIN_SECRET": "super-secret-2027"}, clear=False):
                with self.assertRaises(HTTPException) as ctx_old:
                    get_admin_stats(x_admin_key="quizprep-admin", x_admin_secret=None, key=None, admin_key=None, db=db)
                self.assertEqual(ctx_old.exception.status_code, 403)

                stats_custom = get_admin_stats(
                    x_admin_key="super-secret-2027",
                    x_admin_secret=None,
                    key=None,
                    admin_key=None,
                    db=db,
                    _now_utc=ref_utc,
                )
                self.assertEqual(stats_custom.total_attempts_today, 2)
        finally:
            db.close()

    def test_exam_ownership_403_for_other_users_and_full_admin_workspace_crud(self):
        db = self.SessionLocal()
        try:
            owner = User(email="owner@example.com", full_name="Owner SV", password_hash="h", is_verified=True)
            intruder = User(
                email="intruder@example.com",
                full_name="Intruder SV",
                password_hash="h",
                google_id="g-123",
                is_verified=True,
            )
            db.add_all([owner, intruder])
            db.commit()
            db.refresh(owner)
            db.refresh(intruder)

            raw = "Câu 1. Thủ đô Việt Nam?\n*A. Hà Nội\nB. Huế\n"
            owner_exam = save_parsed_exams(
                db,
                parse_text(raw, default_title="Đề của Owner"),
                subject="Địa lý",
                owner_id=owner.id,
            )[0]
            guest_exam = save_parsed_exams(
                db,
                parse_text(raw, default_title="Đề của Khách"),
                subject="Chung",
                owner_id=None,
            )[0]
            owner_q1 = db.query(Question).filter(Question.exam_id == owner_exam.id).first()

            # Add 1 user attempt + 1 guest attempt + 1 OTP row for owner
            db.add_all([
                Attempt(
                    exam_id=owner_exam.id,
                    user_id=owner.id,
                    user_answers_json={str(owner_q1.id): ["A"]},
                    score=10.0,
                    correct_count=1,
                    wrong_question_ids_json=[],
                    duration_seconds=18,
                ),
                Attempt(
                    exam_id=guest_exam.id,
                    user_id=None,
                    user_answers_json={},
                    score=0.0,
                    correct_count=0,
                    wrong_question_ids_json=[1],
                    duration_seconds=5,
                ),
                EmailOTP(
                    email=owner.email,
                    otp_code="123456",
                    expires_at=utc_now(),
                    is_used=True,
                ),
            ])
            db.commit()

            # 1) Intruder user gets 403 when editing/deleting Owner's exam, Owner's question, OR Guest/legacy exam
            with self.assertRaises(HTTPException) as ctx_edit_other:
                update_exam(
                    owner_exam.id,
                    ExamUpdateRequest(title="Hack"),
                    _current_user=intruder,
                    db=db,
                )
            self.assertEqual(ctx_edit_other.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_del_other:
                delete_exam(owner_exam.id, _current_user=intruder, db=db)
            self.assertEqual(ctx_del_other.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_edit_q_other:
                update_question(
                    owner_q1.id,
                    QuestionUpdateRequest(
                        content="Hack?",
                        options_json={"A": "1", "B": "2"},
                        correct_answers_json=["B"],
                    ),
                    _current_user=intruder,
                    db=db,
                )
            self.assertEqual(ctx_edit_q_other.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_del_q_other:
                delete_question(owner_q1.id, _current_user=intruder, db=db)
            self.assertEqual(ctx_del_q_other.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_guest_exam:
                delete_exam(guest_exam.id, _current_user=owner, db=db)
            self.assertEqual(ctx_guest_exam.exception.status_code, 403)

            # 2) Owner CAN edit their own exam
            own_updated = update_exam(
                owner_exam.id,
                ExamUpdateRequest(title="Đề của Owner (Đã sửa)"),
                _current_user=owner,
                db=db,
            )
            self.assertEqual(own_updated.title, "Đề của Owner (Đã sửa)")

            # 3) Admin endpoints reject invalid/missing X-Admin-Key with 403
            with self.assertRaises(HTTPException) as ctx_bad_hdr:
                _require_admin_header(x_admin_key="invalid-key")
            self.assertEqual(ctx_bad_hdr.exception.status_code, 403)

            # 4) Admin with valid X-Admin-Key has full visibility & CRUD across all exams, users, attempts
            with patch.dict(os.environ, {"ADMIN_SECRET": "tindeptrai"}, clear=False):
                _require_admin_header(x_admin_key="tindeptrai")
                admin_actor = require_admin_or_user(
                    x_admin_key="tindeptrai",
                    credentials=None,
                    db=db,
                )

                exams_admin = admin_list_exams(_admin=None, db=db)
                self.assertEqual(len(exams_admin), 2)
                owner_exam_row = next(e for e in exams_admin if e.id == owner_exam.id)
                self.assertEqual(owner_exam_row.owner_email, "owner@example.com")
                self.assertEqual(owner_exam_row.attempt_count, 1)

                users_admin = admin_list_users(_admin=None, db=db)
                self.assertEqual(len(users_admin), 2)
                intruder_row = next(u for u in users_admin if u.id == intruder.id)
                self.assertEqual(intruder_row.auth_method, "Google")

                attempts_admin = admin_list_recent_attempts(limit=20, _admin=None, db=db)
                self.assertEqual(len(attempts_admin), 2)
                self.assertTrue(any(a.is_guest for a in attempts_admin))

                # Admin can edit & delete ANY exam (including Owner's exam and Guest exam)
                admin_edited = update_exam(
                    owner_exam.id,
                    ExamUpdateRequest(title="Admin hiệu đính đề Owner"),
                    _current_user=admin_actor,
                    db=db,
                )
                self.assertEqual(admin_edited.title, "Admin hiệu đính đề Owner")

                delete_exam(guest_exam.id, _current_user=admin_actor, db=db)
                self.assertIsNone(db.query(Exam).filter(Exam.id == guest_exam.id).first())

                # 5) Admin safely deletes user who owns exams & attempts without SQL FK errors
                del_msg = admin_delete_user(owner.id, _admin=None, db=db)
                self.assertIn("owner@example.com", del_msg.message)
                self.assertIsNone(db.query(User).filter(User.id == owner.id).first())

                db.refresh(owner_exam)
                self.assertIsNone(owner_exam.owner_id)
                remaining_attempt = db.query(Attempt).filter(Attempt.exam_id == owner_exam.id).first()
                self.assertIsNotNone(remaining_attempt)
                self.assertIsNone(remaining_attempt.user_id)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
