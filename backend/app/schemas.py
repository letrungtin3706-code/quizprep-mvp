from datetime import datetime
from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator


class ExamSummary(BaseModel):
    """Public summary metadata for an exam."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    description: Optional[str] = None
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


class ExamDetailResponse(BaseModel):
    """Exam payload returned by GET /api/exams/{id} without correct answers."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    description: Optional[str] = None
    total_questions: int
    created_at: datetime
    questions: list[QuestionPublic]


class UploadedExamItem(BaseModel):
    """Summary of one exam section created from an upload."""

    exam_id: int
    title: str
    description: Optional[str] = None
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


class AttemptResultResponse(BaseModel):
    """Full graded attempt response for POST /api/exams/{id}/submit and GET /api/attempts/{id}."""

    id: int
    exam_id: int
    exam_title: str
    score: float
    correct_count: int
    total_questions: int
    wrong_question_ids: list[int]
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


class ExamStudyResponse(BaseModel):
    """Response payload for GET /api/exams/{exam_id}/study."""

    id: int
    title: str
    description: Optional[str] = None
    total_questions: int
    study_count: int
    questions: list[StudyQuestionItem]
