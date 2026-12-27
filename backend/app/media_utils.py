import base64
import re
from typing import Optional

import fitz

MAX_IMAGE_WIDTH = 1000
DEFAULT_JPEG_QUALITY = 78
MAX_COMPRESSED_BYTES = 500 * 1024  # 500 KB max after compression
MIN_EXTRACT_DIMENSION = 24  # Ignore tiny decorative bullets/icons

_DATA_URI_RE = re.compile(
    r"^data:image/(?P<fmt>jpeg|jpg|png|webp|gif);base64,(?P<b64>[A-Za-z0-9+/=\s]+)$",
    re.IGNORECASE,
)


def compress_image_bytes_to_data_uri(
    raw_bytes: bytes,
    *,
    max_width: int = MAX_IMAGE_WIDTH,
    quality: int = DEFAULT_JPEG_QUALITY,
    max_bytes: int = MAX_COMPRESSED_BYTES,
    min_dimension: int = 1,
) -> Optional[str]:
    """
    Decode arbitrary image bytes with PyMuPDF, resize to max_width (preserving aspect ratio),
    composite alpha onto white, compress to JPEG (~78% quality), and return a Data URI.
    Returns None if the image is smaller than min_dimension (when skipping tiny icons).
    Raises ValueError if invalid or still exceeds max_bytes after stepped compression.
    """
    if not raw_bytes:
        raise ValueError("Dữ liệu ảnh trống.")

    try:
        src_pix = fitz.Pixmap(raw_bytes)
    except Exception as exc:
        raise ValueError(f"Không thể đọc dữ liệu ảnh: {exc}") from exc

    w, h = src_pix.width, src_pix.height
    if w <= 0 or h <= 0:
        raise ValueError("Kích thước ảnh không hợp lệ.")
    if w < min_dimension or h < min_dimension:
        return None

    if w > max_width:
        scale = max_width / float(w)
        new_w = max_width
        new_h = max(1, int(round(h * scale)))
    else:
        new_w, new_h = w, h

    # Render onto a clean white 1-page PDF canvas to handle alpha compositing + smooth downscaling
    canvas_doc = fitz.open()
    try:
        page = canvas_doc.new_page(width=float(new_w), height=float(new_h))
        page.insert_image(fitz.Rect(0, 0, float(new_w), float(new_h)), stream=raw_bytes)
        out_pix = page.get_pixmap(dpi=72, alpha=False)
    finally:
        canvas_doc.close()

    jpeg_bytes = out_pix.tobytes("jpeg", jpg_quality=quality)
    if len(jpeg_bytes) > max_bytes:
        for fallback_q in (65, 52):
            jpeg_bytes = out_pix.tobytes("jpeg", jpg_quality=fallback_q)
            if len(jpeg_bytes) <= max_bytes:
                break

    if len(jpeg_bytes) > max_bytes:
        raise ValueError(
            f"Ảnh sau khi nén vẫn vượt quá giới hạn tối đa ({max_bytes // 1024}KB)."
        )

    b64 = base64.b64encode(jpeg_bytes).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def normalize_and_validate_image_data(value: Optional[str]) -> Optional[str]:
    """
    Validate and normalize an incoming image_data Data URI string.
    Re-compresses oversized or non-JPEG/WebP uploads into a compact JPEG Data URI <= 500KB.
    """
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None

    match = _DATA_URI_RE.match(cleaned)
    if not match:
        raise ValueError("Định dạng ảnh không hợp lệ (chỉ chấp nhận Data URI ảnh PNG/JPG/WebP/GIF).")

    fmt = match.group("fmt").lower()
    b64_payload = re.sub(r"\s+", "", match.group("b64"))
    try:
        raw_bytes = base64.b64decode(b64_payload, validate=True)
    except Exception as exc:
        raise ValueError("Dữ liệu base64 của ảnh không hợp lệ.") from exc

    if not raw_bytes:
        return None

    # If already compact JPEG/WebP within size & width limits, keep as-is without double compression
    if fmt in ("jpeg", "jpg", "webp") and len(raw_bytes) <= MAX_COMPRESSED_BYTES:
        try:
            pix = fitz.Pixmap(raw_bytes)
            if 0 < pix.width <= MAX_IMAGE_WIDTH:
                mime = "webp" if fmt == "webp" else "jpeg"
                return f"data:image/{mime};base64,{b64_payload}"
        except Exception:
            pass

    return compress_image_bytes_to_data_uri(raw_bytes)
