import logging
from pathlib import Path
from sqlalchemy.orm import Session

from app.auth_utils import hash_password
from app.models import Collection, CollectionItem, Exam, Question, User
from app.parser import ParsedExam, parse_docx_bytes

logger = logging.getLogger(__name__)

SAMPLE_DOCX_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "On_Tap_Trac_Nghiem_Lap_Trinh_Web.docx"
)

DEMO_USER_EMAIL = "demo@quizprep.vn"
DEMO_USER_PASSWORD = "QuizPrep123!"
DEMO_USER_NAME = "Tài khoản Demo"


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


def seed_demo_user_and_collection(db: Session) -> None:
    """Ensure a ready-to-use verified demo account and sample collection exist for testing."""
    demo_user = db.query(User).filter(User.email == DEMO_USER_EMAIL).first()
    if demo_user is None:
        demo_user = User(
            email=DEMO_USER_EMAIL,
            full_name=DEMO_USER_NAME,
            password_hash=hash_password(DEMO_USER_PASSWORD),
            is_verified=True,
        )
        db.add(demo_user)
        db.commit()
        db.refresh(demo_user)
        logger.info("Seeded verified demo account: %s", DEMO_USER_EMAIL)
    elif not demo_user.is_verified:
        demo_user.is_verified = True
        db.commit()

    has_demo_collection = (
        db.query(Collection).filter(Collection.owner_id == demo_user.id).first() is not None
    )
    if not has_demo_collection:
        sample_exams = db.query(Exam).order_by(Exam.id.asc()).limit(3).all()
        if sample_exams:
            col = Collection(
                title="Lập trình Web (Gói học phần mẫu)",
                description="Gói môn học mẫu thuộc Tài khoản Demo — bạn có thể thử kéo thả, thêm/gỡ đề và chia sẻ link.",
                subject="Lập trình Web",
                owner_id=demo_user.id,
                visibility="public",
            )
            db.add(col)
            db.flush()
            for idx, exam in enumerate(sample_exams):
                db.add(
                    CollectionItem(
                        collection_id=col.id,
                        exam_id=exam.id,
                        order_index=idx + 1,
                    )
                )
            db.commit()
            logger.info("Seeded sample collection #%d for demo account.", col.id)


def seed_initial_data(db: Session) -> None:
    """Seed the 3 sample Web Programming exams and the verified demo account."""
    existing_count = db.query(Exam).count()
    if existing_count > 0:
        logger.info("Database already contains %d exam(s); skipping exam seed.", existing_count)
    elif not SAMPLE_DOCX_PATH.exists():
        logger.warning("Sample file not found at %s; skipping exam seed.", SAMPLE_DOCX_PATH)
    else:
        data = SAMPLE_DOCX_PATH.read_bytes()
        parsed_exams = parse_docx_bytes(data)
        created = save_parsed_exams(db, parsed_exams)
        total_q = sum(e.total_questions for e in created)
        logger.info("Seeded %d exam(s) with %d total question(s).", len(created), total_q)

    seed_demo_user_and_collection(db)
