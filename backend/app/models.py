from datetime import datetime, timezone
from sqlalchemy import Column, DateTime, ForeignKey, Integer, JSON, Numeric, String, Text
from sqlalchemy.orm import relationship

from app.database import Base


def utc_now() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(timezone.utc)


class Exam(Base):
    """Represents an independent exam / question bank section."""

    __tablename__ = "exams"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    total_questions = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    questions = relationship(
        "Question",
        back_populates="exam",
        cascade="all, delete-orphan",
        order_by="Question.order_index",
    )
    attempts = relationship(
        "Attempt",
        back_populates="exam",
        cascade="all, delete-orphan",
    )


class Question(Base):
    """Represents a single or multiple-choice question belonging to an exam."""

    __tablename__ = "questions"

    id = Column(Integer, primary_key=True, index=True)
    exam_id = Column(Integer, ForeignKey("exams.id", ondelete="CASCADE"), nullable=False, index=True)
    order_index = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    options_json = Column(JSON, nullable=False)
    question_type = Column(String(20), nullable=False, default="single")
    correct_answers_json = Column(JSON, nullable=False)
    explanation = Column(Text, nullable=True)

    exam = relationship("Exam", back_populates="questions")


class Attempt(Base):
    """Represents a graded user submission for an exam."""

    __tablename__ = "attempts"

    id = Column(Integer, primary_key=True, index=True)
    exam_id = Column(Integer, ForeignKey("exams.id", ondelete="CASCADE"), nullable=False, index=True)
    user_answers_json = Column(JSON, nullable=False)
    score = Column(Numeric(4, 2), nullable=False)
    correct_count = Column(Integer, nullable=False)
    wrong_question_ids_json = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    exam = relationship("Exam", back_populates="attempts")
