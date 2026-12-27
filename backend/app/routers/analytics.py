from datetime import datetime, timedelta, timezone
import threading
import time
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.auth_utils import is_valid_admin_key
from app.database import get_db
from app.models import Attempt, EmailOTP, Exam, QuestionReport, User, ensure_utc
from app.schemas import MessageResponse

router = APIRouter(prefix="/api", tags=["Analytics & Admin Workspace"])

ONLINE_WINDOW_SECONDS = 60.0
MAX_TRACKED_SESSIONS = 50_000
VN_TZ = timezone(timedelta(hours=7))

_sessions_lock = threading.Lock()
_active_sessions: dict[str, float] = {}


def _prune_locked(now_ts: float) -> None:
    cutoff = now_ts - ONLINE_WINDOW_SECONDS
    expired = [sid for sid, last_seen in _active_sessions.items() if last_seen < cutoff]
    for sid in expired:
        _active_sessions.pop(sid, None)


def clear_online_sessions() -> None:
    """Reset in-memory session tracker (used in isolated unit tests)."""
    with _sessions_lock:
        _active_sessions.clear()


def record_session_ping(session_id: str, now_ts: Optional[float] = None) -> int:
    """Record heartbeat for an anonymous session_id and prune sessions older than 60s."""
    ts = time.time() if now_ts is None else float(now_ts)
    with _sessions_lock:
        _prune_locked(ts)
        if len(_active_sessions) >= MAX_TRACKED_SESSIONS and session_id not in _active_sessions:
            oldest_sid = min(_active_sessions, key=_active_sessions.get)  # type: ignore[arg-type]
            _active_sessions.pop(oldest_sid, None)
        _active_sessions[session_id] = ts
        return len(_active_sessions)


def count_online_sessions(now_ts: Optional[float] = None) -> int:
    """Prune stale entries (>60s) and return active unique session count."""
    ts = time.time() if now_ts is None else float(now_ts)
    with _sessions_lock:
        _prune_locked(ts)
        return len(_active_sessions)


def _verify_admin_access(
    x_admin_key: Optional[str] = None,
    x_admin_secret: Optional[str] = None,
    key: Optional[str] = None,
    admin_key: Optional[str] = None,
) -> None:
    candidate = x_admin_key or x_admin_secret or key or admin_key
    if not is_valid_admin_key(candidate):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Không có quyền truy cập khu vực Admin (X-Admin-Key không hợp lệ).",
        )


def _require_admin_header(
    x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key"),
) -> None:
    _verify_admin_access(x_admin_key=x_admin_key)


class AnalyticsPingRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128)


class AnalyticsPingResponse(BaseModel):
    ok: bool = True


class AdminStatsResponse(BaseModel):
    online_users: int
    total_exams: int
    total_attempts_all_time: int
    total_attempts_today: int
    total_users: int
    pending_reports: int = 0


class AdminExamItem(BaseModel):
    id: int
    title: str
    description: Optional[str] = None
    subject: Optional[str] = None
    tags: Optional[str] = None
    visibility: str = "public"
    total_questions: int
    owner_id: Optional[int] = None
    owner_name: Optional[str] = None
    owner_email: Optional[str] = None
    attempt_count: int = 0
    created_at: datetime


class AdminUserItem(BaseModel):
    id: int
    full_name: str
    email: str
    auth_method: str
    is_verified: bool
    exam_count: int = 0
    attempt_count: int = 0
    created_at: datetime


class AdminAttemptItem(BaseModel):
    id: int
    exam_id: int
    exam_title: str
    user_id: Optional[int] = None
    user_name: str
    user_email: Optional[str] = None
    is_guest: bool
    score: float
    correct_count: int
    total_questions: int
    duration_seconds: Optional[int] = None
    created_at: datetime


@router.post("/analytics/ping", response_model=AnalyticsPingResponse)
def analytics_ping(payload: AnalyticsPingRequest):
    """Lightweight anonymous heartbeat endpoint to count realtime active visitors."""
    sid = payload.session_id.strip()
    if not sid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="session_id không được để trống.",
        )
    record_session_ping(sid)
    return AnalyticsPingResponse(ok=True)


@router.get("/admin/stats", response_model=AdminStatsResponse)
def get_admin_stats(
    x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key"),
    x_admin_secret: Optional[str] = Header(default=None, alias="X-Admin-Secret"),
    key: Optional[str] = Query(default=None),
    admin_key: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
    _now_utc: Optional[datetime] = None,
):
    """Return realtime online visitor count and core database statistics for Admin Workspace."""
    _verify_admin_access(
        x_admin_key=x_admin_key,
        x_admin_secret=x_admin_secret,
        key=key,
        admin_key=admin_key,
    )

    online_users = count_online_sessions()
    total_exams = int(db.query(func.count(Exam.id)).scalar() or 0)
    total_attempts_all_time = int(db.query(func.count(Attempt.id)).scalar() or 0)
    total_users = int(db.query(func.count(User.id)).scalar() or 0)
    pending_reports = int(
        db.query(func.count(QuestionReport.id))
        .filter(QuestionReport.status == "pending")
        .scalar()
        or 0
    )

    ref_utc = ensure_utc(_now_utc) if _now_utc is not None else datetime.now(timezone.utc)
    now_vn = ref_utc.astimezone(VN_TZ)
    start_today_vn = now_vn.replace(hour=0, minute=0, second=0, microsecond=0)
    end_today_vn = start_today_vn + timedelta(days=1)
    start_utc = start_today_vn.astimezone(timezone.utc)
    end_utc = end_today_vn.astimezone(timezone.utc)

    window_floor = (start_utc - timedelta(days=1)).replace(tzinfo=None)
    recent_rows = (
        db.query(Attempt.created_at)
        .filter(Attempt.created_at >= window_floor)
        .all()
    )
    total_attempts_today = sum(
        1
        for (created_at,) in recent_rows
        if created_at is not None and (start_utc <= ensure_utc(created_at) < end_utc)
    )

    return AdminStatsResponse(
        online_users=online_users,
        total_exams=total_exams,
        total_attempts_all_time=total_attempts_all_time,
        total_attempts_today=total_attempts_today,
        total_users=total_users,
        pending_reports=pending_reports,
    )


@router.get("/admin/exams", response_model=list[AdminExamItem])
def admin_list_exams(
    _admin: None = Depends(_require_admin_header),
    db: Session = Depends(get_db),
):
    """Return all exams with creator metadata and attempt counts for Admin Workspace."""
    attempt_counts = dict(
        db.query(Attempt.exam_id, func.count(Attempt.id))
        .group_by(Attempt.exam_id)
        .all()
    )
    exams = (
        db.query(Exam)
        .options(joinedload(Exam.owner))
        .order_by(Exam.id.desc())
        .all()
    )
    return [
        AdminExamItem(
            id=e.id,
            title=e.title,
            description=e.description,
            subject=e.subject,
            tags=e.tags,
            visibility=(e.visibility or "public"),
            total_questions=e.total_questions,
            owner_id=e.owner_id,
            owner_name=(e.owner.full_name if e.owner else None),
            owner_email=(e.owner.email if e.owner else None),
            attempt_count=int(attempt_counts.get(e.id, 0)),
            created_at=e.created_at,
        )
        for e in exams
    ]


@router.get("/admin/users", response_model=list[AdminUserItem])
def admin_list_users(
    _admin: None = Depends(_require_admin_header),
    db: Session = Depends(get_db),
):
    """Return all registered user accounts with exam & attempt counts."""
    attempt_counts = dict(
        db.query(Attempt.user_id, func.count(Attempt.id))
        .filter(Attempt.user_id.is_not(None))
        .group_by(Attempt.user_id)
        .all()
    )
    exam_counts = dict(
        db.query(Exam.owner_id, func.count(Exam.id))
        .filter(Exam.owner_id.is_not(None))
        .group_by(Exam.owner_id)
        .all()
    )
    users = db.query(User).order_by(User.id.desc()).all()
    items: list[AdminUserItem] = []
    for u in users:
        auth_method = "Google" if u.google_id else "Email"
        items.append(
            AdminUserItem(
                id=u.id,
                full_name=u.full_name,
                email=u.email,
                auth_method=auth_method,
                is_verified=bool(u.is_verified),
                exam_count=int(exam_counts.get(u.id, 0)),
                attempt_count=int(attempt_counts.get(u.id, 0)),
                created_at=u.created_at,
            )
        )
    return items


@router.delete("/admin/users/{user_id}", response_model=MessageResponse)
def admin_delete_user(
    user_id: int,
    _admin: None = Depends(_require_admin_header),
    db: Session = Depends(get_db),
):
    """Safely delete a user account while nullifying foreign keys on exams and attempts."""
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy tài khoản người dùng.",
        )

    db.query(Attempt).filter(Attempt.user_id == user_id).update(
        {Attempt.user_id: None}, synchronize_session=False
    )
    db.query(Exam).filter(Exam.owner_id == user_id).update(
        {Exam.owner_id: None}, synchronize_session=False
    )
    db.query(EmailOTP).filter(EmailOTP.email == user.email).delete(synchronize_session=False)
    db.delete(user)
    db.commit()
    return MessageResponse(message=f"Đã xóa tài khoản {user.email} thành công.")


@router.get("/admin/attempts", response_model=list[AdminAttemptItem])
def admin_list_recent_attempts(
    limit: int = Query(default=20, ge=1, le=100),
    _admin: None = Depends(_require_admin_header),
    db: Session = Depends(get_db),
):
    """Return the most recent exam submissions across guests and registered users."""
    attempts = (
        db.query(Attempt)
        .options(joinedload(Attempt.exam), joinedload(Attempt.user))
        .order_by(Attempt.id.desc())
        .limit(limit)
        .all()
    )
    results: list[AdminAttemptItem] = []
    for a in attempts:
        exam_title = a.exam.title if a.exam else f"Đề #{a.exam_id}"
        wrong_count = len(a.wrong_question_ids_json or [])
        computed_total = a.correct_count + wrong_count
        total_q = computed_total if computed_total > 0 else (a.exam.total_questions if a.exam else 0)
        is_guest = a.user is None
        results.append(
            AdminAttemptItem(
                id=a.id,
                exam_id=a.exam_id,
                exam_title=exam_title,
                user_id=a.user_id,
                user_name=(a.user.full_name if a.user else "Khách (Guest)"),
                user_email=(a.user.email if a.user else None),
                is_guest=is_guest,
                score=float(a.score),
                correct_count=a.correct_count,
                total_questions=total_q,
                duration_seconds=a.duration_seconds,
                created_at=a.created_at,
            )
        )
    return results
