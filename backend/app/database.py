import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker

logger = logging.getLogger(__name__)

BACKEND_ENV_PATH = Path(__file__).resolve().parents[1] / ".env"
load_dotenv(dotenv_path=BACKEND_ENV_PATH)
load_dotenv()

raw_database_url = os.getenv("DATABASE_URL", "sqlite:///./quizprep.db")
# Normalize legacy postgres:// scheme used by some PaaS providers for SQLAlchemy 2.x
if raw_database_url.startswith("postgres://"):
    DATABASE_URL = raw_database_url.replace("postgres://", "postgresql://", 1)
else:
    DATABASE_URL = raw_database_url

is_sqlite = DATABASE_URL.startswith("sqlite")
connect_args = {"check_same_thread": False} if is_sqlite else {}

engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=not is_sqlite,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def ensure_schema_migrations(target_engine=engine) -> None:
    """Safely add v1.2/v1.3 columns to existing tables on SQLite/PostgreSQL."""
    inspector = inspect(target_engine)
    statements: list[str] = []

    if inspector.has_table("exams"):
        exam_cols = {col["name"] for col in inspector.get_columns("exams")}
        if "subject" not in exam_cols:
            statements.append("ALTER TABLE exams ADD COLUMN subject VARCHAR(255)")
            statements.append("CREATE INDEX IF NOT EXISTS ix_exams_subject ON exams (subject)")
        if "tags" not in exam_cols:
            statements.append("ALTER TABLE exams ADD COLUMN tags VARCHAR(500)")
        if "owner_id" not in exam_cols:
            statements.append(
                "ALTER TABLE exams ADD COLUMN owner_id INTEGER REFERENCES users(id) ON DELETE SET NULL"
            )
            statements.append("CREATE INDEX IF NOT EXISTS ix_exams_owner_id ON exams (owner_id)")
        if "visibility" not in exam_cols:
            statements.append(
                "ALTER TABLE exams ADD COLUMN visibility VARCHAR(20) NOT NULL DEFAULT 'public'"
            )
            statements.append("CREATE INDEX IF NOT EXISTS ix_exams_visibility ON exams (visibility)")

    if inspector.has_table("questions"):
        question_cols = {col["name"] for col in inspector.get_columns("questions")}
        if "image_data" not in question_cols:
            statements.append("ALTER TABLE questions ADD COLUMN image_data TEXT")

    if inspector.has_table("users"):
        user_cols = {col["name"] for col in inspector.get_columns("users")}
        if "google_id" not in user_cols:
            statements.append("ALTER TABLE users ADD COLUMN google_id VARCHAR(255)")
            statements.append("CREATE INDEX IF NOT EXISTS ix_users_google_id ON users (google_id)")
        if "avatar_url" not in user_cols:
            statements.append("ALTER TABLE users ADD COLUMN avatar_url TEXT")

    if inspector.has_table("attempts"):
        attempt_cols = {col["name"] for col in inspector.get_columns("attempts")}
        if "user_id" not in attempt_cols:
            statements.append(
                "ALTER TABLE attempts ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE SET NULL"
            )
            statements.append(
                "CREATE INDEX IF NOT EXISTS ix_attempts_user_id ON attempts (user_id)"
            )
        if "duration_seconds" not in attempt_cols:
            statements.append("ALTER TABLE attempts ADD COLUMN duration_seconds INTEGER")

    if not inspector.has_table("question_reports") and "question_reports" in Base.metadata.tables:
        Base.metadata.tables["question_reports"].create(bind=target_engine, checkfirst=True)
        logger.info("Applied schema migration: created table question_reports")

    if not inspector.has_table("collections") and "collections" in Base.metadata.tables:
        Base.metadata.tables["collections"].create(bind=target_engine, checkfirst=True)
        logger.info("Applied schema migration: created table collections")

    if not inspector.has_table("collection_items") and "collection_items" in Base.metadata.tables:
        Base.metadata.tables["collection_items"].create(bind=target_engine, checkfirst=True)
        logger.info("Applied schema migration: created table collection_items")

    if not statements:
        return

    with target_engine.begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))
            logger.info("Applied schema migration: %s", stmt)


def get_db():
    """Provide a transactional database session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
