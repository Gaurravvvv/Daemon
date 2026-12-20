from datetime import datetime, timezone
import logging
import secrets
import time
from typing import Any, Dict, Optional
from urllib.parse import urlencode
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
import httpx
from pymongo.errors import DuplicateKeyError

from core.config import get_settings
from core.rate_limit import rate_limit
from core.security import (
    create_user_jwt,
    get_current_user,
    hash_otp,
    hash_password,
    sanitize_user_doc,
    verify_otp_hash,
    verify_password_hash,
)
from models.auth_schemas import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    GoogleExchangeRequest,
    LoginRequest,
    ProfileUpdateRequest,
    ResendOtpRequest,
    ResetPasswordRequest,
    SignupRequest,
    VerifyOtpRequest,
)
from services.database import db
from services.mailer import send_otp_email
from services.redis_client import redis_manager

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["Authentication & Profile"])

_OTP_KEY_PREFIX = "daemon:auth:otp:"
_OTP_COOLDOWN_PREFIX = "daemon:auth:otp_cooldown:"
_RESET_KEY_PREFIX = "daemon:auth:reset:"
_RESET_COOLDOWN_PREFIX = "daemon:auth:reset_cooldown:"
_OAUTH_STATE_PREFIX = "daemon:auth:oauth_state:"
_OAUTH_EXCHANGE_PREFIX = "daemon:auth:oauth_code:"
_MAX_OTP_ATTEMPTS = 5
_OTP_RESEND_COOLDOWN_S = 60


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _mask_email(email: str) -> str:
    if "@" not in email:
        return email
    local, domain = email.split("@", 1)
    if len(local) <= 2:
        masked_local = local[0] + "*"
    else:
        masked_local = local[0] + "*" * min(4, len(local) - 2) + local[-1]
    return f"{masked_local}@{domain}"


@router.post("/signup", status_code=202, dependencies=[rate_limit("auth_signup", 10, 60, "ip")])
async def signup(req: SignupRequest):
    """Validate signup details, send 6-digit verification OTP, and stage pending user in Redis."""
    if req.password != req.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")

    email = _normalize_email(req.email)
    existing = await db.db.users.find_one({"email": email})
    if existing:
        raise HTTPException(
            status_code=409,
            detail="An account with this email already exists. Please sign in instead.",
        )

    cooldown = redis_manager.get_json_ephemeral(f"{_OTP_COOLDOWN_PREFIX}{email}")
    if cooldown and int(cooldown.get("until", 0)) > int(time.time()):
        remaining = int(cooldown["until"]) - int(time.time())
        raise HTTPException(
            status_code=429,
            detail=f"Please wait {remaining}s before requesting another verification code.",
        )

    settings = get_settings()
    otp_code = f"{secrets.randbelow(1_000_000):06d}"
    otp_key = f"{_OTP_KEY_PREFIX}{email}"
    cooldown_key = f"{_OTP_COOLDOWN_PREFIX}{email}"
    pending_payload = {
        "first_name": req.first_name,
        "last_name": req.last_name,
        "email": email,
        "password_hash": hash_password(req.password),
        "default_role": req.default_role,
        "otp_hash": hash_otp(email, otp_code),
        "expires_at": int(time.time()) + settings.otp_ttl_seconds,
    }

    redis_manager.set_json_ephemeral(
        cooldown_key,
        {"until": int(time.time()) + _OTP_RESEND_COOLDOWN_S},
        _OTP_RESEND_COOLDOWN_S,
    )
    try:
        delivery = await send_otp_email(email, req.first_name, otp_code)
    except Exception:
        redis_manager.delete_ephemeral(cooldown_key)
        raise

    redis_manager.reset_rate_limits(f"{otp_key}:attempts")
    redis_manager.set_json_ephemeral(
        otp_key,
        pending_payload,
        settings.otp_ttl_seconds,
    )

    return {
        "status": "verification_required",
        "email": email,
        "masked_email": _mask_email(email),
        "expires_in": settings.otp_ttl_seconds,
        "resend_cooldown": _OTP_RESEND_COOLDOWN_S,
        "delivery": delivery,
    }


@router.post("/verify-otp", dependencies=[rate_limit("auth_verify_otp", 15, 60, "ip")])
async def verify_otp(req: VerifyOtpRequest):
    """Verify the 6-digit email OTP, activate the user in MongoDB, and issue a JWT."""
    email = _normalize_email(req.email)
    otp_key = f"{_OTP_KEY_PREFIX}{email}"
    attempts_key = f"{otp_key}:attempts"
    pending = redis_manager.get_json_ephemeral(otp_key)
    if not pending or (pending.get("expires_at") and int(time.time()) >= int(pending["expires_at"])):
        if pending:
            redis_manager.delete_ephemeral(otp_key)
            redis_manager.reset_rate_limits(attempts_key)
        raise HTTPException(
            status_code=400,
            detail="Verification code expired or not found. Please request a new code.",
        )

    if not verify_otp_hash(email, req.otp, pending.get("otp_hash")):
        attempts, _ = redis_manager.increment_rate_limit(
            attempts_key,
            get_settings().otp_ttl_seconds,
        )
        if attempts >= _MAX_OTP_ATTEMPTS:
            redis_manager.delete_ephemeral(otp_key)
            redis_manager.reset_rate_limits(attempts_key)
            raise HTTPException(
                status_code=400,
                detail="Too many incorrect codes. Please sign up again to get a fresh verification code.",
            )
        remaining = _MAX_OTP_ATTEMPTS - attempts
        raise HTTPException(
            status_code=400,
            detail=f"Invalid verification code ({remaining} attempts remaining).",
        )

    redis_manager.delete_ephemeral(otp_key)
    redis_manager.reset_rate_limits(attempts_key)
    redis_manager.delete_ephemeral(f"{_OTP_COOLDOWN_PREFIX}{email}")

    existing = await db.db.users.find_one({"email": email})
    if existing:
        raise HTTPException(status_code=409, detail="Account already exists. Please sign in.")

    now_iso = datetime.now(timezone.utc).isoformat()
    user_doc: Dict[str, Any] = {
        "user_id": f"usr-{uuid.uuid4().hex[:12]}",
        "first_name": pending["first_name"],
        "last_name": pending["last_name"],
        "email": email,
        "password_hash": pending["password_hash"],
        "email_verified": True,
        "auth_providers": ["local"],
        "google_id": None,
        "avatar_url": None,
        "default_role": pending.get("default_role") or "orchestrator",
        "default_pool_id": "public_pool",
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    try:
        await db.db.users.insert_one(user_doc)
    except DuplicateKeyError as exc:
        raise HTTPException(
            status_code=409,
            detail="Account already exists. Please sign in.",
        ) from exc

    token, expires_in = create_user_jwt(user_doc)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": sanitize_user_doc(user_doc),
    }


@router.post("/resend-otp", dependencies=[rate_limit("auth_resend_otp", 8, 60, "ip")])
async def resend_otp(req: ResendOtpRequest):
    """Regenerate and resend a 6-digit verification OTP for an active pending signup."""
    email = _normalize_email(req.email)
    otp_key = f"{_OTP_KEY_PREFIX}{email}"
    pending = redis_manager.get_json_ephemeral(otp_key)
    if not pending:
        raise HTTPException(
            status_code=404,
            detail="No pending registration found for this email. Please sign up first.",
        )

    cooldown = redis_manager.get_json_ephemeral(f"{_OTP_COOLDOWN_PREFIX}{email}")
    if cooldown and int(cooldown.get("until", 0)) > int(time.time()):
        remaining = int(cooldown["until"]) - int(time.time())
        raise HTTPException(
            status_code=429,
            detail=f"Please wait {remaining}s before resending the code.",
        )

    settings = get_settings()
    otp_code = f"{secrets.randbelow(1_000_000):06d}"
    cooldown_key = f"{_OTP_COOLDOWN_PREFIX}{email}"
    pending["otp_hash"] = hash_otp(email, otp_code)
    pending["expires_at"] = int(time.time()) + settings.otp_ttl_seconds

    redis_manager.set_json_ephemeral(
        cooldown_key,
        {"until": int(time.time()) + _OTP_RESEND_COOLDOWN_S},
        _OTP_RESEND_COOLDOWN_S,
    )
    try:
        delivery = await send_otp_email(email, pending.get("first_name", ""), otp_code)
    except Exception:
        redis_manager.delete_ephemeral(cooldown_key)
        raise

    redis_manager.reset_rate_limits(f"{otp_key}:attempts")
    redis_manager.set_json_ephemeral(otp_key, pending, settings.otp_ttl_seconds)
    return {
        "status": "resent",
        "masked_email": _mask_email(email),
        "expires_in": settings.otp_ttl_seconds,
        "resend_cooldown": _OTP_RESEND_COOLDOWN_S,
        "delivery": delivery,
    }


@router.post("/login", dependencies=[rate_limit("auth_login", 15, 60, "ip")])
async def login(req: LoginRequest):
    """Authenticate an email + password account and issue a signed JWT."""
    email = _normalize_email(req.email)
    user_doc = await db.db.users.find_one({"email": email})
    if not user_doc:
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    stored_hash = user_doc.get("password_hash")
    if not stored_hash:
        raise HTTPException(
            status_code=400,
            detail="This account uses Google Sign-In. Click 'Continue with Google' or set a password in Profile.",
        )

    if not verify_password_hash(req.password, stored_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    token, expires_in = create_user_jwt(user_doc)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": sanitize_user_doc(user_doc),
    }


@router.get("/google/login", dependencies=[rate_limit("auth_google_login", 30, 60, "ip")])
async def google_login(
    redirect_role: Optional[str] = Query(None, alias="role"),
    mode: Optional[str] = Query(None),
):
    """Generate CSRF state and redirect to Google OAuth 2.0 consent screen."""
    settings = get_settings()
    client_id = (settings.google_client_id or "").strip()
    client_secret = (settings.google_client_secret or "").strip()
    redirect_uri = settings.effective_google_redirect_uri

    if not client_id or not client_secret or not redirect_uri:
        if mode == "json":
            raise HTTPException(
                status_code=503,
                detail="Google OAuth is not configured on the server.",
            )
        fe_base = (settings.effective_frontend_url or "").rstrip("/") or "http://localhost:5555"
        return RedirectResponse(
            f"{fe_base}/login?{urlencode({'error': 'Google OAuth is not configured on this server.'})}"
        )

    clean_role = "worker" if redirect_role == "worker" else "orchestrator"
    state_token = secrets.token_urlsafe(24)
    redis_manager.set_json_ephemeral(
        f"{_OAUTH_STATE_PREFIX}{state_token}",
        {"role": clean_role, "created_at": int(time.time())},
        300,
    )

    params = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state_token,
            "access_type": "online",
            "prompt": "select_account",
        }
    )
    google_url = f"https://accounts.google.com/o/oauth2/v2/auth?{params}"
    if mode == "json":
        return {"auth_url": google_url}
    return RedirectResponse(google_url)


@router.get("/google/callback", dependencies=[rate_limit("auth_google_callback", 30, 60, "ip")])
async def google_callback(
    code: Optional[str] = Query(None),
    state: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
):
    """Handle Google OAuth callback, upsert passwordless verified user, and redirect with 1-time code."""
    settings = get_settings()
    fe_base = settings.effective_frontend_url or "http://localhost:5555"

    def _error_redirect(msg: str) -> RedirectResponse:
        return RedirectResponse(f"{fe_base}/auth/callback?{urlencode({'error': msg})}")

    if error:
        return _error_redirect("Google sign-in was cancelled or denied.")
    if not code or not state:
        return _error_redirect("Missing Google OAuth authorization parameters.")

    state_data = redis_manager.consume_json_ephemeral(f"{_OAUTH_STATE_PREFIX}{state}")
    if not state_data:
        return _error_redirect("OAuth session expired or invalid. Please try again.")

    intended_role = "worker" if state_data.get("role") == "worker" else "orchestrator"
    client_id = (settings.google_client_id or "").strip()
    client_secret = (settings.google_client_secret or "").strip()
    redirect_uri = settings.effective_google_redirect_uri
    if not client_id or not client_secret or not redirect_uri:
        return _error_redirect("Google OAuth is not configured on the server.")

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            token_res = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            if token_res.status_code != 200:
                logger.warning("Google token exchange failed: HTTP %s", token_res.status_code)
                return _error_redirect("Failed to verify authorization code with Google.")

            token_payload = token_res.json()
            google_access_token = token_payload.get("access_token")
            if not google_access_token:
                return _error_redirect("Google did not return an access token.")

            info_res = await client.get(
                "https://www.googleapis.com/oauth2/v3/userinfo",
                headers={"Authorization": f"Bearer {google_access_token}"},
            )
            if info_res.status_code != 200:
                return _error_redirect("Unable to load Google account profile.")
            g_user = info_res.json()
    except Exception as exc:
        logger.warning("Google OAuth HTTP exchange error: %s", exc)
        return _error_redirect("Network error communicating with Google.")

    email = _normalize_email(str(g_user.get("email") or ""))
    if not email or not g_user.get("email_verified", False):
        return _error_redirect("Google account must have a verified email address.")

    google_sub = str(g_user.get("sub") or "")
    first_name = str(g_user.get("given_name") or "").strip() or email.split("@", 1)[0]
    last_name = str(g_user.get("family_name") or "").strip() or "User"
    avatar_url = g_user.get("picture")
    now_iso = datetime.now(timezone.utc).isoformat()

    existing = await db.db.users.find_one({"email": email})
    if existing:
        providers = list(existing.get("auth_providers") or [])
        if "google" not in providers:
            providers.append("google")
        updates: Dict[str, Any] = {
            "auth_providers": providers,
            "email_verified": True,
            "google_id": google_sub or existing.get("google_id"),
            "updated_at": now_iso,
        }
        if avatar_url and not existing.get("avatar_url"):
            updates["avatar_url"] = avatar_url
        await db.db.users.update_one({"user_id": existing["user_id"]}, {"$set": updates})
        user_id = existing["user_id"]
    else:
        user_id = f"usr-{uuid.uuid4().hex[:12]}"
        user_doc = {
            "user_id": user_id,
            "first_name": first_name,
            "last_name": last_name,
            "email": email,
            "password_hash": None,
            "email_verified": True,
            "auth_providers": ["google"],
            "google_id": google_sub,
            "avatar_url": avatar_url,
            "default_role": intended_role,
            "default_pool_id": "public_pool",
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        await db.db.users.insert_one(user_doc)

    one_time_code = secrets.token_urlsafe(32)
    redis_manager.set_json_ephemeral(
        f"{_OAUTH_EXCHANGE_PREFIX}{one_time_code}",
        {"user_id": user_id, "role": intended_role},
        60,
    )
    return RedirectResponse(
        f"{fe_base}/auth/callback?{urlencode({'code': one_time_code, 'role': intended_role})}"
    )


@router.post("/google/exchange", dependencies=[rate_limit("auth_google_exchange", 30, 60, "ip")])
async def google_exchange(req: GoogleExchangeRequest):
    """Consume single-use OAuth exchange code and issue the signed app JWT."""
    entry = redis_manager.consume_json_ephemeral(f"{_OAUTH_EXCHANGE_PREFIX}{req.code}")
    if not entry or not entry.get("user_id"):
        raise HTTPException(status_code=400, detail="OAuth sign-in code is invalid or expired.")

    user_doc = await db.db.users.find_one({"user_id": entry["user_id"]})
    if not user_doc:
        raise HTTPException(status_code=404, detail="User account not found.")

    token, expires_in = create_user_jwt(user_doc)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "role": entry.get("role") or user_doc.get("default_role") or "orchestrator",
        "user": sanitize_user_doc(user_doc),
    }


@router.get("/me", dependencies=[rate_limit("auth_me", 120, 60, "user_or_ip")])
async def get_me(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Return the authenticated user's sanitized profile and job count."""
    jobs_count = 0
    try:
        jobs_count = await db.db.jobs.count_documents({"created_by": current_user["user_id"]})
    except Exception:
        jobs_count = 0
    return {
        "user": sanitize_user_doc(current_user),
        "jobs_created": jobs_count,
    }


@router.patch("/profile", dependencies=[rate_limit("auth_profile", 20, 60, "user_or_ip")])
async def update_profile(
    req: ProfileUpdateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Update editable user profile fields (name, default role, default target pool)."""
    now_iso = datetime.now(timezone.utc).isoformat()
    updates = {
        "first_name": req.first_name,
        "last_name": req.last_name,
        "default_role": req.default_role,
        "default_pool_id": req.default_pool_id,
        "updated_at": now_iso,
    }
    await db.db.users.update_one({"user_id": current_user["user_id"]}, {"$set": updates})
    updated = await db.db.users.find_one({"user_id": current_user["user_id"]})
    if not updated:
        raise HTTPException(status_code=404, detail="User not found.")
    token, expires_in = create_user_jwt(updated)
    return {
        "user": sanitize_user_doc(updated),
        "access_token": token,
        "expires_in": expires_in,
    }


@router.post("/password", dependencies=[rate_limit("auth_password", 15, 60, "user_or_ip")])
async def change_or_set_password(
    req: ChangePasswordRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Change existing password or set an initial password for OAuth-only accounts."""
    if req.new_password != req.confirm_password:
        raise HTTPException(status_code=400, detail="New passwords do not match.")

    existing_hash = current_user.get("password_hash")
    if existing_hash:
        if not req.current_password:
            raise HTTPException(status_code=400, detail="Current password is required.")
        if not verify_password_hash(req.current_password, existing_hash):
            raise HTTPException(status_code=401, detail="Current password is incorrect.")

    providers = list(current_user.get("auth_providers") or [])
    if "local" not in providers:
        providers.append("local")

    await db.db.users.update_one(
        {"user_id": current_user["user_id"]},
        {
            "$set": {
                "password_hash": hash_password(req.new_password),
                "auth_providers": providers,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        },
    )
    updated = await db.db.users.find_one({"user_id": current_user["user_id"]})
    return {
        "status": "updated",
        "user": sanitize_user_doc(updated or current_user),
    }


@router.post("/forgot-password", status_code=202, dependencies=[rate_limit("auth_forgot_password", 8, 60, "ip")])
async def forgot_password(req: ForgotPasswordRequest):
    """Send a 6-digit reset OTP if account exists, returning a generic anti-enumeration response."""
    email = _normalize_email(req.email)
    masked = _mask_email(email)

    cooldown = redis_manager.get_json_ephemeral(f"{_RESET_COOLDOWN_PREFIX}{email}")
    if cooldown and int(cooldown.get("until", 0)) > int(time.time()):
        remaining = int(cooldown["until"]) - int(time.time())
        raise HTTPException(
            status_code=429,
            detail=f"Please wait {remaining}s before requesting another reset code.",
        )

    settings = get_settings()
    user_doc = await db.db.users.find_one({"email": email})
    delivery = "skipped"

    if user_doc:
        otp_code = f"{secrets.randbelow(1_000_000):06d}"
        reset_key = f"{_RESET_KEY_PREFIX}{email}"
        cooldown_key = f"{_RESET_COOLDOWN_PREFIX}{email}"
        reset_payload = {
            "user_id": user_doc["user_id"],
            "email": email,
            "otp_hash": hash_otp(email, otp_code),
            "expires_at": int(time.time()) + settings.otp_ttl_seconds,
        }
        redis_manager.set_json_ephemeral(
            cooldown_key,
            {"until": int(time.time()) + _OTP_RESEND_COOLDOWN_S},
            _OTP_RESEND_COOLDOWN_S,
        )
        try:
            delivery = await send_otp_email(
                email,
                str(user_doc.get("first_name") or ""),
                otp_code,
                purpose="reset",
            )
        except Exception:
            redis_manager.delete_ephemeral(cooldown_key)
            raise
        redis_manager.reset_rate_limits(f"{reset_key}:attempts")
        redis_manager.set_json_ephemeral(
            reset_key,
            reset_payload,
            settings.otp_ttl_seconds,
        )

    return {
        "status": "reset_requested",
        "masked_email": masked,
        "expires_in": settings.otp_ttl_seconds,
        "resend_cooldown": _OTP_RESEND_COOLDOWN_S,
        "delivery": delivery,
        "message": f"If an account exists for {masked}, we sent a 6-digit reset code.",
    }


@router.post("/reset-password", dependencies=[rate_limit("auth_reset_password", 12, 60, "ip")])
async def reset_password(req: ResetPasswordRequest):
    """Verify 6-digit reset OTP and set a new local password (including for OAuth-only users)."""
    if req.new_password != req.confirm_password:
        raise HTTPException(status_code=400, detail="New passwords do not match.")

    email = _normalize_email(req.email)
    reset_key = f"{_RESET_KEY_PREFIX}{email}"
    attempts_key = f"{reset_key}:attempts"
    pending = redis_manager.get_json_ephemeral(reset_key)
    if not pending or (pending.get("expires_at") and int(time.time()) >= int(pending["expires_at"])):
        if pending:
            redis_manager.delete_ephemeral(reset_key)
            redis_manager.reset_rate_limits(attempts_key)
        raise HTTPException(
            status_code=400,
            detail="Reset code expired or not found. Please request a new code.",
        )

    if not verify_otp_hash(email, req.otp, pending.get("otp_hash")):
        attempts, _ = redis_manager.increment_rate_limit(
            attempts_key,
            get_settings().otp_ttl_seconds,
        )
        if attempts >= _MAX_OTP_ATTEMPTS:
            redis_manager.delete_ephemeral(reset_key)
            redis_manager.reset_rate_limits(attempts_key)
            raise HTTPException(
                status_code=400,
                detail="Too many incorrect codes. Please request a fresh password reset code.",
            )
        remaining = _MAX_OTP_ATTEMPTS - attempts
        raise HTTPException(
            status_code=400,
            detail=f"Invalid verification code ({remaining} attempts remaining).",
        )

    redis_manager.delete_ephemeral(reset_key)
    redis_manager.reset_rate_limits(attempts_key)
    redis_manager.delete_ephemeral(f"{_RESET_COOLDOWN_PREFIX}{email}")

    user_doc = await db.db.users.find_one({"email": email})
    if not user_doc:
        raise HTTPException(status_code=404, detail="Account not found.")

    providers = list(user_doc.get("auth_providers") or [])
    if "local" not in providers:
        providers.append("local")

    await db.db.users.update_one(
        {"user_id": user_doc["user_id"]},
        {
            "$set": {
                "password_hash": hash_password(req.new_password),
                "auth_providers": providers,
                "email_verified": True,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        },
    )
    return {
        "status": "password_reset",
        "message": "Your password has been updated. Sign in with your new password.",
    }
