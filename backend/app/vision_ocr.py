import base64
import json
import os
import re
from typing import Any, Literal, Optional

import pymupdf as fitz
import requests

from app.parser import ParsedPreviewExam, ParsedPreviewQuestion

MAX_OCR_PAGES = 15
OCR_RENDER_DPI = 150
OCR_BATCH_SIZE = 3
DEFAULT_GEMINI_MODEL = "gemini-3.1-flash-lite"

SCAN_OCR_WARNING = (
    "File được nhận diện là PDF ảnh chụp và đã bóc tách bằng AI — vui lòng kiểm tra lại trước khi lưu"
)

_VISION_PROMPT = """Bạn là trợ lý số hóa đề thi trắc nghiệm tiếng Việt chính xác cao.
Hãy đọc toàn bộ các câu hỏi trắc nghiệm trên các trang ảnh đề thi đính kèm và trả về JSON THUẦN (không bọc markdown ```json) theo đúng schema sau:
{
  "suggested_title": "Tên đề thi nếu thấy trên trang (hoặc chuỗi rỗng)",
  "questions": [
    {
      "content": "Nội dung câu hỏi (viết công thức toán/lý/hóa bằng LaTeX trong dấu $...$)",
      "options": {"A": "Phương án A", "B": "Phương án B", "C": "Phương án C", "D": "Phương án D"},
      "correct_answers": ["A"],
      "explanation": null
    }
  ]
}
Quy tắc bắt buộc:
1. Giữ nguyên đầy đủ tiếng Việt có dấu; viết các công thức toán học, phân số, chỉ số bằng LaTeX inline $...$.
2. Nếu trên ảnh có dấu hiệu đánh dấu đáp án đúng (khoanh tròn chữ cái/phương án, đánh dấu tích ✓, gạch chân, tô màu hoặc tô highlight), hãy ghi chính xác chữ cái đó vào mảng "correct_answers" (ví dụ ["C"] hoặc ["A", "C"]). Nếu hoàn toàn không thấy dấu hiệu đáp án đúng, để "correct_answers": [].
3. Chỉ trích xuất câu hỏi trắc nghiệm hợp lệ, giữ đúng thứ tự xuất hiện trên trang.
"""


def get_gemini_config() -> tuple[str, str]:
    """Return (api_key, model_name) from environment variables."""
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    model = (os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    return api_key, model


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Phản hồi từ Gemini Vision không phải đối tượng JSON hợp lệ.")
    return parsed


def call_gemini_vision_batch(
    page_jpegs: list[bytes],
    *,
    model: str,
    api_key: str,
    timeout: int = 90,
) -> dict[str, Any]:
    """Send a batch of 1..3 rendered PDF page JPEGs to Gemini Vision API and return parsed JSON."""
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )
    parts: list[dict[str, Any]] = [{"text": _VISION_PROMPT}]
    for img_bytes in page_jpegs:
        parts.append(
            {
                "inline_data": {
                    "mime_type": "image/jpeg",
                    "data": base64.b64encode(img_bytes).decode("ascii"),
                }
            }
        )

    body = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }
    resp = requests.post(url, json=body, timeout=timeout)
    if resp.status_code >= 400:
        raise RuntimeError(f"Gemini Vision API trả về lỗi HTTP {resp.status_code}: {resp.text[:250]}")

    data = resp.json()
    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini Vision API không trả về nội dung nào.")
    content_parts = (candidates[0].get("content") or {}).get("parts") or []
    raw_text = "".join(str(p.get("text") or "") for p in content_parts)
    return _extract_json_object(raw_text)


def ocr_scanned_pdf_to_preview(
    pdf_bytes: bytes,
    *,
    default_title: Optional[str] = None,
    custom_title: Optional[str] = None,
) -> list[ParsedPreviewExam]:
    """
    Fallback OCR pipeline for scanned image-only PDFs using PyMuPDF 150 DPI rendering
    + Gemini Vision AI in batches of 2-3 pages.
    """
    api_key, model = get_gemini_config()
    if not api_key:
        raise ValueError(
            "File này là PDF dạng ảnh chụp (scan), nhưng máy chủ chưa cấu hình biến môi trường "
            "GEMINI_API_KEY để bật tính năng đọc đề bằng Vision AI."
        )

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        page_count = len(doc)
        if page_count == 0:
            raise ValueError("File PDF không có trang nào.")
        if page_count > MAX_OCR_PAGES:
            raise ValueError(
                f"File PDF ảnh chụp có {page_count} trang, vượt quá giới hạn an toàn "
                f"{MAX_OCR_PAGES} trang/lần. Vui lòng tách nhỏ file PDF (<= {MAX_OCR_PAGES} trang) rồi thử lại."
            )

        page_jpegs: list[bytes] = []
        for page in doc:
            pix = page.get_pixmap(dpi=OCR_RENDER_DPI, alpha=False)
            page_jpegs.append(pix.tobytes("jpeg", jpg_quality=80))
    finally:
        doc.close()

    detected_title: Optional[str] = None
    preview_questions: list[ParsedPreviewQuestion] = []
    warnings: list[str] = [SCAN_OCR_WARNING]
    review_count = 0

    for batch_start in range(0, len(page_jpegs), OCR_BATCH_SIZE):
        batch = page_jpegs[batch_start : batch_start + OCR_BATCH_SIZE]
        result = call_gemini_vision_batch(batch, model=model, api_key=api_key)

        if not detected_title:
            cand_title = str(result.get("suggested_title") or "").strip()
            if cand_title:
                detected_title = cand_title

        raw_qs = result.get("questions") or []
        if not isinstance(raw_qs, list):
            continue

        for item in raw_qs:
            if not isinstance(item, dict):
                continue
            q_content = str(item.get("content") or "").strip()
            raw_opts = item.get("options") or {}
            options: dict[str, str] = {}
            if isinstance(raw_opts, dict):
                for k, v in raw_opts.items():
                    key = str(k).strip().upper()
                    val = str(v or "").strip()
                    if key in ("A", "B", "C", "D", "E", "F") and val:
                        options[key] = val

            raw_ans = item.get("correct_answers") or []
            if isinstance(raw_ans, str):
                raw_ans = [raw_ans]
            valid_answers = sorted(
                {
                    str(a).strip().upper()
                    for a in raw_ans
                    if str(a).strip().upper() in options
                }
            )
            explanation = str(item.get("explanation") or "").strip() or None

            needs_review = False
            warning_reason: Optional[str] = None
            if not q_content or len(options) < 2:
                needs_review = True
                warning_reason = "Câu hỏi AI trích xuất còn thiếu nội dung hoặc ít hơn 2 phương án."
            elif not valid_answers:
                needs_review = True
                warning_reason = "Chưa nhận diện được đáp án đúng trên ảnh scan (hãy chọn thủ công)."

            if needs_review:
                review_count += 1

            q_type: Literal["single", "multiple"] = "multiple" if len(valid_answers) >= 2 else "single"
            preview_questions.append(
                ParsedPreviewQuestion(
                    order_index=len(preview_questions) + 1,
                    content=q_content or "(Chưa đọc rõ nội dung câu hỏi)",
                    options=options,
                    question_type=q_type,
                    correct_answers=valid_answers,
                    explanation=explanation,
                    image_data=None,
                    needs_review=needs_review,
                    warning_reason=warning_reason,
                )
            )

    final_title = (
        (custom_title or "").strip()
        or detected_title
        or (default_title or "").strip()
        or "Đề thi từ PDF ảnh chụp"
    )
    return [
        ParsedPreviewExam(
            title=final_title,
            description="Trích xuất tự động từ file PDF ảnh chụp bằng Vision AI.",
            questions=preview_questions,
            warnings=warnings,
            review_count=review_count,
        )
    ]
