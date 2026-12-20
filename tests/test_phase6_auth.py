import copy
import os
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlparse

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT_DIR / "orchestrator"
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

from api import auth_routes, routes  # noqa: E402
from core.config import reset_settings_cache  # noqa: E402
from services.redis_client import RedisManager  # noqa: E402


class _FakeCursor:
    def __init__(self, docs: list):
        self.docs = list(docs)

    def sort(self, field: str, direction: int):
        reverse = direction < 0
        self.docs.sort(key=lambda d: str(d.get(field) or ""), reverse=reverse)
        return self

    def __aiter__(self):
        async def _gen():
            for doc in self.docs:
                yield copy.deepcopy(doc)

        return _gen()


class _FakeCollection:
    def __init__(self, key_field: str = "job_id"):
        self.key_field = key_field
        self.docs = []

    def _matches(self, doc: dict, query: dict) -> bool:
        for k, v in (query or {}).items():
            if doc.get(k) != v:
                return False
        return True

    def find(self, query: dict = None, projection: dict = None):
        matched = [d for d in self.docs if self._matches(d, query or {})]
        return _FakeCursor(matched)

    async def find_one(self, query: dict):
        for doc in self.docs:
            if self._matches(doc, query or {}):
                return copy.deepcopy(doc)
        return None

    async def count_documents(self, query: dict):
        return sum(1 for d in self.docs if self._matches(d, query or {}))

    async def insert_one(self, doc: dict):
        stored = copy.deepcopy(doc)
        stored.setdefault("_id", f"oid-{len(self.docs) + 1}")
        self.docs.append(stored)

    async def update_one(self, query: dict, update: dict, upsert: bool = False):
        target = None
        for doc in self.docs:
            if self._matches(doc, query or {}):
                target = doc
                break
        if target is None:
            if not upsert:
                return
            target = dict(query or {})
            target.setdefault("_id", f"oid-{len(self.docs) + 1}")
            self.docs.append(target)
        if "$set" in update:
            target.update(copy.deepcopy(update["$set"]))

    async def delete_one(self, query: dict):
        self.docs = [d for d in self.docs if not self._matches(d, query or {})]

    async def delete_many(self, query: dict):
        self.docs = [d for d in self.docs if not self._matches(d, query or {})]


class _FakeDB:
    def __init__(self):
        self.jobs = _FakeCollection("job_id")
        self.workers = _FakeCollection("worker_id")
        self.job_events = _FakeCollection("job_id")
        self.users = _FakeCollection("user_id")


class _FakeDBWrapper:
    def __init__(self):
        self.db = _FakeDB()


class _FakeStorage:
    def __init__(self):
        self.objects = {}

    def upload_bytes(self, data: bytes, object_name: str, content_type: str = "application/octet-stream") -> str:
        self.objects[object_name] = data
        return f"minio://daemon-jobs/{object_name}"

    def list_results(self, job_id: str) -> list:
        return []

    def check_health(self) -> bool:
        return True


class _FakeRMQ:
    def publish_task(self, pool_id: str, payload: dict):
        return None


@pytest.fixture()
def phase6_env(monkeypatch):
    monkeypatch.setenv("DAEMON_ENV", "development")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-jwt-secret-key-at-least-32-chars-long")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-google-client-id.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-google-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "http://localhost:8000/api/v1/auth/google/callback")
    monkeypatch.setenv("FRONTEND_URL", "http://localhost:5555")
    reset_settings_cache()

    fake_db = _FakeDBWrapper()
    fake_storage = _FakeStorage()
    fake_rmq = _FakeRMQ()
    mem_redis = RedisManager()
    mem_redis.client = None

    monkeypatch.setattr("core.security.db", fake_db)
    monkeypatch.setattr(auth_routes, "db", fake_db)
    monkeypatch.setattr(auth_routes, "redis_manager", mem_redis)
    monkeypatch.setattr(routes, "db", fake_db)
    monkeypatch.setattr(routes, "storage", fake_storage)
    monkeypatch.setattr(routes, "rabbitmq_client", fake_rmq)
    monkeypatch.setattr(routes, "redis_manager", mem_redis)

    captured_otps = []

    async def _mock_send_otp(to_email: str, first_name: str, otp_code: str) -> str:
        captured_otps.append({"email": to_email, "first_name": first_name, "otp": otp_code})
        return "smtp"

    monkeypatch.setattr(auth_routes, "send_otp_email", _mock_send_otp)

    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(auth_routes.router)

    yield TestClient(app), fake_db, captured_otps
    reset_settings_cache()


def test_signup_otp_verification_and_jwt_login(phase6_env):
    client, fake_db, captured_otps = phase6_env

    # Mismatched passwords rejected upfront
    bad_pw = client.post(
        "/api/v1/auth/signup",
        json={
            "first_name": "Gaurav",
            "last_name": "Tester",
            "email": "gaurav@example.com",
            "password": "Password123!",
            "confirm_password": "DifferentPassword!",
            "default_role": "orchestrator",
        },
    )
    assert bad_pw.status_code == 400

    # Valid signup stages OTP without immediately writing MongoDB users
    ok_signup = client.post(
        "/api/v1/auth/signup",
        json={
            "first_name": "Gaurav",
            "last_name": "Tester",
            "email": "Gaurav@Example.com",
            "password": "Password123!",
            "confirm_password": "Password123!",
            "default_role": "orchestrator",
        },
    )
    assert ok_signup.status_code == 202
    assert len(fake_db.db.users.docs) == 0
    assert len(captured_otps) == 1
    otp_code = captured_otps[0]["otp"]
    assert len(otp_code) == 6 and otp_code.isdigit()

    # Cooldown prevents immediate resend
    too_soon = client.post("/api/v1/auth/resend-otp", json={"email": "gaurav@example.com"})
    assert too_soon.status_code == 429

    # Wrong OTP fails cleanly without creating user
    wrong_otp = client.post(
        "/api/v1/auth/verify-otp",
        json={"email": "gaurav@example.com", "otp": "000000" if otp_code != "000000" else "111111"},
    )
    assert wrong_otp.status_code == 400
    assert len(fake_db.db.users.docs) == 0

    # Valid OTP activates verified user + returns JWT
    verified = client.post(
        "/api/v1/auth/verify-otp",
        json={"email": "gaurav@example.com", "otp": otp_code},
    )
    assert verified.status_code == 200
    vbody = verified.json()
    assert vbody["token_type"] == "bearer"
    assert vbody["user"]["email"] == "gaurav@example.com"
    assert vbody["user"]["email_verified"] is True
    assert vbody["user"]["has_password"] is True
    assert "password_hash" not in vbody["user"]

    # Duplicate email signup now rejected with 409
    dup = client.post(
        "/api/v1/auth/signup",
        json={
            "first_name": "Other",
            "last_name": "User",
            "email": "gaurav@example.com",
            "password": "Password123!",
            "confirm_password": "Password123!",
        },
    )
    assert dup.status_code == 409

    # Email + password login issues valid JWT
    bad_login = client.post(
        "/api/v1/auth/login",
        json={"email": "gaurav@example.com", "password": "WrongPassword"},
    )
    assert bad_login.status_code == 401

    good_login = client.post(
        "/api/v1/auth/login",
        json={"email": "gaurav@example.com", "password": "Password123!"},
    )
    assert good_login.status_code == 200
    jwt_token = good_login.json()["access_token"]

    me_res = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {jwt_token}"})
    assert me_res.status_code == 200
    assert me_res.json()["user"]["first_name"] == "Gaurav"


def test_google_oauth_passwordless_flow_and_profile_password_set(phase6_env, monkeypatch):
    client, fake_db, _ = phase6_env

    # Step 1: Request Google OAuth redirect URL
    login_init = client.get("/api/v1/auth/google/login?role=worker", follow_redirects=False)
    assert login_init.status_code in (302, 307)
    redirect_loc = login_init.headers["location"]
    state = parse_qs(urlparse(redirect_loc).query)["state"][0]

    # Mock Google token + userinfo HTTP client
    class _MockResponse:
        def __init__(self, status_code: int, body: dict):
            self.status_code = status_code
            self._body = body

        def json(self):
            return self._body

    class _MockAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, data=None, **kwargs):
            return _MockResponse(200, {"access_token": "mock-google-token"})

        async def get(self, url, headers=None, **kwargs):
            return _MockResponse(
                200,
                {
                    "sub": "google-sub-999",
                    "email": "oauth.user@gmail.com",
                    "email_verified": True,
                    "given_name": "OAuth",
                    "family_name": "Explorer",
                    "picture": "https://example.com/avatar.png",
                },
            )

    monkeypatch.setattr(auth_routes.httpx, "AsyncClient", _MockAsyncClient)

    # Step 2: Callback exchanges code and redirects to frontend /auth/callback?code=...
    cb = client.get(
        f"/api/v1/auth/google/callback?code=google-auth-code&state={state}",
        follow_redirects=False,
    )
    assert cb.status_code in (302, 307)
    cb_query = parse_qs(urlparse(cb.headers["location"]).query)
    exchange_code = cb_query["code"][0]
    assert cb_query["role"][0] == "worker"

    # Step 3: Frontend exchanges single-use code for JWT
    ex = client.post("/api/v1/auth/google/exchange", json={"code": exchange_code})
    assert ex.status_code == 200
    ex_body = ex.json()
    jwt_token = ex_body["access_token"]
    assert ex_body["user"]["email"] == "oauth.user@gmail.com"
    assert ex_body["user"]["has_password"] is False
    assert ex_body["user"]["auth_providers"] == ["google"]
    assert len(fake_db.db.users.docs) == 1

    # Single-use exchange code cannot be reused
    assert client.post("/api/v1/auth/google/exchange", json={"code": exchange_code}).status_code == 400

    # Password login on passwordless OAuth account gives clear prompt
    pw_attempt = client.post(
        "/api/v1/auth/login",
        json={"email": "oauth.user@gmail.com", "password": "anything"},
    )
    assert pw_attempt.status_code == 400

    # User updates profile (name + default_pool_id + role)
    prof = client.patch(
        "/api/v1/auth/profile",
        headers={"Authorization": f"Bearer {jwt_token}"},
        json={
            "first_name": "Updated",
            "last_name": "Pilot",
            "default_role": "orchestrator",
            "default_pool_id": "private_cluster_01",
        },
    )
    assert prof.status_code == 200
    assert prof.json()["user"]["first_name"] == "Updated"
    assert prof.json()["user"]["default_pool_id"] == "private_cluster_01"

    # OAuth user can set an optional initial password cleanly
    set_pw = client.post(
        "/api/v1/auth/password",
        headers={"Authorization": f"Bearer {jwt_token}"},
        json={"new_password": "NewPassword123!", "confirm_password": "NewPassword123!"},
    )
    assert set_pw.status_code == 200
    assert set_pw.json()["user"]["has_password"] is True
    assert "local" in set_pw.json()["user"]["auth_providers"]


def test_job_ownership_scoping_and_pool_visibility(phase6_env):
    client, _, captured_otps = phase6_env

    def _create_user_token(email: str, name: str) -> str:
        r1 = client.post(
            "/api/v1/auth/signup",
            json={
                "first_name": name,
                "last_name": "Owner",
                "email": email,
                "password": "Password123!",
                "confirm_password": "Password123!",
            },
        )
        assert r1.status_code == 202
        otp = [o["otp"] for o in captured_otps if o["email"] == email][-1]
        r2 = client.post("/api/v1/auth/verify-otp", json={"email": email, "otp": otp})
        assert r2.status_code == 200
        return r2.json()["access_token"]

    token_a = _create_user_token("alice@example.com", "Alice")
    token_b = _create_user_token("bob@example.com", "Bob")

    sub_a = client.post(
        "/api/v1/jobs/upload_and_submit",
        headers={"Authorization": f"Bearer {token_a}"},
        data={
            "job_name": "Alice CSV Job",
            "job_type": "csv_cleaning",
            "pool_id": "public_pool",
            "split_count": "1",
        },
        files={"file": ("a.csv", b"id,name\n1,alice\n", "text/csv")},
    )
    assert sub_a.status_code == 202
    job_a_id = sub_a.json()["job_id"]

    # Unauthenticated scope=mine rejected with 401
    assert client.get("/api/v1/jobs?scope=mine").status_code == 401

    # Alice sees her job in scope=mine; Bob sees 0 jobs in scope=mine
    mine_a = client.get("/api/v1/jobs?scope=mine", headers={"Authorization": f"Bearer {token_a}"}).json()["jobs"]
    mine_b = client.get("/api/v1/jobs?scope=mine", headers={"Authorization": f"Bearer {token_b}"}).json()["jobs"]
    assert len(mine_a) == 1 and mine_a[0]["job_id"] == job_a_id
    assert len(mine_b) == 0

    # Unauthenticated scope=pool is also rejected with 401; authenticated user sees active pool tasks
    assert client.get("/api/v1/jobs?scope=pool").status_code == 401
    pool_jobs = client.get("/api/v1/jobs?scope=pool", headers={"Authorization": f"Bearer {token_b}"}).json()["jobs"]
    assert any(j["job_id"] == job_a_id for j in pool_jobs)

    # Bob cannot halt or delete Alice's job (403); Alice can halt/delete her own
    assert client.put(f"/api/v1/jobs/{job_a_id}/halt", headers={"Authorization": f"Bearer {token_b}"}).status_code == 403
    assert client.delete(f"/api/v1/jobs/{job_a_id}", headers={"Authorization": f"Bearer {token_b}"}).status_code == 403
    assert client.put(f"/api/v1/jobs/{job_a_id}/halt", headers={"Authorization": f"Bearer {token_a}"}).status_code == 200
    assert client.delete(f"/api/v1/jobs/{job_a_id}", headers={"Authorization": f"Bearer {token_a}"}).status_code == 200
