import logging
from pathlib import Path
from sqlalchemy.orm import Session

from app.models import Exam, Question
from app.parser import ParsedExam, parse_docx_bytes

logger = logging.getLogger(__name__)

SAMPLE_DOCX_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "On_Tap_Trac_Nghiem_Lap_Trinh_Web.docx"
)


def save_parsed_exams(
    db: Session,
    parsed_exams: list[ParsedExam],
    subject: str | None = None,
    tags: str | None = None,
    owner_id: int | None = None,
    visibility: str = "public",
) -> list[Exam]:
    """Persist parsed exams and their questions in the database."""
    created_exams: list[Exam] = []
    for parsed in parsed_exams:
        if not parsed.questions:
            continue
        exam = Exam(
            title=parsed.title[:255],
            description=parsed.description,
            subject=subject,
            tags=tags,
            owner_id=owner_id,
            visibility=visibility or "public",
            total_questions=len(parsed.questions),
        )
        db.add(exam)
        db.flush()  # Populate exam.id before inserting questions

        for pq in parsed.questions:
            db.add(
                Question(
                    exam_id=exam.id,
                    order_index=pq.order_index,
                    content=pq.content,
                    options_json=pq.options_json,
                    question_type=pq.question_type,
                    correct_answers_json=pq.correct_answers_json,
                    explanation=pq.explanation,
                    image_data=pq.image_data,
                )
            )
        created_exams.append(exam)

    db.commit()
    for exam in created_exams:
        db.refresh(exam)
    return created_exams


def seed_initial_data(db: Session) -> None:
    """Seed the 3 sample Web Programming exams if the exams table is empty."""
    existing_count = db.query(Exam).count()
    if existing_count > 0:
        logger.info("Database already contains %d exam(s); skipping seed.", existing_count)
        return

    if not SAMPLE_DOCX_PATH.exists():
        logger.warning("Sample file not found at %s; skipping seed.", SAMPLE_DOCX_PATH)
        return

    data = SAMPLE_DOCX_PATH.read_bytes()
    parsed_exams = parse_docx_bytes(data)
    created = save_parsed_exams(db, parsed_exams)
    total_q = sum(e.total_questions for e in created)
    logger.info("Seeded %d exam(s) with %d total question(s).", len(created), total_q)
