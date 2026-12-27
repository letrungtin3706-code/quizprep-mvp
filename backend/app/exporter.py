from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import re
from typing import Sequence

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor
import fitz

from app.models import Exam, Question

FONTS_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"
ROBOTO_REGULAR_PATH = FONTS_DIR / "Roboto-Regular.ttf"
ROBOTO_BOLD_PATH = FONTS_DIR / "Roboto-Bold.ttf"

VN_TZ = timezone(timedelta(hours=7))


def make_safe_export_filename(title: str, ext: str) -> str:
    """Create a clean ASCII-safe download filename preserving readability."""
    ascii_map = str.maketrans(
        "àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ"
        "ÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴĐ",
        "aaaaaaaaaaaaaaaaaeeeeeeeeeeeiiiiiooooooooooooooooouuuuuuuuuuuyyyyyd"
        "AAAAAAAAAAAAAAAAAEEEEEEEEEEEIIIIIOOOOOOOOOOOOOOOOOUUUUUUUUUUUYYYYYD",
    )
    slug = (title or "de-thi").translate(ascii_map)
    slug = re.sub(r"[^A-Za-z0-9]+", "_", slug).strip("_")[:64] or "de_thi"
    return f"QuizPrep_{slug}.{ext}"


def export_exam_to_docx_bytes(
    exam: Exam,
    questions: Sequence[Question],
    include_answers: bool = False,
) -> bytes:
    """Export an exam to a clean, print-ready .docx file using python-docx."""
    doc = Document()

    # Configure default Normal style font
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Arial"
    normal_style.font.size = Pt(11)

    # Title
    title_p = doc.add_paragraph()
    title_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title_run = title_p.add_run(exam.title)
    title_run.bold = True
    title_run.font.size = Pt(16)
    title_run.font.color.rgb = RGBColor(0x1E, 0x3A, 0x8A)

    # Subtitle / metadata
    meta_parts = [f"Số câu hỏi: {len(questions)}"]
    if exam.subject:
        meta_parts.insert(0, f"Môn học: {exam.subject}")
    if include_answers:
        meta_parts.append("Bản có đáp án & giải thích")
    else:
        meta_parts.append("Đề luyện tập")
    meta_parts.append(f"Xuất lúc: {datetime.now(VN_TZ).strftime('%d/%m/%Y %H:%M')}")

    meta_p = doc.add_paragraph()
    meta_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    meta_run = meta_p.add_run(" | ".join(meta_parts))
    meta_run.italic = True
    meta_run.font.size = Pt(9.5)
    meta_run.font.color.rgb = RGBColor(0x47, 0x55, 0x69)

    doc.add_paragraph("")

    # Questions
    for idx, q in enumerate(questions, start=1):
        correct_set = {str(a).strip().upper() for a in (q.correct_answers_json or [])}

        q_p = doc.add_paragraph()
        q_p.paragraph_format.space_before = Pt(6)
        q_p.paragraph_format.space_after = Pt(2)
        q_lbl = q_p.add_run(f"Câu {idx}. ")
        q_lbl.bold = True
        q_lbl.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)
        q_body = q_p.add_run(q.content)
        q_body.bold = False

        options = q.options_json or {}
        for opt_key in sorted(options.keys()):
            opt_text = str(options[opt_key])
            is_correct = include_answers and (opt_key.upper() in correct_set)
            opt_p = doc.add_paragraph()
            opt_p.paragraph_format.left_indent = Pt(18)
            opt_p.paragraph_format.space_before = Pt(1)
            opt_p.paragraph_format.space_after = Pt(1)
            run_lbl = opt_p.add_run(f"{opt_key}. ")
            run_lbl.bold = True
            run_val = opt_p.add_run(opt_text)
            if is_correct:
                run_lbl.font.color.rgb = RGBColor(0x04, 0x78, 0x57)
                run_val.bold = True
                run_val.font.color.rgb = RGBColor(0x04, 0x78, 0x57)

    # Answer Key Table & Explanations when include_answers=True
    if include_answers and questions:
        doc.add_page_break()
        ans_heading = doc.add_paragraph()
        ans_heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
        ans_run = ans_heading.add_run("BẢNG ĐÁP ÁN TỔNG HỢP")
        ans_run.bold = True
        ans_run.font.size = Pt(13)
        ans_run.font.color.rgb = RGBColor(0x1E, 0x3A, 0x8A)

        pairs_per_row = 4
        table = doc.add_table(rows=1, cols=pairs_per_row * 2)
        table.style = "Table Grid"
        hdr_cells = table.rows[0].cells
        for col_pair in range(pairs_per_row):
            hdr_cells[col_pair * 2].text = "Câu"
            hdr_cells[col_pair * 2 + 1].text = "Đáp án"
            for cell_idx in (col_pair * 2, col_pair * 2 + 1):
                for r in hdr_cells[cell_idx].paragraphs[0].runs:
                    r.bold = True

        total = len(questions)
        num_rows = (total + pairs_per_row - 1) // pairs_per_row
        for r_idx in range(num_rows):
            row_cells = table.add_row().cells
            for c_pair in range(pairs_per_row):
                q_idx = r_idx + c_pair * num_rows
                if q_idx < total:
                    q_obj = questions[q_idx]
                    ans_str = ", ".join(sorted({str(a).upper() for a in (q_obj.correct_answers_json or [])}))
                    row_cells[c_pair * 2].text = str(q_idx + 1)
                    row_cells[c_pair * 2 + 1].text = ans_str

        # Explanations section
        explained = [(idx, q) for idx, q in enumerate(questions, start=1) if (q.explanation or "").strip()]
        if explained:
            doc.add_paragraph("")
            exp_title = doc.add_paragraph()
            exp_run = exp_title.add_run("GIẢI THÍCH CHI TIẾT")
            exp_run.bold = True
            exp_run.font.size = Pt(12)
            exp_run.font.color.rgb = RGBColor(0x1E, 0x3A, 0x8A)

            for idx, q in explained:
                ans_str = ", ".join(sorted({str(a).upper() for a in (q.correct_answers_json or [])}))
                ep = doc.add_paragraph()
                ep.paragraph_format.space_before = Pt(3)
                ep.paragraph_format.space_after = Pt(2)
                r1 = ep.add_run(f"Câu {idx} ({ans_str}): ")
                r1.bold = True
                r1.font.color.rgb = RGBColor(0x04, 0x78, 0x57)
                ep.add_run((q.explanation or "").strip())

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _resolve_vietnamese_font_paths() -> tuple[str, str]:
    """Return (regular_font_path, bold_font_path) guaranteed to support full Vietnamese Unicode."""
    if ROBOTO_REGULAR_PATH.exists() and ROBOTO_BOLD_PATH.exists():
        return str(ROBOTO_REGULAR_PATH), str(ROBOTO_BOLD_PATH)

    # Fallback to common Linux/Windows system Unicode TTF fonts
    candidates = [
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ]
    for reg, bld in candidates:
        if Path(reg).exists():
            return reg, bld if Path(bld).exists() else reg
    raise RuntimeError("Không tìm thấy font Unicode tiếng Việt để xuất file PDF.")


def _wrap_text_to_width(text: str, font_obj: fitz.Font, fontsize: float, max_width: float) -> list[str]:
    """Word-wrap text accurately using PyMuPDF font glyph widths."""
    lines: list[str] = []
    for raw_para in (text or "").replace("\r\n", "\n").split("\n"):
        words = raw_para.split(" ")
        if not words:
            lines.append("")
            continue
        current = ""
        for word in words:
            candidate = word if not current else f"{current} {word}"
            if font_obj.text_length(candidate, fontsize=fontsize) <= max_width:
                current = candidate
            else:
                if current:
                    lines.append(current)
                # Break very long single tokens if wider than max_width
                if font_obj.text_length(word, fontsize=fontsize) <= max_width:
                    current = word
                else:
                    chunk = ""
                    for ch in word:
                        if font_obj.text_length(chunk + ch, fontsize=fontsize) <= max_width:
                            chunk += ch
                        else:
                            if chunk:
                                lines.append(chunk)
                            chunk = ch
                    current = chunk
        if current:
            lines.append(current)
    return lines or [""]


def export_exam_to_pdf_bytes(
    exam: Exam,
    questions: Sequence[Question],
    include_answers: bool = False,
) -> bytes:
    """Export an exam to a crisp, Vietnamese-safe A4 PDF using PyMuPDF + embedded Roboto TTF."""
    reg_path, bold_path = _resolve_vietnamese_font_paths()
    reg_font = fitz.Font(fontfile=reg_path)
    bold_font = fitz.Font(fontfile=bold_path)

    doc = fitz.open()
    page_w, page_h = fitz.paper_size("a4")  # 595 x 842 pt
    margin_x = 48.0
    margin_top = 50.0
    margin_bottom = 50.0
    content_w = page_w - 2 * margin_x

    page = None
    y = margin_top

    def new_page():
        nonlocal page, y
        page = doc.new_page(width=page_w, height=page_h)
        page.insert_font(fontname="qp_reg", fontfile=reg_path)
        page.insert_font(fontname="qp_bold", fontfile=bold_path)
        y = margin_top

    def ensure_space(needed_h: float):
        nonlocal y
        if page is None or (y + needed_h > page_h - margin_bottom):
            new_page()

    def draw_wrapped(
        text: str,
        *,
        fontsize: float = 10.5,
        bold: bool = False,
        indent: float = 0.0,
        color: tuple[float, float, float] = (0.06, 0.09, 0.16),
        line_gap: float = 1.4,
        space_after: float = 4.0,
        center: bool = False,
    ):
        nonlocal y
        font_obj = bold_font if bold else reg_font
        font_name = "qp_bold" if bold else "qp_reg"
        avail_w = max(80.0, content_w - indent)
        wrapped = _wrap_text_to_width(text, font_obj, fontsize, avail_w)
        line_h = fontsize * line_gap
        for ln in wrapped:
            ensure_space(line_h)
            x = margin_x + indent
            if center:
                tw = font_obj.text_length(ln, fontsize=fontsize)
                x = max(margin_x, (page_w - tw) / 2.0)
            page.insert_text(
                (x, y + fontsize),
                ln,
                fontname=font_name,
                fontsize=fontsize,
                color=color,
            )
            y += line_h
        y += space_after

    new_page()

    # Header
    draw_wrapped(
        exam.title,
        fontsize=15.0,
        bold=True,
        color=(0.12, 0.23, 0.54),
        space_after=4.0,
        center=True,
    )
    meta_parts = [f"Số câu hỏi: {len(questions)}"]
    if exam.subject:
        meta_parts.insert(0, f"Môn học: {exam.subject}")
    meta_parts.append("Bản có đáp án & giải thích" if include_answers else "Đề luyện tập")
    meta_parts.append(f"Xuất lúc: {datetime.now(VN_TZ).strftime('%d/%m/%Y %H:%M')}")
    draw_wrapped(
        " | ".join(meta_parts),
        fontsize=9.0,
        bold=False,
        color=(0.35, 0.42, 0.52),
        space_after=14.0,
        center=True,
    )

    # Questions
    for idx, q in enumerate(questions, start=1):
        correct_set = {str(a).strip().upper() for a in (q.correct_answers_json or [])}
        draw_wrapped(
            f"Câu {idx}. {q.content}",
            fontsize=10.5,
            bold=True,
            color=(0.06, 0.09, 0.16),
            space_after=2.5,
        )
        options = q.options_json or {}
        for opt_key in sorted(options.keys()):
            opt_text = str(options[opt_key])
            is_correct = include_answers and (opt_key.upper() in correct_set)
            prefix = f"{opt_key}. {opt_text}" + ("  [Đáp án đúng]" if is_correct else "")
            draw_wrapped(
                prefix,
                fontsize=10.0,
                bold=is_correct,
                indent=14.0,
                color=(0.02, 0.47, 0.34) if is_correct else (0.15, 0.20, 0.28),
                space_after=2.0,
            )
        y += 5.0

    # Summary Answer Key & Explanations
    if include_answers and questions:
        new_page()
        draw_wrapped(
            "BẢNG ĐÁP ÁN TỔNG HỢP",
            fontsize=13.0,
            bold=True,
            color=(0.12, 0.23, 0.54),
            space_after=10.0,
            center=True,
        )
        # Render compact grid: 5 answers per line
        row_items: list[str] = []
        for idx, q in enumerate(questions, start=1):
            ans_str = ",".join(sorted({str(a).upper() for a in (q.correct_answers_json or [])}))
            row_items.append(f"{idx}. {ans_str}")
            if len(row_items) == 5 or idx == len(questions):
                draw_wrapped(
                    "    |    ".join(row_items),
                    fontsize=10.0,
                    bold=False,
                    color=(0.06, 0.09, 0.16),
                    space_after=3.5,
                )
                row_items = []

        explained = [(idx, q) for idx, q in enumerate(questions, start=1) if (q.explanation or "").strip()]
        if explained:
            y += 10.0
            draw_wrapped(
                "GIẢI THÍCH CHI TIẾT",
                fontsize=12.0,
                bold=True,
                color=(0.12, 0.23, 0.54),
                space_after=6.0,
            )
            for idx, q in explained:
                ans_str = ", ".join(sorted({str(a).upper() for a in (q.correct_answers_json or [])}))
                draw_wrapped(
                    f"Câu {idx} ({ans_str}): {(q.explanation or '').strip()}",
                    fontsize=9.5,
                    bold=False,
                    color=(0.15, 0.20, 0.28),
                    space_after=4.0,
                )

    # Page numbers footer
    total_pages = len(doc)
    for p_idx, p in enumerate(doc, start=1):
        footer = f"QuizPrep — Trang {p_idx}/{total_pages}"
        tw = reg_font.text_length(footer, fontsize=8.5)
        p.insert_text(
            ((page_w - tw) / 2.0, page_h - 24.0),
            footer,
            fontname="qp_reg",
            fontsize=8.5,
            color=(0.50, 0.55, 0.62),
        )

    pdf_bytes = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return pdf_bytes
