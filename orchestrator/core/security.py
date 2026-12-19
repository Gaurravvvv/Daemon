import base64
import hashlib
import hmac
import os
import time
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException, Request

try:
    from core.config import get_settings
except ImportError:
    from orchestrator.core.config import get_settings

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
    ttl = int(ttl_seconds if ttl_seconds is not None else settings.presigned_url_ttl_seconds)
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
    """Enforce operator API token authentication (mandatory in production or when configured)."""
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


def require_job_access(job: Dict[str, Any], request: Request) -> None:
    """Enforce job-level password, signed access token, or operator API token when job['password'] is set."""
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

    settings = get_settings()
    expected_api = (settings.api_auth_token or "").strip()
    if expected_api and _is_token_valid(_extract_bearer_or_header(request, "X-API-Token"), expected_api):
        return

    raise HTTPException(status_code=401, detail="Job access authentication required")
