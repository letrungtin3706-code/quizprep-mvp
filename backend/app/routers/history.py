from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session, joinedload

from app.auth_utils import get_current_user
from app.database import get_db
from app.models import Attempt, Exam, User
from app.routers.exams import _build_attempt_response
from app.schemas import AttemptResultResponse, HistoryAttemptItem

router = APIRouter(prefix="/api/me", tags=["History"])


@router.get("/history", response_model=list[HistoryAttemptItem])
def get_my_history(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List all graded attempts submitted by the authenticated user (newest first)."""
    attempts = (
        db.query(Attempt)
        .options(joinedload(Attempt.exam))
        .filter(Attempt.user_id == current_user.id)
        .order_by(Attempt.created_at.desc(), Attempt.id.desc())
        .all()
    )

    items: list[HistoryAttemptItem] = []
    for att in attempts:
        if att.exam is None:
            continue
        wrong_count = len(att.wrong_question_ids_json or [])
        graded_total = att.correct_count + wrong_count
        total_q = graded_total if graded_total > 0 else att.exam.total_questions
        items.append(
            HistoryAttemptItem(
                attempt_id=att.id,
                exam_id=att.exam_id,
                exam_title=att.exam.title,
                score=float(att.score),
                correct_count=att.correct_count,
                total_questions=total_q,
                duration_seconds=att.duration_seconds,
                submitted_at=att.created_at,
            )
        )
    return items


@router.get("/history/{attempt_id}", response_model=AttemptResultResponse)
def get_my_history_detail(
    attempt_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return full question-by-question review details for an attempt owned by current user."""
    attempt = (
        db.query(Attempt)
        .options(joinedload(Attempt.exam).joinedload(Exam.questions))
        .filter(Attempt.id == attempt_id)
        .first()
    )
    if attempt is None or attempt.exam is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy lịch sử bài làm.",
        )

    if attempt.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền xem chi tiết bài làm này.",
        )

    return _build_attempt_response(attempt, attempt.exam)
