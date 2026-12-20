import asyncio
from typing import Any, Literal

from fastapi import Depends, HTTPException, Request, Response

from core.config import get_settings
from core.security import decode_user_jwt, is_admin_api_request
from services.redis_client import redis_manager

RateLimitKeyMode = Literal["ip", "user_or_ip", "worker_or_ip"]


def _extract_client_ip(request: Request) -> str:
    """Resolve client IP from the rightmost untrusted proxy hop when trust_proxy_headers is enabled."""
    if get_settings().trust_proxy_headers:
        xff = request.headers.get("X-Forwarded-For")
        if xff:
            hops = [h.strip() for h in xff.split(",") if h.strip()]
            if hops:
                return hops[-1]
        x_real_ip = (request.headers.get("X-Real-IP") or "").strip()
        if x_real_ip:
            return x_real_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _extract_bearer(request: Request) -> str:
    auth_header = request.headers.get("Authorization") or ""
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return ""


def _build_subject_key(request: Request, key_mode: RateLimitKeyMode) -> str:
    ip = _extract_client_ip(request)
    if key_mode == "worker_or_ip":
        worker_id = (
            request.path_params.get("worker_id")
            or request.headers.get("X-Worker-Id")
            or ""
        ).strip()
        if worker_id:
            return f"wrk:{worker_id}"
        return f"ip:{ip}"

    if key_mode == "user_or_ip":
        token = _extract_bearer(request)
        if token:
            payload = decode_user_jwt(token)
            if payload and payload.get("sub"):
                return f"usr:{payload['sub']}"
        if is_admin_api_request(request):
            return "admin:api"
        return f"ip:{ip}"

    return f"ip:{ip}"


def rate_limit(
    scope: str,
    max_requests: int,
    window_seconds: int = 60,
    key_mode: RateLimitKeyMode = "ip",
) -> Any:
    """Create a FastAPI dependency enforcing Redis-backed fixed-window rate limits."""

    async def _enforce_rate_limit(request: Request, response: Response) -> None:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return

        effective_window = max(1, window_seconds or settings.rate_limit_window_seconds)
        subject = _build_subject_key(request, key_mode)
        redis_key = f"daemon:rl:{scope}:{subject}"
        count, retry_after = await asyncio.to_thread(
            redis_manager.increment_rate_limit,
            redis_key,
            effective_window,
        )

        remaining = max(0, max_requests - count)
        rl_headers = {
            "X-RateLimit-Limit": str(max_requests),
            "X-RateLimit-Remaining": str(remaining),
            "X-RateLimit-Reset": str(retry_after),
        }
        request.state.rate_limit_headers = rl_headers
        for header_name, header_val in rl_headers.items():
            response.headers[header_name] = header_val

        if count > max_requests:
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded for {scope}. Please retry in {retry_after}s.",
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(max_requests),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(retry_after),
                },
            )

    return Depends(_enforce_rate_limit)
