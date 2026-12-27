import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.ai_explain import _AI_EXPLAIN_IP_TIMESTAMPS  # noqa: E402
from app.auth_utils import ADMIN_ACTOR, hash_password  # noqa: E402
from app.database import Base, ensure_schema_migrations  # noqa: E402
from app.models import Exam, Question, User  # noqa: E402
from app.routers.exams import explain_question_with_ai  # noqa: E402
from app.schemas import ExplainQuestionRequest  # noqa: E402


class AiExplainTestCase(unittest.TestCase):
    def setUp(self):
        _AI_EXPLAIN_IP_TIMESTAMPS.clear()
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
                email="alice@example.com",
                full_name="Alice",
                password_hash=hash_password("secret123"),
                is_verified=True,
            )
            db.add(u1)
            db.flush()

            pub_exam = Exam(
                title="Xác suất thống kê",
                subject="Toán học",
                owner_id=u1.id,
                visibility="public",
                total_questions=2,
            )
            priv_exam = Exam(
                title="Đề riêng tư",
                subject="Toán học",
                owner_id=u1.id,
                visibility="private",
                total_questions=1,
            )
            db.add_all([pub_exam, priv_exam])
            db.flush()

            q_no_exp = Question(
                exam_id=pub_exam.id,
                order_index=1,
                content="Kỳ vọng của biến ngẫu nhiên phân phối chuẩn tắc $Z \\sim N(0, 1)$ là bao nhiêu?",
                options_json={"A": "0", "B": "1", "C": "-1", "D": "0.5"},
                question_type="single",
                correct_answers_json=["A"],
                explanation=None,
            )
            q_rate = Question(
                exam_id=pub_exam.id,
                order_index=2,
                content="Phương sai của $Z \\sim N(0, 1)$ là bao nhiêu?",
                options_json={"A": "0", "B": "1"},
                question_type="single",
                correct_answers_json=["B"],
                explanation=None,
            )
            q_priv = Question(
                exam_id=priv_exam.id,
                order_index=1,
                content="Câu riêng tư?",
                options_json={"A": "Đúng", "B": "Sai"},
                question_type="single",
                correct_answers_json=["A"],
                explanation=None,
            )
            db.add_all([q_no_exp, q_rate, q_priv])
            db.commit()

            self.user1 = u1
            self.q_id = q_no_exp.id
            self.q_rate_id = q_rate.id
            self.q_priv_id = q_priv.id
        finally:
            db.close()

    def tearDown(self):
        _AI_EXPLAIN_IP_TIMESTAMPS.clear()
        self.engine.dispose()

    def test_first_call_invokes_ai_and_caches_in_db_second_call_uses_cache(self):
        db = self.SessionLocal()
        try:
            mock_text = (
                "Đáp án A đúng vì phân phối chuẩn tắc $N(0, 1)$ có kỳ vọng $\\mu = 0$ và phương sai $\\sigma^2 = 1$.\n"
                "Phương án B là giá trị của phương sai chứ không phải kỳ vọng.\n"
                "Các phương án C, D không đúng với định nghĩa chuẩn tắc."
            )
            with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key-for-test"}, clear=False):
                with patch("app.ai_explain.call_gemini_explain", return_value=mock_text) as mock_ai:
                    # 1st call -> invokes AI, persists to DB, cached=False
                    res1 = explain_question_with_ai(
                        question_id=self.q_id,
                        payload=ExplainQuestionRequest(force=False),
                        request=None,
                        actor=None,
                        db=db,
                    )
                    self.assertFalse(res1.cached)
                    self.assertEqual(res1.explanation, mock_text)
                    self.assertEqual(mock_ai.call_count, 1)

                    # Verify persisted in DB
                    saved_q = db.query(Question).filter(Question.id == self.q_id).first()
                    self.assertEqual(saved_q.explanation, mock_text)

                    # 2nd call -> returns cached=True WITHOUT calling AI again
                    res2 = explain_question_with_ai(
                        question_id=self.q_id,
                        payload=ExplainQuestionRequest(force=False),
                        request=None,
                        actor=None,
                        db=db,
                    )
                    self.assertTrue(res2.cached)
                    self.assertEqual(res2.explanation, mock_text)
                    self.assertEqual(mock_ai.call_count, 1)

                    # Non-admin force=True -> rejected 403
                    with self.assertRaises(HTTPException) as ctx_force:
                        explain_question_with_ai(
                            question_id=self.q_id,
                            payload=ExplainQuestionRequest(force=True),
                            request=None,
                            actor=self.user1,
                            db=db,
                        )
                    self.assertEqual(ctx_force.exception.status_code, 403)

                    # Admin force=True -> regenerates via AI and overwrites DB
                    mock_ai.return_value = "Lời giải mới tinh gọn hơn từ Admin force refresh."
                    res3 = explain_question_with_ai(
                        question_id=self.q_id,
                        payload=ExplainQuestionRequest(force=True),
                        request=None,
                        actor=ADMIN_ACTOR,
                        db=db,
                    )
                    self.assertFalse(res3.cached)
                    self.assertEqual(res3.explanation, "Lời giải mới tinh gọn hơn từ Admin force refresh.")
                    self.assertEqual(mock_ai.call_count, 2)
        finally:
            db.close()

    def test_missing_gemini_api_key_returns_503_cleanly(self):
        db = self.SessionLocal()
        try:
            with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
                with self.assertRaises(HTTPException) as ctx:
                    explain_question_with_ai(
                        question_id=self.q_id,
                        payload=ExplainQuestionRequest(force=False),
                        request=None,
                        actor=None,
                        db=db,
                    )
            self.assertEqual(ctx.exception.status_code, 503)
            self.assertIn("chưa được kích hoạt", str(ctx.exception.detail))
        finally:
            db.close()

    def test_private_exam_blocked_and_rate_limit_enforced(self):
        db = self.SessionLocal()
        try:
            # Guest cannot request AI explanation for another user's private exam -> 403
            with self.assertRaises(HTTPException) as ctx_priv:
                explain_question_with_ai(
                    question_id=self.q_priv_id,
                    payload=ExplainQuestionRequest(force=False),
                    request=None,
                    actor=None,
                    db=db,
                )
            self.assertEqual(ctx_priv.exception.status_code, 403)

            # Rate limit: 10 fresh calls/min per IP -> 11th returns 429
            _AI_EXPLAIN_IP_TIMESTAMPS.clear()
            with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False):
                with patch("app.ai_explain.call_gemini_explain", return_value="Giải thích test"):
                    for _ in range(10):
                        explain_question_with_ai(
                            question_id=self.q_rate_id,
                            payload=ExplainQuestionRequest(force=True),
                            request=None,
                            actor=ADMIN_ACTOR,
                            db=db,
                        )
                    with self.assertRaises(HTTPException) as ctx_429:
                        explain_question_with_ai(
                            question_id=self.q_rate_id,
                            payload=ExplainQuestionRequest(force=True),
                            request=None,
                            actor=ADMIN_ACTOR,
                            db=db,
                        )
            self.assertEqual(ctx_429.exception.status_code, 429)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
