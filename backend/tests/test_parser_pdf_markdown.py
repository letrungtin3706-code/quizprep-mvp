import sys
import unittest
from pathlib import Path

import pymupdf as fitz

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.parser import parse_pdf_bytes, parse_text


class TestMarkdownAndPdfParser(unittest.TestCase):
    def test_60_question_markdown_exam_with_mixed_markers_and_quick_table(self):
        letters = ["A", "B", "C", "D"]
        expected_answers: dict[int, str] = {}
        lines: list[str] = [
            "# ĐỀ THI CHỦ NGHĨA XÃ HỘI KHOA HỌC",
            "**Quy ước:** Đọc kỹ câu hỏi trước khi chọn đáp án.",
            "---",
            "## PHẦN MỞ ĐẦU",
        ]

        # Build 60 questions with varied markdown styles
        for idx in range(1, 61):
            ans = letters[(idx * 3) % 4]
            expected_answers[idx] = ans

            if idx == 21:
                lines.append("---")
                lines.append("## CHƯƠNG 2: SỨ MỆNH LỊCH SỬ CỦA GIAI CẤP CÔNG NHÂN")
            elif idx == 41:
                lines.append("---")
                lines.append("# BỘ ĐỀ ÔN TẬP TỔNG HỢP")

            if idx % 4 == 1:
                q_header = f"**Câu {idx}.** Nội dung câu hỏi số {idx} về chủ nghĩa xã hội khoa học?"
            elif idx % 4 == 2:
                q_header = f"**Câu {idx}:** Nội dung câu hỏi số {idx} về chủ nghĩa xã hội khoa học?"
            elif idx % 4 == 3:
                q_header = f"### Câu {idx}. Nội dung câu hỏi số {idx} về chủ nghĩa xã hội khoa học?"
            else:
                q_header = f"{idx}. Nội dung câu hỏi số {idx} về chủ nghĩa xã hội khoa học?"

            lines.append(q_header)

            # First 30 questions have inline * markers in various formats; last 30 rely on answer table
            use_inline_star = idx <= 30
            for opt in letters:
                text = f"Phương án {opt} của câu {idx}"
                if use_inline_star and opt == ans:
                    if idx % 3 == 0:
                        lines.append(f"**{opt}.** {text}") if False else lines.append(f"\\*{opt}. {text}")
                    elif idx % 3 == 1:
                        lines.append(f"*{opt}. {text}")
                    else:
                        lines.append(f"**\\*{opt}.** {text}")
                else:
                    lines.append(f"{opt}. {text}")

        lines.append("---")
        lines.append("## TỔNG HỢP ĐÁP ÁN NHANH")

        # Format answer table in chunks using |, spaces, -, :
        chunk: list[str] = []
        for idx in range(1, 61):
            ans = expected_answers[idx]
            if idx <= 40:
                chunk.append(f"{idx}.{ans}")
                if len(chunk) == 5:
                    lines.append(" | ".join(chunk))
                    chunk = []
            elif idx <= 50:
                lines.append(f"{idx}. {ans}")
            elif idx <= 55:
                lines.append(f"{idx}-{ans}")
            else:
                lines.append(f"{idx}:{ans}")
        if chunk:
            lines.append(" | ".join(chunk))

        raw_md = "\n".join(lines)
        exams = parse_text(raw_md, default_title="De_Tai_Len.txt", custom_title=None)

        self.assertEqual(len(exams), 1)
        exam = exams[0]
        self.assertEqual(exam.title, "ĐỀ THI CHỦ NGHĨA XÃ HỘI KHOA HỌC")
        self.assertEqual(exam.warnings, [])
        self.assertEqual(len(exam.questions), 60)

        for q in exam.questions:
            exp = expected_answers[q.order_index]
            self.assertEqual(q.correct_answers_json, [exp], f"Mismatch at question {q.order_index}")
            self.assertEqual(q.question_type, "single")
            for opt in letters:
                self.assertIn(opt, q.options_json)
                self.assertEqual(q.options_json[opt], f"Phương án {opt} của câu {q.order_index}")
                self.assertNotIn("---", q.options_json[opt])
                self.assertNotIn("Quy ước", q.options_json[opt])

    def test_pdf_color_highlight_and_bold_detection(self):
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)

        y = 60
        # Question 1: Red text on option B
        page.insert_text((50, y), "Cau 1. Giao thuc web nao hoat dong khong trang thai?", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 20
        page.insert_text((60, y), "A. FTP", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 18
        page.insert_text((60, y), "B. HTTP", fontsize=11, fontname="helv", color=(1, 0, 0))
        y += 18
        page.insert_text((60, y), "C. SMTP", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 18
        page.insert_text((60, y), "D. SSH", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 30

        # Question 2: Yellow highlight background drawing on option C
        page.insert_text((50, y), "Cau 2. The HTML nao dung de tao lien ket?", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 20
        page.insert_text((60, y), "A. <p>", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 18
        page.insert_text((60, y), "B. <div>", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 18
        # Draw highlight rect behind C
        page.draw_rect(fitz.Rect(58, y - 12, 160, y + 4), color=(1, 1, 0), fill=(1, 1, 0))
        page.insert_text((60, y), "C. <a>", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 18
        page.insert_text((60, y), "D. <span>", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 30

        # Question 3: Unique bold on option D
        page.insert_text((50, y), "Cau 3. Phuong thuc HTTP nao dung de xoa tai nguyen?", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 20
        page.insert_text((60, y), "A. GET", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 18
        page.insert_text((60, y), "B. POST", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 18
        page.insert_text((60, y), "C. PUT", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 18
        page.insert_text((60, y), "D. DELETE", fontsize=11, fontname="hebo", color=(0, 0, 0))

        pdf_bytes = doc.tobytes()
        doc.close()

        exams = parse_pdf_bytes(pdf_bytes, default_title="Sample_PDF.pdf")
        self.assertEqual(len(exams), 1)
        exam = exams[0]
        self.assertEqual(exam.warnings, [])
        self.assertEqual(len(exam.questions), 3)
        self.assertEqual(exam.questions[0].correct_answers_json, ["B"])
        self.assertEqual(exam.questions[1].correct_answers_json, ["C"])
        self.assertEqual(exam.questions[2].correct_answers_json, ["D"])


if __name__ == "__main__":
    unittest.main()
