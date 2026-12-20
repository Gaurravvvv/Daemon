import copy
import importlib.util
import io
import os
import sys
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))

import api.routes as routes_mod
import core.text_splitter as text_splitter_mod
from api.routes import router as api_router
from core.config import reset_settings_cache
from core.security import (
    create_job_access_token,
    create_user_jwt,
    hash_password,
    verify_job_access_token,
    verify_password_hash,
)


class _FakeCollection:
    def __init__(self, key_field: str):
        self.docs = []
        self.key_field = key_field

    def find(self, query: dict = None, projection: dict = None):
        class _Cursor:
            def __init__(self, items):
                self._items = items

            def sort(self, field: str, direction: int):
                self._items.sort(key=lambda d: d.get(field, 0), reverse=(direction < 0))
                return self

            def __aiter__(self):
                self._it = iter(self._items)
                return self

            async def __anext__(self):
                try:
                    return next(self._it)
                except StopIteration as exc:
                    raise StopAsyncIteration from exc

        return _Cursor([copy.deepcopy(d) for d in self.docs])

    async def find_one(self, query: dict):
        key_val = query.get(self.key_field)
        for doc in self.docs:
            if doc.get(self.key_field) == key_val:
                return copy.deepcopy(doc)
        return None

    async def insert_one(self, doc: dict):
        stored = copy.deepcopy(doc)
        stored.setdefault("_id", f"oid-{len(self.docs) + 1}")
        self.docs.append(stored)

    async def update_one(self, query: dict, update: dict, upsert: bool = False):
        key_val = query.get(self.key_field)
        target = None
        for doc in self.docs:
            if doc.get(self.key_field) == key_val:
                target = doc
                break
        if target is None:
            if not upsert:
                return
            target = {self.key_field: key_val, "_id": f"oid-{len(self.docs) + 1}"}
            self.docs.append(target)
        if "$set" in update:
            target.update(copy.deepcopy(update["$set"]))
        if "$inc" in update:
            for k, delta in update["$inc"].items():
                if "." in k:
                    parent, child = k.split(".", 1)
                    nested = target.setdefault(parent, {})
                    nested[child] = nested.get(child, 0) + delta
                else:
                    target[k] = target.get(k, 0) + delta
        if "$addToSet" in update:
            for k, val in update["$addToSet"].items():
                arr = target.setdefault(k, [])
                if val not in arr:
                    arr.append(val)
        if "$push" in update:
            for k, val in update["$push"].items():
                arr = target.setdefault(k, [])
                arr.append(copy.deepcopy(val))

    async def find_one_and_update(self, query: dict, update: dict, return_document: bool = False):
        await self.update_one(query, update)
        return await self.find_one(query)

    async def delete_one(self, query: dict):
        key_val = query.get(self.key_field)
        self.docs = [d for d in self.docs if d.get(self.key_field) != key_val]

    async def delete_many(self, query: dict):
        key_val = query.get(self.key_field)
        self.docs = [d for d in self.docs if d.get(self.key_field) != key_val]


class _FakeDB:
    def __init__(self):
        self.jobs = _FakeCollection("job_id")
        self.workers = _FakeCollection("worker_id")
        self.job_events = _FakeCollection("job_id")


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
        prefix = f"{job_id}/results/"
        return [
            {"key": k, "filename": k.split("/")[-1], "size": len(v)}
            for k, v in self.objects.items()
            if k.startswith(prefix)
        ]

    def download_file(self, object_key: str) -> bytes:
        if object_key not in self.objects:
            raise KeyError(object_key)
        return self.objects[object_key]


class _FakeRabbitMQ:
    def __init__(self):
        self.published = []

    def publish_task(self, pool_id: str, task_payload: dict):
        self.published.append({"pool_id": pool_id, "task": task_payload})


class _FakeRedis:
    def __init__(self):
        self.lease_ttl = 15
        self.leases = {}

    def renew_lease(self, worker_id: str, pool_id: str = "public_pool") -> bool:
        self.leases[worker_id] = pool_id
        return True

    def get_active_workers(self):
        return list(self.leases.keys())


@pytest.fixture
def auth_client(monkeypatch):
    for key in ("DAEMON_ENV", "API_AUTH_TOKEN", "WORKER_AUTH_TOKEN", "JOB_TOKEN_SECRET", "CORS_ORIGINS"):
        monkeypatch.delenv(key, raising=False)
    reset_settings_cache()

    fake_db = _FakeDBWrapper()
    fake_storage = _FakeStorage()
    fake_rmq = _FakeRabbitMQ()
    fake_redis = _FakeRedis()

    orig_db = routes_mod.db
    orig_storage = routes_mod.storage
    orig_rmq = routes_mod.rabbitmq_client
    orig_redis = routes_mod.redis_manager
    orig_text_storage = text_splitter_mod.storage

    try:
        routes_mod.db = fake_db
        routes_mod.storage = fake_storage
        routes_mod.rabbitmq_client = fake_rmq
        routes_mod.redis_manager = fake_redis
        text_splitter_mod.storage = fake_storage

        app = FastAPI()
        app.include_router(api_router)
        yield TestClient(app), fake_db, fake_storage, fake_rmq
    finally:
        routes_mod.db = orig_db
        routes_mod.storage = orig_storage
        routes_mod.rabbitmq_client = orig_rmq
        routes_mod.redis_manager = orig_redis
        text_splitter_mod.storage = orig_text_storage
        reset_settings_cache()


def test_pbkdf2_password_hashing_and_legacy_fallback():
    h1 = hash_password("super-secret-pw")
    h2 = hash_password("super-secret-pw")
    assert h1.startswith("pbkdf2_sha256$260000$")
    assert h1 != h2
    assert verify_password_hash("super-secret-pw", h1) is True
    assert verify_password_hash("wrong-pw", h1) is False
    assert verify_password_hash("super-secret-pw", "pbkdf2_sha256$invalid$abc$def") is False

    # Legacy plaintext document compatibility
    assert verify_password_hash("legacy-pw", "legacy-pw") is True
    assert verify_password_hash("other-pw", "legacy-pw") is False


def test_job_access_token_lifecycle(monkeypatch):
    monkeypatch.setenv("JOB_TOKEN_SECRET", "unit-test-hmac-secret-123456")
    reset_settings_cache()

    token, ttl = create_job_access_token("job-1234", ttl_seconds=60)
    assert ttl == 60
    assert verify_job_access_token(token, "job-1234") is True
    assert verify_job_access_token(token, "job-other") is False

    payload_b64, sig = token.split(".", 1)
    tampered_sig = ("0" if sig[0] != "0" else "1") + sig[1:]
    assert verify_job_access_token(f"{payload_b64}.{tampered_sig}", "job-1234") is False

    expired_token, _ = create_job_access_token("job-1234", ttl_seconds=-5)
    assert verify_job_access_token(expired_token, "job-1234") is False


def test_upload_hashes_password_and_guards_job_routes(auth_client, monkeypatch):
    client, fake_db, fake_storage, _ = auth_client
    monkeypatch.setenv("API_AUTH_TOKEN", "operator-secret-token-1234")
    monkeypatch.setenv("JWT_SECRET_KEY", "unit-test-jwt-secret-at-least-32-chars-long")
    reset_settings_cache()

    owner_jwt, _ = create_user_jwt({"user_id": "usr-owner", "email": "owner@example.com"})
    other_jwt, _ = create_user_jwt({"user_id": "usr-other", "email": "other@example.com"})
    owner_headers = {"Authorization": f"Bearer {owner_jwt}"}
    other_headers = {"Authorization": f"Bearer {other_jwt}"}

    resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        headers=owner_headers,
        data={
            "job_name": "Protected Text Job",
            "job_type": "text_cleaning",
            "pool_id": "private_pool",
            "split_count": "1",
            "password": "team-password-42",
        },
        files={"file": ("corpus.jsonl", b'{"text":"hello world corpus sample"}\n', "application/x-ndjson")},
    )
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]

    stored = fake_db.db.jobs.docs[0]
    assert stored["password"].startswith("pbkdf2_sha256$260000$")
    assert stored["password"] != "team-password-42"

    # Unauthenticated list/detail are rejected
    assert client.get("/api/v1/jobs").status_code == 401
    assert client.get(f"/api/v1/jobs/{job_id}").status_code == 401

    # Password is never exposed on list/detail endpoints; non-owner sees requires_password
    listed = client.get("/api/v1/jobs", headers=other_headers).json()["jobs"][0]
    assert "password" not in listed
    assert listed["requires_password"] is True
    assert "creator_email" not in listed

    # Owner detail returns job without password hash
    owner_detail = client.get(f"/api/v1/jobs/{job_id}", headers=owner_headers).json()
    assert "password" not in owner_detail
    assert owner_detail["requires_password"] is True

    # Stage deliverable ZIP in fake storage
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("cleaned.jsonl", '{"text":"clean"}\n')
    fake_storage.objects[f"{job_id}/results/{job_id}_master_results.zip"] = zip_buf.getvalue()

    # Protected endpoints must reject callers without job access credentials
    for endpoint in (
        f"/api/v1/jobs/{job_id}",
        f"/api/v1/jobs/{job_id}/events",
        f"/api/v1/jobs/{job_id}/preview",
        f"/api/v1/jobs/{job_id}/results",
        f"/api/v1/jobs/{job_id}/download",
        f"/api/v1/jobs/{job_id}/report.json",
    ):
        assert client.get(endpoint).status_code == 401
        assert client.get(endpoint, headers=other_headers).status_code == 401

    # Wrong password returns 401; valid password returns signed access_token
    bad_pw = client.post(f"/api/v1/jobs/{job_id}/verify_password", json={"password": "wrong"})
    assert bad_pw.status_code == 401

    good_pw = client.post(f"/api/v1/jobs/{job_id}/verify_password", json={"password": "team-password-42"})
    assert good_pw.status_code == 200
    good_body = good_pw.json()
    assert good_body["success"] is True
    access_token = good_body["access_token"]
    assert good_body["expires_in"] > 0

    # Access via ?access_token=, X-Job-Token, X-Job-Password, and operator X-API-Token
    assert client.get(f"/api/v1/jobs/{job_id}/download?access_token={access_token}", headers=other_headers).status_code == 200
    assert client.get(f"/api/v1/jobs/{job_id}/report.json", headers={**other_headers, "X-Job-Token": access_token}).status_code == 200
    assert client.get(f"/api/v1/jobs/{job_id}/preview", headers={**other_headers, "X-Job-Password": "team-password-42"}).status_code == 200
    assert client.get(f"/api/v1/jobs/{job_id}/results", headers={"X-API-Token": "operator-secret-token-1234"}).status_code == 200

    # Unprotected job remains accessible to any authenticated user
    fake_db.db.jobs.docs.append({
        "_id": "oid-open",
        "job_id": "job-open-1",
        "job_name": "Open Job",
        "job_type": "text_cleaning",
        "status": "completed",
    })
    assert client.get("/api/v1/jobs/job-open-1/preview", headers=other_headers).status_code == 200
    assert client.get("/api/v1/jobs/job-open-1/report.json", headers=other_headers).status_code == 200


def test_admin_and_worker_route_auth_guards(auth_client, monkeypatch):
    client, fake_db, _, _ = auth_client
    fake_db.db.jobs.docs.append({
        "_id": "oid-admin",
        "job_id": "job-admin-1",
        "job_name": "Admin Target",
        "job_type": "text_cleaning",
        "status": "processing",
        "total_chunks": 2,
        "completed_chunks": 0,
        "failed_chunks": 0,
    })

    monkeypatch.setenv("API_AUTH_TOKEN", "api-token-secret-12345")
    monkeypatch.setenv("WORKER_AUTH_TOKEN", "worker-token-secret-12345")
    reset_settings_cache()

    # Admin routes require API_AUTH_TOKEN
    assert client.get("/api/v1/network-info").status_code == 401
    assert client.put("/api/v1/jobs/job-admin-1/halt").status_code == 401
    assert client.delete("/api/v1/jobs/job-admin-1").status_code == 401

    assert client.get("/api/v1/network-info", headers={"Authorization": "Bearer api-token-secret-12345"}).status_code == 200
    assert client.put("/api/v1/jobs/job-admin-1/halt", headers={"X-API-Token": "api-token-secret-12345"}).status_code == 200

    # Worker routes require WORKER_AUTH_TOKEN
    reg_payload = {
        "worker_id": "w-auth-1",
        "pool_id": "public_pool",
        "capabilities": ["text_cleaning"],
        "system_info": {"device": "CPU"},
    }
    assert client.post("/api/v1/workers/register", json=reg_payload).status_code == 401
    assert client.post("/api/v1/workers/w-auth-1/heartbeat").status_code == 401
    assert client.post("/api/v1/jobs/job-admin-1/task_complete", json={"total_chunks": 2, "status": "success"}).status_code == 401
    assert client.post("/api/v1/jobs/job-admin-1/events", json={"source": "WORKER", "level": "INFO", "message": "ok"}).status_code == 401

    w_headers = {"X-Worker-Token": "worker-token-secret-12345"}
    assert client.post("/api/v1/workers/register", json=reg_payload, headers=w_headers).status_code == 200
    assert client.post("/api/v1/workers/w-auth-1/heartbeat", headers={"Authorization": "Bearer worker-token-secret-12345"}).status_code == 200
    assert client.post("/api/v1/jobs/job-admin-1/events", json={"source": "WORKER", "level": "INFO", "message": "ok"}, headers=w_headers).status_code == 200
    assert client.post("/api/v1/jobs/job-admin-1/task_complete", json={"total_chunks": 2, "status": "success"}, headers=w_headers).status_code == 200

    assert client.delete("/api/v1/jobs/job-admin-1", headers={"X-API-Token": "api-token-secret-12345"}).status_code == 200

    # Production mode without configured tokens fails closed with 503
    monkeypatch.setenv("DAEMON_ENV", "production")
    monkeypatch.delenv("API_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("WORKER_AUTH_TOKEN", raising=False)
    reset_settings_cache()
    assert client.get("/api/v1/network-info").status_code == 503
    assert client.post("/api/v1/workers/register", json=reg_payload).status_code == 503


def _load_orchestrator_main():
    main_path = os.path.join(BASE_DIR, "orchestrator", "main.py")
    spec = importlib.util.spec_from_file_location("orchestrator_main_auth_test", main_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_sanitized_503_middleware_hides_internals_and_checks_cors(monkeypatch):
    monkeypatch.setenv("DAEMON_ENV", "production")
    monkeypatch.setenv("MONGO_URI", "mongodb://prod:pw@mongo:27017")
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("RABBITMQ_URL", "amqp://prod:pw@rabbitmq:5672/")
    monkeypatch.setenv("MINIO_URL", "http://minio:9000")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "prod_access_key")
    monkeypatch.setenv("MINIO_SECRET_KEY", "prod_secret_key_1234")
    monkeypatch.setenv("API_AUTH_TOKEN", "api_prod_token_1234567890")
    monkeypatch.setenv("WORKER_AUTH_TOKEN", "worker_prod_token_1234567890")
    monkeypatch.setenv("JWT_SECRET_KEY", "jwt_prod_secret_key_at_least_32_characters_long")
    monkeypatch.setenv("JOB_TOKEN_SECRET", "job_prod_hmac_secret_at_least_32_characters_long")
    monkeypatch.setenv("FRONTEND_URL", "https://trusted.example.com")
    monkeypatch.setenv("CORS_ORIGINS", "https://trusted.example.com")
    reset_settings_cache()

    class _ExplodingJobs:
        def find(self, *args, **kwargs):
            raise RuntimeError("mongodb://secret_user:secret_pass@internal-db:27017 failed")

    class _ExplodingDB:
        jobs = _ExplodingJobs()

    class _ExplodingWrapper:
        db = _ExplodingDB()

    orig_db = routes_mod.db
    try:
        prod_main = _load_orchestrator_main()
        routes_mod.db = _ExplodingWrapper()
        client = TestClient(prod_main.app, raise_server_exceptions=False)

        evil_resp = client.get(
            "/api/v1/jobs",
            headers={"Origin": "https://evil.example.com", "X-API-Token": "api_prod_token_1234567890"},
        )
        assert evil_resp.status_code == 503
        assert evil_resp.json() == {"detail": "Service temporarily unavailable"}
        assert "RuntimeError" not in evil_resp.text
        assert "secret_user" not in evil_resp.text
        assert "internal-db" not in evil_resp.text
        assert "access-control-allow-origin" not in {k.lower() for k in evil_resp.headers.keys()}

        trusted_resp = client.get(
            "/api/v1/jobs",
            headers={"Origin": "https://trusted.example.com", "X-API-Token": "api_prod_token_1234567890"},
        )
        assert trusted_resp.status_code == 503
        assert trusted_resp.json() == {"detail": "Service temporarily unavailable"}
        assert trusted_resp.headers.get("access-control-allow-origin") == "https://trusted.example.com"
    finally:
        routes_mod.db = orig_db
        for key in (
            "DAEMON_ENV",
            "MONGO_URI",
            "REDIS_URL",
            "RABBITMQ_URL",
            "MINIO_URL",
            "MINIO_ACCESS_KEY",
            "MINIO_SECRET_KEY",
            "API_AUTH_TOKEN",
            "WORKER_AUTH_TOKEN",
            "JWT_SECRET_KEY",
            "JOB_TOKEN_SECRET",
            "FRONTEND_URL",
            "CORS_ORIGINS",
        ):
            monkeypatch.delenv(key, raising=False)
        reset_settings_cache()
