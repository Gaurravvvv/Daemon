import base64
import hashlib
import hmac
import os
import time
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException, Request
import jwt

try:
    from core.config import get_settings
except ImportError:
    from orchestrator.core.config import get_settings

try:
    from services.database import db
except ImportError:
    from orchestrator.services.database import db

PBKDF2_PREFIX = "pbkdf2_sha256"
PBKDF2_ITERATIONS = 260_000


def hash_password(password: str) -> str:
    """Hash a job password with salted PBKDF2-HMAC-SHA256."""
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"{PBKDF2_PREFIX}${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password_hash(plain_password: Optional[str], stored_value: Optional[str]) -> bool:
    """Verify a password against a PBKDF2-HMAC-SHA256 hash or legacy plaintext string."""
    if plain_password is None or not stored_value:
        return False

    if stored_value.startswith(f"{PBKDF2_PREFIX}$"):
        parts = stored_value.split("$")
        if len(parts) != 4:
            return False
        _, iter_str, salt_hex, digest_hex = parts
        try:
            iterations = int(iter_str)
            if iterations <= 0:
                return False
            salt = bytes.fromhex(salt_hex)
            expected_digest = bytes.fromhex(digest_hex)
        except (ValueError, TypeError):
            return False
        computed = hashlib.pbkdf2_hmac("sha256", plain_password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(computed, expected_digest)

    # Legacy plaintext fallback for pre-Phase-4 job records
    return hmac.compare_digest(plain_password, stored_value)


def create_job_access_token(job_id: str, ttl_seconds: Optional[int] = None) -> Tuple[str, int]:
    """Create a short-lived HMAC-SHA256 signed access token scoped to a single job_id."""
    settings = get_settings()
    ttl = ttl_seconds if ttl_seconds is not None else settings.presigned_url_ttl_seconds
    exp = int(time.time()) + ttl
    payload_b64 = base64.urlsafe_b64encode(f"{job_id}:{exp}".encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(
        settings.effective_job_token_secret.encode("utf-8"),
        payload_b64.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{payload_b64}.{sig}", ttl


def verify_job_access_token(token: Optional[str], expected_job_id: str) -> bool:
    """Verify an HMAC-signed job access token for expected_job_id and expiration."""
    if not token or "." not in token or not expected_job_id:
        return False
    try:
        payload_b64, sig = token.split(".", 1)
        if not payload_b64 or not sig:
            return False
        settings = get_settings()
        expected_sig = hmac.new(
            settings.effective_job_token_secret.encode("utf-8"),
            payload_b64.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            return False
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        job_id, exp_str = decoded.rsplit(":", 1)
        return job_id == expected_job_id and int(exp_str) >= int(time.time())
    except Exception:
        return False


def _extract_bearer_or_header(request: Request, header_name: str) -> Optional[str]:
    """Extract an auth token from a custom header or Authorization: Bearer header."""
    header_val = request.headers.get(header_name)
    if header_val and header_val.strip():
        return header_val.strip()
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    return None


def _is_token_valid(candidate: Optional[str], expected: Optional[str]) -> bool:
    """Constant-time token comparison."""
    return bool(candidate and expected and hmac.compare_digest(candidate, expected))


async def require_api_auth(request: Request) -> None:
    """Enforce operator API token OR valid user JWT authentication."""
    token = _extract_bearer_token(request)
    if token:
        payload = decode_user_jwt(token)
        if payload is not None:
            if db.db is not None and getattr(db.db, "users", None) is not None:
                user_doc = await db.db.users.find_one({"user_id": payload["sub"]})
                if user_doc:
                    return
            else:
                return

    settings = get_settings()
    expected = (settings.api_auth_token or "").strip()
    if expected:
        candidate = _extract_bearer_or_header(request, "X-API-Token")
        if not _is_token_valid(candidate, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing API authentication token")
        return
    if settings.is_production:
        raise HTTPException(status_code=503, detail="API authentication token not configured")


async def require_worker_auth(request: Request) -> None:
    """Enforce worker node authentication (mandatory in production or when configured)."""
    settings = get_settings()
    expected = (settings.worker_auth_token or "").strip()
    if expected:
        candidate = _extract_bearer_or_header(request, "X-Worker-Token")
        if not _is_token_valid(candidate, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing worker authentication token")
        return
    if settings.is_production:
        raise HTTPException(status_code=503, detail="Worker authentication token not configured")


def is_admin_api_request(request: Request) -> bool:
    """Return True if the request carries the configured operator X-API-Token."""
    expected_api = (get_settings().api_auth_token or "").strip()
    return bool(expected_api and _is_token_valid(_extract_bearer_or_header(request, "X-API-Token"), expected_api))


def require_job_access(job: Dict[str, Any], request: Request) -> None:
    """Enforce job-level password, signed access token, owner JWT, or operator API token."""
    stored_password = job.get("password")
    if not stored_password:
        return

    x_pw = request.headers.get("X-Job-Password")
    if x_pw is not None and verify_password_hash(x_pw, stored_password):
        return

    job_id = str(job.get("job_id") or "")
    token = request.headers.get("X-Job-Token") or request.query_params.get("access_token")
    if token and verify_job_access_token(token, job_id):
        return

    jwt_payload = decode_user_jwt(_extract_bearer_token(request))
    if jwt_payload and job.get("created_by") and jwt_payload.get("sub") == job.get("created_by"):
        return

    if is_admin_api_request(request):
        return

    raise HTTPException(status_code=401, detail="Job access authentication required")


def hash_otp(email: str, otp: str) -> str:
    """Hash a 6-digit verification OTP bound to the normalized email using HMAC-SHA256."""
    settings = get_settings()
    norm_email = (email or "").strip().lower()
    return hmac.new(
        settings.effective_jwt_secret.encode("utf-8"),
        f"{norm_email}:{otp.strip()}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_otp_hash(email: str, otp: str, expected_hash: Optional[str]) -> bool:
    """Constant-time verification of an email verification OTP."""
    if not email or not otp or not expected_hash:
        return False
    computed = hash_otp(email, otp)
    return hmac.compare_digest(computed, expected_hash)


def sanitize_user_doc(user_doc: Dict[str, Any]) -> Dict[str, Any]:
    """Return a public user dictionary free of internal secrets or Mongo ObjectIds."""
    return {
        "user_id": str(user_doc.get("user_id") or ""),
        "first_name": str(user_doc.get("first_name") or ""),
        "last_name": str(user_doc.get("last_name") or ""),
        "email": str(user_doc.get("email") or ""),
        "email_verified": bool(user_doc.get("email_verified", False)),
        "auth_providers": list(user_doc.get("auth_providers") or []),
        "has_password": bool(user_doc.get("password_hash")),
        "default_role": str(user_doc.get("default_role") or "orchestrator"),
        "default_pool_id": str(user_doc.get("default_pool_id") or "public_pool"),
        "avatar_url": user_doc.get("avatar_url"),
        "created_at": user_doc.get("created_at"),
    }


def create_user_jwt(user_doc: Dict[str, Any]) -> Tuple[str, int]:
    """Create a signed HS256 JWT access token for an authenticated user."""
    settings = get_settings()
    ttl_seconds = max(60, settings.jwt_expire_minutes * 60)
    now = int(time.time())
    payload = {
        "sub": str(user_doc.get("user_id") or ""),
        "email": str(user_doc.get("email") or ""),
        "name": f"{user_doc.get('first_name', '')} {user_doc.get('last_name', '')}".strip(),
        "iat": now,
        "exp": now + ttl_seconds,
        "typ": "access",
    }
    token = jwt.encode(payload, settings.effective_jwt_secret, algorithm="HS256")
    if isinstance(token, bytes):
        token = token.decode("utf-8")
    return token, ttl_seconds


def decode_user_jwt(token: Optional[str]) -> Optional[Dict[str, Any]]:
    """Verify and decode an HS256 user JWT; returns payload dict or None if invalid/expired."""
    if not token:
        return None
    try:
        settings = get_settings()
        payload = jwt.decode(
            token,
            settings.effective_jwt_secret,
            algorithms=["HS256"],
        )
        if not isinstance(payload, dict) or payload.get("typ") != "access" or not payload.get("sub"):
            return None
        return payload
    except Exception:
        return None


def _extract_bearer_token(request: Request) -> Optional[str]:
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        candidate = auth_header[7:].strip()
        if candidate:
            return candidate
    return None


async def get_optional_current_user(request: Request) -> Optional[Dict[str, Any]]:
    """Resolve authenticated user from Authorization Bearer JWT if valid, else None."""
    token = _extract_bearer_token(request)
    if not token:
        return None
    payload = decode_user_jwt(token)
    if not payload or db.db is None:
        return None
    user_doc = await db.db.users.find_one({"user_id": payload["sub"]})
    if not user_doc:
        return None
    return user_doc


async def get_current_user(request: Request) -> Dict[str, Any]:
    """Require a valid user JWT and return the active MongoDB user document."""
    token = _extract_bearer_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required")
    payload = decode_user_jwt(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired authentication token")
    if db.db is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    user_doc = await db.db.users.find_one({"user_id": payload["sub"]})
    if not user_doc:
        raise HTTPException(status_code=401, detail="User account no longer exists")
    return user_doc


async def require_user_or_admin(request: Request) -> Dict[str, Any]:
    """Require either a verified user Bearer JWT or a valid operator API_AUTH_TOKEN."""
    if is_admin_api_request(request):
        return {"is_admin": True, "user_id": None, "user": None}

    token = _extract_bearer_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required")

    payload = decode_user_jwt(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired authentication token")

    user_doc: Optional[Dict[str, Any]] = None
    if db.db is not None and getattr(db.db, "users", None) is not None:
        user_doc = await db.db.users.find_one({"user_id": payload["sub"]})
        if not user_doc:
            raise HTTPException(status_code=401, detail="User account no longer exists")
    else:
        name_parts = str(payload.get("name") or "").strip().split(" ", 1)
        user_doc = {
            "user_id": str(payload["sub"]),
            "email": str(payload.get("email") or ""),
            "first_name": name_parts[0] if name_parts else "",
            "last_name": name_parts[1] if len(name_parts) > 1 else "",
        }

    return {
        "is_admin": False,
        "user_id": str(user_doc.get("user_id") or payload["sub"]),
        "user": user_doc,
    }
