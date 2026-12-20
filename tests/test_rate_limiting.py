import sys
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT_DIR / "orchestrator"
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

from api import auth_routes, routes  # noqa: E402
from core.config import reset_settings_cache  # noqa: E402
from core.rate_limit import _extract_client_ip  # noqa: E402
from core.security import create_user_jwt  # noqa: E402
from services.redis_client import RedisManager  # noqa: E402


class _NullCollection:
    async def find_one(self, query: dict):
        return None

    async def update_one(self, query: dict, update: dict, upsert: bool = False):
        return None

    def find(
        self,
        query: Optional[Dict[str, Any]] = None,
        projection: Optional[Dict[str, Any]] = None,
    ):
        class _EmptyCursor:
            def sort(self, *args, **kwargs):
                return self

            def __aiter__(self):
                async def _gen():
                    if False:
                        yield {}

                return _gen()

        return _EmptyCursor()


class _FakeDb:
    def __init__(self):
        self.users = _NullCollection()
        self.jobs = _NullCollection()
        self.workers = _NullCollection()
        self.job_events = _NullCollection()


@pytest.fixture
def rate_limit_client(monkeypatch):
    monkeypatch.setenv("DAEMON_ENV", "development")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-rate-limit-secret-at-least-32-chars")
    reset_settings_cache()

    mem_redis = RedisManager()
    mem_redis.client = None

    fake_db = _FakeDb()
    monkeypatch.setattr(routes, "redis_manager", mem_redis)
    monkeypatch.setattr(auth_routes, "redis_manager", mem_redis)
    monkeypatch.setattr("core.rate_limit.redis_manager", mem_redis)
    monkeypatch.setattr(routes.db, "db", fake_db)
    monkeypatch.setattr(auth_routes.db, "db", fake_db)

    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(auth_routes.router)

    @app.get("/healthz")
    async def _root_healthz():
        return {"status": "ok"}

    return TestClient(app), mem_redis


def test_all_routes_have_expected_rate_limit_coverage():
    exempt_paths = {"/api/v1/healthz", "/api/v1/readyz"}
    checked = 0
    for route in (*routes.router.routes, *auth_routes.router.routes):
        if not isinstance(route, APIRoute):
            continue
        dep_names = [getattr(d.dependency, "__name__", "") for d in route.dependencies]
        if route.path in exempt_paths:
            assert "_enforce_rate_limit" not in dep_names
        else:
            assert "_enforce_rate_limit" in dep_names, f"Missing rate_limit on {route.path}"
            checked += 1

    # 19 non-health routes in routes.py + 10 routes in auth_routes.py
    assert checked >= 29


def test_login_rate_limit_enforces_429_with_retry_after(rate_limit_client):
    client, _ = rate_limit_client
    for _ in range(15):
        res = client.post(
            "/api/v1/auth/login",
            json={"email": "nobody@example.com", "password": "wrong-password"},
        )
        assert res.status_code == 401

    blocked = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "wrong-password"},
    )
    assert blocked.status_code == 429
    assert int(blocked.headers.get("Retry-After", "0")) >= 1
    assert blocked.headers.get("X-RateLimit-Limit") == "15"
    assert blocked.headers.get("X-RateLimit-Remaining") == "0"


def test_rate_limit_headers_on_200_responses(rate_limit_client, monkeypatch):
    monkeypatch.setenv("API_AUTH_TOKEN", "rate-limit-test-api-token")
    reset_settings_cache()
    client, _ = rate_limit_client
    res = client.get("/api/v1/jobs", headers={"X-API-Token": "rate-limit-test-api-token"})
    assert res.status_code == 200
    assert res.headers.get("X-RateLimit-Limit") == "240"
    assert res.headers.get("X-RateLimit-Remaining") == "239"
    assert int(res.headers.get("X-RateLimit-Reset", "0")) >= 1


def test_worker_heartbeat_isolated_per_worker_id(rate_limit_client):
    client, _ = rate_limit_client
    for _ in range(120):
        res = client.post("/api/v1/workers/worker-a/heartbeat")
        assert res.status_code == 200

    throttled_a = client.post("/api/v1/workers/worker-a/heartbeat")
    assert throttled_a.status_code == 429

    # Different worker behind the same NAT/LAN IP stays completely unaffected
    healthy_b = client.post("/api/v1/workers/worker-b/heartbeat")
    assert healthy_b.status_code == 200


def test_user_or_ip_isolates_authenticated_users(rate_limit_client):
    client, _ = rate_limit_client
    tok1, _ = create_user_jwt({"user_id": "usr-one", "email": "u1@example.com"})
    tok2, _ = create_user_jwt({"user_id": "usr-two", "email": "u2@example.com"})

    for _ in range(15):
        res = client.post(
            "/api/v1/auth/password",
            headers={"Authorization": f"Bearer {tok1}"},
            json={"current_password": "old", "new_password": "NewPass123!", "confirm_password": "NewPass123!"},
        )
        assert res.status_code in (401, 404)

    blocked_u1 = client.post(
        "/api/v1/auth/password",
        headers={"Authorization": f"Bearer {tok1}"},
        json={"current_password": "old", "new_password": "NewPass123!", "confirm_password": "NewPass123!"},
    )
    assert blocked_u1.status_code == 429

    # Second user on same IP still has their own bucket
    allowed_u2 = client.post(
        "/api/v1/auth/password",
        headers={"Authorization": f"Bearer {tok2}"},
        json={"current_password": "old", "new_password": "NewPass123!", "confirm_password": "NewPass123!"},
    )
    assert allowed_u2.status_code != 429


def test_healthz_never_rate_limited(rate_limit_client):
    client, _ = rate_limit_client
    for _ in range(25):
        assert client.get("/healthz").status_code == 200
        assert client.get("/api/v1/healthz").status_code == 200


def test_trust_proxy_headers_controls_forwarded_ip(monkeypatch):
    req = MagicMock()
    req.headers = {"X-Forwarded-For": "203.0.113.55, 10.0.0.2"}
    req.client = MagicMock(host="127.0.0.1")

    monkeypatch.setenv("TRUST_PROXY_HEADERS", "false")
    reset_settings_cache()
    assert _extract_client_ip(req) == "127.0.0.1"

    monkeypatch.setenv("TRUST_PROXY_HEADERS", "true")
    reset_settings_cache()
    assert _extract_client_ip(req) == "10.0.0.2"
