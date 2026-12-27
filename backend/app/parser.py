from collections import Counter
from dataclasses import dataclass, field
from io import BytesIO
import re
from typing import Literal, Optional

from docx import Document
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
import pymupdf as fitz

from app.media_utils import MIN_EXTRACT_DIMENSION, compress_image_bytes_to_data_uri

SECTION_HEADER_RE = re.compile(r"^(?:PHẦN|Phần)\s+\d+\s*[:\.\-]?\s*.*$", re.IGNORECASE)
QUESTION_START_RE = re.compile(
    r"^(?:C[âa]u(?:\s+hỏi)?|Question|Bài)\s+(\d+)\s*[:\.\)\-]\s*(.*)$",
    re.IGNORECASE,
)
NUMERIC_QUESTION_START_RE = re.compile(r"^(\d+)\s*[\.\)]\s+(.+)$")
OPTION_LINE_RE = re.compile(r"^(\*?)([A-Fa-f])(\*?)[\.\)]\s*(.+)$")
OPTION_SPLIT_RE = re.compile(
    r"(?:\t+|\s{2,})(?=(?:[-•+–—\*]\s+)?(?:\*{1,3}|\\?\*)?[A-Fa-f]\*?[\.\)]\s*)"
)
OPTION_BULLET_PREFIX_RE = re.compile(r"^(?:[-•+–—]\s+)+")
OPTION_STAR_BULLET_RE = re.compile(r"^\*\s+")
INLINE_ANSWER_RE = re.compile(
    r"^(?:[👉✅✔➤➔\-\*]|=>|->)?\s*(?:Đáp\s+án(?:\s+đúng)?|Answer|Key|Chọn)\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)
INLINE_EXPLANATION_RE = re.compile(
    r"^(?:[💡📌📝\-\*])?\s*(?:Giải\s+thích|Explanation)\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)
ANSWER_HEADER_RE = re.compile(
    r"^(?:BẢNG\s+ĐÁP\s+ÁN|TỔNG\s+HỢP\s+ĐÁP\s+ÁN|ĐÁP\s+ÁN|ANSWER\s+KEY)(?:\s+|$|:)",
    re.IGNORECASE,
)
GLUED_ANSWER_TABLE_START_RE = re.compile(r"^(?:Câu\s*Đáp\s*án){2,}", re.IGNORECASE)
GLUED_ANSWER_PAIR_RE = re.compile(
    r"(\d{1,3})\s*[\.\:\-\)]?\s*([A-Da-d])(?=(?:\d|\s|[|,;/]|$))"
)
EXPLANATION_HEADER_RE = re.compile(
    r"^(?:Lưu\s+ý\s+đối\s+chiếu|Lưu\s+ý|Giải\s+thích)\b", re.IGNORECASE
)
EXPLANATION_ITEM_RE = re.compile(
    r"^[•\-\*]?\s*C[âa]u\s+(\d+)\s*[:\.\-]\s*(.+)$", re.IGNORECASE
)
ANSWER_PAIR_TEXT_RE = re.compile(
    r"(?:C[âa]u\s*)?(\d+)\s*[:\.\-\)]\s*([A-Fa-f\*,\s&/]+?)(?=(?:\s+(?:C[âa]u\s*)?\d+\s*[:\.\-\)])|$)",
    re.IGNORECASE,
)
MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")
MD_SEPARATOR_RE = re.compile(r"^[-_*]{3,}$")
RULE_NOTE_RE = re.compile(r"^\*{0,2}Quy\s+ước\s*:", re.IGNORECASE)


@dataclass
class ParsedQuestion:
    """Validated question ready for persistence."""

    order_index: int
    content: str
    options_json: dict[str, str]
    question_type: Literal["single", "multiple"]
    correct_answers_json: list[str]
    explanation: Optional[str] = None
    image_data: Optional[str] = None


@dataclass
class ParsedExam:
    """Parsed exam section containing valid questions and skip warnings."""

    title: str
    description: Optional[str] = None
    questions: list[ParsedQuestion] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class ParsedPreviewQuestion:
    """Single parsed question for preview mode (retains items needing review)."""

    order_index: int
    content: str
    options: dict[str, str]
    question_type: Literal["single", "multiple"]
    correct_answers: list[str] = field(default_factory=list)
    explanation: Optional[str] = None
    image_data: Optional[str] = None
    needs_review: bool = False
    warning_reason: Optional[str] = None


@dataclass
class ParsedPreviewExam:
    """Parsed exam section for non-persisting preview UI."""

    title: str
    description: Optional[str] = None
    questions: list[ParsedPreviewQuestion] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    review_count: int = 0


@dataclass
class _StyledSpan:
    start: int
    end: int
    underline: bool = False
    font_color: bool = False
    highlight: bool = False
    bold: bool = False


@dataclass
class _LineBlock:
    text: str
    spans: list[_StyledSpan] = field(default_factory=list)


@dataclass
class _OptionStyleFlags:
    underline: bool = False
    font_color: bool = False
    highlight: bool = False
    label_highlight: bool = False
    bold: bool = False
    content_bold: bool = False


@dataclass
class _DraftQuestion:
    q_num: int
    content_lines: list[str] = field(default_factory=list)
    options: dict[str, str] = field(default_factory=dict)
    option_styles: dict[str, _OptionStyleFlags] = field(default_factory=dict)
    star_answers: list[str] = field(default_factory=list)
    bullet_star_answers: list[str] = field(default_factory=list)
    inline_answers: list[str] = field(default_factory=list)
    last_option_key: Optional[str] = None
    image_data: Optional[str] = None


@dataclass
class _SectionBuffer:
    title: str
    description_lines: list[str] = field(default_factory=list)
    drafts: list[_DraftQuestion] = field(default_factory=list)
    answers_map: dict[int, list[str]] = field(default_factory=dict)
    explanations_map: dict[int, list[str]] = field(default_factory=dict)
    zone: str = "description"  # description | questions | answers | explanations
    current_exp_qnum: Optional[int] = None


def _strip_md_inline(text: str) -> str:
    """Clean Markdown bold/heading markers from structural lines while preserving single '*' markers."""
    cleaned = text.replace("\\*", "*")
    cleaned = re.sub(r"\*{2}(.+?)\*{2}", r"\1", cleaned)
    cleaned = re.sub(r"__(.+?)__", r"\1", cleaned)
    return cleaned.strip()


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


def _run_style_flags(run) -> tuple[bool, bool, bool, bool]:
    """Extract (underline, non_black_color, highlight, bold) from a python-docx Run."""
    underline = bool(run.underline)
    highlight = run.font.highlight_color is not None
    non_black_color = False
    if run.font.color is not None and run.font.color.rgb is not None:
        rgb_hex = str(run.font.color.rgb).strip().upper()
        if rgb_hex and rgb_hex not in ("000000", "AUTO"):
            non_black_color = True
    bold = bool(run.bold)
    return underline, non_black_color, highlight, bold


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
        underline, font_color, highlight, bold = _run_style_flags(run)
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
                if underline or font_color or highlight or bold:
                    cur_spans.append(
                        _StyledSpan(
                            start=start,
                            end=end,
                            underline=underline,
                            font_color=font_color,
                            highlight=highlight,
                            bold=bold,
                        )
                    )
                cur_len = end

    lines.append(_LineBlock(text="".join(cur_text_parts), spans=cur_spans))
    return lines


_TABLE_OPTION_WORD_RE = re.compile(
    r"^(?P<star>\*)?\s*(?:Lựa\s*chọn|Phương\s*án|Đáp\s*án|Option|Choice)\s*(?P<key>[1-6A-Fa-f])\s*[\.\)\:\-]?\s*\*?$",
    re.IGNORECASE,
)
_TABLE_OPTION_LETTER_RE = re.compile(
    r"^(?P<star>\*)?\s*(?P<key>[A-Fa-f])\s*[\.\)\:]?\s*\*?$"
)
_TABLE_CHAPTER_RE = re.compile(r"^(?:CHƯƠNG|PHẦN)\s+[0-9IVXLCDM]+\b", re.IGNORECASE)
_NUM_TO_LETTER = {"1": "A", "2": "B", "3": "C", "4": "D", "5": "E", "6": "F"}


def _cell_has_non_white_shading(cell) -> bool:
    """Return True if a python-docx table cell has a non-white background fill (w:shd)."""
    try:
        shd_nodes = cell._tc.xpath("./w:tcPr/w:shd")
        for node in shd_nodes:
            for attr_name, attr_val in node.attrib.items():
                if attr_name.endswith("}fill") or attr_name == "fill":
                    val = str(attr_val or "").strip().upper()
                    if val and val not in ("AUTO", "FFFFFF", "000000", "NIL", "NONE"):
                        return True
    except Exception:
        pass
    return False


def _extract_cell_info(cell) -> tuple[str, bool, bool, bool, bool]:
    """Return (text, underline, font_color, highlight_or_shading, bold) for a docx table cell."""
    text_parts: list[str] = []
    underline = False
    font_color = False
    highlight = _cell_has_non_white_shading(cell)
    bold_chars = 0
    total_chars = 0

    for para in cell.paragraphs:
        p_text = para.text.strip()
        if p_text:
            text_parts.append(p_text)
        for run in para.runs:
            r_text = (run.text or "").strip()
            if not r_text:
                continue
            u, fc, hl, b = _run_style_flags(run)
            if u:
                underline = True
            if fc:
                font_color = True
            if hl:
                highlight = True
            total_chars += len(r_text)
            if b:
                bold_chars += len(r_text)

    # Treat cell as bold if at least half of its non-whitespace characters are bold
    bold = total_chars > 0 and (bold_chars * 2 >= total_chars)
    return " ".join(text_parts).strip(), underline, font_color, highlight, bold


def _match_table_option_label(label_text: str, allow_bare_letter: bool = True) -> Optional[tuple[str, bool]]:
    """Match 'Lựa chọn 1'..'4' or 'A.'..'D.' in a table label cell -> (letter, has_star)."""
    cleaned = _strip_md_inline(label_text).strip()
    if not cleaned:
        return None
    m = _TABLE_OPTION_WORD_RE.match(cleaned)
    if m:
        raw_key = m.group("key").upper()
        letter = _NUM_TO_LETTER.get(raw_key, raw_key)
        has_star = bool(m.group("star")) or cleaned.endswith("*")
        return letter, has_star
    if allow_bare_letter:
        m2 = _TABLE_OPTION_LETTER_RE.match(cleaned)
        if m2:
            letter = m2.group("key").upper()
            has_star = bool(m2.group("star")) or cleaned.endswith("*")
            return letter, has_star
    return None


def _extract_question_table_blocks(table: Table, q_counter_start: int) -> tuple[Optional[list[tuple[str, object]]], int]:
    """
    If `table` is a quiz-question table (e.g. merged question row + 'Lựa chọn 1..4' or 'A..D' rows),
    convert it into styled ('line', _LineBlock) items while preserving run/cell answer styling.
    Returns (None, q_counter_start) if `table` is NOT a question table (e.g. an answer-key table).
    """
    logical_rows: list[list[tuple[str, bool, bool, bool, bool]]] = []
    for row in table.rows:
        seen_tcs: set[int] = set()
        row_cells: list[tuple[str, bool, bool, bool, bool]] = []
        for cell in row.cells:
            tc_id = id(cell._tc)
            if tc_id in seen_tcs:
                continue
            seen_tcs.add(tc_id)
            info = _extract_cell_info(cell)
            if info[0]:
                row_cells.append(info)
        if row_cells:
            logical_rows.append(row_cells)

    if len(logical_rows) < 3:
        return None, q_counter_start

    # Count rows that look like option rows (col 0 = option label, col 1+ = option content)
    option_row_flags: list[Optional[tuple[str, bool]]] = []
    option_word_hits = 0
    option_letter_hits = 0
    for r_cells in logical_rows:
        if len(r_cells) >= 2:
            matched = _match_table_option_label(r_cells[0][0], allow_bare_letter=True)
            # For bare letter labels (A/B/C/D), ensure col 1 isn't just another number (like answer tables)
            if matched and _TABLE_OPTION_WORD_RE.match(_strip_md_inline(r_cells[0][0]).strip()):
                option_word_hits += 1
                option_row_flags.append(matched)
                continue
            if matched and not re.match(r"^\d+$", r_cells[1][0].strip()):
                option_letter_hits += 1
                option_row_flags.append(matched)
                continue
        option_row_flags.append(None)

    is_question_table = (option_word_hits >= 2) or (option_letter_hits >= 3)
    if not is_question_table:
        return None, q_counter_start

    out_blocks: list[tuple[str, object]] = []
    q_num = q_counter_start

    for idx, r_cells in enumerate(logical_rows):
        opt_match = option_row_flags[idx]
        if opt_match is not None:
            letter, label_star = opt_match
            lbl_info = r_cells[0]
            content_cells = r_cells[1:]
            opt_text = " ".join(c[0] for c in content_cells if c[0]).strip()
            has_star = label_star
            if opt_text.startswith("*"):
                has_star = True
                opt_text = opt_text[1:].strip()

            # Combine style flags: content cell drives bold (since 'Lựa chọn 1..4' labels are often uniformly bold),
            # while underline/color/highlight/shading on either label or content cell marks the option.
            underline = lbl_info[1] or any(c[1] for c in content_cells)
            font_color = lbl_info[2] or any(c[2] for c in content_cells)
            highlight = lbl_info[3] or any(c[3] for c in content_cells)
            bold = any(c[4] for c in content_cells)

            prefix = f"*{letter}. " if has_star else f"{letter}. "
            full_line = f"{prefix}{opt_text}"
            spans: list[_StyledSpan] = []
            if underline or font_color or highlight or bold:
                spans.append(
                    _StyledSpan(
                        start=0,
                        end=len(full_line),
                        underline=underline,
                        font_color=font_color,
                        highlight=highlight,
                        bold=bold,
                    )
                )
            out_blocks.append(("line", _LineBlock(text=full_line, spans=spans)))
            continue

        # Non-option row: could be chapter/section header, inline answer/explanation, or question stem
        row_text = " ".join(c[0] for c in r_cells if c[0]).strip()
        if not row_text:
            continue

        if INLINE_ANSWER_RE.match(row_text) or INLINE_EXPLANATION_RE.match(row_text):
            out_blocks.append(("line", _LineBlock(text=row_text)))
            continue

        if SECTION_HEADER_RE.match(row_text) or (
            _TABLE_CHAPTER_RE.match(row_text)
            and idx + 1 < len(logical_rows)
            and option_row_flags[idx + 1] is None
        ):
            out_blocks.append(("line", _LineBlock(text=row_text)))
            continue

        # Question stem row: keep existing numbering if present, else auto-number 'Câu {q_num}.'
        if QUESTION_START_RE.match(row_text) or NUMERIC_QUESTION_START_RE.match(row_text):
            out_blocks.append(("line", _LineBlock(text=row_text)))
        else:
            out_blocks.append(("line", _LineBlock(text=f"Câu {q_num}. {row_text}")))
            q_num += 1

    return out_blocks, q_num


def _extract_paragraph_images(para: Paragraph, doc_part=None) -> list[str]:
    """Extract and compress embedded Word images (a:blip / v:imagedata) inside a Paragraph."""
    images: list[str] = []
    seen_rids: set[str] = set()
    rel_ids: list[str] = []

    try:
        for elem in para._element.iter():
            tag = elem.tag or ""
            if tag.endswith("}blip") or tag == "blip":
                for attr_k, attr_v in elem.attrib.items():
                    if attr_k.endswith("}embed") or attr_k == "embed":
                        if attr_v and attr_v not in seen_rids:
                            seen_rids.add(attr_v)
                            rel_ids.append(attr_v)
            elif tag.endswith("}imagedata") or tag == "imagedata":
                for attr_k, attr_v in elem.attrib.items():
                    if attr_k.endswith("}id") or attr_k == "id":
                        if attr_v and attr_v not in seen_rids:
                            seen_rids.add(attr_v)
                            rel_ids.append(attr_v)
    except Exception:
        return images

    part_owner = doc_part or getattr(para, "part", None)
    if part_owner is None:
        return images
    rels = getattr(part_owner, "rels", {}) or {}
    related = getattr(part_owner, "related_parts", {}) or {}
    for rid in rel_ids:
        target_part = None
        if rid in rels:
            rel = rels[rid]
            if not getattr(rel, "is_external", False):
                target_part = getattr(rel, "target_part", None)
        if target_part is None:
            target_part = related.get(rid)
        blob = getattr(target_part, "blob", None) if target_part is not None else None
        if not blob:
            continue
        try:
            uri = compress_image_bytes_to_data_uri(blob, min_dimension=MIN_EXTRACT_DIMENSION)
            if uri:
                images.append(uri)
        except Exception:
            continue
    return images


def _extract_docx_blocks(data: bytes) -> list[tuple[str, object]]:
    """Extract styled line blocks, embedded images, and tables in exact document order from a .docx payload."""
    doc = Document(BytesIO(data))
    blocks: list[tuple[str, object]] = []
    table_q_counter = 1
    for child in doc.element.body:
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            for line_block in _extract_paragraph_line_blocks(para):
                blocks.append(("line", line_block))
            for img_uri in _extract_paragraph_images(para, doc.part):
                blocks.append(("image", img_uri))
        elif isinstance(child, CT_Tbl):
            table = Table(child, doc)
            q_blocks, table_q_counter = _extract_question_table_blocks(table, table_q_counter)
            if q_blocks is not None:
                blocks.extend(q_blocks)
            else:
                rows: list[list[str]] = []
                for row in table.rows:
                    rows.append([cell.text.strip() for cell in row.cells])
                blocks.append(("table", rows))
    return blocks


def _int_to_rgb(color_int: int) -> tuple[int, int, int]:
    return ((color_int >> 16) & 0xFF, (color_int >> 8) & 0xFF, color_int & 0xFF)


def _is_non_white_fill(fill: object) -> bool:
    if not fill or not isinstance(fill, (tuple, list)) or len(fill) < 3:
        return False
    r, g, b = fill[0], fill[1], fill[2]
    # Ignore pure white / near-white page backgrounds and pure black strokes
    if r >= 0.96 and g >= 0.96 and b >= 0.96:
        return False
    if r <= 0.05 and g <= 0.05 and b <= 0.05:
        return False
    return True


def _rect_overlaps_highlight(span_bbox: tuple[float, float, float, float], rects: list[fitz.Rect]) -> bool:
    if not rects:
        return False
    s_rect = fitz.Rect(span_bbox)
    s_height = max(1.0, s_rect.height)
    for h_rect in rects:
        inter = s_rect & h_rect
        if not inter.is_empty and inter.width >= 4.0 and inter.height >= 0.3 * s_height:
            return True
    return False


def is_scanned_pdf(data: bytes, min_avg_chars_per_page: float = 30.0) -> tuple[bool, int, float]:
    """Detect whether a PDF is image-only/scanned (< 30 non-whitespace chars/page on average)."""
    doc = fitz.open(stream=data, filetype="pdf")
    try:
        page_count = len(doc)
        if page_count == 0:
            return False, 0, 0.0
        total_chars = 0
        for page in doc:
            txt = page.get_text("text") or ""
            total_chars += sum(1 for ch in txt if not ch.isspace())
        avg_chars = total_chars / float(page_count)
        return avg_chars < min_avg_chars_per_page, page_count, avg_chars
    finally:
        doc.close()


def _extract_pdf_blocks(data: bytes) -> list[tuple[str, object]]:
    """Extract styled _LineBlock items and Y-ordered embedded images from a text-based PDF."""
    doc = fitz.open(stream=data, filetype="pdf")
    try:
        page_entries: list[tuple[dict, list[fitz.Rect], list[tuple[float, str]]]] = []
        color_counts: Counter[tuple[int, int, int]] = Counter()
        extracted_xref_cache: dict[int, Optional[str]] = {}

        for page in doc:
            highlight_rects: list[fitz.Rect] = []
            for annot in page.annots() or []:
                if annot.type[0] in (8, 9, 10):  # Highlight, Underline, Squiggly
                    highlight_rects.append(annot.rect)

            for drawing in page.get_drawings() or []:
                fill = drawing.get("fill")
                rect = drawing.get("rect")
                if rect and _is_non_white_fill(fill):
                    if 4.0 <= rect.height <= 50.0 and rect.width >= 8.0:
                        highlight_rects.append(rect)

            page_images: list[tuple[float, str]] = []
            try:
                for img_info in page.get_image_info(xrefs=True) or []:
                    xref = int(img_info.get("xref") or 0)
                    bbox = img_info.get("bbox") or (0, 0, 0, 0)
                    if xref <= 0:
                        continue
                    if (bbox[2] - bbox[0]) < 24 or (bbox[3] - bbox[1]) < 24:
                        continue
                    if xref not in extracted_xref_cache:
                        try:
                            extracted = doc.extract_image(xref)
                            img_bytes = extracted.get("image") if extracted else None
                            extracted_xref_cache[xref] = (
                                compress_image_bytes_to_data_uri(
                                    img_bytes, min_dimension=MIN_EXTRACT_DIMENSION
                                )
                                if img_bytes
                                else None
                            )
                        except Exception:
                            extracted_xref_cache[xref] = None
                    uri = extracted_xref_cache[xref]
                    if uri:
                        page_images.append((float(bbox[1]), uri))
            except Exception:
                pass

            page_dict = page.get_text("dict")
            page_entries.append((page_dict, highlight_rects, page_images))

            for block in page_dict.get("blocks", []):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        txt = span.get("text", "")
                        non_ws = sum(1 for ch in txt if not ch.isspace())
                        if non_ws > 0:
                            rgb = _int_to_rgb(int(span.get("color", 0)))
                            color_counts[rgb] += non_ws

        base_rgb = color_counts.most_common(1)[0][0] if color_counts else (0, 0, 0)
        blocks: list[tuple[str, object]] = []

        for page_dict, highlight_rects, page_images in page_entries:
            positioned: list[tuple[float, int, tuple[str, object]]] = []
            seq = 0
            for block in page_dict.get("blocks", []):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    cur_parts: list[str] = []
                    cur_spans: list[_StyledSpan] = []
                    cur_len = 0

                    for span in line.get("spans", []):
                        s_text = span.get("text", "")
                        if not s_text:
                            continue
                        rgb = _int_to_rgb(int(span.get("color", 0)))
                        color_dist = (
                            abs(rgb[0] - base_rgb[0])
                            + abs(rgb[1] - base_rgb[1])
                            + abs(rgb[2] - base_rgb[2])
                        )
                        is_diff_color = color_dist >= 60
                        is_hl = _rect_overlaps_highlight(span.get("bbox", (0, 0, 0, 0)), highlight_rects)
                        flags = int(span.get("flags", 0))
                        font_name = str(span.get("font", "")).lower()
                        is_bold = bool(flags & 16) or ("bold" in font_name)

                        start = cur_len
                        end = start + len(s_text)
                        cur_parts.append(s_text)
                        if is_diff_color or is_hl or is_bold:
                            cur_spans.append(
                                _StyledSpan(
                                    start=start,
                                    end=end,
                                    underline=False,
                                    font_color=is_diff_color,
                                    highlight=is_hl,
                                    bold=is_bold,
                                )
                            )
                        cur_len = end

                    full_line = "".join(cur_parts)
                    if full_line.strip():
                        line_bbox = line.get("bbox") or (0, 0, 0, 0)
                        positioned.append((float(line_bbox[1]), seq, ("line", _LineBlock(text=full_line, spans=cur_spans))))
                        seq += 1

            for y0, img_uri in page_images:
                positioned.append((y0, seq, ("image", img_uri)))
                seq += 1

            positioned.sort(key=lambda item: (item[0], item[1]))
            for _, _, blk in positioned:
                blocks.append(blk)

        return blocks
    finally:
        doc.close()


_RAW_TD_TAG_RE = re.compile(r"<td\b[^>]*/>|<td\b[^>]*>|</td>", re.IGNORECASE)
_TEXT_TABLE_OPTION_LINE_RE = re.compile(
    r"^(?:\|\s*)?(?P<star>\*)?\s*(?:Lựa\s*chọn|Phương\s*án|Option|Choice)\s*(?P<key>[1-6A-Fa-f])\s*[\.\)\:\-]?\s*(?:\||\t)\s*(?P<rest>.+?)\s*\|?$",
    re.IGNORECASE,
)


def _extract_text_blocks(text: str) -> list[tuple[str, object]]:
    """Convert raw plain text into unstyled _LineBlock blocks, supporting pasted 'Lựa chọn 1..4' tables."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = normalized.split("\n")

    # Detect pasted LMS/Word table quiz format ('Lựa chọn 1 | ...' or 'Lựa chọn 1\t...')
    cleaned_probe = [_RAW_TD_TAG_RE.sub("", ln).strip() for ln in raw_lines]
    opt_line_hits = sum(1 for ln in cleaned_probe if _TEXT_TABLE_OPTION_LINE_RE.match(ln))
    if opt_line_hits >= 2:
        blocks: list[tuple[str, object]] = []
        q_num = 1
        for idx, raw_ln in enumerate(cleaned_probe):
            if not raw_ln:
                continue
            opt_m = _TEXT_TABLE_OPTION_LINE_RE.match(raw_ln)
            if opt_m:
                raw_key = opt_m.group("key").upper()
                letter = _NUM_TO_LETTER.get(raw_key, raw_key)
                # Strip trailing empty pipe cells
                rest_cells = [c.strip() for c in opt_m.group("rest").split("|") if c.strip()]
                opt_text = " ".join(rest_cells).strip()
                has_star = bool(opt_m.group("star"))
                if opt_text.startswith("*"):
                    has_star = True
                    opt_text = opt_text[1:].strip()
                prefix = f"*{letter}. " if has_star else f"{letter}. "
                blocks.append(("line", _LineBlock(text=f"{prefix}{opt_text}")))
                continue

            # Strip pipe table wrapper and empty cells
            if "|" in raw_ln:
                cells = [c.strip() for c in raw_ln.strip("|").split("|") if c.strip()]
                if not cells or all(re.match(r"^[:\-]+$", c) for c in cells):
                    continue
                row_text = " ".join(cells)
            else:
                row_text = raw_ln

            if INLINE_ANSWER_RE.match(row_text) or INLINE_EXPLANATION_RE.match(row_text):
                blocks.append(("line", _LineBlock(text=row_text)))
                continue

            if SECTION_HEADER_RE.match(row_text) or _TABLE_CHAPTER_RE.match(row_text):
                # Check if next non-empty line is an option row; if not, keep as chapter/header
                next_is_opt = False
                for nxt in cleaned_probe[idx + 1 :]:
                    if not nxt:
                        continue
                    next_is_opt = bool(_TEXT_TABLE_OPTION_LINE_RE.match(nxt))
                    break
                if not next_is_opt:
                    blocks.append(("line", _LineBlock(text=row_text)))
                    continue

            if QUESTION_START_RE.match(row_text) or NUMERIC_QUESTION_START_RE.match(row_text):
                blocks.append(("line", _LineBlock(text=row_text)))
            else:
                blocks.append(("line", _LineBlock(text=f"Câu {q_num}. {row_text}")))
                q_num += 1
        return blocks

    return [("line", _LineBlock(text=line)) for line in raw_lines]


def _parse_answer_cell_value(raw_cell: str) -> list[str]:
    """Extract normalized answer letter(s) from a table cell, ignoring Markdown & parenthetical notes."""
    cleaned = _strip_md_inline(raw_cell).replace("*", " ").strip()
    if not cleaned:
        return []
    without_parens = re.sub(r"\([^)]*\)", "", cleaned).strip()
    normalized = normalize_answer_tokens(without_parens)
    if normalized:
        return normalized
    # Fallback: cell starts with a single answer letter followed by note/whitespace (e.g. "b (note...)")
    lead_match = re.match(r"^([A-Da-d])(?:\s|\(|$)", cleaned)
    if lead_match:
        return [lead_match.group(1).upper()]
    return []


def _parse_answer_table_rows(rows: list[list[str]], answers_map: dict[int, list[str]]) -> None:
    """Parse (question_num, answer) pairs from table rows."""
    for row in rows:
        idx = 0
        while idx + 1 < len(row):
            q_cell = _strip_md_inline(row[idx]).replace("*", "").strip()
            a_cell = row[idx + 1].strip()
            q_match = re.match(r"^(?:Câu\s*)?(\d+)\.?$", q_cell, re.IGNORECASE)
            if q_match:
                q_num = int(q_match.group(1))
                normalized = _parse_answer_cell_value(a_cell)
                if normalized:
                    answers_map[q_num] = normalized
            idx += 2


def _parse_answer_text_line(line: str, answers_map: dict[int, list[str]]) -> None:
    """Parse answers from plain-text, Markdown tables, or glued copy-pasted answer tables."""
    cleaned_line = _strip_md_inline(line)
    cleaned_line = re.sub(r"^[•\-\s]+", "", cleaned_line).strip()
    if not cleaned_line:
        return

    if "|" in cleaned_line:
        trimmed = cleaned_line.strip("|").strip()
        cells = [c.strip() for c in trimmed.split("|")]
        non_empty = [c for c in cells if c]
        if not non_empty:
            return
        # Skip Markdown table separator lines (e.g. "| --- | :---: | --- |")
        if all(re.match(r"^[:\-]+$", c) for c in non_empty):
            return
        # Skip header-only rows (e.g. "| Câu | Đáp án | Câu | Đáp án |")
        if all(re.match(r"^(?:Câu|Đáp\s*án|STT)$", c, re.IGNORECASE) for c in non_empty):
            return

        # First try self-contained cells like "1.D | 2.B | 3.A"
        matched_any = False
        for cell in non_empty:
            for q_str, ans_str in ANSWER_PAIR_TEXT_RE.findall(cell):
                normalized = normalize_answer_tokens(ans_str)
                if normalized:
                    answers_map[int(q_str)] = normalized
                    matched_any = True
        if not matched_any:
            # Alternating columns: "| **1** | **c** | **6** | **d** | ..."
            _parse_answer_table_rows([cells], answers_map)
        return

    if "\t" in cleaned_line:
        cells = [c.strip() for c in cleaned_line.split("\t") if c.strip()]
        if len(cells) >= 2 and re.match(r"^(?:Câu\s*)?\d+\.?$", cells[0], re.IGNORECASE):
            _parse_answer_table_rows([cells], answers_map)
            return

    matched_standard = False
    for q_str, ans_str in ANSWER_PAIR_TEXT_RE.findall(cleaned_line):
        normalized = normalize_answer_tokens(ans_str)
        if normalized:
            answers_map[int(q_str)] = normalized
            matched_standard = True

    if not matched_standard:
        # Fallback for glued table text (e.g. "CâuĐáp án...1c6d11b...10b (note)15a")
        glued = re.sub(r"\([^)]*\)", " ", cleaned_line)
        glued = re.sub(r"(?:Câu|Đáp\s*án)", " ", glued, flags=re.IGNORECASE)
        glued_matches = list(GLUED_ANSWER_PAIR_RE.finditer(glued))
        if glued_matches:
            # Guard against AI trailing prose (e.g. "Nếu bạn muốn... Chương 3...")
            leftover = GLUED_ANSWER_PAIR_RE.sub("", glued)
            leftover_alnum = re.sub(r"[^0-9A-Za-zÀ-ỹ]+", "", leftover)
            matched_len = sum(len(m.group(0)) for m in glued_matches)
            if not leftover_alnum or (
                len(glued_matches) >= 2 and len(leftover_alnum) <= matched_len * 0.4
            ):
                for m in glued_matches:
                    answers_map[int(m.group(1))] = [m.group(2).upper()]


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
        if span.font_color:
            flags.font_color = True
        if span.highlight:
            flags.highlight = True
            if content_start is not None and content_start > seg_start:
                l_end = min(content_start, ov_end)
                if ov_start < l_end and any(not ch.isspace() for ch in raw[ov_start:l_end]):
                    flags.label_highlight = True
        if span.bold:
            flags.bold = True
            if content_start is not None:
                c_start = max(content_start, span.start)
                if c_start < ov_end and any(not ch.isspace() for ch in raw[c_start:ov_end]):
                    flags.content_bold = True
    return flags


def _clean_option_segment_md(seg_clean: str) -> tuple[str, bool]:
    """Strip leading bullet prefixes & Markdown bold/escaped-star wrappers around an option segment.

    Returns (cleaned_segment, has_bullet_star) where has_bullet_star is True when the
    segment started with '* ' (Markdown asterisk bullet, commonly emitted by ChatGPT/Gemini).
    """
    s = OPTION_BULLET_PREFIX_RE.sub("", seg_clean.strip())
    has_bullet_star = False
    if OPTION_STAR_BULLET_RE.match(s):
        has_bullet_star = True
        s = OPTION_STAR_BULLET_RE.sub("", s, count=1)
    s = s.replace("\\*", "*")
    s = re.sub(
        r"^\*{2,3}(\*?[A-Fa-f]\*?[\.\)])\*{2,3}",
        r"*\1" if s.startswith("***") else r"\1",
        s,
    )
    s = re.sub(r"\*{2}(.+?)\*{2}", r"\1", s)
    return s.strip(), has_bullet_star


def _parse_option_segments(
    line_block: _LineBlock,
) -> list[tuple[str, str, bool, bool, _OptionStyleFlags]]:
    """Split a line into (key, clean_text, has_star, has_bullet_star, style_flags) option tuples."""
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

    parsed: list[tuple[str, str, bool, bool, _OptionStyleFlags]] = []
    for rel_start, rel_end in boundaries:
        seg_raw = stripped[rel_start:rel_end]
        seg_clean, has_bullet_star = _clean_option_segment_md(seg_raw.strip())
        match = OPTION_LINE_RE.match(seg_clean)
        if not match:
            continue

        has_star = bool(match.group(1) or match.group(3))
        opt_key = match.group(2).upper()
        opt_text = match.group(4).strip()

        seg_abs_start = leading_offset + rel_start + (len(seg_raw) - len(seg_raw.lstrip()))
        seg_abs_end = leading_offset + rel_start + len(seg_raw.rstrip())
        content_abs_start = min(seg_abs_end, seg_abs_start + match.start(4))

        style_flags = _collect_span_flags(
            line_block,
            seg_start=seg_abs_start,
            seg_end=seg_abs_end,
            content_start=content_abs_start,
        )
        parsed.append((opt_key, opt_text, has_star, has_bullet_star, style_flags))

    return parsed


def _detect_style_answers(draft: _DraftQuestion) -> list[str]:
    """Detect highlighted answer(s) from docx/pdf run styles per Azota priority rules."""
    opt_keys = list(draft.options.keys())
    total_opts = len(opt_keys)
    if total_opts < 2:
        return []

    # a. Underline
    underlined = [k for k in opt_keys if draft.option_styles.get(k, _OptionStyleFlags()).underline]
    if 1 <= len(underlined) <= total_opts - 1:
        return sorted(underlined)

    # b. Non-base font color (e.g., red/blue answer text — prioritized above keyword highlights)
    font_colored = [k for k in opt_keys if draft.option_styles.get(k, _OptionStyleFlags()).font_color]
    if 1 <= len(font_colored) <= total_opts - 1:
        return sorted(font_colored)

    # c. Highlight background (when font color does not differentiate options)
    highlighted = [k for k in opt_keys if draft.option_styles.get(k, _OptionStyleFlags()).highlight]
    if 1 <= len(highlighted) <= total_opts - 1:
        return sorted(highlighted)
    if len(highlighted) == total_opts:
        label_hl = [
            k for k in opt_keys if draft.option_styles.get(k, _OptionStyleFlags()).label_highlight
        ]
        if 1 <= len(label_hl) <= total_opts - 1:
            return sorted(label_hl)

    # d. Bold (only when differentiating; skip if all N option labels are uniformly bold)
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
    """Resolve correct answers following priority: explicit markers -> run styles -> answer table."""
    if draft.star_answers:
        return sorted(set(draft.star_answers))
    # Only treat '* a.' (space after asterisk) as answer marker if differentiating (not all N bullets)
    unique_bullet_stars = sorted(set(draft.bullet_star_answers))
    if 1 <= len(unique_bullet_stars) <= len(draft.options) - 1:
        return unique_bullet_stars
    if draft.inline_answers:
        return sorted(set(draft.inline_answers))

    styled_answers = _detect_style_answers(draft)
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
                image_data=draft.image_data,
            )
        )

    return ParsedExam(
        title=section.title,
        description=description,
        questions=valid_questions,
        warnings=warnings,
    )


def _finalize_section_for_preview(section: _SectionBuffer) -> ParsedPreviewExam:
    """Build non-persisting preview items, keeping questions that need user review."""
    description = "\n".join(line for line in section.description_lines if line).strip() or None
    preview_questions: list[ParsedPreviewQuestion] = []
    warnings: list[str] = []
    review_count = 0

    for idx, draft in enumerate(section.drafts, start=1):
        content = "\n".join(draft.content_lines).strip()
        options = dict(draft.options)
        raw_answers = _resolve_draft_answers(draft, section) or []
        exp_lines = section.explanations_map.get(draft.q_num, [])
        explanation = "\n".join(exp_lines).strip() or None

        needs_review = False
        warning_reason: Optional[str] = None
        valid_answers = [ans for ans in raw_answers if ans in options]

        if not content or len(options) < 2:
            needs_review = True
            warning_reason = "Thiếu nội dung hoặc có ít hơn 2 phương án trả lời."
            warnings.append(f"Câu {draft.q_num}: {warning_reason}")
        elif not raw_answers:
            needs_review = True
            warning_reason = "Chưa nhận diện được đáp án đúng (vui lòng tick chọn đáp án đúng)."
            warnings.append(f"Câu {draft.q_num}: {warning_reason}")
        elif len(valid_answers) != len(raw_answers):
            needs_review = True
            warning_reason = (
                f"Đáp án ({', '.join(raw_answers)}) không khớp phương án ({', '.join(options.keys())})."
            )
            warnings.append(f"Câu {draft.q_num}: {warning_reason}")

        if needs_review:
            review_count += 1

        q_type: Literal["single", "multiple"] = "multiple" if len(valid_answers) >= 2 else "single"
        preview_questions.append(
            ParsedPreviewQuestion(
                order_index=idx,
                content=content or f"(Câu {draft.q_num} chưa có nội dung)",
                options=options,
                question_type=q_type,
                correct_answers=valid_answers,
                explanation=explanation,
                image_data=draft.image_data,
                needs_review=needs_review,
                warning_reason=warning_reason,
            )
        )

    return ParsedPreviewExam(
        title=section.title,
        description=description,
        questions=preview_questions,
        warnings=warnings,
        review_count=review_count,
    )


def _merge_flags(target: _OptionStyleFlags, incoming: _OptionStyleFlags) -> None:
    target.underline = target.underline or incoming.underline
    target.font_color = target.font_color or incoming.font_color
    target.highlight = target.highlight or incoming.highlight
    target.label_highlight = target.label_highlight or incoming.label_highlight
    target.bold = target.bold or incoming.bold
    target.content_bold = target.content_bold or incoming.content_bold


def _match_question_start(
    cleaned_line: str,
    current: Optional[_SectionBuffer],
) -> Optional[tuple[int, str]]:
    """Match 'Câu 1.', '**Câu 1.**', '### Câu 1.', or '1. ...' question headers."""
    q_match = QUESTION_START_RE.match(cleaned_line)
    if q_match:
        return int(q_match.group(1)), q_match.group(2).strip()

    # Numeric '1. Question...' only when not inside an active question still gathering options
    can_start_numeric = (
        current is None
        or not current.drafts
        or len(current.drafts[-1].options) >= 2
    )
    if can_start_numeric:
        num_match = NUMERIC_QUESTION_START_RE.match(cleaned_line)
        if num_match:
            return int(num_match.group(1)), num_match.group(2).strip()
    return None


def _parse_blocks(
    blocks: list[tuple[str, object]],
    default_title: Optional[str] = None,
    custom_title: Optional[str] = None,
    join_soft_wraps: bool = False,
) -> list[ParsedExam]:
    """Parse sequential line/table blocks into one or more ParsedExam sections."""
    sections: list[_SectionBuffer] = []
    current: Optional[_SectionBuffer] = None
    fallback_title = (custom_title or default_title or "").strip() or "Đề thi tải lên"
    detected_h1_title: Optional[str] = None

    for kind, payload in blocks:
        if kind == "image":
            if (
                current is not None
                and current.zone == "questions"
                and current.drafts
                and current.drafts[-1].image_data is None
            ):
                current.drafts[-1].image_data = str(payload)
            continue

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

        # Ignore Markdown horizontal dividers & rule notes ('---', '**Quy ước:** ...')
        if MD_SEPARATOR_RE.match(stripped) or RULE_NOTE_RE.match(stripped):
            continue

        # Inspect Markdown heading prefix if present
        heading_match = MD_HEADING_RE.match(stripped)
        cleaned_structural = _strip_md_inline(heading_match.group(2) if heading_match else stripped)

        if SECTION_HEADER_RE.match(cleaned_structural):
            current = _SectionBuffer(title=cleaned_structural)
            sections.append(current)
            continue

        # Inline answer & inline explanation directly under a question BEFORE section-level zones
        if current is not None and current.zone == "questions" and current.drafts:
            inline_match = INLINE_ANSWER_RE.match(cleaned_structural)
            if inline_match:
                raw_inline = inline_match.group(1).strip()
                inline_tokens = normalize_answer_tokens(raw_inline)
                if not inline_tokens:
                    lead_opt = re.match(r"^([A-Fa-f])(?:\s*[\.\)\:\-\(]|\s|$)", raw_inline)
                    if lead_opt:
                        inline_tokens = [lead_opt.group(1).upper()]
                if inline_tokens:
                    current.drafts[-1].inline_answers.extend(inline_tokens)
                    continue

            inline_exp_match = INLINE_EXPLANATION_RE.match(cleaned_structural)
            if inline_exp_match and current.drafts[-1].options:
                exp_text = inline_exp_match.group(1).strip()
                if exp_text:
                    current.explanations_map.setdefault(current.drafts[-1].q_num, []).append(exp_text)
                continue

        if EXPLANATION_HEADER_RE.match(cleaned_structural):
            if current is not None:
                current.zone = "explanations"
                current.current_exp_qnum = None
            continue

        if ANSWER_HEADER_RE.match(cleaned_structural):
            if current is not None:
                current.zone = "answers"
            continue

        if current is not None and current.drafts and GLUED_ANSWER_TABLE_START_RE.match(cleaned_structural):
            current.zone = "answers"
            _parse_answer_text_line(raw_line, current.answers_map)
            continue

        # Handle explanation lines
        if current is not None and current.zone == "explanations":
            exp_match = EXPLANATION_ITEM_RE.match(cleaned_structural)
            if exp_match:
                q_num = int(exp_match.group(1))
                note = exp_match.group(2).strip()
                current.current_exp_qnum = q_num
                current.explanations_map.setdefault(q_num, []).append(note)
            elif current.current_exp_qnum is not None:
                current.explanations_map[current.current_exp_qnum].append(cleaned_structural)
            continue

        # Handle answer-key text lines
        if current is not None and current.zone == "answers":
            _parse_answer_text_line(raw_line, current.answers_map)
            continue

        # Check for new question start (supports **Câu 1.**, ### Câu 1., 1. ...)
        q_start = _match_question_start(cleaned_structural, current)
        if q_start is not None:
            q_num, q_first_line = q_start
            if current is None:
                initial_title = (
                    custom_title.strip()
                    if custom_title and custom_title.strip()
                    else (detected_h1_title or fallback_title)
                )
                current = _SectionBuffer(title=initial_title, zone="questions")
                sections.append(current)
            current.zone = "questions"
            draft = _DraftQuestion(q_num=q_num)
            if q_first_line:
                draft.content_lines.append(q_first_line)
            current.drafts.append(draft)
            continue

        # Non-question Markdown headings (# ĐỀ THI..., ### ĐỀ ÔN TẬP...)
        if heading_match:
            if current is None:
                if heading_match.group(1) == "#":
                    if detected_h1_title is None:
                        detected_h1_title = cleaned_structural
                elif detected_h1_title is None and len(heading_match.group(1)) <= 3:
                    detected_h1_title = cleaned_structural
            # Never append group headings onto a preceding question's last option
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
                for opt_key, opt_text, has_star, has_bullet_star, style_flags in option_pairs:
                    active_draft.options[opt_key] = opt_text
                    active_draft.option_styles[opt_key] = style_flags
                    active_draft.last_option_key = opt_key
                    if has_star and opt_key not in active_draft.star_answers:
                        active_draft.star_answers.append(opt_key)
                    if has_bullet_star and opt_key not in active_draft.bullet_star_answers:
                        active_draft.bullet_star_answers.append(opt_key)
            elif active_draft.options and active_draft.last_option_key:
                # Continuation line of an option
                last_key = active_draft.last_option_key
                sep = " " if join_soft_wraps else "\n"
                active_draft.options[last_key] += f"{sep}{stripped}"
                cont_flags = _collect_span_flags(
                    line_block,
                    seg_start=0,
                    seg_end=len(raw_line),
                    content_start=0,
                )
                _merge_flags(active_draft.option_styles[last_key], cont_flags)
            else:
                # Preserve indentation for multi-line code snippets; join soft-wrapped PDF prose lines
                if join_soft_wraps and active_draft.content_lines:
                    active_draft.content_lines[-1] = f"{active_draft.content_lines[-1]} {stripped}".strip()
                else:
                    active_draft.content_lines.append(raw_line.rstrip())

    parsed_exams = [_finalize_section(sec) for sec in sections]
    if len(parsed_exams) == 1:
        if custom_title and custom_title.strip():
            parsed_exams[0].title = custom_title.strip()
        elif detected_h1_title and parsed_exams[0].title == fallback_title:
            parsed_exams[0].title = detected_h1_title
    return parsed_exams


def _parse_blocks_preview(
    blocks: list[tuple[str, object]],
    default_title: Optional[str] = None,
    custom_title: Optional[str] = None,
    join_soft_wraps: bool = False,
) -> list[ParsedPreviewExam]:
    """Parse blocks into preview exam sections keeping questions flagged with needs_review."""
    # Reuse the exact same section-building pipeline by capturing finalized sections
    sections: list[_SectionBuffer] = []
    current: Optional[_SectionBuffer] = None
    fallback_title = (custom_title or default_title or "").strip() or "Đề thi tải lên"
    detected_h1_title: Optional[str] = None

    for kind, payload in blocks:
        if kind == "image":
            if (
                current is not None
                and current.zone == "questions"
                and current.drafts
                and current.drafts[-1].image_data is None
            ):
                current.drafts[-1].image_data = str(payload)
            continue

        if kind == "table":
            rows = payload  # type: ignore[assignment]
            if current is None:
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
        if MD_SEPARATOR_RE.match(stripped) or RULE_NOTE_RE.match(stripped):
            continue

        heading_match = MD_HEADING_RE.match(stripped)
        cleaned_structural = _strip_md_inline(heading_match.group(2) if heading_match else stripped)

        if SECTION_HEADER_RE.match(cleaned_structural):
            current = _SectionBuffer(title=cleaned_structural)
            sections.append(current)
            continue

        if current is not None and current.zone == "questions" and current.drafts:
            inline_match = INLINE_ANSWER_RE.match(cleaned_structural)
            if inline_match:
                raw_inline = inline_match.group(1).strip()
                inline_tokens = normalize_answer_tokens(raw_inline)
                if not inline_tokens:
                    lead_opt = re.match(r"^([A-Fa-f])(?:\s*[\.\)\:\-\(]|\s|$)", raw_inline)
                    if lead_opt:
                        inline_tokens = [lead_opt.group(1).upper()]
                if inline_tokens:
                    current.drafts[-1].inline_answers.extend(inline_tokens)
                    continue

            inline_exp_match = INLINE_EXPLANATION_RE.match(cleaned_structural)
            if inline_exp_match and current.drafts[-1].options:
                exp_text = inline_exp_match.group(1).strip()
                if exp_text:
                    current.explanations_map.setdefault(current.drafts[-1].q_num, []).append(exp_text)
                continue

        if EXPLANATION_HEADER_RE.match(cleaned_structural):
            if current is not None:
                current.zone = "explanations"
                current.current_exp_qnum = None
            continue

        if ANSWER_HEADER_RE.match(cleaned_structural):
            if current is not None:
                current.zone = "answers"
            continue

        if current is not None and current.drafts and GLUED_ANSWER_TABLE_START_RE.match(cleaned_structural):
            current.zone = "answers"
            _parse_answer_text_line(raw_line, current.answers_map)
            continue

        if current is not None and current.zone == "explanations":
            exp_match = EXPLANATION_ITEM_RE.match(cleaned_structural)
            if exp_match:
                q_num = int(exp_match.group(1))
                note = exp_match.group(2).strip()
                current.current_exp_qnum = q_num
                current.explanations_map.setdefault(q_num, []).append(note)
            elif current.current_exp_qnum is not None:
                current.explanations_map[current.current_exp_qnum].append(cleaned_structural)
            continue

        if current is not None and current.zone == "answers":
            _parse_answer_text_line(raw_line, current.answers_map)
            continue

        q_start = _match_question_start(cleaned_structural, current)
        if q_start is not None:
            q_num, q_first_line = q_start
            if current is None:
                initial_title = (
                    custom_title.strip()
                    if custom_title and custom_title.strip()
                    else (detected_h1_title or fallback_title)
                )
                current = _SectionBuffer(title=initial_title, zone="questions")
                sections.append(current)
            current.zone = "questions"
            draft = _DraftQuestion(q_num=q_num)
            if q_first_line:
                draft.content_lines.append(q_first_line)
            current.drafts.append(draft)
            continue

        if heading_match:
            if current is None:
                if heading_match.group(1) == "#":
                    if detected_h1_title is None:
                        detected_h1_title = cleaned_structural
                elif detected_h1_title is None and len(heading_match.group(1)) <= 3:
                    detected_h1_title = cleaned_structural
            continue

        if current is None:
            continue

        if current.zone == "description":
            current.description_lines.append(stripped)
            continue

        if current.drafts:
            active_draft = current.drafts[-1]
            option_pairs = _parse_option_segments(line_block)
            if option_pairs:
                for opt_key, opt_text, has_star, has_bullet_star, style_flags in option_pairs:
                    active_draft.options[opt_key] = opt_text
                    active_draft.option_styles[opt_key] = style_flags
                    active_draft.last_option_key = opt_key
                    if has_star and opt_key not in active_draft.star_answers:
                        active_draft.star_answers.append(opt_key)
                    if has_bullet_star and opt_key not in active_draft.bullet_star_answers:
                        active_draft.bullet_star_answers.append(opt_key)
            elif active_draft.options and active_draft.last_option_key:
                last_key = active_draft.last_option_key
                sep = " " if join_soft_wraps else "\n"
                active_draft.options[last_key] += f"{sep}{stripped}"
                cont_flags = _collect_span_flags(
                    line_block,
                    seg_start=0,
                    seg_end=len(raw_line),
                    content_start=0,
                )
                _merge_flags(active_draft.option_styles[last_key], cont_flags)
            else:
                if join_soft_wraps and active_draft.content_lines:
                    active_draft.content_lines[-1] = f"{active_draft.content_lines[-1]} {stripped}".strip()
                else:
                    active_draft.content_lines.append(raw_line.rstrip())

    preview_exams = [_finalize_section_for_preview(sec) for sec in sections]
    if len(preview_exams) == 1:
        if custom_title and custom_title.strip():
            preview_exams[0].title = custom_title.strip()
        elif detected_h1_title and preview_exams[0].title == fallback_title:
            preview_exams[0].title = detected_h1_title
    return preview_exams


def parse_docx_bytes(
    data: bytes,
    default_title: Optional[str] = None,
    custom_title: Optional[str] = None,
) -> list[ParsedExam]:
    """Parse a .docx byte buffer into ParsedExam objects."""
    blocks = _extract_docx_blocks(data)
    return _parse_blocks(blocks, default_title=default_title, custom_title=custom_title)


def parse_pdf_bytes(
    data: bytes,
    default_title: Optional[str] = None,
    custom_title: Optional[str] = None,
) -> list[ParsedExam]:
    """Parse a .pdf byte buffer into ParsedExam objects with color/bold/highlight detection."""
    blocks = _extract_pdf_blocks(data)
    return _parse_blocks(
        blocks,
        default_title=default_title,
        custom_title=custom_title,
        join_soft_wraps=True,
    )


def parse_text(
    text: str,
    default_title: Optional[str] = None,
    custom_title: Optional[str] = None,
) -> list[ParsedExam]:
    """Parse raw plain text (.txt, Markdown, or pasted input) into ParsedExam objects."""
    blocks = _extract_text_blocks(text)
    return _parse_blocks(blocks, default_title=default_title, custom_title=custom_title)


def parse_docx_bytes_preview(
    data: bytes,
    default_title: Optional[str] = None,
    custom_title: Optional[str] = None,
) -> list[ParsedPreviewExam]:
    blocks = _extract_docx_blocks(data)
    return _parse_blocks_preview(blocks, default_title=default_title, custom_title=custom_title)


def parse_pdf_bytes_preview(
    data: bytes,
    default_title: Optional[str] = None,
    custom_title: Optional[str] = None,
) -> list[ParsedPreviewExam]:
    blocks = _extract_pdf_blocks(data)
    return _parse_blocks_preview(
        blocks,
        default_title=default_title,
        custom_title=custom_title,
        join_soft_wraps=True,
    )


def parse_text_preview(
    text: str,
    default_title: Optional[str] = None,
    custom_title: Optional[str] = None,
) -> list[ParsedPreviewExam]:
    blocks = _extract_text_blocks(text)
    return _parse_blocks_preview(blocks, default_title=default_title, custom_title=custom_title)
