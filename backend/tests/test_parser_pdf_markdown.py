from io import BytesIO
import sys
import unittest
from pathlib import Path

from docx import Document
import pymupdf as fitz

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.parser import parse_docx_bytes, parse_pdf_bytes, parse_text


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

    def _build_15_noisy_bullet_questions(self) -> list[str]:
        lines: list[str] = ["# ĐỀ ÔN TẬP TRẮC NGHIỆM (COPY TỪ AI)"]
        for idx in range(1, 16):
            lines.append(f"**Câu {idx}.** Nội dung câu hỏi số {idx}?")
            if idx == 14:
                # Verify varied bullet prefixes & closing paren
                lines.append("• a) Phương án A của câu 14")
                lines.append("+ b) Phương án B của câu 14")
                lines.append("– c) Phương án C của câu 14")
                lines.append("— d) Phương án D của câu 14")
            else:
                lines.append(f"- a. Phương án A của câu {idx}")
                lines.append(f"- b. Phương án B của câu {idx}")
                lines.append(f"- c. Phương án C của câu {idx}")
                lines.append(f"- d. Phương án D của câu {idx}")
        return lines

    def test_15_question_bullet_lowercase_with_markdown_table_answer_key(self):
        expected = {
            1: "C", 2: "C", 3: "D", 4: "D", 5: "B",
            6: "D", 7: "D", 8: "C", 9: "C", 10: "B",
            11: "B", 12: "D", 13: "A", 14: "A", 15: "A",
        }
        lines = self._build_15_noisy_bullet_questions()
        lines.extend([
            "---",
            "### BẢNG ĐÁP ÁN ĐỐI CHIẾU",
            "| Câu | Đáp án | Câu | Đáp án | Câu | Đáp án |",
            "| --- | --- | --- | --- | --- | --- |",
            "| **1** | **c** | **6** | **d** | **11** | **b** |",
            "| **2** | **c** | **7** | **d** | **12** | **d** |",
            "| **3** | **d** | **8** | **c** | **13** | **a** |",
            "| **4** | **d** | **9** | **c** | **14** | **a** |",
            "| **5** | **b** | **10** | **b** *(kiểm tra lại với* **d** *theo đáp án trường)* | **15** | **a** |",
        ])

        exams = parse_text("\n".join(lines), default_title="Noisy_MD.txt")
        self.assertEqual(len(exams), 1)
        exam = exams[0]
        self.assertEqual(exam.warnings, [])
        self.assertEqual(len(exam.questions), 15)
        for q in exam.questions:
            self.assertEqual(set(q.options_json.keys()), {"A", "B", "C", "D"})
            self.assertEqual(
                q.correct_answers_json,
                [expected[q.order_index]],
                f"Mismatch at question {q.order_index}",
            )

    def test_15_question_bullet_lowercase_with_glued_answer_table(self):
        expected = {
            1: "C", 2: "C", 3: "D", 4: "D", 5: "B",
            6: "D", 7: "D", 8: "C", 9: "C", 10: "B",
            11: "B", 12: "D", 13: "A", 14: "A", 15: "A",
        }
        lines = self._build_15_noisy_bullet_questions()
        lines.append(
            "CâuĐáp ánCâuĐáp ánCâuĐáp án"
            "1c6d11b2c7d12d3d8c13a4d9c14a"
            "5b10b (kiểm tra lại với d theo đáp án trường)15a"
        )

        exams = parse_text("\n".join(lines), default_title="Noisy_Glued.txt")
        self.assertEqual(len(exams), 1)
        exam = exams[0]
        self.assertEqual(exam.warnings, [])
        self.assertEqual(len(exam.questions), 15)
        for q in exam.questions:
            self.assertEqual(set(q.options_json.keys()), {"A", "B", "C", "D"})
            self.assertEqual(
                q.correct_answers_json,
                [expected[q.order_index]],
                f"Mismatch at question {q.order_index}",
            )

    def test_bullet_with_star_marks_correct_answer_while_plain_dash_does_not(self):
        raw = "\n".join([
            "Câu 1. Thủ đô của Việt Nam là gì?",
            "- a. TP. Hồ Chí Minh",
            "- *b. Hà Nội",
            "- c. Đà Nẵng",
            "- d. Huế",
            "Câu 2. Giao thức bảo mật web?",
            "- A) HTTP",
            "- *B) HTTPS",
            "- C) FTP",
            "- D) Telnet",
        ])
        exams = parse_text(raw, default_title="Bullet_Star.txt")
        self.assertEqual(len(exams), 1)
        exam = exams[0]
        self.assertEqual(exam.warnings, [])
        self.assertEqual(len(exam.questions), 2)
        self.assertEqual(exam.questions[0].correct_answers_json, ["B"])
        self.assertEqual(exam.questions[0].options_json["B"], "Hà Nội")
        self.assertEqual(exam.questions[1].correct_answers_json, ["B"])
        self.assertEqual(exam.questions[1].options_json["B"], "HTTPS")

    def test_exact_ai_star_bullet_exam_text_and_docx(self):
        expected = {
            1: "C", 2: "C", 3: "D", 4: "D", 5: "B",
            6: "D", 7: "D", 8: "C", 9: "C", 10: "B",
            11: "B", 12: "D", 13: "A", 14: "A", 15: "A",
        }
        raw_ai_exam = """### ĐỀ ÔN TẬP TRẮC NGHIỆM (15 CÂU)

**Câu 1.** Chỉ ra định nghĩa đúng nhất về giai cấp công nhân:
* a. Là giai cấp đông đảo trong dân cư và có khả năng cách mạng to lớn
* b. Là giai cấp bị áp bức, bóc lột nặng nề nhất
* c. Là giai cấp lao động trong nền sản xuất công nghiệp với trình độ kỹ thuật và công nghệ ngày càng hiện đại
* d. Là giai cấp ra đời gắn liền với nền sản xuất nông nghiệp của xã hội

**Câu 2.** Cơ cấu xã hội của xã hội TBCN được đặc trưng bởi hai giai cấp cơ bản đối lập nhau về lợi ích là:
* a. Giai cấp tư sản và tầng lớp trí thức
* b. Giai cấp nông dân và giai cấp tư sản
* c. Giai cấp tư sản và giai cấp vô sản
* d. Giai cấp tư sản và giai cấp địa chủ

**Câu 3.** Đặc điểm nào sau đây không phải là đặc điểm của giai cấp công nhân?
* a. Có hệ tư tưởng là chủ nghĩa Mác - Lênin
* b. Có bản chất quốc tế và bản sắc dân tộc
* c. Có lợi ích cơ bản đối lập trực tiếp với lợi ích cơ bản của giai cấp tư sản
* d. Có phương thức lao động mang tính sáng tạo cá nhân

**Câu 4.** Giai cấp có sứ mệnh xóa bỏ CNTB, xây dựng CNXH và CNCS là:
* a. Giai cấp tư sản
* b. Giai cấp nông dân
* c. Tầng lớp trí thức
* d. Giai cấp công nhân

**Câu 5.** Giai cấp công nhân thông qua con đường nào để giải phóng mình và giải phóng nhân dân lao động?
* a. Đấu tranh nghị viện
* b. Cách mạng xã hội chủ nghĩa
* c. Bãi công
* d. Biểu tình

**Câu 6.** Lĩnh vực nào sau đây không thuộc đối tượng nghiên cứu của CNXH khoa học?
* a. Chế độ dân chủ XHCN
* b. Sứ mệnh lịch sử của giai cấp công nhân
* c. Thời kỳ quá độ lên CNXH
* d. Quá trình hình thành Đảng Cộng sản Việt Nam

**Câu 7.** Nhân tố chủ quan để giai cấp công nhân hoàn thành sứ mệnh lịch sử của mình:
* a. Giai cấp công nhân là lực lượng đông đảo trong xã hội
* b. Giai cấp công nhân phải có ý thức tổ chức kỷ luật cao
* c. Giai cấp công nhân phải phát triển về số lượng
* d. Giai cấp công nhân phải tổ chức ra chính đảng của mình

**Câu 8.** Nội dung sứ mệnh lịch sử của giai cấp công nhân là:
* a. Liên minh với địa chủ để xây dựng CNXH
* b. Xóa bỏ chế độ phong kiến
* c. Lãnh đạo, tổ chức giành chính quyền và xây dựng CNXH, CNCS
* d. Cùng với giai cấp tư sản xây dựng CNXH

**Câu 9.** Phong trào của giai cấp công nhân chống lại giai cấp tư sản nổ ra ngay từ khi:
* a. Chế độ phong kiến bắt đầu suy tàn
* b. Chủ nghĩa tư bản tiêu vong
* c. Chủ nghĩa tư bản hình thành và phát triển
* d. Chủ nghĩa Mác - Lênin ra đời

**Câu 10.** Theo Lênin, quy luật hình thành và phát triển Đảng Cộng sản của giai cấp công nhân là:
* a. Chủ nghĩa Mác - Lênin kết hợp với phong trào công nhân với phong trào yêu nước
* b. Chủ nghĩa Mác kết hợp với phong trào công nhân
* c. Chủ nghĩa Mác - Lênin kết hợp với phong trào tư sản
* d. Chủ nghĩa Mác - Lênin kết hợp với phong trào công nhân

**Câu 11.** Theo quan điểm của chủ nghĩa Mác - Lênin, luận điểm nào sau đây nói về bản chất của giai cấp tư sản?
* a. Giai cấp tư sản thực hiện chính sách an sinh xã hội
* b. Giai cấp tư sản bóc lột giá trị thặng dư
* c. Giai cấp tư sản đổi mới phương pháp quản lý
* d. Giai cấp tư sản tích cực áp dụng tiến bộ khoa học kỹ thuật và công nghệ

**Câu 12.** Tìm ý đúng điền vào (…) trong câu nói của C.Mác và Ph.Ăngghen: *“Trong tất cả các giai cấp hiện đang đối lập với giai cấp tư sản thì chỉ có giai cấp vô sản là giai cấp thật sự…”*
* a. Khoa học
* b. Tiên phong
* c. Triệt để
* d. Cách mạng

**Câu 13.** Tìm ý đúng điền vào chỗ trống trong câu nói của C.Mác và Ph.Ăngghen: *“Tất cả các giai cấp khác đều suy tàn và tiêu vong cùng với sự phát triển của đại công nghiệp, còn giai cấp vô sản lại là…… của bản thân nền đại công nghiệp”*
* a. Sản phẩm
* b. Chủ thể
* c. Sự phát triển
* d. Lực lượng

**Câu 14.** Vì sao giai cấp công nhân có sứ mệnh lịch sử là xóa bỏ CNTB, xây dựng CNXH và CNCS?
* a. Do địa vị kinh tế - xã hội
* b. Do nguồn gốc xuất thân
* c. Do chiếm số đông trong dân cư
* d. Do đại biểu cho trí tuệ của dân tộc và thời đại

**Câu 15.** Xét trong quan hệ sản xuất TBCN, giai cấp công nhân là:
* a. Giai cấp không có tư liệu sản xuất, đi làm thuê cho nhà tư bản, bị bóc lột giá trị thặng dư
* b. Giai cấp nghèo khổ nhất
* c. Giai cấp sở hữu tư liệu sản xuất
* d. Giai cấp có số lượng đông trong dân cư

---

### BẢNG ĐÁP ÁN ĐỐI CHIẾU

| Câu | Đáp án | Câu | Đáp án | Câu | Đáp án |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **1** | **c** | **6** | **d** | **11** | **b** |
| **2** | **c** | **7** | **d** | **12** | **d** |
| **3** | **d** | **8** | **c** | **13** | **a** |
| **4** | **d** | **9** | **c** | **14** | **a** |
| **5** | **b** | **10** | **b** *(kiểm tra lại với **d** theo đáp án trường)* | **15** | **a** |

📄 Nếu bạn muốn xuất đề này thành file Word hoặc PDF để in ra làm bài, hoặc muốn làm thêm phần kiểm tra nhanh cho Chương 3 vừa học, cứ nhắn mình nhé!
"""

        # 1) Direct pasted text
        exams = parse_text(raw_ai_exam, default_title="Đề thi tải lên", custom_title=None)
        self.assertEqual(len(exams), 1)
        exam = exams[0]
        self.assertEqual(exam.title, "ĐỀ ÔN TẬP TRẮC NGHIỆM (15 CÂU)")
        self.assertEqual(exam.warnings, [])
        self.assertEqual(len(exam.questions), 15)
        for q in exam.questions:
            self.assertEqual(set(q.options_json.keys()), {"A", "B", "C", "D"})
            self.assertEqual(q.correct_answers_json, [expected[q.order_index]])

        # 2) Same AI exam pasted into a .docx file with a Word table
        doc = Document()
        doc.add_paragraph("### ĐỀ ÔN TẬP TRẮC NGHIỆM (15 CÂU)")
        for idx in range(1, 16):
            doc.add_paragraph(f"Câu {idx}. Nội dung câu {idx}?")
            doc.add_paragraph(f"* a. Phương án A câu {idx}")
            doc.add_paragraph(f"* b. Phương án B câu {idx}")
            doc.add_paragraph(f"* c. Phương án C câu {idx}")
            doc.add_paragraph(f"* d. Phương án D câu {idx}")
        doc.add_paragraph("BẢNG ĐÁP ÁN ĐỐI CHIẾU")
        tbl = doc.add_table(rows=6, cols=6)
        rows_data = [
            ["Câu", "Đáp án", "Câu", "Đáp án", "Câu", "Đáp án"],
            ["1", "c", "6", "d", "11", "b"],
            ["2", "c", "7", "d", "12", "d"],
            ["3", "d", "8", "c", "13", "a"],
            ["4", "d", "9", "c", "14", "a"],
            ["5", "b", "10", "b (kiểm tra lại với d theo đáp án trường)", "15", "a"],
        ]
        for r_idx, row_vals in enumerate(rows_data):
            for c_idx, val in enumerate(row_vals):
                tbl.cell(r_idx, c_idx).text = val
        buf = BytesIO()
        doc.save(buf)

        docx_exams = parse_docx_bytes(buf.getvalue(), default_title="AI_Export.docx")
        self.assertEqual(len(docx_exams), 1)
        self.assertEqual(docx_exams[0].warnings, [])
        self.assertEqual(len(docx_exams[0].questions), 15)
        for q in docx_exams[0].questions:
            self.assertEqual(q.correct_answers_json, [expected[q.order_index]])

    def test_inline_explanation_between_questions_and_varied_ai_labels(self):
        raw = """## ĐỀ KIỂM TRA NHANH
Câu hỏi 1: Thủ đô của Pháp là gì?
- a. Lyon
- b. Paris
- c. Marseille
- d. Nice
✅ Đáp án: B. Paris
💡 Giải thích: Paris là thủ đô và thành phố lớn nhất của Pháp.

Question 2. Which HTTP method is idempotent?
* a. POST
* b. PUT
* c. CONNECT
* d. PATCH
Answer: B (PUT replaces the target resource)
Explanation: PUT is defined as idempotent by RFC 9110.

Bài 3) Chọn các ngôn ngữ chạy trên trình duyệt:
A. HTML
B. JavaScript
C. C++
D. CSS
=> Đáp án: B, D
"""
        exams = parse_text(raw, default_title="Fallback.txt")
        self.assertEqual(len(exams), 1)
        exam = exams[0]
        self.assertEqual(exam.title, "ĐỀ KIỂM TRA NHANH")
        self.assertEqual(exam.warnings, [])
        self.assertEqual(len(exam.questions), 3)

        self.assertEqual(exam.questions[0].correct_answers_json, ["B"])
        self.assertIn("Paris là thủ đô", exam.questions[0].explanation or "")

        self.assertEqual(exam.questions[1].correct_answers_json, ["B"])
        self.assertIn("RFC 9110", exam.questions[1].explanation or "")

        self.assertEqual(exam.questions[2].correct_answers_json, ["B", "D"])
        self.assertEqual(exam.questions[2].question_type, "multiple")

    def test_pdf_red_answer_with_yellow_study_highlights_on_other_options(self):
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        y = 60

        # Mirrors Q41: Option A is yellow-highlighted (study note), Option C is RED text (actual answer)
        page.insert_text((50, y), "41. Phan phoi theo lao dong la cua xa hoi nao?", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 20
        page.draw_rect(fitz.Rect(58, y - 12, 260, y + 4), color=(1, 1, 0), fill=(1, 1, 0))
        page.insert_text((60, y), "A. Xa hoi cong san chu nghia", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 18
        page.insert_text((60, y), "B. Xa hoi tu ban chu nghia", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 18
        page.insert_text((60, y), "C. Xa hoi xa hoi chu nghia", fontsize=11, fontname="helv", color=(1, 0, 0))
        y += 18
        page.insert_text((60, y), "D. Xa hoi chiem huu no le", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 30

        # Mirrors Q45: Options A, B, D all have yellow keyword highlights, while Option C is RED text
        page.insert_text((50, y), "45. Dac trung ve kinh te cua CNXH la:", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 20
        page.draw_rect(fitz.Rect(140, y - 12, 260, y + 4), color=(1, 1, 0), fill=(1, 1, 0))
        page.insert_text((60, y), "A. Che do do nhan dan lam chu", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 18
        page.draw_rect(fitz.Rect(75, y - 12, 180, y + 4), color=(1, 1, 0), fill=(1, 1, 0))
        page.insert_text((60, y), "B. Giai phong giai cap", fontsize=11, fontname="helv", color=(0, 0, 0))
        y += 18
        page.insert_text((60, y), "C. Co nen kinh te phat trien cao", fontsize=11, fontname="helv", color=(1, 0, 0))
        y += 18
        page.draw_rect(fitz.Rect(75, y - 12, 180, y + 4), color=(1, 1, 0), fill=(1, 1, 0))
        page.insert_text((60, y), "D. Co nha nuoc kieu moi", fontsize=11, fontname="helv", color=(0, 0, 0))

        pdf_bytes = doc.tobytes()
        doc.close()

        exams = parse_pdf_bytes(pdf_bytes, default_title="CIII_Mixed_Highlight.pdf")
        self.assertEqual(len(exams), 1)
        exam = exams[0]
        self.assertEqual(exam.warnings, [])
        self.assertEqual(len(exam.questions), 2)
        self.assertEqual(exam.questions[0].correct_answers_json, ["C"])
        self.assertEqual(exam.questions[0].question_type, "single")
        self.assertEqual(exam.questions[1].correct_answers_json, ["C"])
        self.assertEqual(exam.questions[1].question_type, "single")


if __name__ == "__main__":
    unittest.main()
