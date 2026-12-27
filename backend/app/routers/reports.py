from collections import defaultdict
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import case
from sqlalchemy.orm import Session

from app.auth_utils import ADMIN_ACTOR, get_optional_actor, require_admin_key
from app.database import get_db
from app.models import Exam, Question, QuestionReport, User
from app.routers.exams import _assert_can_view_exam
from app.schemas import (
    AdminQuestionReportItem,
    AdminReportApproveRequest,
    QuestionReportCreateRequest,
    QuestionReportResponse,
)

router = APIRouter(prefix="/api", tags=["Question Reports"])

# Basic per-IP spam limiter: max 10 reports within 5 minutes
REPORT_RATE_WINDOW_SECONDS = 300.0
REPORT_RATE_MAX_REQUESTS = 10
_REPORT_IP_TIMESTAMPS: dict[str, list[float]] = defaultdict(list)


def _check_report_rate_limit(client_ip: str, now: Optional[float] = None) -> None:
    now_ts = time.monotonic() if now is None else now
    cutoff = now_ts - REPORT_RATE_WINDOW_SECONDS
    recent = [t for t in _REPORT_IP_TIMESTAMPS.get(client_ip, []) if t >= cutoff]
    if len(recent) >= REPORT_RATE_MAX_REQUESTS:
        _REPORT_IP_TIMESTAMPS[client_ip] = recent
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Bạn gửi báo lỗi quá nhanh. Vui lòng thử lại sau vài phút.",
        )
    recent.append(now_ts)
    _REPORT_IP_TIMESTAMPS[client_ip] = recent


def _extract_client_ip(request: Optional[Request]) -> str:
    if request is None:
        return "local-test"
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip() or "unknown"
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


@router.post("/reports", response_model=QuestionReportResponse, status_code=status.HTTP_201_CREATED)
def create_question_report(
    payload: QuestionReportCreateRequest,
    request: Request = None,  # type: ignore[assignment]
    actor: object = Depends(get_optional_actor),
    db: Session = Depends(get_db),
):
    """Allow guests or logged-in users to report an error in a question/answer."""
    _check_report_rate_limit(_extract_client_ip(request))

    exam = db.query(Exam).filter(Exam.id == payload.exam_id).first()
    if exam is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy bộ đề.")
    _assert_can_view_exam(exam, actor)

    question = (
        db.query(Question)
        .filter(Question.id == payload.question_id, Question.exam_id == exam.id)
        .first()
    )
    if question is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy câu hỏi thuộc bộ đề này.",
        )

    valid_keys = {str(k).strip().upper() for k in (question.options_json or {}).keys()}
    suggested: Optional[list[str]] = None
    if payload.suggested_answers:
        cleaned = sorted({str(a).strip().upper() for a in payload.suggested_answers if str(a).strip()})
        invalid = [a for a in cleaned if a not in valid_keys]
        if invalid:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Đáp án gợi ý không hợp lệ: {', '.join(invalid)}.",
            )
        suggested = cleaned or None

    reporter_user_id: Optional[int] = None
    reporter_name = (payload.reporter_name or "").strip() or None
    if isinstance(actor, User):
        reporter_user_id = actor.id
        if not reporter_name:
            reporter_name = actor.full_name
    elif not reporter_name:
        reporter_name = "Khách"

    report = QuestionReport(
        exam_id=exam.id,
        question_id=question.id,
        reporter_user_id=reporter_user_id,
        reporter_name=reporter_name,
        suggested_answers_json=suggested,
        reason=payload.reason.strip(),
        status="pending",
    )
    db.add(report)
    db.commit()
    db.refresh(report)

    return QuestionReportResponse(
        id=report.id,
        exam_id=report.exam_id,
        question_id=report.question_id,
        reporter_name=report.reporter_name,
        suggested_answers=list(report.suggested_answers_json or []),
        reason=report.reason,
        status=report.status,  # type: ignore[arg-type]
        created_at=report.created_at,
    )


@router.get("/admin/reports", response_model=list[AdminQuestionReportItem])
def admin_list_reports(
    report_status: Optional[str] = Query(default=None, alias="status"),
    _admin: bool = Depends(require_admin_key),
    db: Session = Depends(get_db),
):
    """List question reports for Admin (pending prioritized first, then newest)."""
    query = db.query(QuestionReport)
    if isinstance(report_status, str) and report_status.strip().lower() in {"pending", "resolved", "dismissed"}:
        query = query.filter(QuestionReport.status == report_status.strip().lower())

    status_priority = case(
        (QuestionReport.status == "pending", 0),
        (QuestionReport.status == "resolved", 1),
        else_=2,
    )
    reports = query.order_by(status_priority.asc(), QuestionReport.created_at.desc(), QuestionReport.id.desc()).all()

    items: list[AdminQuestionReportItem] = []
    for rep in reports:
        exam = rep.exam
        question = rep.question
        if exam is None or question is None:
            continue
        items.append(
            AdminQuestionReportItem(
                id=rep.id,
                exam_id=exam.id,
                exam_title=exam.title,
                question_id=question.id,
                question_order_index=question.order_index,
                question_content=question.content,
                question_options=dict(question.options_json or {}),
                current_correct_answers=sorted(
                    {str(a).strip().upper() for a in (question.correct_answers_json or [])}
                ),
                current_explanation=question.explanation,
                suggested_answers=sorted(
                    {str(a).strip().upper() for a in (rep.suggested_answers_json or [])}
                ),
                reason=rep.reason,
                reporter_name=rep.reporter_name or "Khách",
                status=rep.status,  # type: ignore[arg-type]
                created_at=rep.created_at,
            )
        )
    return items


@router.post("/admin/reports/{report_id}/approve", response_model=AdminQuestionReportItem)
def admin_approve_report(
    report_id: int,
    payload: Optional[AdminReportApproveRequest] = None,
    _admin: bool = Depends(require_admin_key),
    db: Session = Depends(get_db),
):
    """One-click approve: update question's correct_answers (and optional explanation) & resolve report."""
    report = db.query(QuestionReport).filter(QuestionReport.id == report_id).first()
    if report is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy báo lỗi.")

    question = db.query(Question).filter(Question.id == report.question_id).first()
    exam = db.query(Exam).filter(Exam.id == report.exam_id).first()
    if question is None or exam is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Câu hỏi hoặc bộ đề liên quan không còn tồn tại.",
        )

    raw_answers = (
        payload.correct_answers
        if (payload is not None and payload.correct_answers is not None)
        else (report.suggested_answers_json or [])
    )
    cleaned_answers = sorted({str(a).strip().upper() for a in raw_answers if str(a).strip()})
    valid_keys = {str(k).strip().upper() for k in (question.options_json or {}).keys()}
    if not cleaned_answers:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cần chọn ít nhất 1 đáp án đúng để cập nhật cho câu hỏi.",
        )
    invalid = [a for a in cleaned_answers if a not in valid_keys]
    if invalid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Đáp án không tồn tại trong phương án câu hỏi: {', '.join(invalid)}.",
        )

    question.correct_answers_json = cleaned_answers
    question.question_type = "multiple" if len(cleaned_answers) > 1 else "single"
    if payload is not None and "explanation" in payload.model_fields_set:
        exp_val = (payload.explanation or "").strip()
        question.explanation = exp_val or None

    report.status = "resolved"
    # Safely resolve any duplicate pending reports for the same question
    other_pending = (
        db.query(QuestionReport)
        .filter(
            QuestionReport.question_id == question.id,
            QuestionReport.id != report.id,
            QuestionReport.status == "pending",
        )
        .all()
    )
    for dup in other_pending:
        dup.status = "resolved"

    db.commit()
    db.refresh(report)
    db.refresh(question)

    return AdminQuestionReportItem(
        id=report.id,
        exam_id=exam.id,
        exam_title=exam.title,
        question_id=question.id,
        question_order_index=question.order_index,
        question_content=question.content,
        question_options=dict(question.options_json or {}),
        current_correct_answers=list(question.correct_answers_json or []),
        current_explanation=question.explanation,
        suggested_answers=sorted(
            {str(a).strip().upper() for a in (report.suggested_answers_json or [])}
        ),
        reason=report.reason,
        reporter_name=report.reporter_name or "Khách",
        status=report.status,  # type: ignore[arg-type]
        created_at=report.created_at,
    )


@router.post("/admin/reports/{report_id}/dismiss", response_model=AdminQuestionReportItem)
def admin_dismiss_report(
    report_id: int,
    _admin: bool = Depends(require_admin_key),
    db: Session = Depends(get_db),
):
    """Dismiss a question report without modifying the question."""
    report = db.query(QuestionReport).filter(QuestionReport.id == report_id).first()
    if report is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy báo lỗi.")

    question = db.query(Question).filter(Question.id == report.question_id).first()
    exam = db.query(Exam).filter(Exam.id == report.exam_id).first()
    if question is None or exam is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Câu hỏi hoặc bộ đề liên quan không còn tồn tại.",
        )

    report.status = "dismissed"
    db.commit()
    db.refresh(report)

    return AdminQuestionReportItem(
        id=report.id,
        exam_id=exam.id,
        exam_title=exam.title,
        question_id=question.id,
        question_order_index=question.order_index,
        question_content=question.content,
        question_options=dict(question.options_json or {}),
        current_correct_answers=sorted(
            {str(a).strip().upper() for a in (question.correct_answers_json or [])}
        ),
        current_explanation=question.explanation,
        suggested_answers=sorted(
            {str(a).strip().upper() for a in (report.suggested_answers_json or [])}
        ),
        reason=report.reason,
        reporter_name=report.reporter_name or "Khách",
        status=report.status,  # type: ignore[arg-type]
        created_at=report.created_at,
    )
