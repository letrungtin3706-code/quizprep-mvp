from pathlib import Path
import random
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse, Response
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from app.ai_explain import (
    extract_client_ip,
    generate_question_explanation,
    get_gemini_explain_config,
)
from app.ai_parser import ai_fix_broken_questions, ai_parse_full_text
from app.auth_utils import (
    ADMIN_ACTOR,
    get_optional_actor,
    get_optional_current_user,
    require_admin_or_user,
)
from app.database import get_db
from app.exporter import (
    export_exam_to_docx_bytes,
    export_exam_to_pdf_bytes,
    make_safe_export_filename,
)
from app.media_utils import normalize_and_validate_image_data
from app.models import Attempt, Exam, Question, User
from app.parser import (
    ParsedExam,
    ParsedPreviewExam,
    ParsedQuestion,
    is_scanned_pdf,
    parse_docx_bytes,
    parse_docx_bytes_preview,
    parse_pdf_bytes,
    parse_pdf_bytes_preview,
    parse_text,
    parse_text_preview,
)
from app.vision_ocr import ocr_scanned_pdf_to_preview
from app.schemas import (
    AiFixQuestionOutput,
    AiFixQuestionsRequest,
    AiFixQuestionsResponse,
    AttemptResultResponse,
    CheckAnswerRequest,
    CheckAnswerResponse,
    ExamDetailResponse,
    ExamStudyResponse,
    ExamSubmitRequest,
    ExamSummary,
    ExamUpdateRequest,
    ExamUploadResponse,
    ExplainQuestionRequest,
    ExplainQuestionResponse,
    FromPreviewExamRequest,
    MessageResponse,
    MixExamRequest,
    MixExamResponse,
    ParsePreviewPart,
    ParsePreviewResponse,
    PreviewQuestionItem,
    QuestionPublic,
    QuestionResultDetail,
    QuestionUpdateRequest,
    StudyQuestionItem,
    UploadedExamItem,
)
from app.seed import SAMPLE_DOCX_PATH, save_parsed_exams

router = APIRouter(prefix="/api", tags=["QuizPrep API"])

MAX_UPLOAD_BYTES = 2 * 1024 * 1024  # 2 MB (AC-01.2)
ALLOWED_EXTENSIONS = {".docx", ".txt", ".pdf"}


def _decode_text_bytes(raw: bytes) -> str:
    """Decode uploaded .txt bytes cleanly supporting UTF-8 BOM and Vietnamese encodings."""
    for encoding in ("utf-8-sig", "utf-8", "cp1258", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _build_attempt_response(
    attempt: Attempt,
    exam: Exam,
    target_question_ids: Optional[list[int]] = None,
) -> AttemptResultResponse:
    """Reconstruct detailed per-question grading payload for an Attempt."""
    questions = sorted(exam.questions, key=lambda q: q.order_index)
    if target_question_ids is not None:
        id_set = set(target_question_ids)
        questions = [q for q in questions if q.id in id_set]
    user_answers_map: dict[str, list[str]] = attempt.user_answers_json or {}
    details: list[QuestionResultDetail] = []

    for q in questions:
        correct_list = sorted({str(a).strip().upper() for a in (q.correct_answers_json or [])})
        user_list = sorted({str(a).strip().upper() for a in user_answers_map.get(str(q.id), [])})
        is_correct = bool(correct_list) and (user_list == correct_list)
        details.append(
            QuestionResultDetail(
                question_id=q.id,
                order_index=q.order_index,
                content=q.content,
                options_json=q.options_json,
                question_type=q.question_type,  # type: ignore[arg-type]
                user_answers=user_list,
                correct_answers=correct_list,
                is_correct=is_correct,
                explanation=q.explanation,
                image_data=q.image_data,
            )
        )

    return AttemptResultResponse(
        id=attempt.id,
        exam_id=exam.id,
        exam_title=exam.title,
        score=float(attempt.score),
        correct_count=attempt.correct_count,
        total_questions=len(questions),
        wrong_question_ids=list(attempt.wrong_question_ids_json or []),
        duration_seconds=attempt.duration_seconds,
        details=details,
        created_at=attempt.created_at,
    )


@router.get("/sample-file")
def download_sample_file():
    """Download the sample Web Programming .docx outline (TR-01)."""
    if not SAMPLE_DOCX_PATH.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy file đề cương mẫu.",
        )
    return FileResponse(
        path=str(SAMPLE_DOCX_PATH),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename="On_Tap_Trac_Nghiem_Lap_Trinh_Web.docx",
    )


def _normalize_optional_text(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _normalize_tags(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    parts = [part.strip() for part in value.split(",") if part.strip()]
    return ", ".join(parts) if parts else None


VALID_VISIBILITIES = {"public", "unlisted", "private"}


def _normalize_visibility(value: Optional[str], actor: object) -> str:
    vis = (value or "public").strip().lower()
    if vis not in VALID_VISIBILITIES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Chế độ hiển thị không hợp lệ (chỉ chấp nhận public, unlisted hoặc private).",
        )
    is_admin = actor is ADMIN_ACTOR or getattr(actor, "is_admin", False) is True
    if vis == "private" and not is_admin and not isinstance(actor, User):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Vui lòng đăng nhập để tạo bộ đề ở chế độ Riêng tư (private).",
        )
    return vis


def _assert_can_view_exam(exam: Exam, actor: object) -> None:
    """Allow public & unlisted for everyone; restrict private to owner_id or Admin (403)."""
    vis = (exam.visibility or "public").strip().lower()
    if vis != "private":
        return
    if actor is ADMIN_ACTOR or getattr(actor, "is_admin", False) is True:
        return
    if isinstance(actor, User) and exam.owner_id is not None and exam.owner_id == actor.id:
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Bộ đề này đang ở chế độ Riêng tư. Bạn không có quyền truy cập.",
    )


@router.get("/exams", response_model=list[ExamSummary])
def list_exams(
    q: Optional[str] = Query(default=None, description="Tìm kiếm theo tên bộ đề"),
    subject: Optional[str] = Query(default=None, description="Lọc theo môn học"),
    tag: Optional[str] = Query(default=None, description="Lọc theo tag"),
    mine: bool = Query(default=False, description="Chỉ lấy các bộ đề do tôi tạo"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db),
):
    """Get public exams plus any private/unlisted exams owned by the logged-in user."""
    query = db.query(Exam)
    if mine is True:
        if not isinstance(current_user, User):
            return []
        query = query.filter(Exam.owner_id == current_user.id)
    else:
        if isinstance(current_user, User):
            query = query.filter(
                or_(Exam.visibility == "public", Exam.owner_id == current_user.id)
            )
        else:
            query = query.filter(Exam.visibility == "public")

    if q and q.strip():
        query = query.filter(Exam.title.ilike(f"%{q.strip()}%"))
    if subject and subject.strip():
        query = query.filter(Exam.subject.ilike(subject.strip()))

    exams = query.order_by(Exam.id.asc()).all()
    if tag and tag.strip():
        target_tag = tag.strip().lower()
        exams = [
            e
            for e in exams
            if any(t.strip().lower() == target_tag for t in (e.tags or "").split(",") if t.strip())
        ]
    return exams


@router.post("/exams/parse-preview", response_model=ParsePreviewResponse)
async def parse_exam_preview(
    file: Optional[UploadFile] = File(default=None),
    raw_text: Optional[str] = Form(default=None),
    title: Optional[str] = Form(default=None),
    use_ai_fallback: bool = Form(default=True),
):
    """Parse an uploaded file or pasted text for interactive preview WITHOUT saving to DB."""
    has_file = file is not None and bool(file.filename)
    has_text = raw_text is not None and bool(raw_text.strip())

    if not has_file and not has_text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Vui lòng tải lên file (.pdf, .docx, .txt) hoặc dán nội dung đề cương.",
        )

    preview_sections: list[ParsedPreviewExam] = []
    fallback_source_text: Optional[str] = None
    custom_title = title.strip() if title and title.strip() else None
    fallback_title = custom_title or "Đề thi dán trực tiếp"
    used_ai = False

    if has_file:
        assert file is not None and file.filename is not None
        ext = Path(file.filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Định dạng file không hợp lệ. Hệ thống chỉ hỗ trợ file .pdf, .docx hoặc .txt.",
            )

        content_bytes = await file.read()
        if len(content_bytes) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Dung lượng file vượt quá giới hạn tối đa 2MB.",
            )
        if len(content_bytes) == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File tải lên rỗng. Vui lòng kiểm tra lại nội dung đề cương.",
            )

        fallback_title = custom_title or Path(file.filename).stem
        if ext == ".docx":
            try:
                preview_sections = parse_docx_bytes_preview(
                    content_bytes,
                    default_title=fallback_title,
                    custom_title=custom_title,
                )
                if not any(sec.questions for sec in preview_sections):
                    from docx import Document as _DocxDoc
                    from io import BytesIO as _BytesIO
                    _d = _DocxDoc(_BytesIO(content_bytes))
                    fallback_source_text = "\n".join(p.text for p in _d.paragraphs if p.text.strip())
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Không thể đọc file .docx: {exc}",
                ) from exc
        elif ext == ".pdf":
            try:
                scanned, _page_cnt, _avg_chars = is_scanned_pdf(content_bytes)
                if scanned:
                    preview_sections = ocr_scanned_pdf_to_preview(
                        content_bytes,
                        default_title=fallback_title,
                        custom_title=custom_title,
                    )
                    used_ai = True
                else:
                    preview_sections = parse_pdf_bytes_preview(
                        content_bytes,
                        default_title=fallback_title,
                        custom_title=custom_title,
                    )
                    if not any(sec.questions for sec in preview_sections):
                        import pymupdf as _fitz
                        _doc = _fitz.open(stream=content_bytes, filetype="pdf")
                        try:
                            fallback_source_text = "\n".join(p.get_text("text") or "" for p in _doc)
                        finally:
                            _doc.close()
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=str(exc),
                ) from exc
            except RuntimeError as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=str(exc),
                ) from exc
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Không thể đọc file .pdf: {exc}",
                ) from exc
        else:
            decoded = _decode_text_bytes(content_bytes)
            fallback_source_text = decoded
            preview_sections = parse_text_preview(
                decoded,
                default_title=fallback_title,
                custom_title=custom_title,
            )
    else:
        assert raw_text is not None
        if len(raw_text.encode("utf-8")) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Nội dung văn bản vượt quá giới hạn tối đa 2MB.",
            )
        fallback_source_text = raw_text
        preview_sections = parse_text_preview(
            raw_text,
            default_title=fallback_title,
            custom_title=custom_title,
        )

    non_empty_parts = [sec for sec in preview_sections if len(sec.questions) > 0]

    # Option 2 Hybrid Fallback: only invoke AI if Rule-Based found 0 questions (or < 30% valid on >= 3 items)
    total_rb_q = sum(len(sec.questions) for sec in non_empty_parts)
    total_rb_review = sum(sec.review_count for sec in non_empty_parts)
    rb_valid_ratio = ((total_rb_q - total_rb_review) / total_rb_q) if total_rb_q > 0 else 0.0
    needs_ai_fallback = (total_rb_q == 0) or (total_rb_q >= 3 and rb_valid_ratio < 0.3)

    if (
        use_ai_fallback
        and not used_ai
        and needs_ai_fallback
        and fallback_source_text
        and fallback_source_text.strip()
        and bool(get_gemini_explain_config()[0])
    ):
        try:
            ai_sec, _ai_cached = ai_parse_full_text(
                fallback_source_text,
                default_title=fallback_title,
                custom_title=custom_title,
            )
            if ai_sec.questions:
                non_empty_parts = [ai_sec]
                used_ai = True
        except HTTPException:
            # Keep Rule-Based result (or fall through to 400 if empty) when AI fails
            pass

    if not non_empty_parts:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Không nhận diện được câu hỏi nào trong tài liệu. "
                "Vui lòng kiểm tra định dạng: 'Câu 1. ...' và phương án 'A. ...', 'B. ...'."
            ),
        )

    parts_out: list[ParsePreviewPart] = []
    flat_questions: list[PreviewQuestionItem] = []
    all_warnings: list[str] = []
    total_review = 0
    multi = len(non_empty_parts) > 1

    for sec in non_empty_parts:
        q_items = [
            PreviewQuestionItem(
                order_index=q.order_index,
                content=q.content,
                options=q.options,
                question_type=q.question_type,
                correct_answers=q.correct_answers,
                explanation=q.explanation,
                image_data=q.image_data,
                needs_review=q.needs_review,
                warning_reason=q.warning_reason,
            )
            for q in sec.questions
        ]
        parts_out.append(
            ParsePreviewPart(
                title=sec.title,
                description=sec.description,
                questions=q_items,
                warnings=sec.warnings,
                review_count=sec.review_count,
            )
        )
        for q_item in q_items:
            flat_questions.append(
                PreviewQuestionItem(
                    order_index=len(flat_questions) + 1,
                    content=q_item.content,
                    options=q_item.options,
                    question_type=q_item.question_type,
                    correct_answers=q_item.correct_answers,
                    explanation=q_item.explanation,
                    image_data=q_item.image_data,
                    needs_review=q_item.needs_review,
                    warning_reason=q_item.warning_reason,
                )
            )
        total_review += sec.review_count
        if multi:
            all_warnings.extend([f"[{sec.title}] {w}" for w in sec.warnings])
        else:
            all_warnings.extend(sec.warnings)

    suggested_title = (
        title.strip() if title and title.strip() else non_empty_parts[0].title
    )
    return ParsePreviewResponse(
        suggested_title=suggested_title,
        parts=parts_out,
        questions=flat_questions,
        warnings=all_warnings,
        total_questions=len(flat_questions),
        review_count=total_review,
        used_ai=used_ai,
    )


@router.post("/exams/ai-fix-questions", response_model=AiFixQuestionsResponse)
def ai_fix_preview_questions(payload: AiFixQuestionsRequest):
    """Surgical AI: repair ONLY the broken/needs_review questions from Parser Preview."""
    broken_dicts = [q.model_dump() for q in payload.questions]
    fixed_list, cached = ai_fix_broken_questions(
        broken_questions=broken_dicts,
        raw_context=payload.raw_context,
    )
    return AiFixQuestionsResponse(
        fixed_questions=[AiFixQuestionOutput(**item) for item in fixed_list],
        cached=cached,
    )


@router.post("/exams/from-preview", response_model=ExamUploadResponse, status_code=status.HTTP_201_CREATED)
def create_exam_from_preview(
    payload: FromPreviewExamRequest,
    actor: object = Depends(get_optional_actor),
    db: Session = Depends(get_db),
):
    """Persist a user-reviewed exam directly from the Parser Preview editor."""
    visibility = _normalize_visibility(payload.visibility, actor)
    owner_id = actor.id if isinstance(actor, User) else None

    parsed_questions: list[ParsedQuestion] = []
    for idx, q in enumerate(payload.questions, start=1):
        missing_ans = [a for a in q.correct_answers if a not in q.options]
        if missing_ans:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Câu {idx}: đáp án đúng ({', '.join(missing_ans)}) không tồn tại trong các phương án.",
            )
        try:
            normalized_img = normalize_and_validate_image_data(q.image_data)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Câu {idx}: {exc}",
            ) from exc
        parsed_questions.append(
            ParsedQuestion(
                order_index=idx,
                content=q.content,
                options_json=q.options,
                question_type="multiple" if len(q.correct_answers) >= 2 else "single",
                correct_answers_json=q.correct_answers,
                explanation=_normalize_optional_text(q.explanation),
                image_data=normalized_img,
            )
        )

    parsed_exam = ParsedExam(
        title=payload.title,
        description=_normalize_optional_text(payload.description),
        questions=parsed_questions,
        warnings=[],
    )
    created = save_parsed_exams(
        db,
        [parsed_exam],
        subject=_normalize_optional_text(payload.subject),
        tags=_normalize_tags(payload.tags),
        owner_id=owner_id,
        visibility=visibility,
    )[0]

    item = UploadedExamItem(
        exam_id=created.id,
        title=created.title,
        description=created.description,
        subject=created.subject,
        tags=created.tags,
        owner_id=created.owner_id,
        visibility=created.visibility,  # type: ignore[arg-type]
        total_questions=created.total_questions,
        warnings=[],
    )
    return ExamUploadResponse(
        exam_id=created.id,
        title=created.title,
        total_questions=created.total_questions,
        warnings=[],
        exams=[item],
    )


@router.post("/exams/upload", response_model=ExamUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_exam(
    file: Optional[UploadFile] = File(default=None),
    raw_text: Optional[str] = Form(default=None),
    title: Optional[str] = Form(default=None),
    subject: Optional[str] = Form(default=None),
    tags: Optional[str] = Form(default=None),
    visibility: Optional[str] = Form(default="public"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    actor: object = Depends(get_optional_actor),
    db: Session = Depends(get_db),
):
    """Upload a .docx/.txt file or paste raw text to parse into one or more exams."""
    has_file = file is not None and bool(file.filename)
    has_text = raw_text is not None and bool(raw_text.strip())

    if not has_file and not has_text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Vui lòng tải lên file (.pdf, .docx, .txt) hoặc dán nội dung đề cương.",
        )

    parsed_sections: list[ParsedExam] = []
    if has_file:
        assert file is not None and file.filename is not None
        ext = Path(file.filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Định dạng file không hợp lệ. Hệ thống chỉ hỗ trợ file .pdf, .docx hoặc .txt.",
            )

        content_bytes = await file.read()
        if len(content_bytes) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Dung lượng file vượt quá giới hạn tối đa 2MB.",
            )
        if len(content_bytes) == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File tải lên rỗng. Vui lòng kiểm tra lại nội dung đề cương.",
            )

        custom_title = title.strip() if title and title.strip() else None
        fallback_title = custom_title or Path(file.filename).stem
        if ext == ".docx":
            try:
                parsed_sections = parse_docx_bytes(
                    content_bytes,
                    default_title=fallback_title,
                    custom_title=custom_title,
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Không thể đọc file .docx: {exc}",
                ) from exc
        elif ext == ".pdf":
            try:
                parsed_sections = parse_pdf_bytes(
                    content_bytes,
                    default_title=fallback_title,
                    custom_title=custom_title,
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Không thể đọc file .pdf: {exc}",
                ) from exc
        else:
            decoded = _decode_text_bytes(content_bytes)
            parsed_sections = parse_text(
                decoded,
                default_title=fallback_title,
                custom_title=custom_title,
            )
    else:
        assert raw_text is not None
        if len(raw_text.encode("utf-8")) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Nội dung văn bản vượt quá giới hạn tối đa 2MB.",
            )
        custom_title = title.strip() if title and title.strip() else None
        fallback_title = custom_title or "Đề thi dán trực tiếp"
        parsed_sections = parse_text(
            raw_text,
            default_title=fallback_title,
            custom_title=custom_title,
        )

    valid_sections = [sec for sec in parsed_sections if len(sec.questions) > 0]
    if not valid_sections:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Không bóc tách được câu hỏi hợp lệ nào. "
                "Vui lòng đảm bảo đúng định dạng mẫu: 'Câu 1. ...', phương án 'A. ...', "
                "và bảng 'BẢNG ĐÁP ÁN' ở cuối phần."
            ),
        )

    clean_subject = _normalize_optional_text(subject)
    clean_tags = _normalize_tags(tags)
    resolved_actor = current_user if isinstance(current_user, User) else actor
    clean_visibility = _normalize_visibility(visibility, resolved_actor)
    owner_id = current_user.id if isinstance(current_user, User) else None
    created_exams = save_parsed_exams(
        db,
        valid_sections,
        subject=clean_subject,
        tags=clean_tags,
        owner_id=owner_id,
        visibility=clean_visibility,
    )
    all_warnings: list[str] = []
    exam_items: list[UploadedExamItem] = []
    multi_section = len(created_exams) > 1

    for sec, exam_obj in zip(valid_sections, created_exams):
        if multi_section:
            prefixed = [f"[{exam_obj.title}] {w}" for w in sec.warnings]
            all_warnings.extend(prefixed)
        else:
            all_warnings.extend(sec.warnings)
        exam_items.append(
            UploadedExamItem(
                exam_id=exam_obj.id,
                title=exam_obj.title,
                description=exam_obj.description,
                subject=exam_obj.subject,
                tags=exam_obj.tags,
                owner_id=exam_obj.owner_id,
                visibility=exam_obj.visibility,  # type: ignore[arg-type]
                total_questions=exam_obj.total_questions,
                warnings=sec.warnings,
            )
        )

    total_valid = sum(item.total_questions for item in exam_items)
    return ExamUploadResponse(
        exam_id=created_exams[0].id,
        title=created_exams[0].title,
        total_questions=total_valid,
        warnings=all_warnings,
        exams=exam_items,
    )


@router.get("/exams/{exam_id}", response_model=ExamDetailResponse)
def get_exam_detail(
    exam_id: int,
    actor: object = Depends(get_optional_actor),
    db: Session = Depends(get_db),
):
    """Get exam metadata and questions WITHOUT correct_answers_json (NFR-03)."""
    exam = (
        db.query(Exam)
        .options(joinedload(Exam.questions))
        .filter(Exam.id == exam_id)
        .first()
    )
    if exam is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy bộ đề thi.")
    _assert_can_view_exam(exam, actor)
    return exam


@router.post("/exams/{exam_id}/submit", response_model=AttemptResultResponse)
def submit_exam(
    exam_id: int,
    payload: ExamSubmitRequest,
    current_user: Optional[User] = Depends(get_optional_current_user),
    actor: object = Depends(get_optional_actor),
    db: Session = Depends(get_db),
):
    """Grade exam answers on the backend per BRule-02 and persist the attempt."""
    exam = (
        db.query(Exam)
        .options(joinedload(Exam.questions))
        .filter(Exam.id == exam_id)
        .first()
    )
    if exam is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy bộ đề thi.")
    resolved_actor = current_user if isinstance(current_user, User) else actor
    _assert_can_view_exam(exam, resolved_actor)

    questions: list[Question] = sorted(exam.questions, key=lambda q: q.order_index)
    target_question_ids: Optional[list[int]] = None
    if payload.question_ids:
        requested_set = set(payload.question_ids)
        questions = [q for q in questions if q.id in requested_set]
        if not questions:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Danh sách câu hỏi cần chấm không hợp lệ.",
            )
        target_question_ids = [q.id for q in questions]

    total_questions = len(questions)
    correct_count = 0
    wrong_question_ids: list[int] = []
    normalized_user_answers: dict[str, list[str]] = {}

    for q in questions:
        qid_key = str(q.id)
        user_choices = sorted({a.upper() for a in payload.user_answers_json.get(qid_key, [])})
        if user_choices:
            normalized_user_answers[qid_key] = user_choices

        correct_choices = sorted({str(a).strip().upper() for a in (q.correct_answers_json or [])})
        if correct_choices and user_choices == correct_choices:
            correct_count += 1
        else:
            wrong_question_ids.append(q.id)

    score = round((correct_count / total_questions) * 10, 2) if total_questions > 0 else 0.0

    attempt = Attempt(
        exam_id=exam.id,
        user_id=current_user.id if current_user else None,
        user_answers_json=normalized_user_answers,
        score=score,
        correct_count=correct_count,
        wrong_question_ids_json=wrong_question_ids,
        duration_seconds=payload.duration_seconds,
    )
    db.add(attempt)
    db.commit()
    db.refresh(attempt)

    return _build_attempt_response(attempt, exam, target_question_ids=target_question_ids)


@router.get("/attempts/{attempt_id}", response_model=AttemptResultResponse)
def get_attempt_detail(attempt_id: int, db: Session = Depends(get_db)):
    """Retrieve a previously graded attempt and its per-question review details."""
    attempt = (
        db.query(Attempt)
        .options(joinedload(Attempt.exam).joinedload(Exam.questions))
        .filter(Attempt.id == attempt_id)
        .first()
    )
    if attempt is None or attempt.exam is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy kết quả lượt làm bài.",
        )

    return _build_attempt_response(attempt, attempt.exam)


@router.post("/exams/{exam_id}/check-answer", response_model=CheckAnswerResponse)
def check_single_answer(
    exam_id: int,
    payload: CheckAnswerRequest,
    actor: object = Depends(get_optional_actor),
    db: Session = Depends(get_db),
):
    """Immediately verify one question's selected answers for Practice Mode."""
    question = (
        db.query(Question)
        .options(joinedload(Question.exam))
        .filter(Question.id == payload.question_id, Question.exam_id == exam_id)
        .first()
    )
    if question is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy câu hỏi thuộc bộ đề này.",
        )
    if question.exam is not None:
        _assert_can_view_exam(question.exam, actor)

    correct_answers = sorted(
        {str(a).strip().upper() for a in (question.correct_answers_json or [])}
    )
    user_selected = sorted({str(a).strip().upper() for a in payload.selected if str(a).strip()})
    is_correct = bool(correct_answers) and (user_selected == correct_answers)

    return CheckAnswerResponse(
        is_correct=is_correct,
        correct_answers=correct_answers,
        explanation=question.explanation,
    )


@router.get("/exams/{exam_id}/study", response_model=ExamStudyResponse)
def get_exam_study_materials(
    exam_id: int,
    limit: Optional[int] = Query(default=None, ge=1, le=500),
    shuffle: bool = Query(default=True),
    actor: object = Depends(get_optional_actor),
    db: Session = Depends(get_db),
):
    """Return questions with correct_answers and explanation for Study Mode (Flashcard / Practice)."""
    exam = (
        db.query(Exam)
        .options(joinedload(Exam.questions))
        .filter(Exam.id == exam_id)
        .first()
    )
    if exam is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy bộ đề thi.",
        )
    _assert_can_view_exam(exam, actor)

    pool = sorted(exam.questions, key=lambda q: q.order_index)
    if shuffle:
        pool = list(pool)
        random.shuffle(pool)
    if limit is not None:
        pool = pool[:limit]

    items = [
        StudyQuestionItem(
            id=q.id,
            order_index=q.order_index,
            content=q.content,
            options_json=q.options_json,
            question_type=q.question_type,  # type: ignore[arg-type]
            correct_answers=sorted(
                {str(a).strip().upper() for a in (q.correct_answers_json or [])}
            ),
            explanation=q.explanation,
            image_data=q.image_data,
        )
        for q in pool
    ]

    return ExamStudyResponse(
        id=exam.id,
        title=exam.title,
        description=exam.description,
        subject=exam.subject,
        tags=exam.tags,
        visibility=(exam.visibility or "public"),  # type: ignore[arg-type]
        total_questions=len(exam.questions),
        study_count=len(items),
        questions=items,
    )


def _assert_can_manage_exam(exam: Exam, actor: object) -> None:
    """Allow super-admin (ADMIN_ACTOR) or the exact owner_id of the exam; raise 403 otherwise."""
    if actor is ADMIN_ACTOR or getattr(actor, "is_admin", False) is True:
        return
    if isinstance(actor, User) and exam.owner_id is not None and exam.owner_id == actor.id:
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Bạn không có quyền chỉnh sửa hoặc xóa bộ đề của người khác.",
    )


@router.put("/exams/{exam_id}", response_model=ExamSummary)
def update_exam(
    exam_id: int,
    payload: ExamUpdateRequest,
    _current_user: object = Depends(require_admin_or_user),
    db: Session = Depends(get_db),
):
    """Update exam metadata (title, description, subject, tags) for owner or Admin."""
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if exam is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy bộ đề thi.",
        )
    _assert_can_manage_exam(exam, _current_user)

    fields_set = payload.model_fields_set
    if "title" in fields_set and payload.title is not None:
        exam.title = payload.title
    if "description" in fields_set:
        exam.description = _normalize_optional_text(payload.description)
    if "subject" in fields_set:
        exam.subject = _normalize_optional_text(payload.subject)
    if "tags" in fields_set:
        exam.tags = _normalize_tags(payload.tags)
    if "visibility" in fields_set and payload.visibility is not None:
        exam.visibility = _normalize_visibility(payload.visibility, _current_user)

    db.commit()
    db.refresh(exam)
    return exam


@router.delete("/exams/{exam_id}", response_model=MessageResponse)
def delete_exam(
    exam_id: int,
    _current_user: object = Depends(require_admin_or_user),
    db: Session = Depends(get_db),
):
    """Delete an exam and its cascade-linked questions/attempts (owner or Admin only)."""
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if exam is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy bộ đề thi.",
        )
    _assert_can_manage_exam(exam, _current_user)

    db.delete(exam)
    db.commit()
    return MessageResponse(message="Đã xóa bộ đề thi thành công.")


@router.put("/questions/{question_id}", response_model=StudyQuestionItem)
def update_question(
    question_id: int,
    payload: QuestionUpdateRequest,
    _current_user: object = Depends(require_admin_or_user),
    db: Session = Depends(get_db),
):
    """Update a question's content, options, correct answers, and explanation (owner or Admin only)."""
    question = db.query(Question).options(joinedload(Question.exam)).filter(Question.id == question_id).first()
    if question is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy câu hỏi.",
        )
    if question.exam is not None:
        _assert_can_manage_exam(question.exam, _current_user)

    missing_keys = [ans for ans in payload.correct_answers_json if ans not in payload.options_json]
    if missing_keys:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Đáp án đúng ({', '.join(missing_keys)}) không tồn tại trong danh sách phương án.",
        )

    question.content = payload.content
    question.options_json = payload.options_json
    question.correct_answers_json = payload.correct_answers_json
    question.question_type = "multiple" if len(payload.correct_answers_json) >= 2 else "single"
    question.explanation = _normalize_optional_text(payload.explanation)
    if "image_data" in payload.model_fields_set:
        try:
            question.image_data = normalize_and_validate_image_data(payload.image_data)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

    db.commit()
    db.refresh(question)
    return StudyQuestionItem(
        id=question.id,
        order_index=question.order_index,
        content=question.content,
        options_json=question.options_json,
        question_type=question.question_type,  # type: ignore[arg-type]
        correct_answers=list(question.correct_answers_json or []),
        explanation=question.explanation,
        image_data=question.image_data,
    )


@router.delete("/questions/{question_id}")
def delete_question(
    question_id: int,
    _current_user: object = Depends(require_admin_or_user),
    db: Session = Depends(get_db),
):
    """Delete a single question and recalculate parent exam's total_questions (owner or Admin only)."""
    question = db.query(Question).options(joinedload(Question.exam)).filter(Question.id == question_id).first()
    if question is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy câu hỏi.",
        )
    if question.exam is not None:
        _assert_can_manage_exam(question.exam, _current_user)

    exam_id = question.exam_id
    db.delete(question)
    db.flush()

    remaining = db.query(Question).filter(Question.exam_id == exam_id).count()
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if exam is not None:
        exam.total_questions = remaining

    db.commit()
    return {
        "message": "Đã xóa câu hỏi khỏi bộ đề.",
        "question_id": question_id,
        "exam_id": exam_id,
        "total_questions": remaining,
    }


def _normalize_question_dedup_key(content: str) -> str:
    return " ".join((content or "").strip().lower().split())


@router.post("/exams/mix", response_model=MixExamResponse, status_code=status.HTTP_201_CREATED)
def mix_exams(
    payload: MixExamRequest,
    actor: object = Depends(get_optional_actor),
    db: Session = Depends(get_db),
):
    """Mix random questions across multiple source exams with visibility check & optional deduplication."""
    visibility = _normalize_visibility(payload.visibility, actor)
    owner_id = actor.id if isinstance(actor, User) else None

    selected_questions: list[Question] = []
    seen_content_keys: set[str] = set()
    deduplicated_count = 0
    source_titles: list[str] = []

    for src in payload.sources:
        src_exam = (
            db.query(Exam)
            .options(joinedload(Exam.questions))
            .filter(Exam.id == src.exam_id)
            .first()
        )
        if src_exam is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy bộ đề nguồn ID #{src.exam_id}.",
            )
        _assert_can_view_exam(src_exam, actor)
        source_titles.append(src_exam.title)

        pool = list(src_exam.questions or [])
        random.shuffle(pool)

        taken = 0
        for q in pool:
            if taken >= src.count:
                break
            if payload.deduplicate:
                key = _normalize_question_dedup_key(q.content)
                if key in seen_content_keys:
                    deduplicated_count += 1
                    continue
                seen_content_keys.add(key)
            selected_questions.append(q)
            taken += 1

    if not selected_questions:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Không lấy được câu hỏi nào từ các bộ đề nguồn đã chọn.",
        )

    random.shuffle(selected_questions)

    if not payload.save_as_exam:
        public_qs = [
            QuestionPublic(
                id=q.id,
                order_index=idx,
                content=q.content,
                options_json=dict(q.options_json or {}),
                question_type=q.question_type,  # type: ignore[arg-type]
                image_data=q.image_data,
            )
            for idx, q in enumerate(selected_questions, start=1)
        ]
        return MixExamResponse(
            exam_id=None,
            title=payload.title,
            subject=_normalize_optional_text(payload.subject),
            visibility=visibility,  # type: ignore[arg-type]
            total_questions=len(public_qs),
            deduplicated_count=deduplicated_count,
            saved=False,
            questions=public_qs,
        )

    parsed_qs = [
        ParsedQuestion(
            order_index=idx,
            content=q.content,
            options_json=dict(q.options_json or {}),
            question_type=q.question_type,
            correct_answers_json=sorted({str(a).strip().upper() for a in (q.correct_answers_json or [])}),
            explanation=q.explanation,
            image_data=q.image_data,
        )
        for idx, q in enumerate(selected_questions, start=1)
    ]
    desc = f"Đề trộn tổng hợp từ {len(source_titles)} bộ đề ({len(parsed_qs)} câu)."
    parsed_exam = ParsedExam(
        title=payload.title,
        description=desc,
        questions=parsed_qs,
        warnings=[],
    )
    saved_exams = save_parsed_exams(
        db,
        [parsed_exam],
        subject=_normalize_optional_text(payload.subject),
        tags="Trộn đề liên chương",
        owner_id=owner_id,
        visibility=visibility,
    )
    created = saved_exams[0]
    created_qs = (
        db.query(Question)
        .filter(Question.exam_id == created.id)
        .order_by(Question.order_index.asc())
        .all()
    )
    return MixExamResponse(
        exam_id=created.id,
        title=created.title,
        subject=created.subject,
        visibility=(created.visibility or "public"),  # type: ignore[arg-type]
        total_questions=created.total_questions,
        deduplicated_count=deduplicated_count,
        saved=True,
        questions=[
            QuestionPublic(
                id=q.id,
                order_index=q.order_index,
                content=q.content,
                options_json=dict(q.options_json or {}),
                question_type=q.question_type,  # type: ignore[arg-type]
            )
            for q in created_qs
        ],
    )


@router.get("/exams/{exam_id}/export")
def export_exam(
    exam_id: int,
    format: str = Query(default="docx", description="Định dạng xuất: docx hoặc pdf"),
    include_answers: bool = Query(default=False, description="Kèm đáp án đúng và giải thích"),
    actor: object = Depends(get_optional_actor),
    db: Session = Depends(get_db),
):
    """Export an exam to print-ready .docx or Vietnamese-safe .pdf respecting visibility."""
    fmt = (format or "docx").strip().lower()
    if fmt not in ("docx", "pdf"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Định dạng xuất không hợp lệ (chỉ hỗ trợ 'docx' hoặc 'pdf').",
        )

    exam = (
        db.query(Exam)
        .options(joinedload(Exam.questions))
        .filter(Exam.id == exam_id)
        .first()
    )
    if exam is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy bộ đề thi.",
        )
    _assert_can_view_exam(exam, actor)

    questions = sorted(exam.questions or [], key=lambda q: q.order_index)
    inc_ans = include_answers is True

    if fmt == "docx":
        data = export_exam_to_docx_bytes(exam, questions, include_answers=inc_ans)
        media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    else:
        data = export_exam_to_pdf_bytes(exam, questions, include_answers=inc_ans)
        media_type = "application/pdf"

    filename = make_safe_export_filename(exam.title, fmt)
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/questions/{question_id}/explain", response_model=ExplainQuestionResponse)
def explain_question_with_ai(
    question_id: int,
    payload: Optional[ExplainQuestionRequest] = None,
    request: Request = None,  # type: ignore[assignment]
    actor: object = Depends(get_optional_actor),
    db: Session = Depends(get_db),
):
    """Return cached explanation from DB or call Gemini AI once and cache into questions.explanation."""
    question = (
        db.query(Question)
        .options(joinedload(Question.exam))
        .filter(Question.id == question_id)
        .first()
    )
    if question is None or question.exam is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy câu hỏi.",
        )

    _assert_can_view_exam(question.exam, actor)

    force = bool(payload.force) if payload is not None else False
    is_admin = actor is ADMIN_ACTOR or getattr(actor, "is_admin", False) is True
    if force and not is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Chỉ quản trị viên mới có quyền tạo lại giải thích AI.",
        )

    existing_exp = (question.explanation or "").strip()
    if existing_exp and not force:
        return ExplainQuestionResponse(
            question_id=question.id,
            explanation=existing_exp,
            cached=True,
        )

    generated = generate_question_explanation(
        question_content=question.content,
        options_json=dict(question.options_json or {}),
        correct_answers=list(question.correct_answers_json or []),
        client_ip=extract_client_ip(request),
    )

    question.explanation = generated
    db.commit()
    db.refresh(question)

    return ExplainQuestionResponse(
        question_id=question.id,
        explanation=question.explanation or generated,
        cached=False,
    )
