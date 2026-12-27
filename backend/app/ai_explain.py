from collections import defaultdict
import os
import time
from typing import Optional

from fastapi import HTTPException, Request, status
import requests

DEFAULT_GEMINI_MODEL = "gemini-3.1-flash-lite"
FALLBACK_GEMINI_MODELS = (
    "gemini-3.1-flash-lite",
    "gemini-flash-latest",
    "gemini-flash-lite-latest",
)
AI_EXPLAIN_RATE_WINDOW_SECONDS = 60.0
AI_EXPLAIN_RATE_MAX_REQUESTS = 10
_AI_EXPLAIN_IP_TIMESTAMPS: dict[str, list[float]] = defaultdict(list)

_SYSTEM_PROMPT = (
    "Bạn là giảng viên đại học giải thích câu hỏi trắc nghiệm ngắn gọn, chính xác bằng tiếng Việt.\n"
    "Yêu cầu bắt buộc:\n"
    "1. Trình bày súc tích trong đúng 3 đến 5 dòng (không dài dòng, không chào hỏi mở đầu).\n"
    "2. Giải thích rõ vì sao đáp án đúng là chính xác.\n"
    "3. Chỉ ra ngắn gọn điểm sai của các phương án nhiễu quan trọng.\n"
    "4. Nếu là câu toán học, xác suất thống kê, vật lý hoặc hóa học, hãy viết công thức bằng LaTeX inline trong dấu $...$ (ví dụ: $\\bar{x} = \\frac{1}{n}\\sum x_i$). Không dùng ký tự $ cho tiền tệ."
)


def get_gemini_explain_config() -> tuple[str, str]:
    """Return (api_key, model) from environment variables."""
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    raw_model = (os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    if raw_model.startswith("models/"):
        raw_model = raw_model[len("models/") :]
    return api_key, raw_model


def extract_client_ip(request: Optional[Request]) -> str:
    if request is None:
        return "local-test"
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip() or "unknown"
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def check_ai_explain_rate_limit(client_ip: str, now: Optional[float] = None) -> None:
    """Enforce max 10 fresh AI explanation requests per minute per IP."""
    now_ts = time.monotonic() if now is None else now
    cutoff = now_ts - AI_EXPLAIN_RATE_WINDOW_SECONDS
    recent = [t for t in _AI_EXPLAIN_IP_TIMESTAMPS.get(client_ip, []) if t >= cutoff]
    if len(recent) >= AI_EXPLAIN_RATE_MAX_REQUESTS:
        _AI_EXPLAIN_IP_TIMESTAMPS[client_ip] = recent
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Bạn đã yêu cầu AI giải thích quá nhanh (tối đa 10 lượt/phút). Vui lòng thử lại sau ít phút.",
        )
    recent.append(now_ts)
    _AI_EXPLAIN_IP_TIMESTAMPS[client_ip] = recent


def call_gemini_explain(
    *,
    question_content: str,
    options_json: dict[str, str],
    correct_answers: list[str],
    model: str,
    api_key: str,
    timeout: int = 18,
) -> str:
    """Call Gemini REST API to generate a concise Vietnamese explanation."""
    options_lines = "\n".join(
        f"{k}. {options_json[k]}" for k in sorted((options_json or {}).keys())
    )
    ans_str = ", ".join(sorted({str(a).strip().upper() for a in (correct_answers or [])}))
    user_prompt = (
        f"Câu hỏi: {question_content}\n"
        f"Các phương án:\n{options_lines}\n"
        f"Đáp án đúng: {ans_str}\n\n"
        "Hãy giải thích ngắn gọn (3-5 dòng) theo đúng quy tắc."
    )

    body = {
        "system_instruction": {"parts": [{"text": _SYSTEM_PROMPT}]},
        "contents": [{"parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 450,
        },
    }

    candidate_models: list[str] = []
    for cand in (model, *FALLBACK_GEMINI_MODELS):
        cleaned_m = (cand or "").strip()
        if cleaned_m.startswith("models/"):
            cleaned_m = cleaned_m[len("models/") :]
        if cleaned_m and cleaned_m not in candidate_models:
            candidate_models.append(cleaned_m)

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
                detail="Không thể kết nối tới dịch vụ AI lúc này. Vui lòng thử lại sau.",
            ) from exc

        if resp.status_code < 400:
            break
        last_status = resp.status_code
        # Automatically fall back on deprecated model (404) or temporary overload (503/429)
        if resp.status_code in (404, 503, 429) and idx + 1 < len(candidate_models):
            continue
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Dịch vụ AI tạm thời gián đoạn (HTTP {resp.status_code}). Vui lòng thử lại sau.",
        )

    if resp is None or resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Dịch vụ AI tạm thời gián đoạn (HTTP {last_status}). Vui lòng thử lại sau.",
        )

    data = resp.json()
    candidates = data.get("candidates") or []
    if not candidates:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI không trả về lời giải thích hợp lệ.",
        )
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(str(p.get("text") or "") for p in parts).strip()
    if not text:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI trả về lời giải thích rỗng.",
        )
    return text


def generate_question_explanation(
    *,
    question_content: str,
    options_json: dict[str, str],
    correct_answers: list[str],
    client_ip: str,
) -> str:
    """Validate API key, enforce rate-limit, and call Gemini to explain a question."""
    api_key, model = get_gemini_explain_config()
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Tính năng AI chưa được kích hoạt trên máy chủ.",
        )
    check_ai_explain_rate_limit(client_ip)
    return call_gemini_explain(
        question_content=question_content,
        options_json=options_json,
        correct_answers=correct_answers,
        model=model,
        api_key=api_key,
    )
