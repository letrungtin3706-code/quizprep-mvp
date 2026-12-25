from datetime import timedelta
import logging
import smtplib

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth_utils import (
    OTP_EXPIRE_MINUTES,
    create_access_token,
    generate_otp_code,
    generate_unusable_password_hash,
    get_current_user,
    get_google_client_id,
    hash_password,
    is_valid_admin_key,
    send_otp_email,
    verify_google_credential,
    verify_password,
)
from app.database import get_db
from app.models import EmailOTP, User, ensure_utc, utc_now
from app.schemas import (
    AuthConfigResponse,
    AuthTokenResponse,
    ForgotPasswordRequest,
    GoogleLoginRequest,
    LoginRequest,
    MessageResponse,
    OTPResponse,
    RegisterRequest,
    ResendOTPRequest,
    ResetPasswordRequest,
    UserPublic,
    VerifyOTPRequest,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/auth", tags=["Authentication"])


def _create_and_send_otp(
    db: Session,
    email: str,
    full_name: str,
    purpose: str = "register",
) -> None:
    """Invalidate previous unused OTPs, generate a 6-digit OTP, and dispatch via SMTP/console."""
    db.query(EmailOTP).filter(
        EmailOTP.email == email,
        EmailOTP.is_used.is_(False),
    ).update({"is_used": True}, synchronize_session=False)

    otp_code = generate_otp_code()
    otp_row = EmailOTP(
        email=email,
        otp_code=otp_code,
        expires_at=utc_now() + timedelta(minutes=OTP_EXPIRE_MINUTES),
        is_used=False,
    )
    db.add(otp_row)
    db.flush()

    try:
        send_otp_email(to_email=email, otp_code=otp_code, full_name=full_name, purpose=purpose)
    except (smtplib.SMTPException, OSError) as exc:
        db.rollback()
        logger.exception("Lỗi gửi email OTP tới %s", email)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Không thể gửi mã OTP qua email: {exc}",
        ) from exc

    db.commit()


@router.post("/register", response_model=OTPResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    """Register or update an unverified account and send a 6-digit email OTP."""
    existing = db.query(User).filter(User.email == payload.email).first()
    if existing is not None:
        if existing.is_verified:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email này đã được đăng ký và xác thực. Vui lòng đăng nhập.",
            )
        existing.full_name = payload.full_name
        existing.password_hash = hash_password(payload.password)
        user = existing
    else:
        user = User(
            email=payload.email,
            full_name=payload.full_name,
            password_hash=hash_password(payload.password),
            is_verified=False,
        )
        db.add(user)

    db.flush()
    _create_and_send_otp(db, email=user.email, full_name=user.full_name)

    return OTPResponse(
        message="Mã OTP 6 số đã được gửi tới email của bạn. Vui lòng kiểm tra hộp thư.",
        email=user.email,
        expires_in_seconds=OTP_EXPIRE_MINUTES * 60,
    )


@router.post("/verify-otp", response_model=AuthTokenResponse)
def verify_otp(payload: VerifyOTPRequest, db: Session = Depends(get_db)):
    """Verify 6-digit OTP, activate user account, and return a JWT access token."""
    user = db.query(User).filter(User.email == payload.email).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy tài khoản với email này.",
        )

    otp_row = (
        db.query(EmailOTP)
        .filter(
            EmailOTP.email == payload.email,
            EmailOTP.otp_code == payload.otp_code,
            EmailOTP.is_used.is_(False),
        )
        .order_by(EmailOTP.id.desc())
        .first()
    )

    if otp_row is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã OTP không chính xác hoặc đã được sử dụng.",
        )

    if ensure_utc(otp_row.expires_at) < utc_now():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã OTP đã hết hạn (quá 5 phút). Vui lòng bấm Gửi lại mã.",
        )

    otp_row.is_used = True
    user.is_verified = True
    db.commit()
    db.refresh(user)

    token = create_access_token(user)
    return AuthTokenResponse(access_token=token, user=UserPublic.model_validate(user))


@router.post("/resend-otp", response_model=OTPResponse)
def resend_otp(payload: ResendOTPRequest, db: Session = Depends(get_db)):
    """Generate and resend a fresh 6-digit OTP for an unverified user."""
    user = db.query(User).filter(User.email == payload.email).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy tài khoản với email này.",
        )
    if user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tài khoản này đã được xác thực trước đó. Bạn có thể đăng nhập ngay.",
        )

    _create_and_send_otp(db, email=user.email, full_name=user.full_name)
    return OTPResponse(
        message="Đã gửi lại mã OTP mới tới email của bạn.",
        email=user.email,
        expires_in_seconds=OTP_EXPIRE_MINUTES * 60,
    )


@router.post("/login", response_model=AuthTokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    """Authenticate a verified user and return a JWT access token."""
    user = db.query(User).filter(User.email == payload.email).first()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email hoặc mật khẩu không chính xác.",
        )

    if not user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tài khoản chưa được xác thực email. Vui lòng nhập mã OTP để kích hoạt.",
        )

    token = create_access_token(user)
    return AuthTokenResponse(access_token=token, user=UserPublic.model_validate(user))


@router.get("/config", response_model=AuthConfigResponse)
def get_auth_config():
    """Return public authentication config (Google Client ID) for Frontend."""
    return AuthConfigResponse(google_client_id=get_google_client_id())


@router.post("/google", response_model=AuthTokenResponse)
def google_login(payload: GoogleLoginRequest, db: Session = Depends(get_db)):
    """Verify Google ID token, upsert verified user in users table, and return JWT."""
    idinfo = verify_google_credential(payload.credential)
    email = str(idinfo["email"]).strip().lower()
    google_sub = str(idinfo["sub"]).strip()
    full_name = str(idinfo.get("name") or email.split("@")[0]).strip()[:255]
    avatar_url = str(idinfo.get("picture")).strip() if idinfo.get("picture") else None

    user = db.query(User).filter(User.email == email).first()
    if user is not None:
        user.google_id = google_sub
        if avatar_url:
            user.avatar_url = avatar_url
        if not user.full_name and full_name:
            user.full_name = full_name
        user.is_verified = True
    else:
        user = User(
            email=email,
            full_name=full_name or email.split("@")[0],
            password_hash=generate_unusable_password_hash(),
            google_id=google_sub,
            avatar_url=avatar_url,
            is_verified=True,
        )
        db.add(user)

    db.commit()
    db.refresh(user)

    token = create_access_token(user)
    return AuthTokenResponse(access_token=token, user=UserPublic.model_validate(user))


@router.get("/me", response_model=UserPublic)
def get_me(current_user: User = Depends(get_current_user)):
    """Return the currently authenticated user profile."""
    return current_user


@router.post("/forgot-password", response_model=OTPResponse)
def forgot_password(payload: ForgotPasswordRequest, db: Session = Depends(get_db)):
    """Send a 6-digit password-reset OTP to an existing user's email."""
    user = db.query(User).filter(User.email == payload.email).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy tài khoản nào ứng với email này.",
        )

    _create_and_send_otp(db, email=user.email, full_name=user.full_name, purpose="reset")
    return OTPResponse(
        message="Mã OTP đặt lại mật khẩu (6 số) đã được gửi tới email của bạn.",
        email=user.email,
        expires_in_seconds=OTP_EXPIRE_MINUTES * 60,
    )


@router.post("/reset-password", response_model=MessageResponse)
def reset_password(payload: ResetPasswordRequest, db: Session = Depends(get_db)):
    """Verify password-reset OTP and update the user's hashed password."""
    user = db.query(User).filter(User.email == payload.email).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy tài khoản nào ứng với email này.",
        )

    otp_row = (
        db.query(EmailOTP)
        .filter(
            EmailOTP.email == payload.email,
            EmailOTP.otp_code == payload.otp_code,
            EmailOTP.is_used.is_(False),
        )
        .order_by(EmailOTP.id.desc())
        .first()
    )

    if otp_row is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã OTP không chính xác hoặc đã được sử dụng.",
        )

    if ensure_utc(otp_row.expires_at) < utc_now():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã OTP đã hết hạn (quá 5 phút). Vui lòng bấm gửi lại mã.",
        )

    otp_row.is_used = True
    user.password_hash = hash_password(payload.new_password)
    user.is_verified = True
    db.commit()

    return MessageResponse(
        message="Đặt lại mật khẩu thành công. Bạn có thể đăng nhập bằng mật khẩu mới."
    )


class AdminVerifyRequest(BaseModel):
    admin_key: str


@router.post("/admin-verify")
def verify_admin_key(payload: AdminVerifyRequest):
    """Verify the Admin Mode passcode without requiring Gmail/Google login."""
    if not is_valid_admin_key(payload.admin_key):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Mã Admin không chính xác.",
        )
    return {"is_admin": True, "message": "Đã bật Chế độ Admin thành công."}
