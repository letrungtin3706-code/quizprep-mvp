from collections import OrderedDict
import hashlib
import json
import re
from typing import Any, Optional

from fastapi import HTTPException, status
import requests

from app.ai_explain import FALLBACK_GEMINI_MODELS, get_gemini_explain_config
from app.parser import ParsedPreviewExam, ParsedPreviewQuestion

MAX_AI_PARSE_CHARS = 28_000
MAX_AI_CACHE_ENTRIES = 128

_AI_FULL_PARSE_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_AI_FIX_CACHE: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()

_FULL_PARSE_SYSTEM_PROMPT = (
    "Bạn là công cụ bóc tách đề thi trắc nghiệm chuyên nghiệp cho nền tảng QuizPrep.\n"
    "Hãy đọc văn bản đầu vào (có thể lộn xộn, thiếu định dạng chuẩn, copy từ PDF/Word/ChatGPT) "
    "và trích xuất toàn bộ câu hỏi trắc nghiệm thành JSON hợp lệ.\n"
    "Quy tắc bắt buộc:\n"
    "1. CHỈ trả về duy nhất 1 JSON object theo cấu trúc:\n"
    '{"title": "Tên đề gợi ý", "questions": [{"content": "...", "options": {"A": "...", "B": "...", "C": "...", "D": "..."}, "correct_answers": ["A"], "explanation": "... hoặc null"}]}\n'
    "2. Giữ nguyên nội dung câu hỏi, phương án và công thức (nếu có công thức toán dùng LaTeX $...$). Không bỏ sót câu nào.\n"
    "3. Nếu tài liệu có bảng đáp án hoặc dòng giải thích ở bất kỳ đâu (ngay dưới câu hoặc cuối bài), hãy ánh xạ chính xác vào `correct_answers` và `explanation` của từng câu.\n"
    "4. Nếu câu hỏi hoàn toàn không có đáp án trong tài liệu, trả `correct_answers: []` (để người dùng tự chọn trong bước Xem trước).\n"
    "5. `options` dùng các khóa chữ cái in hoa A, B, C, D (hoặc A, B cho Đúng/Sai)."
)

_FIX_BROKEN_SYSTEM_PROMPT = (
    "Bạn là trợ lý hiệu đính đề trắc nghiệm cho QuizPrep.\n"
    "Bạn nhận danh sách một số câu hỏi đang bị thiếu đáp án đúng, thiếu phương án hoặc thiếu giải thích, "
    "kèm theo (tùy chọn) đoạn văn bản gốc của đề thi.\n"
    "Nhiệm vụ:\n"
    "1. CHỈ trả về JSON object dạng:\n"
    '{"fixed_questions": [{"index": 0, "content": "...", "options": {"A": "...", "B": "..."}, "correct_answers": ["A"], "explanation": "... hoặc null"}]}\n'
    "2. Giữ đúng `index` của từng câu hỏi được gửi vào.\n"
    "3. Ưu tiên tìm đáp án đúng và giải thích có sẵn trong `raw_context` (nếu có). Nếu `raw_context` không ghi đáp án, hãy suy luận đáp án đúng chính xác nhất về mặt học thuật và viết giải thích ngắn gọn (2-3 dòng tiếng Việt).\n"
    "4. Không bịa thêm câu mới ngoài danh sách `index` đã cho."
)


def _cache_get(cache: OrderedDict, key: str):
    if key in cache:
        cache.move_to_end(key)
        return cache[key]
    return None


def _cache_put(cache: OrderedDict, key: str, value: Any) -> None:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > MAX_AI_CACHE_ENTRIES:
        cache.popitem(last=False)


def _extract_json_payload(raw_text: str) -> dict[str, Any]:
    """Parse JSON object from Gemini response, tolerating markdown code fences."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("AI trả về nội dung rỗng.")
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    else:
        first = text.find("{")
        last = text.rfind("}")
        if first != -1 and last != -1 and last > first:
            text = text[first : last + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("AI không trả về JSON object hợp lệ.")
    return parsed


def _call_gemini_json(
    *,
    system_prompt: str,
    user_prompt: str,
    api_key: str,
    model: str,
    max_output_tokens: int = 8192,
    timeout: int = 45,
) -> dict[str, Any]:
    """Call Gemini REST API expecting JSON output, with automatic model fallback."""
    body = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": max_output_tokens,
            "responseMimeType": "application/json",
        },
    }

    candidate_models: list[str] = []
    for cand in (model, *FALLBACK_GEMINI_MODELS):
        cleaned = (cand or "").strip()
        if cleaned.startswith("models/"):
            cleaned = cleaned[len("models/") :]
        if cleaned and cleaned not in candidate_models:
            candidate_models.append(cleaned)

    last_status = 502
    resp = None
    for idx, cand_model in enumerate(candidate_models):
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{cand_model}:generateContent?key={api_key}"
        )
        try:
            resp = requests.post(url, json=body, timeout=timeout)
        except requests.RequestException as exc:
            if idx + 1 < len(candidate_models):
                continue
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Không thể kết nối tới dịch vụ AI bóc tách lúc này. Vui lòng thử lại sau.",
            ) from exc

        if resp.status_code < 400:
            break
        last_status = resp.status_code
        if resp.status_code in (404, 503, 429) and idx + 1 < len(candidate_models):
            continue
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Dịch vụ AI bóc tách tạm thời gián đoạn (HTTP {resp.status_code}). Vui lòng thử lại sau.",
        )

    if resp is None or resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Dịch vụ AI bóc tách tạm thời gián đoạn (HTTP {last_status}). Vui lòng thử lại sau.",
        )

    data = resp.json()
    candidates = data.get("candidates") or []
    if not candidates:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI không trả về dữ liệu bóc tách hợp lệ.",
        )
    parts = (candidates[0].get("content") or {}).get("parts") or []
    raw_out = "".join(str(p.get("text") or "") for p in parts).strip()
    try:
        return _extract_json_payload(raw_out)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI trả về định dạng JSON không hợp lệ. Vui lòng thử lại.",
        ) from exc


def _normalize_ai_question_dict(raw_q: dict[str, Any], order_index: int) -> ParsedPreviewQuestion:
    content = str(raw_q.get("content") or "").strip()
    raw_opts = raw_q.get("options") if isinstance(raw_q.get("options"), dict) else {}
    options: dict[str, str] = {}
    for k, v in raw_opts.items():
        key = str(k).strip().upper()
        val = str(v or "").strip()
        if len(key) == 1 and "A" <= key <= "F" and val:
            options[key] = val

    raw_ans = raw_q.get("correct_answers") if isinstance(raw_q.get("correct_answers"), list) else []
    valid_answers = sorted(
        {
            str(a).strip().upper()
            for a in raw_ans
            if str(a).strip().upper() in options
        }
    )

    exp_raw = raw_q.get("explanation")
    explanation = str(exp_raw).strip() if exp_raw is not None and str(exp_raw).strip() else None

    needs_review = False
    warning_reason: Optional[str] = None
    if not content or len(options) < 2:
        needs_review = True
        warning_reason = "Thiếu nội dung hoặc có ít hơn 2 phương án trả lời."
    elif not valid_answers:
        needs_review = True
        warning_reason = "Chưa nhận diện được đáp án đúng (vui lòng tick chọn đáp án đúng)."

    return ParsedPreviewQuestion(
        order_index=order_index,
        content=content or f"(Câu {order_index} chưa có nội dung)",
        options=options,
        question_type="multiple" if len(valid_answers) >= 2 else "single",
        correct_answers=valid_answers,
        explanation=explanation,
        needs_review=needs_review,
        warning_reason=warning_reason,
    )


def ai_parse_full_text(
    raw_text: str,
    *,
    default_title: Optional[str] = None,
    custom_title: Optional[str] = None,
) -> tuple[ParsedPreviewExam, bool]:
    """Fallback full-text AI parser with SHA-256 cache. Returns (ParsedPreviewExam, cached)."""
    api_key, model = get_gemini_explain_config()
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Tính năng AI dự phòng chưa được kích hoạt trên máy chủ (thiếu GEMINI_API_KEY).",
        )

    trimmed = (raw_text or "").strip()
    if not trimmed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nội dung đề thi trống, không thể bóc tách bằng AI.",
        )

    truncated = trimmed[:MAX_AI_PARSE_CHARS]
    cache_key = hashlib.sha256(truncated.encode("utf-8")).hexdigest()
    cached_payload = _cache_get(_AI_FULL_PARSE_CACHE, cache_key)
    cached = cached_payload is not None

    if cached_payload is None:
        user_prompt = (
            "Hãy bóc tách toàn bộ câu hỏi trắc nghiệm, đáp án đúng và giải thích (nếu có) "
            "từ văn bản sau thành JSON theo đúng cấu trúc yêu cầu:\n\n"
            f"{truncated}"
        )
        cached_payload = _call_gemini_json(
            system_prompt=_FULL_PARSE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            api_key=api_key,
            model=model,
        )
        _cache_put(_AI_FULL_PARSE_CACHE, cache_key, cached_payload)

    raw_questions = cached_payload.get("questions") or []
    questions: list[ParsedPreviewQuestion] = []
    warnings: list[str] = [
        "Đã dùng AI bóc tách nâng cao — vui lòng kiểm tra lại câu hỏi và đáp án trước khi lưu."
    ]
    if len(trimmed) > MAX_AI_PARSE_CHARS:
        warnings.append(
            f"Văn bản quá dài, AI đã bóc tách {MAX_AI_PARSE_CHARS:,} ký tự đầu tiên."
        )

    review_count = 0
    for idx, rq in enumerate(raw_questions, start=1):
        if not isinstance(rq, dict):
            continue
        pq = _normalize_ai_question_dict(rq, idx)
        if pq.needs_review:
            review_count += 1
            if pq.warning_reason:
                warnings.append(f"Câu {idx}: {pq.warning_reason}")
        questions.append(pq)

    ai_title = str(cached_payload.get("title") or "").strip()
    final_title = (
        (custom_title or "").strip()
        or ai_title
        or (default_title or "").strip()
        or "Đề thi bóc tách bằng AI"
    )
    return (
        ParsedPreviewExam(
            title=final_title,
            description=None,
            questions=questions,
            warnings=warnings,
            review_count=review_count,
        ),
        cached,
    )


def ai_fix_broken_questions(
    *,
    broken_questions: list[dict[str, Any]],
    raw_context: Optional[str] = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Surgical AI: repair ONLY the broken/needs_review questions. Returns (fixed_list, cached)."""
    api_key, model = get_gemini_explain_config()
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Tính năng AI chưa được kích hoạt trên máy chủ (thiếu GEMINI_API_KEY).",
        )

    if not broken_questions:
        return [], True

    context_excerpt = (raw_context or "").strip()[:14_000]
    req_blob = json.dumps(
        {"questions": broken_questions, "context": context_excerpt},
        ensure_ascii=False,
        sort_keys=True,
    )
    cache_key = hashlib.sha256(req_blob.encode("utf-8")).hexdigest()
    cached_list = _cache_get(_AI_FIX_CACHE, cache_key)
    if cached_list is not None:
        return cached_list, True

    user_prompt_parts = [
        "Danh sách các câu hỏi cần sửa / bổ sung đáp án đúng & giải thích:",
        json.dumps(broken_questions, ensure_ascii=False, indent=2),
    ]
    if context_excerpt:
        user_prompt_parts.append(
            "\nĐoạn văn bản gốc tham khảo (ưu tiên đối chiếu đáp án/giải thích từ đây nếu có):\n"
            + context_excerpt
        )

    payload = _call_gemini_json(
        system_prompt=_FIX_BROKEN_SYSTEM_PROMPT,
        user_prompt="\n".join(user_prompt_parts),
        api_key=api_key,
        model=model,
        max_output_tokens=4096,
    )

    raw_fixed = payload.get("fixed_questions") or []
    fixed_out: list[dict[str, Any]] = []
    for item in raw_fixed:
        if not isinstance(item, dict) or "index" not in item:
            continue
        idx_val = int(item["index"])
        pq = _normalize_ai_question_dict(item, idx_val + 1)
        fixed_out.append(
            {
                "index": idx_val,
                "content": pq.content,
                "options": pq.options,
                "question_type": pq.question_type,
                "correct_answers": pq.correct_answers,
                "explanation": pq.explanation,
                "needs_review": pq.needs_review,
                "warning_reason": pq.warning_reason,
            }
        )

    _cache_put(_AI_FIX_CACHE, cache_key, fixed_out)
    return fixed_out, False
