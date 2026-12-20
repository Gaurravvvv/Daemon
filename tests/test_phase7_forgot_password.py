import copy
from pathlib import Path
import sys
from typing import Any, Dict, Optional

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT_DIR / "orchestrator"
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

from api import auth_routes  # noqa: E402
from core.config import reset_settings_cache  # noqa: E402
from core.security import hash_password  # noqa: E402
from services.redis_client import RedisManager  # noqa: E402


class _FakeUsersCollection:
    def __init__(self) -> None:
        self.docs: list[Dict[str, Any]] = []

    async def find_one(self, query: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        for doc in self.docs:
            if all(doc.get(k) == v for k, v in query.items()):
                return copy.deepcopy(doc)
        return None

    async def update_one(self, query: Dict[str, Any], update: Dict[str, Any]) -> None:
        for doc in self.docs:
            if all(doc.get(k) == v for k, v in query.items()):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))


class _FakeDb:
    def __init__(self) -> None:
        self.users = _FakeUsersCollection()


@pytest.fixture
def forgot_env(monkeypatch):
    monkeypatch.setenv("DAEMON_ENV", "development")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-forgot-pw-secret-at-least-32-chars")
    monkeypatch.setenv("SMTP_HOST", "")
    monkeypatch.setenv("SMTP_USER", "")
    monkeypatch.setenv("SMTP_PASSWORD", "")
    reset_settings_cache()

    fake_db = _FakeDb()
    mem_redis = RedisManager()
    mem_redis.client = None
    sent_emails: list[Dict[str, Any]] = []

    async def _fake_send_otp(to_email: str, first_name: str, otp_code: str, purpose: str = "signup") -> str:
        sent_emails.append({
            "to": to_email,
            "first_name": first_name,
            "otp": otp_code,
            "purpose": purpose,
        })
        return "mock_smtp"

    monkeypatch.setattr(auth_routes.db, "db", fake_db)
    monkeypatch.setattr(auth_routes, "redis_manager", mem_redis)
    monkeypatch.setattr(auth_routes, "send_otp_email", _fake_send_otp)

    app = FastAPI()
    app.include_router(auth_routes.router)
    return TestClient(app), fake_db, sent_emails


def test_forgot_password_unknown_email_sends_zero_emails(forgot_env):
    client, _, sent_emails = forgot_env
    res = client.post("/api/v1/auth/forgot-password", json={"email": "unknown@example.com"})
    assert res.status_code == 202
    body = res.json()
    assert body["delivery"] == "skipped"
    assert "If an account exists" in body["message"]
    assert len(sent_emails) == 0


def test_forgot_password_resets_local_account_and_enforces_lockout(forgot_env):
    client, fake_db, sent_emails = forgot_env
    fake_db.users.docs.append(
        {
            "user_id": "usr-local-1",
            "first_name": "Gaurav",
            "last_name": "Test",
            "email": "gaurav@example.com",
            "password_hash": hash_password("oldpassword123"),
            "email_verified": True,
            "auth_providers": ["local"],
            "default_role": "orchestrator",
            "default_pool_id": "public_pool",
        }
    )

    res = client.post("/api/v1/auth/forgot-password", json={"email": "gaurav@example.com"})
    assert res.status_code == 202
    assert len(sent_emails) == 1
    assert sent_emails[0]["purpose"] == "reset"
    otp = sent_emails[0]["otp"]

    # Wrong OTP decrements remaining attempts
    bad = client.post(
        "/api/v1/auth/reset-password",
        json={
            "email": "gaurav@example.com",
            "otp": "999999" if otp != "999999" else "111111",
            "new_password": "NewPassword123!",
            "confirm_password": "NewPassword123!",
        },
    )
    assert bad.status_code == 400
    assert "4 attempts remaining" in bad.json()["detail"]

    # Correct OTP updates password
    ok = client.post(
        "/api/v1/auth/reset-password",
        json={
            "email": "gaurav@example.com",
            "otp": otp,
            "new_password": "NewPassword123!",
            "confirm_password": "NewPassword123!",
        },
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "password_reset"

    # Old password rejected, new password works
    old_login = client.post(
        "/api/v1/auth/login",
        json={"email": "gaurav@example.com", "password": "oldpassword123"},
    )
    assert old_login.status_code == 401
    new_login = client.post(
        "/api/v1/auth/login",
        json={"email": "gaurav@example.com", "password": "NewPassword123!"},
    )
    assert new_login.status_code == 200


def test_oauth_only_user_can_set_password_via_forgot_password(forgot_env):
    client, fake_db, sent_emails = forgot_env
    fake_db.users.docs.append(
        {
            "user_id": "usr-oauth-1",
            "first_name": "OAuth",
            "last_name": "User",
            "email": "oauth@example.com",
            "password_hash": None,
            "email_verified": False,
            "auth_providers": ["google"],
            "google_id": "g-123",
            "default_role": "orchestrator",
            "default_pool_id": "public_pool",
        }
    )

    res = client.post("/api/v1/auth/forgot-password", json={"email": "oauth@example.com"})
    assert res.status_code == 202
    assert len(sent_emails) == 1
    otp = sent_emails[0]["otp"]

    ok = client.post(
        "/api/v1/auth/reset-password",
        json={
            "email": "oauth@example.com",
            "otp": otp,
            "new_password": "MyPassword123!",
            "confirm_password": "MyPassword123!",
        },
    )
    assert ok.status_code == 200
    stored = fake_db.users.docs[0]
    assert "local" in stored["auth_providers"]
    assert "google" in stored["auth_providers"]
    assert stored["email_verified"] is True

    login = client.post(
        "/api/v1/auth/login",
        json={"email": "oauth@example.com", "password": "MyPassword123!"},
    )
    assert login.status_code == 200


@pytest.mark.parametrize(
    "weak_pw",
    [
        "lowercase123!",  # missing uppercase
        "UPPERCASE123!",  # missing lowercase
        "NoDigitsHere!",  # missing digit
        "NoSymbol12345",  # missing symbol
        "Bad\x00Pass123!",  # control character
    ],
)
def test_password_complexity_enforced_on_signup_and_reset(forgot_env, weak_pw):
    client, _, _ = forgot_env
    s_res = client.post(
        "/api/v1/auth/signup",
        json={
            "first_name": "Test",
            "last_name": "User",
            "email": "weak@example.com",
            "password": weak_pw,
            "confirm_password": weak_pw,
            "default_role": "orchestrator",
        },
    )
    assert s_res.status_code == 422

    r_res = client.post(
        "/api/v1/auth/reset-password",
        json={
            "email": "weak@example.com",
            "otp": "123456",
            "new_password": weak_pw,
            "confirm_password": weak_pw,
        },
    )
    assert r_res.status_code == 422
