from datetime import datetime
import re
from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
VisibilityLiteral = Literal["public", "unlisted", "private"]


class ExamSummary(BaseModel):
    """Public summary metadata for an exam."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    description: Optional[str] = None
    subject: Optional[str] = None
    tags: Optional[str] = None
    owner_id: Optional[int] = None
    visibility: VisibilityLiteral = "public"
    total_questions: int
    created_at: datetime


class QuestionPublic(BaseModel):
    """Question schema exposed during active exam session (NFR-03: hides answers & explanations)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    order_index: int
    content: str
    options_json: dict[str, str]
    question_type: Literal["single", "multiple"]
    image_data: Optional[str] = None


class ExamDetailResponse(BaseModel):
    """Exam payload returned by GET /api/exams/{id} without correct answers."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    description: Optional[str] = None
    subject: Optional[str] = None
    tags: Optional[str] = None
    owner_id: Optional[int] = None
    visibility: VisibilityLiteral = "public"
    total_questions: int
    created_at: datetime
    questions: list[QuestionPublic]


class UploadedExamItem(BaseModel):
    """Summary of one exam section created from an upload."""

    exam_id: int
    title: str
    description: Optional[str] = None
    subject: Optional[str] = None
    tags: Optional[str] = None
    owner_id: Optional[int] = None
    visibility: VisibilityLiteral = "public"
    total_questions: int
    warnings: list[str] = Field(default_factory=list)


class ExamUploadResponse(BaseModel):
    """Response returned by POST /api/exams/upload."""

    exam_id: int
    title: str
    total_questions: int
    warnings: list[str] = Field(default_factory=list)
    exams: list[UploadedExamItem] = Field(default_factory=list)


class ExamSubmitRequest(BaseModel):
    """Request payload for submitting answers to an exam."""

    user_answers_json: dict[str, list[str]] = Field(default_factory=dict)
    question_ids: Optional[list[int]] = Field(
        default=None,
        description="Optional subset of question IDs when grading a retry-wrong session.",
    )
    duration_seconds: Optional[int] = Field(
        default=None,
        ge=0,
        description="Optional elapsed duration in seconds.",
    )

    @field_validator("user_answers_json", mode="before")
    @classmethod
    def normalize_user_answers(cls, value: Any) -> dict[str, list[str]]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("user_answers_json must be an object mapping question IDs to selected option keys.")

        normalized: dict[str, list[str]] = {}
        for raw_qid, raw_choices in value.items():
            qid_str = str(raw_qid).strip()
            if isinstance(raw_choices, str):
                choices = [c.strip().upper() for c in raw_choices.split(",") if c.strip()]
            elif isinstance(raw_choices, list):
                choices = [str(c).strip().upper() for c in raw_choices if str(c).strip()]
            else:
                raise ValueError(f"Invalid answer format for question {qid_str}.")
            # Deduplicate while keeping sorted order
            normalized[qid_str] = sorted(set(choices))
        return normalized


class QuestionResultDetail(BaseModel):
    """Detailed grading result for a single question."""

    question_id: int
    order_index: int
    content: str
    options_json: dict[str, str]
    question_type: Literal["single", "multiple"]
    user_answers: list[str]
    correct_answers: list[str]
    is_correct: bool
    explanation: Optional[str] = None
    image_data: Optional[str] = None


class AttemptResultResponse(BaseModel):
    """Full graded attempt response for POST /api/exams/{id}/submit and GET /api/attempts/{id}."""

    id: int
    exam_id: int
    exam_title: str
    score: float
    correct_count: int
    total_questions: int
    wrong_question_ids: list[int]
    duration_seconds: Optional[int] = None
    details: list[QuestionResultDetail]
    created_at: datetime


class CheckAnswerRequest(BaseModel):
    """Request payload for checking a single question in Practice Mode."""

    question_id: int
    selected: list[str] = Field(default_factory=list)

    @field_validator("selected", mode="before")
    @classmethod
    def normalize_selected(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            items = [c.strip().upper() for c in value.split(",") if c.strip()]
        elif isinstance(value, list):
            items = [str(c).strip().upper() for c in value if str(c).strip()]
        else:
            raise ValueError("selected must be a list of option keys.")
        return sorted(set(items))


class CheckAnswerResponse(BaseModel):
    """Immediate feedback payload for Practice Mode check-answer."""

    is_correct: bool
    correct_answers: list[str]
    explanation: Optional[str] = None


class StudyQuestionItem(BaseModel):
    """Question schema including correct_answers and explanation for Study Mode (Flashcard / Practice)."""

    id: int
    order_index: int
    content: str
    options_json: dict[str, str]
    question_type: Literal["single", "multiple"]
    correct_answers: list[str]
    explanation: Optional[str] = None
    image_data: Optional[str] = None


class ExamStudyResponse(BaseModel):
    """Response payload for GET /api/exams/{exam_id}/study."""

    id: int
    title: str
    description: Optional[str] = None
    subject: Optional[str] = None
    tags: Optional[str] = None
    visibility: VisibilityLiteral = "public"
    total_questions: int
    study_count: int
    questions: list[StudyQuestionItem]


class ExamUpdateRequest(BaseModel):
    """Request payload for updating an exam's metadata."""

    title: Optional[str] = Field(default=None, min_length=1, max_length=255)
    description: Optional[str] = None
    subject: Optional[str] = Field(default=None, max_length=255)
    tags: Optional[str] = Field(default=None, max_length=500)
    visibility: Optional[VisibilityLiteral] = None


class PreviewQuestionItem(BaseModel):
    """Single parsed question returned by POST /api/exams/parse-preview."""

    order_index: int
    content: str
    options: dict[str, str]
    question_type: Literal["single", "multiple"]
    correct_answers: list[str] = Field(default_factory=list)
    explanation: Optional[str] = None
    image_data: Optional[str] = None
    needs_review: bool = False
    warning_reason: Optional[str] = None


class ParsePreviewPart(BaseModel):
    """One parsed exam section returned inside parse-preview."""

    title: str
    description: Optional[str] = None
    questions: list[PreviewQuestionItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    review_count: int = 0


class ParsePreviewResponse(BaseModel):
    """Non-persisting preview response for POST /api/exams/parse-preview."""

    suggested_title: str
    parts: list[ParsePreviewPart] = Field(default_factory=list)
    questions: list[PreviewQuestionItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    total_questions: int = 0
    review_count: int = 0
    used_ai: bool = False


class AiFixQuestionInput(BaseModel):
    """Single broken/incomplete question sent to Surgical AI repair."""

    index: int = Field(ge=0)
    content: str
    options: dict[str, str] = Field(default_factory=dict)
    correct_answers: list[str] = Field(default_factory=list)
    explanation: Optional[str] = None
    warning_reason: Optional[str] = None


class AiFixQuestionsRequest(BaseModel):
    """Request payload for POST /api/exams/ai-fix-questions (Surgical AI)."""

    questions: list[AiFixQuestionInput] = Field(min_length=1, max_length=40)
    raw_context: Optional[str] = None


class AiFixQuestionOutput(BaseModel):
    """Repaired question returned by Surgical AI."""

    index: int
    content: str
    options: dict[str, str] = Field(default_factory=dict)
    question_type: Literal["single", "multiple"] = "single"
    correct_answers: list[str] = Field(default_factory=list)
    explanation: Optional[str] = None
    needs_review: bool = False
    warning_reason: Optional[str] = None


class AiFixQuestionsResponse(BaseModel):
    """Response payload for POST /api/exams/ai-fix-questions."""

    fixed_questions: list[AiFixQuestionOutput] = Field(default_factory=list)
    cached: bool = False


class FromPreviewQuestionInput(BaseModel):
    """Validated question payload submitted from the preview editor."""

    content: str = Field(min_length=1)
    options: dict[str, str]
    correct_answers: list[str]
    explanation: Optional[str] = None
    image_data: Optional[str] = None

    @field_validator("content")
    @classmethod
    def clean_preview_content(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Nội dung câu hỏi không được để trống.")
        return cleaned

    @field_validator("options")
    @classmethod
    def clean_preview_options(cls, v: dict[str, str]) -> dict[str, str]:
        cleaned: dict[str, str] = {}
        for k, val in (v or {}).items():
            key = str(k).strip().upper()
            text_val = str(val or "").strip()
            if key and text_val:
                cleaned[key] = text_val
        if len(cleaned) < 2:
            raise ValueError("Mỗi câu hỏi phải có ít nhất 2 phương án trả lời.")
        return cleaned

    @field_validator("correct_answers", mode="before")
    @classmethod
    def clean_preview_answers(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            items = [c.strip().upper() for c in v.split(",") if c.strip()]
        elif isinstance(v, list):
            items = [str(c).strip().upper() for c in v if str(c).strip()]
        else:
            raise ValueError("Đáp án đúng không hợp lệ.")
        unique = sorted(set(items))
        if not unique:
            raise ValueError("Mỗi câu hỏi phải chọn ít nhất 1 đáp án đúng.")
        return unique


class FromPreviewExamRequest(BaseModel):
    """Request payload for saving a reviewed exam via POST /api/exams/from-preview."""

    title: str = Field(min_length=1, max_length=255)
    description: Optional[str] = None
    subject: Optional[str] = Field(default=None, max_length=255)
    tags: Optional[str] = Field(default=None, max_length=500)
    visibility: VisibilityLiteral = "public"
    questions: list[FromPreviewQuestionInput] = Field(min_length=1)

    @field_validator("title")
    @classmethod
    def clean_exam_title(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Tên bộ đề không được để trống.")
        return cleaned

    @field_validator("title")
    @classmethod
    def clean_title(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Tên bộ đề không được để trống.")
        return cleaned


class QuestionUpdateRequest(BaseModel):
    """Request payload for editing a question's content, options, correct answers, and explanation."""

    content: str = Field(min_length=1)
    options_json: dict[str, str]
    correct_answers_json: list[str]
    explanation: Optional[str] = None
    image_data: Optional[str] = None

    @field_validator("content")
    @classmethod
    def clean_content(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Nội dung câu hỏi không được để trống.")
        return cleaned

    @field_validator("options_json")
    @classmethod
    def validate_options(cls, v: dict[str, str]) -> dict[str, str]:
        cleaned: dict[str, str] = {}
        for k, val in (v or {}).items():
            key = str(k).strip().upper()
            text_val = str(val or "").strip()
            if key and text_val:
                cleaned[key] = text_val
        if len(cleaned) < 2:
            raise ValueError("Câu hỏi phải có ít nhất 2 phương án trả lời hợp lệ.")
        return cleaned

    @field_validator("correct_answers_json", mode="before")
    @classmethod
    def normalize_correct(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            items = [c.strip().upper() for c in v.split(",") if c.strip()]
        elif isinstance(v, list):
            items = [str(c).strip().upper() for c in v if str(c).strip()]
        else:
            raise ValueError("Danh sách đáp án đúng không hợp lệ.")
        unique = sorted(set(items))
        if not unique:
            raise ValueError("Phải chọn ít nhất 1 đáp án đúng.")
        return unique


def _validate_email_value(value: str) -> str:
    cleaned = str(value or "").strip().lower()
    if not EMAIL_RE.match(cleaned):
        raise ValueError("Địa chỉ email không hợp lệ.")
    return cleaned


class RegisterRequest(BaseModel):
    """Request payload for registering a new user account."""

    email: str
    full_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=6, max_length=128)

    @field_validator("email")
    @classmethod
    def check_email(cls, v: str) -> str:
        return _validate_email_value(v)

    @field_validator("full_name")
    @classmethod
    def check_full_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Họ tên không được để trống.")
        return cleaned


class VerifyOTPRequest(BaseModel):
    """Request payload for verifying a 6-digit email OTP."""

    email: str
    otp_code: str = Field(min_length=6, max_length=6)

    @field_validator("email")
    @classmethod
    def check_email(cls, v: str) -> str:
        return _validate_email_value(v)

    @field_validator("otp_code")
    @classmethod
    def check_otp(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned.isdigit() or len(cleaned) != 6:
            raise ValueError("Mã OTP phải gồm đúng 6 chữ số.")
        return cleaned


class ResendOTPRequest(BaseModel):
    """Request payload for resending a 6-digit email OTP."""

    email: str

    @field_validator("email")
    @classmethod
    def check_email(cls, v: str) -> str:
        return _validate_email_value(v)


class LoginRequest(BaseModel):
    """Request payload for email/password login."""

    email: str
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def check_email(cls, v: str) -> str:
        return _validate_email_value(v)


class UserPublic(BaseModel):
    """Public user profile returned by auth endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    full_name: str
    google_id: Optional[str] = None
    avatar_url: Optional[str] = None
    is_verified: bool
    created_at: datetime


class AuthConfigResponse(BaseModel):
    """Public auth configuration exposed to the frontend."""

    google_client_id: str


class GoogleLoginRequest(BaseModel):
    """Request payload containing the Google Sign-In ID token."""

    credential: str = Field(min_length=10)


class ForgotPasswordRequest(BaseModel):
    """Request payload for initiating password reset via email OTP."""

    email: str

    @field_validator("email")
    @classmethod
    def check_email(cls, v: str) -> str:
        return _validate_email_value(v)


class ResetPasswordRequest(BaseModel):
    """Request payload for verifying OTP and setting a new password."""

    email: str
    otp_code: str = Field(min_length=6, max_length=6)
    new_password: str = Field(min_length=6, max_length=128)

    @field_validator("email")
    @classmethod
    def check_email(cls, v: str) -> str:
        return _validate_email_value(v)

    @field_validator("otp_code")
    @classmethod
    def check_otp(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned.isdigit() or len(cleaned) != 6:
            raise ValueError("Mã OTP phải gồm đúng 6 chữ số.")
        return cleaned


class MessageResponse(BaseModel):
    """Simple confirmation message response."""

    message: str


class AuthTokenResponse(BaseModel):
    """JWT authentication response with user profile."""

    access_token: str
    token_type: str = "bearer"
    user: UserPublic


class OTPResponse(BaseModel):
    """Response confirming an OTP dispatch."""

    message: str
    email: str
    expires_in_seconds: int


class HistoryAttemptItem(BaseModel):
    """Summary of a user's past exam attempt."""

    attempt_id: int
    exam_id: int
    exam_title: str
    score: float
    correct_count: int
    total_questions: int
    duration_seconds: Optional[int] = None
    submitted_at: datetime


# ==================== CROWDSOURCED QUESTION REPORTS ====================
ReportStatusLiteral = Literal["pending", "resolved", "dismissed"]


class QuestionReportCreateRequest(BaseModel):
    """Payload to report a question/answer issue (guest or authenticated)."""

    exam_id: int
    question_id: int
    suggested_answers: Optional[list[str]] = None
    reason: str = Field(min_length=3, max_length=1500)
    reporter_name: Optional[str] = Field(default=None, max_length=255)


class QuestionReportResponse(BaseModel):
    """Confirmation response after creating a question report."""

    id: int
    exam_id: int
    question_id: int
    reporter_name: Optional[str] = None
    suggested_answers: list[str] = Field(default_factory=list)
    reason: str
    status: ReportStatusLiteral = "pending"
    created_at: datetime


class AdminQuestionReportItem(BaseModel):
    """Detailed report item returned to Admin for 1-click review & approval."""

    id: int
    exam_id: int
    exam_title: str
    question_id: int
    question_order_index: int
    question_content: str
    question_options: dict[str, str]
    current_correct_answers: list[str]
    current_explanation: Optional[str] = None
    suggested_answers: list[str] = Field(default_factory=list)
    reason: str
    reporter_name: str
    status: ReportStatusLiteral
    created_at: datetime


class AdminReportApproveRequest(BaseModel):
    """Optional overrides when Admin approves a question report."""

    correct_answers: Optional[list[str]] = None
    explanation: Optional[str] = None


# ==================== CROSS-CHAPTER EXAM MIXER ====================
class MixSourceItem(BaseModel):
    """One source exam and how many random questions to draw from it."""

    exam_id: int
    count: int = Field(ge=1, le=500)


class MixExamRequest(BaseModel):
    """Request payload for mixing questions across multiple chapters/exams."""

    title: str = Field(min_length=1, max_length=255)
    subject: Optional[str] = Field(default=None, max_length=255)
    visibility: VisibilityLiteral = "public"
    sources: list[MixSourceItem] = Field(min_length=1)
    deduplicate: bool = True
    save_as_exam: bool = True

    @field_validator("title")
    @classmethod
    def clean_mix_title(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Tên bộ đề tổng hợp không được để trống.")
        return cleaned


class MixExamResponse(BaseModel):
    """Result of cross-chapter exam mixing."""

    exam_id: Optional[int] = None
    title: str
    subject: Optional[str] = None
    visibility: VisibilityLiteral = "public"
    total_questions: int
    deduplicated_count: int = 0
    saved: bool = True
    questions: list[QuestionPublic] = Field(default_factory=list)


# ==================== AI EXPLANATION (ON-DEMAND WITH DB CACHE) ====================
class ExplainQuestionRequest(BaseModel):
    """Optional request body for POST /api/questions/{id}/explain."""

    force: bool = False


class ExplainQuestionResponse(BaseModel):
    """Response payload for AI question explanation."""

    question_id: int
    explanation: str
    cached: bool = False


# ==================== COLLECTIONS / STUDY SETS ====================
class CollectionCreateRequest(BaseModel):
    """Request payload for creating a Subject Collection (Study Set)."""

    title: str = Field(min_length=1, max_length=255)
    description: Optional[str] = None
    subject: Optional[str] = Field(default=None, max_length=255)
    visibility: VisibilityLiteral = "unlisted"
    exam_ids: list[int] = Field(min_length=1)

    @field_validator("title")
    @classmethod
    def clean_collection_title(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Tên gói môn học không được để trống.")
        return cleaned


class CollectionUpdateRequest(BaseModel):
    """Request payload for updating a Collection's metadata and/or ordered exam list."""

    title: Optional[str] = Field(default=None, min_length=1, max_length=255)
    description: Optional[str] = None
    subject: Optional[str] = Field(default=None, max_length=255)
    visibility: Optional[VisibilityLiteral] = None
    exam_ids: Optional[list[int]] = None

    @field_validator("title")
    @classmethod
    def clean_update_title(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Tên gói môn học không được để trống.")
        return cleaned


class CollectionSummary(BaseModel):
    """Summary metadata for a Collection displayed in list/cards."""

    id: int
    title: str
    description: Optional[str] = None
    subject: Optional[str] = None
    owner_id: Optional[int] = None
    owner_name: Optional[str] = None
    visibility: VisibilityLiteral = "public"
    exam_count: int = 0
    total_questions: int = 0
    created_at: datetime


class CollectionDetailResponse(CollectionSummary):
    """Full Collection detail with ordered exams for /collection/:id."""

    exams: list[ExamSummary] = Field(default_factory=list)


class CollectionAddItemsRequest(BaseModel):
    """Request payload for appending one or more exams to an existing Collection."""

    exam_ids: list[int] = Field(min_length=1)


class AdminCollectionItem(CollectionSummary):
    """Collection row returned to the Admin Workspace with owner email."""

    owner_email: Optional[str] = None
