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
OPTION_LINE_RE = re.compile(r"^(\*?)([A-F])(\*?)[\.\)]\s*(.+)$")
OPTION_SPLIT_RE = re.compile(r"(?:\t+|\s{2,})(?=\*?[A-F]\*?[\.\)]\s*)")
INLINE_ANSWER_RE = re.compile(r"^Đáp\s+án(?:\s+đúng)?\s*[:\-]\s*(.+)$", re.IGNORECASE)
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
class _StyledSpan:
    start: int
    end: int
    underline: bool = False
    color_or_hl: bool = False
    bold: bool = False


@dataclass
class _LineBlock:
    text: str
    spans: list[_StyledSpan] = field(default_factory=list)


@dataclass
class _OptionStyleFlags:
    underline: bool = False
    color_or_hl: bool = False
    bold: bool = False
    content_bold: bool = False


@dataclass
class _DraftQuestion:
    q_num: int
    content_lines: list[str] = field(default_factory=list)
    options: dict[str, str] = field(default_factory=dict)
    option_styles: dict[str, _OptionStyleFlags] = field(default_factory=dict)
    star_answers: list[str] = field(default_factory=list)
    inline_answers: list[str] = field(default_factory=list)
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


def _run_style_flags(run) -> tuple[bool, bool, bool]:
    """Extract (underline, color_or_highlight, bold) from a python-docx Run."""
    underline = bool(run.underline)
    highlight = run.font.highlight_color is not None
    non_black_color = False
    if run.font.color is not None and run.font.color.rgb is not None:
        rgb_hex = str(run.font.color.rgb).strip().upper()
        if rgb_hex and rgb_hex not in ("000000", "AUTO"):
            non_black_color = True
    bold = bool(run.bold)
    return underline, (highlight or non_black_color), bold


def _extract_paragraph_line_blocks(para: Paragraph) -> list[_LineBlock]:
    """Split a docx Paragraph into logical _LineBlock items while preserving run style offsets."""
    lines: list[_LineBlock] = []
    cur_text_parts: list[str] = []
    cur_spans: list[_StyledSpan] = []
    cur_len = 0

    for run in para.runs:
        r_text = run.text or ""
        if not r_text:
            continue
        underline, color_or_hl, bold = _run_style_flags(run)
        parts = r_text.split("\n")
        for idx, part in enumerate(parts):
            if idx > 0:
                lines.append(_LineBlock(text="".join(cur_text_parts), spans=cur_spans))
                cur_text_parts = []
                cur_spans = []
                cur_len = 0
            if part:
                start = cur_len
                end = start + len(part)
                cur_text_parts.append(part)
                if underline or color_or_hl or bold:
                    cur_spans.append(
                        _StyledSpan(
                            start=start,
                            end=end,
                            underline=underline,
                            color_or_hl=color_or_hl,
                            bold=bold,
                        )
                    )
                cur_len = end

    lines.append(_LineBlock(text="".join(cur_text_parts), spans=cur_spans))
    return lines


def _extract_docx_blocks(data: bytes) -> list[tuple[str, object]]:
    """Extract styled line blocks and tables in exact document order from a .docx payload."""
    doc = Document(BytesIO(data))
    blocks: list[tuple[str, object]] = []
    for child in doc.element.body:
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            for line_block in _extract_paragraph_line_blocks(para):
                blocks.append(("line", line_block))
        elif isinstance(child, CT_Tbl):
            table = Table(child, doc)
            rows: list[list[str]] = []
            for row in table.rows:
                rows.append([cell.text.strip() for cell in row.cells])
            blocks.append(("table", rows))
    return blocks


def _extract_text_blocks(text: str) -> list[tuple[str, object]]:
    """Convert raw plain text into unstyled _LineBlock blocks."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return [("line", _LineBlock(text=line)) for line in normalized.split("\n")]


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


def _collect_span_flags(
    line_block: _LineBlock,
    seg_start: int,
    seg_end: int,
    content_start: Optional[int] = None,
) -> _OptionStyleFlags:
    """Aggregate style flags for non-whitespace characters inside [seg_start, seg_end)."""
    flags = _OptionStyleFlags()
    raw = line_block.text
    for span in line_block.spans:
        ov_start = max(seg_start, span.start)
        ov_end = min(seg_end, span.end)
        if ov_start >= ov_end:
            continue
        if not any(not ch.isspace() for ch in raw[ov_start:ov_end]):
            continue
        if span.underline:
            flags.underline = True
        if span.color_or_hl:
            flags.color_or_hl = True
        if span.bold:
            flags.bold = True
            if content_start is not None:
                c_start = max(content_start, span.start)
                if c_start < ov_end and any(not ch.isspace() for ch in raw[c_start:ov_end]):
                    flags.content_bold = True
    return flags


def _parse_option_segments(
    line_block: _LineBlock,
) -> list[tuple[str, str, bool, _OptionStyleFlags]]:
    """Split a line into (key, clean_text, has_star, style_flags) option tuples."""
    raw = line_block.text
    stripped = raw.strip()
    if not stripped:
        return []

    leading_offset = len(raw) - len(raw.lstrip())
    split_matches = list(OPTION_SPLIT_RE.finditer(stripped))

    boundaries: list[tuple[int, int]] = []
    pos = 0
    for m in split_matches:
        boundaries.append((pos, m.start()))
        pos = m.end()
    boundaries.append((pos, len(stripped)))

    parsed: list[tuple[str, str, bool, _OptionStyleFlags]] = []
    for rel_start, rel_end in boundaries:
        seg_raw = stripped[rel_start:rel_end]
        seg_clean = seg_raw.strip()
        match = OPTION_LINE_RE.match(seg_clean)
        if not match:
            continue

        has_star = bool(match.group(1) or match.group(3))
        opt_key = match.group(2).upper()
        opt_text = match.group(4).strip()

        seg_abs_start = leading_offset + rel_start + (len(seg_raw) - len(seg_raw.lstrip()))
        seg_abs_end = leading_offset + rel_start + len(seg_raw.rstrip())
        content_abs_start = seg_abs_start + match.start(4)

        style_flags = _collect_span_flags(
            line_block,
            seg_start=seg_abs_start,
            seg_end=seg_abs_end,
            content_start=content_abs_start,
        )
        parsed.append((opt_key, opt_text, has_star, style_flags))

    return parsed


def _detect_docx_style_answers(draft: _DraftQuestion) -> list[str]:
    """Detect highlighted answer(s) from docx run styles per Azota priority rules."""
    opt_keys = list(draft.options.keys())
    total_opts = len(opt_keys)
    if total_opts < 2:
        return []

    # a. Underline
    underlined = [k for k in opt_keys if draft.option_styles.get(k, _OptionStyleFlags()).underline]
    if 1 <= len(underlined) <= total_opts - 1:
        return sorted(underlined)

    # b. Highlight or non-black font color
    colored = [k for k in opt_keys if draft.option_styles.get(k, _OptionStyleFlags()).color_or_hl]
    if 1 <= len(colored) <= total_opts - 1:
        return sorted(colored)

    # c. Bold (only when differentiating; skip if all N option labels are uniformly bold)
    bolded = [k for k in opt_keys if draft.option_styles.get(k, _OptionStyleFlags()).bold]
    if 1 <= len(bolded) <= total_opts - 1:
        return sorted(bolded)
    if len(bolded) == total_opts:
        content_bolded = [
            k for k in opt_keys if draft.option_styles.get(k, _OptionStyleFlags()).content_bold
        ]
        if 1 <= len(content_bolded) <= total_opts - 1:
            return sorted(content_bolded)

    return []


def _resolve_draft_answers(draft: _DraftQuestion, section: _SectionBuffer) -> Optional[list[str]]:
    """Resolve correct answers following priority: explicit markers -> docx styles -> answer table."""
    if draft.star_answers:
        return sorted(set(draft.star_answers))
    if draft.inline_answers:
        return sorted(set(draft.inline_answers))

    styled_answers = _detect_docx_style_answers(draft)
    if styled_answers:
        return styled_answers

    return section.answers_map.get(draft.q_num)


def _finalize_section(section: _SectionBuffer) -> ParsedExam:
    """Validate all draft questions in a section against resolved answers & explanations."""
    description = "\n".join(line for line in section.description_lines if line).strip() or None
    valid_questions: list[ParsedQuestion] = []
    warnings: list[str] = []

    for draft in section.drafts:
        content = "\n".join(draft.content_lines).strip()
        if not content or len(draft.options) < 2:
            warnings.append(
                f"Câu {draft.q_num}: thiếu nội dung hoặc có ít hơn 2 phương án trả lời, đã bỏ qua."
            )
            continue

        correct_answers = _resolve_draft_answers(draft, section)
        if not correct_answers:
            warnings.append(
                f"Câu {draft.q_num}: thiếu đáp án (không có dấu hiệu nhận diện hay trong bảng đáp án), đã bỏ qua."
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


def _merge_flags(target: _OptionStyleFlags, incoming: _OptionStyleFlags) -> None:
    target.underline = target.underline or incoming.underline
    target.color_or_hl = target.color_or_hl or incoming.color_or_hl
    target.bold = target.bold or incoming.bold
    target.content_bold = target.content_bold or incoming.content_bold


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

        line_block: _LineBlock = payload  # type: ignore[assignment]
        raw_line = line_block.text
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

        # Check inline answer under a question BEFORE switching to section-level answer zone
        if current is not None and current.zone == "questions" and current.drafts:
            inline_match = INLINE_ANSWER_RE.match(stripped)
            if inline_match:
                inline_tokens = normalize_answer_tokens(inline_match.group(1))
                if inline_tokens:
                    current.drafts[-1].inline_answers.extend(inline_tokens)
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
            option_pairs = _parse_option_segments(line_block)
            if option_pairs:
                for opt_key, opt_text, has_star, style_flags in option_pairs:
                    active_draft.options[opt_key] = opt_text
                    active_draft.option_styles[opt_key] = style_flags
                    active_draft.last_option_key = opt_key
                    if has_star and opt_key not in active_draft.star_answers:
                        active_draft.star_answers.append(opt_key)
            elif active_draft.options and active_draft.last_option_key:
                # Continuation line of an option
                last_key = active_draft.last_option_key
                active_draft.options[last_key] += f"\n{stripped}"
                cont_flags = _collect_span_flags(
                    line_block,
                    seg_start=0,
                    seg_end=len(raw_line),
                    content_start=0,
                )
                _merge_flags(active_draft.option_styles[last_key], cont_flags)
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
