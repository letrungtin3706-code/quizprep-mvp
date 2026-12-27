from datetime import timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import html
import logging
import os
import secrets
import smtplib
from typing import Optional

import bcrypt
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token
import jwt
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User, utc_now

logger = logging.getLogger(__name__)

JWT_ALGORITHM = "HS256"
JWT_EXPIRE_DAYS = 7
OTP_EXPIRE_MINUTES = 5

_EPHEMERAL_DEV_SECRET = secrets.token_urlsafe(32)
_bearer_scheme = HTTPBearer(auto_error=False)


def get_jwt_secret() -> str:
    """Return JWT signing secret from environment, falling back to an ephemeral dev key."""
    secret = os.getenv("JWT_SECRET", "").strip()
    if secret:
        return secret
    logger.warning("JWT_SECRET chưa được cấu hình trong .env; dùng khóa tạm thời cho phiên local.")
    return _EPHEMERAL_DEV_SECRET


def get_google_client_id() -> str:
    """Return configured Google OAuth Client ID from environment."""
    return os.getenv("GOOGLE_CLIENT_ID", "").strip()


def get_admin_key() -> str:
    """Return configured ADMIN_SECRET / ADMIN_KEY from environment (defaults to 'tindeptrai')."""
    secret = os.getenv("ADMIN_SECRET", "").strip() or os.getenv("ADMIN_KEY", "").strip()
    return secret or "tindeptrai"


def is_valid_admin_key(candidate: Optional[str]) -> bool:
    """Constant-time check for X-Admin-Key header / Admin Mode passcode."""
    if not candidate or not candidate.strip():
        return False
    return secrets.compare_digest(candidate.strip(), get_admin_key())


def hash_password(password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def generate_unusable_password_hash() -> str:
    """Generate a random unguessable bcrypt hash for OAuth-created users."""
    return hash_password(secrets.token_urlsafe(32))


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except Exception:
        return False


def generate_otp_code() -> str:
    """Generate a cryptographically random 6-digit OTP string."""
    return f"{secrets.randbelow(1_000_000):06d}"


def create_access_token(user: User) -> str:
    """Issue a signed JWT access token for an authenticated user."""
    now = utc_now()
    payload = {
        "sub": str(user.id),
        "email": user.email,
        "iat": now,
        "exp": now + timedelta(days=JWT_EXPIRE_DAYS),
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> Optional[dict]:
    """Decode and validate a JWT access token; return None if invalid or expired."""
    try:
        return jwt.decode(token, get_jwt_secret(), algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError:
        return None


def verify_google_credential(credential: str) -> dict:
    """Verify a Google Identity Services ID token against GOOGLE_CLIENT_ID."""
    client_id = get_google_client_id()
    if not client_id:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Tính năng đăng nhập Google chưa được cấu hình GOOGLE_CLIENT_ID trên máy chủ.",
        )

    try:
        idinfo = google_id_token.verify_oauth2_token(
            credential,
            google_requests.Request(),
            audience=client_id,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token đăng nhập Google không hợp lệ hoặc đã hết hạn.",
        ) from exc

    email = str(idinfo.get("email") or "").strip().lower()
    sub = str(idinfo.get("sub") or "").strip()
    if not email or not sub:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Không thể lấy thông tin email hoặc định danh từ tài khoản Google.",
        )
    if idinfo.get("email_verified") is False:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email Google của bạn chưa được Google xác minh.",
        )
    return idinfo


def send_otp_email(
    to_email: str,
    otp_code: str,
    full_name: str = "",
    purpose: str = "register",
) -> None:
    """Send 6-digit OTP via Gmail SMTP using multipart plain-text + HTML to minimize spam risk."""
    smtp_email = os.getenv("SMTP_EMAIL", "").strip()
    smtp_password = os.getenv("SMTP_PASSWORD", "").replace(" ", "").strip()

    if not smtp_email or not smtp_password:
        logger.warning(
            "Thiếu SMTP_EMAIL/SMTP_PASSWORD — in mã OTP ra terminal để test local."
        )
        print(
            f"\n[QuizPrep DEV OTP ({purpose})] Email: {to_email} | Mã OTP: {otp_code} (hết hạn sau {OTP_EXPIRE_MINUTES} phút)\n"
        )
        return

    is_reset = purpose == "reset"
    subject = (
        "Mã xác thực OTP đặt lại mật khẩu QuizPrep"
        if is_reset
        else "Mã xác thực OTP đăng ký QuizPrep"
    )
    action_desc = (
        "đặt lại mật khẩu tài khoản QuizPrep của bạn"
        if is_reset
        else "kích hoạt tài khoản QuizPrep của bạn"
    )

    greeting = f"Xin chào {full_name}," if full_name else "Xin chào,"
    safe_greeting = html.escape(greeting)
    safe_otp = html.escape(otp_code)

    plain_body = (
        f"{greeting}\n\n"
        f"Mã xác thực OTP để {action_desc} là: {otp_code}\n"
        f"Mã có hiệu lực trong vòng {OTP_EXPIRE_MINUTES} phút.\n\n"
        "Nếu bạn không thực hiện yêu cầu này, vui lòng bỏ qua email này.\n"
        "Trân trọng,\nQuizPrep"
    )

    html_body = f"""\
<!DOCTYPE html>
<html lang="vi">
<body style="margin:0;padding:0;background-color:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#0f172a;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:480px;background:#ffffff;border:1px solid #e2e8f0;border-radius:16px;padding:28px 24px;">
          <tr>
            <td style="font-size:18px;font-weight:700;color:#2563eb;padding-bottom:12px;">
              QuizPrep
            </td>
          </tr>
          <tr>
            <td style="font-size:14px;line-height:1.6;color:#334155;padding-bottom:16px;">
              {safe_greeting}<br/>
              Đây là mã xác thực OTP 6 chữ số để {action_desc}:
            </td>
          </tr>
          <tr>
            <td align="center" style="padding:12px 0 20px;">
              <div style="display:inline-block;padding:14px 28px;border-radius:12px;background:#eff6ff;border:1px solid #bfdbfe;font-family:monospace;font-size:28px;font-weight:800;letter-spacing:6px;color:#1d4ed8;">
                {safe_otp}
              </div>
            </td>
          </tr>
          <tr>
            <td style="font-size:13px;line-height:1.6;color:#64748b;border-top:1px solid #f1f5f9;padding-top:14px;">
              Mã xác thực có hiệu lực trong vòng <strong>{OTP_EXPIRE_MINUTES} phút</strong>. Nếu bạn không yêu cầu đăng ký, hãy bỏ qua email này.
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>
"""

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"QuizPrep <{smtp_email}>"
    msg["To"] = to_email
    msg["Reply-To"] = smtp_email

    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP("smtp.gmail.com", 587, timeout=15) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(smtp_email, smtp_password)
        server.send_message(msg)


def _resolve_user_from_credentials(
    credentials: Optional[HTTPAuthorizationCredentials],
    db: Session,
) -> Optional[User]:
    if credentials is None or credentials.scheme.lower() != "bearer":
        return None
    payload = decode_access_token(credentials.credentials)
    if not payload or "sub" not in payload:
        return None
    try:
        user_id = int(payload["sub"])
    except (TypeError, ValueError):
        return None
    user = db.query(User).filter(User.id == user_id).first()
    if user is None or not user.is_verified:
        return None
    return user


def get_optional_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> Optional[User]:
    """Resolve authenticated user if Bearer token is valid; otherwise return None (guest mode)."""
    return _resolve_user_from_credentials(credentials, db)


def get_optional_actor(
    x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key"),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
):
    """Return ADMIN_ACTOR if X-Admin-Key is valid, User if Bearer JWT is valid, else None (guest)."""
    if is_valid_admin_key(x_admin_key):
        return ADMIN_ACTOR
    return _resolve_user_from_credentials(credentials, db)


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Require a valid Bearer token belonging to a verified user."""
    user = _resolve_user_from_credentials(credentials, db)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Phiên đăng nhập không hợp lệ hoặc đã hết hạn. Vui lòng đăng nhập lại.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


class AdminActor:
    """Sentinel representing an authenticated super-admin via X-Admin-Key."""

    is_admin: bool = True


ADMIN_ACTOR = AdminActor()


def require_admin_key(
    x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key"),
) -> AdminActor:
    """Strictly require a valid X-Admin-Key header matching ADMIN_SECRET (403 otherwise)."""
    if not is_valid_admin_key(x_admin_key):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Mã quản trị không hợp lệ hoặc không có quyền truy cập.",
        )
    return ADMIN_ACTOR


def require_admin_or_user(
    x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key"),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
):
    """Allow either a valid X-Admin-Key header (AdminActor) or a valid Bearer JWT (User)."""
    if is_valid_admin_key(x_admin_key):
        return ADMIN_ACTOR
    user = _resolve_user_from_credentials(credentials, db)
    if user is not None:
        return user
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Vui lòng đăng nhập hoặc sử dụng quyền Admin để thực hiện thao tác này.",
        headers={"WWW-Authenticate": "Bearer"},
    )
