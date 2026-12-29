from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from app.database import Base


def utc_now() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime) -> datetime:
    """Normalize naive SQLite datetimes to UTC for safe comparison with aware datetimes."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class User(Base):
    """Registered user account verified via email OTP or Google Sign-In."""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, index=True, nullable=False)
    full_name = Column(String(255), nullable=False)
    password_hash = Column(String(255), nullable=False)
    google_id = Column(String(255), nullable=True, index=True)
    avatar_url = Column(Text, nullable=True)
    is_verified = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    attempts = relationship("Attempt", back_populates="user")
    exams = relationship("Exam", back_populates="owner")
    collections = relationship("Collection", back_populates="owner")


class EmailOTP(Base):
    """6-digit one-time verification code sent to a user's email."""

    __tablename__ = "email_otps"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), index=True, nullable=False)
    otp_code = Column(String(6), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    is_used = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)


class Exam(Base):
    """Represents an independent exam / question bank section."""

    __tablename__ = "exams"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    subject = Column(String(255), nullable=True, index=True)
    tags = Column(String(500), nullable=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    visibility = Column(String(20), nullable=False, default="public", index=True)
    total_questions = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    owner = relationship("User", back_populates="exams")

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
    reports = relationship(
        "QuestionReport",
        back_populates="exam",
        cascade="all, delete-orphan",
    )
    collection_items = relationship(
        "CollectionItem",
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
    image_data = Column(Text, nullable=True)

    exam = relationship("Exam", back_populates="questions")
    reports = relationship(
        "QuestionReport",
        back_populates="question",
        cascade="all, delete-orphan",
    )


class QuestionReport(Base):
    """Crowdsourced QA report submitted by users/guests for an exam question."""

    __tablename__ = "question_reports"

    id = Column(Integer, primary_key=True, index=True)
    exam_id = Column(Integer, ForeignKey("exams.id", ondelete="CASCADE"), nullable=False, index=True)
    question_id = Column(Integer, ForeignKey("questions.id", ondelete="CASCADE"), nullable=False, index=True)
    reporter_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    reporter_name = Column(String(255), nullable=True)
    suggested_answers_json = Column(JSON, nullable=True)
    reason = Column(Text, nullable=False)
    status = Column(String(20), nullable=False, default="pending", index=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    exam = relationship("Exam", back_populates="reports")
    question = relationship("Question", back_populates="reports")
    reporter_user = relationship("User")


class Attempt(Base):
    """Represents a graded user submission for an exam (guest or authenticated)."""

    __tablename__ = "attempts"

    id = Column(Integer, primary_key=True, index=True)
    exam_id = Column(Integer, ForeignKey("exams.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    user_answers_json = Column(JSON, nullable=False)
    score = Column(Numeric(4, 2), nullable=False)
    correct_count = Column(Integer, nullable=False)
    wrong_question_ids_json = Column(JSON, nullable=False)
    duration_seconds = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    exam = relationship("Exam", back_populates="attempts")
    user = relationship("User", back_populates="attempts")


class Collection(Base):
    """Represents a Subject Study Set / Collection bundling multiple exams under 1 shareable link."""

    __tablename__ = "collections"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    subject = Column(String(255), nullable=True, index=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    visibility = Column(String(20), nullable=False, default="public", index=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    owner = relationship("User", back_populates="collections")
    items = relationship(
        "CollectionItem",
        back_populates="collection",
        cascade="all, delete-orphan",
        order_by="CollectionItem.order_index",
    )


class CollectionItem(Base):
    """Ordered link between a Collection and an Exam."""

    __tablename__ = "collection_items"
    __table_args__ = (UniqueConstraint("collection_id", "exam_id", name="uq_collection_exam"),)

    id = Column(Integer, primary_key=True, index=True)
    collection_id = Column(
        Integer, ForeignKey("collections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    exam_id = Column(Integer, ForeignKey("exams.id", ondelete="CASCADE"), nullable=False, index=True)
    order_index = Column(Integer, nullable=False, default=0)

    collection = relationship("Collection", back_populates="items")
    exam = relationship("Exam", back_populates="collection_items")
