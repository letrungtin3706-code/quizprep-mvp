import asyncio
import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app.ai_parser import _AI_FIX_CACHE, _AI_FULL_PARSE_CACHE
from app.parser import parse_text, parse_text_preview
from app.routers.exams import ai_fix_preview_questions, parse_exam_preview
from app.schemas import AiFixQuestionInput, AiFixQuestionsRequest


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        return self._payload


class SmartParserAndAiFallbackTestCase(unittest.TestCase):
    def setUp(self) -> None:
        _AI_FULL_PARSE_CACHE.clear()
        _AI_FIX_CACHE.clear()

    def test_three_column_markdown_table_extracts_explanations_and_cleans_links(self) -> None:
        sample = """
## ĐỀ TRẮC NGHIỆM TỔNG HỢP CHƯƠNG 1

**Câu 1.** Chọn phát biểu đúng nhất về website động.

* **A.** Website động là website có giao diện tự động thay đổi theo thiết bị.
* **B.** Website động là website cho phép xem văn bản, hình ảnh.
* **C.** Website động có khả năng thay đổi nội dung theo trạng thái đăng nhập.
* **D.** Website động thường xuyên được cập nhật bởi lập trình viên.

**Câu 2.** Trong URL dưới đây, thành phần nào dùng để truyền tham số đến máy chủ?
`[https://www.bookstore.com/products?category=book&id=12](https://www.bookstore.com/products?category=book&id=12)`

* **A.** `https`
* **B.** `/products`
* **C.** `[www.bookstore.com](https://www.bookstore.com)`
* **D.** `category=book&id=12`

---

## BẢNG ĐÁP ÁN VÀ GIẢI THÍCH

| Câu | Đáp án | Giải thích |
| --- | --- | --- |
| **1** | **C** | Website động có khả năng thay đổi nội dung theo trạng thái đăng nhập. *(Câu A là Responsive Web Design).* |
| **2** | **D** | `category=book&id=12` là chuỗi truy vấn (query string) nằm sau dấu `?`. |
"""
        exams = parse_text(sample)
        self.assertEqual(len(exams), 1)
        exam = exams[0]
        self.assertEqual(exam.title, "ĐỀ TRẮC NGHIỆM TỔNG HỢP CHƯƠNG 1")
        self.assertEqual(len(exam.questions), 2)

        q1, q2 = exam.questions
        self.assertEqual(q1.correct_answers_json, ["C"])
        self.assertIsNotNone(q1.explanation)
        self.assertIn("Website động có khả năng thay đổi nội dung", q1.explanation or "")
        self.assertIn("(Câu A là Responsive Web Design).", q1.explanation or "")
        self.assertNotIn("*(", q1.explanation or "")

        self.assertEqual(q2.correct_answers_json, ["D"])
        self.assertIn("https://www.bookstore.com/products?category=book&id=12", q2.content)
        self.assertNotIn("](https://", q2.content)
        self.assertEqual(q2.options_json["A"], "https")
        self.assertEqual(q2.options_json["C"], "www.bookstore.com")
        self.assertEqual(q2.options_json["D"], "category=book&id=12")
        self.assertIsNotNone(q2.explanation)
        self.assertIn("category=book&id=12 là chuỗi truy vấn", q2.explanation or "")

        # Preview mode should also return 0 needs_review and full explanations
        prev = parse_text_preview(sample)
        self.assertEqual(len(prev), 1)
        self.assertEqual(prev[0].review_count, 0)
        self.assertTrue(all(q.explanation for q in prev[0].questions))

    def test_answer_lines_with_inline_explanation_and_multiline_inline_explanation(self) -> None:
        sample = """
Câu 1. HTTP là viết tắt của từ gì?
A. HyperText Transfer Protocol
B. HyperText Markup Language
C. Hyper Transfer Protocol
D. Hybrid Text Transfer Protocol
Giải thích: HTTP là giao thức truyền tải siêu văn bản.
Nó hoạt động trên mô hình Client - Server.

Câu 2. Mã trạng thái 404 có nghĩa là gì?
A. Thành công
B. Không tìm thấy tài nguyên
C. Lỗi máy chủ
D. Chuyển hướng

## ĐÁP ÁN
1. A
2. B — Mã 404 (Not Found) nghĩa là máy chủ không tìm thấy tài nguyên yêu cầu.
"""
        exams = parse_text(sample)
        self.assertEqual(len(exams), 1)
        q1, q2 = exams[0].questions
        self.assertEqual(q1.correct_answers_json, ["A"])
        self.assertIn("HTTP là giao thức truyền tải siêu văn bản.", q1.explanation or "")
        self.assertIn("Client - Server", q1.explanation or "")
        self.assertEqual(q2.correct_answers_json, ["B"])
        self.assertIn("Mã 404 (Not Found)", q2.explanation or "")

    def test_hybrid_parse_preview_uses_zero_ai_for_valid_exam_and_falls_back_for_messy_text(self) -> None:
        clean_exam = """
Câu 1. 2 + 2 bằng mấy?
*A. 4
B. 5
"""
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}), patch(
            "app.ai_parser.requests.post"
        ) as mock_post:
            res = asyncio.run(
                parse_exam_preview(file=None, raw_text=clean_exam, title=None, use_ai_fallback=True)
            )
            self.assertFalse(res.used_ai)
            self.assertEqual(res.total_questions, 1)
            self.assertEqual(mock_post.call_count, 0)

        messy_text = "Đề ôn tập nhanh: Hỏi giao thức bảo mật cổng 443 là gì? Chọn giữa HTTP, HTTPS (đúng), FTP."
        fake_ai_json = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": '{"title": "Đề ôn tập nhanh", "questions": [{"content": "Giao thức bảo mật cổng 443 là gì?", "options": {"A": "HTTP", "B": "HTTPS", "C": "FTP"}, "correct_answers": ["B"], "explanation": "HTTPS chạy trên cổng 443."}]}'
                            }
                        ]
                    }
                }
            ]
        }

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}), patch(
            "app.ai_parser.requests.post", return_value=_FakeResponse(200, fake_ai_json)
        ) as mock_post:
            res1 = asyncio.run(
                parse_exam_preview(file=None, raw_text=messy_text, title=None, use_ai_fallback=True)
            )
            self.assertTrue(res1.used_ai)
            self.assertEqual(res1.total_questions, 1)
            self.assertEqual(res1.questions[0].correct_answers, ["B"])
            self.assertEqual(res1.questions[0].explanation, "HTTPS chạy trên cổng 443.")
            self.assertEqual(mock_post.call_count, 1)

            # Second identical call hits SHA-256 cache -> 0 additional API calls
            res2 = asyncio.run(
                parse_exam_preview(file=None, raw_text=messy_text, title=None, use_ai_fallback=True)
            )
            self.assertTrue(res2.used_ai)
            self.assertEqual(mock_post.call_count, 1)

    def test_surgical_ai_fix_questions_endpoint_and_missing_key_503(self) -> None:
        req = AiFixQuestionsRequest(
            questions=[
                AiFixQuestionInput(
                    index=0,
                    content="URL viết tắt của từ gì?",
                    options={
                        "A": "Unique Resource Locator",
                        "B": "Uniform Resource Locator",
                    },
                    correct_answers=[],
                    warning_reason="Chưa nhận diện được đáp án đúng.",
                )
            ],
            raw_context="Đáp án: Câu 1 B - Uniform Resource Locator",
        )

        # Missing GEMINI_API_KEY -> clean 503
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            with self.assertRaises(HTTPException) as ctx:
                ai_fix_preview_questions(req)
            self.assertEqual(ctx.exception.status_code, 503)

        fake_fix_json = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": '{"fixed_questions": [{"index": 0, "content": "URL viết tắt của từ gì?", "options": {"A": "Unique Resource Locator", "B": "Uniform Resource Locator"}, "correct_answers": ["B"], "explanation": "URL viết tắt của Uniform Resource Locator."}]}'
                            }
                        ]
                    }
                }
            ]
        }
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}), patch(
            "app.ai_parser.requests.post", return_value=_FakeResponse(200, fake_fix_json)
        ) as mock_post:
            r1 = ai_fix_preview_questions(req)
            self.assertFalse(r1.cached)
            self.assertEqual(len(r1.fixed_questions), 1)
            self.assertEqual(r1.fixed_questions[0].correct_answers, ["B"])
            self.assertFalse(r1.fixed_questions[0].needs_review)
            self.assertEqual(mock_post.call_count, 1)

            # Second identical call hits cache -> 0 additional API calls
            r2 = ai_fix_preview_questions(req)
            self.assertTrue(r2.cached)
            self.assertEqual(mock_post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
