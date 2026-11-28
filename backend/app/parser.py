from dataclasses import dataclass, field
from io import BytesIO
import re
from typing import Literal, Optional

from docx import Document
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph

SECTION_HEADER_RE = re.compile(r"^(?:PHẦN|Phần)\s+\d+\s*[:\.\-]?\s*.*$", re.IGNORECASE)
QUESTION_START_RE = re.compile(r"^Câu\s+(\d+)\s*[:\.]\s*(.*)$", re.IGNORECASE)
OPTION_LINE_RE = re.compile(r"^([A-F])[\.\)]\s*(.+)$")
OPTION_SPLIT_RE = re.compile(r"(?:\t+|\s{2,})(?=[A-F][\.\)]\s*)")
ANSWER_HEADER_RE = re.compile(r"^(?:BẢNG\s+ĐÁP\s+ÁN|ĐÁP\s+ÁN)\b", re.IGNORECASE)
EXPLANATION_HEADER_RE = re.compile(
    r"^(?:Lưu\s+ý\s+đối\s+chiếu|Lưu\s+ý|Giải\s+thích)\b", re.IGNORECASE
)
EXPLANATION_ITEM_RE = re.compile(
    r"^[•\-\*]?\s*Câu\s+(\d+)\s*[:\.\-]\s*(.+)$", re.IGNORECASE
)
ANSWER_PAIR_TEXT_RE = re.compile(
    r"(?:Câu\s*)?(\d+)\s*[:\.\-\|]\s*([A-Fa-f\*,\s&/]+?)(?=(?:\s+(?:Câu\s*)?\d+\s*[:\.\-\|])|$)",
    re.IGNORECASE,
)


@dataclass
class ParsedQuestion:
    """Validated question ready for persistence."""

    order_index: int
    content: str
    options_json: dict[str, str]
    question_type: Literal["single", "multiple"]
    correct_answers_json: list[str]
    explanation: Optional[str] = None


@dataclass
class ParsedExam:
    """Parsed exam section containing valid questions and skip warnings."""

    title: str
    description: Optional[str] = None
    questions: list[ParsedQuestion] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class _DraftQuestion:
    q_num: int
    content_lines: list[str] = field(default_factory=list)
    options: dict[str, str] = field(default_factory=dict)
    last_option_key: Optional[str] = None


@dataclass
class _SectionBuffer:
    title: str
    description_lines: list[str] = field(default_factory=list)
    drafts: list[_DraftQuestion] = field(default_factory=list)
    answers_map: dict[int, list[str]] = field(default_factory=dict)
    explanations_map: dict[int, list[str]] = field(default_factory=dict)
    zone: str = "description"  # description | questions | answers | explanations
    current_exp_qnum: Optional[int] = None


def normalize_answer_tokens(raw_answer: str) -> list[str]:
    """Normalize an answer cell/string (e.g. 'D*', 'B, D*') -> ['D'] or ['B', 'D']."""
    cleaned = raw_answer.replace("*", " ").strip()
    if not cleaned:
        return []
    tokens = re.split(r"[,;&/\s]+", cleaned)
    letters: list[str] = []
    for token in tokens:
        candidate = token.strip().upper()
        if len(candidate) == 1 and "A" <= candidate <= "F":
            if candidate not in letters:
                letters.append(candidate)
        elif candidate:
            # Reject invalid / unknown tokens like '?' or prose
            return []
    return sorted(letters)


def _extract_docx_blocks(data: bytes) -> list[tuple[str, object]]:
    """Extract paragraphs and tables in exact document order from a .docx payload."""
    doc = Document(BytesIO(data))
    blocks: list[tuple[str, object]] = []
    for child in doc.element.body:
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            text = para.text
            for line in text.splitlines():
                blocks.append(("line", line))
        elif isinstance(child, CT_Tbl):
            table = Table(child, doc)
            rows: list[list[str]] = []
            for row in table.rows:
                rows.append([cell.text.strip() for cell in row.cells])
            blocks.append(("table", rows))
    return blocks


def _extract_text_blocks(text: str) -> list[tuple[str, object]]:
    """Convert raw plain text into line blocks."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return [("line", line) for line in normalized.split("\n")]


def _parse_answer_table_rows(rows: list[list[str]], answers_map: dict[int, list[str]]) -> None:
    """Parse (question_num, answer) pairs from table rows."""
    for row in rows:
        idx = 0
        while idx + 1 < len(row):
            q_cell = row[idx].strip()
            a_cell = row[idx + 1].strip()
            q_match = re.match(r"^(?:Câu\s*)?(\d+)\.?$", q_cell, re.IGNORECASE)
            if q_match:
                q_num = int(q_match.group(1))
                normalized = normalize_answer_tokens(a_cell)
                if normalized:
                    answers_map[q_num] = normalized
            idx += 2


def _parse_answer_text_line(line: str, answers_map: dict[int, list[str]]) -> None:
    """Parse answers from a plain-text line (pipe-delimited, tab-delimited, or key-value pairs)."""
    stripped = line.strip()
    if not stripped:
        return

    if "|" in stripped:
        cells = [c.strip() for c in stripped.split("|")]
        _parse_answer_table_rows([cells], answers_map)
        return

    if "\t" in stripped:
        cells = [c.strip() for c in stripped.split("\t") if c.strip()]
        if len(cells) >= 2 and re.match(r"^(?:Câu\s*)?\d+\.?$", cells[0], re.IGNORECASE):
            _parse_answer_table_rows([cells], answers_map)
            return

    for q_str, ans_str in ANSWER_PAIR_TEXT_RE.findall(stripped):
        normalized = normalize_answer_tokens(ans_str)
        if normalized:
            answers_map[int(q_str)] = normalized


def _parse_option_segments(line: str) -> list[tuple[str, str]]:
    """Split a line starting with an option marker into (key, text) pairs."""
    segments = OPTION_SPLIT_RE.split(line.strip())
    parsed: list[tuple[str, str]] = []
    for seg in segments:
        seg_clean = seg.strip()
        match = OPTION_LINE_RE.match(seg_clean)
        if match:
            parsed.append((match.group(1).upper(), match.group(2).strip()))
    return parsed


def _finalize_section(section: _SectionBuffer) -> ParsedExam:
    """Validate all draft questions in a section against extracted answers & explanations."""
    description = "\n".join(line for line in section.description_lines if line).strip() or None
    valid_questions: list[ParsedQuestion] = []
    warnings: list[str] = []

    for idx, draft in enumerate(section.drafts, start=1):
        content = "\n".join(draft.content_lines).strip()
        if not content or len(draft.options) < 2:
            warnings.append(
                f"Câu {draft.q_num}: thiếu nội dung hoặc có ít hơn 2 phương án trả lời, đã bỏ qua."
            )
            continue

        correct_answers = section.answers_map.get(draft.q_num)
        if not correct_answers:
            warnings.append(
                f"Câu {draft.q_num}: thiếu đáp án trong bảng đáp án, đã bỏ qua."
            )
            continue

        invalid_choices = [ans for ans in correct_answers if ans not in draft.options]
        if invalid_choices:
            warnings.append(
                f"Câu {draft.q_num}: đáp án ({', '.join(correct_answers)}) không khớp phương án ({', '.join(draft.options.keys())}), đã bỏ qua."
            )
            continue

        question_type: Literal["single", "multiple"] = (
            "multiple" if len(correct_answers) >= 2 else "single"
        )
        exp_lines = section.explanations_map.get(draft.q_num, [])
        explanation = "\n".join(exp_lines).strip() or None

        valid_questions.append(
            ParsedQuestion(
                order_index=len(valid_questions) + 1,
                content=content,
                options_json=draft.options,
                question_type=question_type,
                correct_answers_json=correct_answers,
                explanation=explanation,
            )
        )

    return ParsedExam(
        title=section.title,
        description=description,
        questions=valid_questions,
        warnings=warnings,
    )


def _parse_blocks(
    blocks: list[tuple[str, object]], default_title: Optional[str] = None
) -> list[ParsedExam]:
    """Parse sequential line/table blocks into one or more ParsedExam sections."""
    sections: list[_SectionBuffer] = []
    current: Optional[_SectionBuffer] = None
    fallback_title = (default_title or "").strip() or "Đề thi tải lên"

    for kind, payload in blocks:
        if kind == "table":
            rows = payload  # type: ignore[assignment]
            if current is None:
                # Ignore document-level header banner tables before PHẦN 1
                continue
            if current.drafts:
                current.zone = "answers"
                _parse_answer_table_rows(rows, current.answers_map)  # type: ignore[arg-type]
            continue

        raw_line: str = payload  # type: ignore[assignment]
        stripped = raw_line.strip()
        if not stripped:
            continue

        if SECTION_HEADER_RE.match(stripped):
            current = _SectionBuffer(title=stripped)
            sections.append(current)
            continue

        if EXPLANATION_HEADER_RE.match(stripped):
            if current is not None:
                current.zone = "explanations"
                current.current_exp_qnum = None
            continue

        if ANSWER_HEADER_RE.match(stripped):
            if current is not None:
                current.zone = "answers"
            continue

        # Handle explanation lines
        if current is not None and current.zone == "explanations":
            exp_match = EXPLANATION_ITEM_RE.match(stripped)
            if exp_match:
                q_num = int(exp_match.group(1))
                note = exp_match.group(2).strip()
                current.current_exp_qnum = q_num
                current.explanations_map.setdefault(q_num, []).append(note)
            elif current.current_exp_qnum is not None:
                current.explanations_map[current.current_exp_qnum].append(stripped)
            continue

        # Handle answer-key text lines (for .txt / pasted text)
        if current is not None and current.zone == "answers":
            _parse_answer_text_line(raw_line, current.answers_map)
            continue

        # Check for new question start
        q_match = QUESTION_START_RE.match(stripped)
        if q_match:
            if current is None:
                current = _SectionBuffer(title=fallback_title, zone="questions")
                sections.append(current)
            current.zone = "questions"
            q_num = int(q_match.group(1))
            q_first_line = q_match.group(2).strip()
            draft = _DraftQuestion(q_num=q_num)
            if q_first_line:
                draft.content_lines.append(q_first_line)
            current.drafts.append(draft)
            continue

        if current is None:
            # Wait until a section or question starts; ignore cover noise
            continue

        if current.zone == "description":
            current.description_lines.append(stripped)
            continue

        # Inside "questions" zone
        if current.drafts:
            active_draft = current.drafts[-1]
            option_pairs = _parse_option_segments(stripped)
            if option_pairs:
                for opt_key, opt_text in option_pairs:
                    active_draft.options[opt_key] = opt_text
                    active_draft.last_option_key = opt_key
            elif active_draft.options and active_draft.last_option_key:
                # Continuation line of an option
                active_draft.options[active_draft.last_option_key] += f"\n{stripped}"
            else:
                # Preserve indentation for multi-line code snippets in question content
                active_draft.content_lines.append(raw_line.rstrip())

    parsed_exams = [_finalize_section(sec) for sec in sections]
    # Apply custom title if user supplied one and there is only a single section
    if default_title and len(parsed_exams) == 1 and parsed_exams[0].title == fallback_title:
        parsed_exams[0].title = default_title.strip()
    return parsed_exams


def parse_docx_bytes(data: bytes, default_title: Optional[str] = None) -> list[ParsedExam]:
    """Parse a .docx byte buffer into ParsedExam objects."""
    blocks = _extract_docx_blocks(data)
    return _parse_blocks(blocks, default_title=default_title)


def parse_text(text: str, default_title: Optional[str] = None) -> list[ParsedExam]:
    """Parse raw plain text (.txt or pasted input) into ParsedExam objects."""
    blocks = _extract_text_blocks(text)
    return _parse_blocks(blocks, default_title=default_title)
