from io import BytesIO
from pathlib import Path
import unittest

from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from docx.shared import RGBColor

from app.parser import parse_docx_bytes, parse_text

SAMPLE_DOCX_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "On_Tap_Trac_Nghiem_Lap_Trinh_Web.docx"
)


def _docx_bytes(doc: Document) -> bytes:
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


class TestParserV11(unittest.TestCase):
    def test_docx_underline_single_and_tab_same_line(self):
        doc = Document()
        doc.add_paragraph("Câu 1. Phương án nào được gạch chân (khác dòng)?")
        p_a = doc.add_paragraph("A. Sai 1")
        p_b = doc.add_paragraph()
        r_b = p_b.add_run("B. Đáp án đúng gạch chân")
        r_b.underline = True
        doc.add_paragraph("C. Sai 2")
        doc.add_paragraph("D. Sai 3")

        doc.add_paragraph("Câu 2. Đáp án gạch chân trên cùng dòng cách nhau bởi Tab?")
        p_line1 = doc.add_paragraph()
        p_line1.add_run("A. Option A\t")
        r_b2 = p_line1.add_run("B. Option B")
        r_b2.underline = True
        p_line2 = doc.add_paragraph()
        r_c2 = p_line2.add_run("C. Option C")
        r_c2.underline = True
        p_line2.add_run("\tD. Option D")

        exams = parse_docx_bytes(_docx_bytes(doc))
        self.assertEqual(len(exams), 1)
        self.assertEqual(len(exams[0].warnings), 0)
        q1, q2 = exams[0].questions
        self.assertEqual(q1.correct_answers_json, ["B"])
        self.assertEqual(q1.question_type, "single")
        self.assertEqual(q2.correct_answers_json, ["B", "C"])
        self.assertEqual(q2.question_type, "multiple")

    def test_docx_red_color_and_highlight(self):
        doc = Document()
        doc.add_paragraph("Câu 1. Đáp án tô màu đỏ?")
        doc.add_paragraph("A. Màu đen mặc định")
        p_b = doc.add_paragraph()
        r_b = p_b.add_run("B. Chữ màu đỏ")
        r_b.font.color.rgb = RGBColor(0xFF, 0x00, 0x00)
        p_c = doc.add_paragraph()
        r_c = p_c.add_run("C. Màu đen tường minh")
        r_c.font.color.rgb = RGBColor(0x00, 0x00, 0x00)
        doc.add_paragraph("D. Bình thường")

        doc.add_paragraph("Câu 2. Đáp án tô nền highlight?")
        p_hl = doc.add_paragraph()
        p_hl.add_run("A. Thường\t")
        r_hl = p_hl.add_run("B. Highlight vàng")
        r_hl.font.highlight_color = WD_COLOR_INDEX.YELLOW

        exams = parse_docx_bytes(_docx_bytes(doc))
        self.assertEqual(len(exams[0].questions), 2)
        self.assertEqual(exams[0].questions[0].correct_answers_json, ["B"])
        self.assertEqual(exams[0].questions[1].correct_answers_json, ["B"])

    def test_docx_all_labels_bold_but_one_underlined_and_bold_differentiation(self):
        doc = Document()
        # Question 1: All 4 labels A. B. C. D. bold, and ONLY C is underlined
        doc.add_paragraph("Câu 1. Cả 4 nhãn đều in đậm nhưng đáp án C gạch chân?")
        for lbl, text, is_u in [
            ("A. ", "Lựa chọn A", False),
            ("B. ", "Lựa chọn B", False),
            ("C. ", "Lựa chọn C đúng", True),
            ("D. ", "Lựa chọn D", False),
        ]:
            p = doc.add_paragraph()
            r_lbl = p.add_run(lbl)
            r_lbl.bold = True
            r_txt = p.add_run(text)
            if is_u:
                r_txt.underline = True

        # Question 2: Only 1 option is bold (no underline/color) -> detected via bold
        doc.add_paragraph("Câu 2. Chỉ có 1 đáp án in đậm?")
        doc.add_paragraph("A. Bình thường 1")
        p_b = doc.add_paragraph()
        r_b = p_b.add_run("B. In đậm duy nhất")
        r_b.bold = True
        doc.add_paragraph("C. Bình thường 2")

        # Question 3: All 4 labels bold uniformly with NO answer table -> skipped cleanly
        doc.add_paragraph("Câu 3. Cả 4 nhãn in đậm giống nhau và không có bảng đáp án?")
        for lbl, text in [("A. ", "1"), ("B. ", "2"), ("C. ", "3"), ("D. ", "4")]:
            p = doc.add_paragraph()
            r = p.add_run(lbl)
            r.bold = True
            p.add_run(text)

        exams = parse_docx_bytes(_docx_bytes(doc))
        self.assertEqual(len(exams[0].questions), 2)
        self.assertEqual(exams[0].questions[0].correct_answers_json, ["C"])
        self.assertEqual(exams[0].questions[1].correct_answers_json, ["B"])
        self.assertEqual(len(exams[0].warnings), 1)
        self.assertIn("Câu 3", exams[0].warnings[0])

    def test_txt_star_markers_and_inline_answer_line(self):
        raw_txt = (
            "Câu 1. Dấu sao đứng trước nhãn?\n"
            "A. Sai\n"
            "*B. Đáp án đúng có sao\n"
            "C. Sai 2\n"
            "\n"
            "Câu 2. Dấu sao sau nhãn và nhiều đáp án?\n"
            "A*. Đúng 1\t*B. Đúng 2\n"
            "C. Sai\n"
            "\n"
            "Câu 3. Dòng Đáp án ngay dưới câu hỏi?\n"
            "A. Lựa chọn A\n"
            "B. Lựa chọn B\n"
            "C. Lựa chọn C\n"
            "Đáp án: A, C\n"
        )
        exams = parse_text(raw_txt, default_title="Azota TXT")
        self.assertEqual(len(exams), 1)
        self.assertEqual(len(exams[0].warnings), 0)
        q1, q2, q3 = exams[0].questions
        self.assertEqual(q1.correct_answers_json, ["B"])
        self.assertEqual(q1.options_json["B"], "Đáp án đúng có sao")
        self.assertEqual(q2.correct_answers_json, ["A", "B"])
        self.assertEqual(q2.question_type, "multiple")
        self.assertEqual(q2.options_json["A"], "Đúng 1")
        self.assertEqual(q2.options_json["B"], "Đúng 2")
        self.assertEqual(q3.correct_answers_json, ["A", "C"])
        self.assertEqual(q3.question_type, "multiple")

    def test_original_111_questions_docx_backward_compatibility(self):
        data = SAMPLE_DOCX_PATH.read_bytes()
        exams = parse_docx_bytes(data)
        self.assertEqual(len(exams), 3)
        self.assertEqual([len(e.questions) for e in exams], [30, 48, 33])
        self.assertEqual(sum(len(e.questions) for e in exams), 111)
        self.assertTrue(all(len(e.warnings) == 0 for e in exams))
        self.assertEqual(exams[0].questions[17].correct_answers_json, ["D"])
        self.assertEqual(exams[1].questions[17].correct_answers_json, ["A", "B"])
        self.assertEqual(exams[2].questions[30].correct_answers_json, ["B", "D"])


if __name__ == "__main__":
    unittest.main()
