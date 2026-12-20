import asyncio
import copy
import io
import json
import os
import smtplib
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlparse

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError, OperationFailure
import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT_DIR / "orchestrator"
WORKER_DIR = ROOT_DIR / "worker"
for _p in (str(ROOT_DIR), str(ORCH_DIR), str(WORKER_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from api import auth_routes, routes as routes_mod  # noqa: E402
from core.ast_sandbox import ASTSecurityError, build_restricted_globals, validate_custom_model_ast  # noqa: E402
from core.config import get_settings, reset_settings_cache, validate_production_settings  # noqa: E402
from core.rate_limit import _extract_client_ip  # noqa: E402
from core.security import create_user_jwt  # noqa: E402
import core.text_splitter as text_splitter_mod  # noqa: E402
from services import database as db_mod, mailer as mailer_mod  # noqa: E402
from services.redis_client import RedisManager  # noqa: E402


class _FakeCursor:
    def __init__(self, docs: list) -> None:
        self.docs = list(docs)

    def sort(self, field: str, direction: int):
        self.docs.sort(key=lambda d: str(d.get(field) or ""), reverse=(direction < 0))
        return self

    def limit(self, n: int):
        self.docs = self.docs[:n]
        return self

    def __aiter__(self):
        async def _gen():
            for doc in self.docs:
                yield copy.deepcopy(doc)

        return _gen()


class _FakeCollection:
    def __init__(self, key_field: str = "job_id") -> None:
        self.key_field = key_field
        self.docs: list[dict] = []
        self.raise_duplicate_on_insert = False

    def _matches(self, doc: dict, query: dict) -> bool:
        for k, v in (query or {}).items():
            if isinstance(v, dict):
                if "$gt" in v and not (str(doc.get(k) or "") > str(v["$gt"])):
                    return False
                if "$ne" in v and doc.get(k) == v["$ne"]:
                    return False
            elif doc.get(k) != v:
                return False
        return True

    def find(self, query: dict = None, projection: dict = None):
        matched = [d for d in self.docs if self._matches(d, query or {})]
        return _FakeCursor(matched)

    async def find_one(self, query: dict):
        for d in self.docs:
            if self._matches(d, query or {}):
                return copy.deepcopy(d)
        return None

    async def count_documents(self, query: dict):
        return sum(1 for d in self.docs if self._matches(d, query or {}))

    async def insert_one(self, doc: dict):
        if self.raise_duplicate_on_insert:
            raise DuplicateKeyError("E11000 duplicate key error")
        stored = copy.deepcopy(doc)
        stored.setdefault("_id", f"oid-{len(self.docs) + 1}")
        self.docs.append(stored)

    async def update_one(self, query: dict, update: dict, upsert: bool = False):
        for d in self.docs:
            if self._matches(d, query or {}):
                if "$set" in update:
                    d.update(copy.deepcopy(update["$set"]))
                return

    async def delete_one(self, query: dict):
        self.docs = [d for d in self.docs if not self._matches(d, query or {})]

    async def delete_many(self, query: dict):
        self.docs = [d for d in self.docs if not self._matches(d, query or {})]


class _FakeDB:
    def __init__(self) -> None:
        self.jobs = _FakeCollection("job_id")
        self.workers = _FakeCollection("worker_id")
        self.job_events = _FakeCollection("job_id")
        self.users = _FakeCollection("user_id")


class _FakeDBWrapper:
    def __init__(self) -> None:
        self.db = _FakeDB()


class _FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def upload_bytes(self, data: bytes, object_name: str, content_type: str = "application/octet-stream") -> str:
        self.objects[object_name] = data
        return f"minio://daemon-jobs/{object_name}"

    def upload_file_path(self, file_path: str, object_name: str, content_type: str = "application/octet-stream") -> str:
        with open(file_path, "rb") as fh:
            self.objects[object_name] = fh.read()
        return f"minio://daemon-jobs/{object_name}"

    def list_results(self, job_id: str) -> list:
        prefix = f"{job_id}/results/"
        return [{"key": k, "filename": k.split("/")[-1], "size": len(v)} for k, v in self.objects.items() if k.startswith(prefix)]

    def download_file(self, object_key: str) -> bytes:
        return self.objects[object_key]


class _FakeRMQ:
    def __init__(self) -> None:
        self.published: list[dict] = []

    def publish_tasks(self, pool_id: str, tasks: list) -> None:
        for t in tasks:
            self.published.append({"pool_id": pool_id, "task": t})

    def publish_task(self, pool_id: str, task: dict) -> None:
        self.published.append({"pool_id": pool_id, "task": task})


@pytest.fixture
def phase8_env(monkeypatch):
    for k in (
        "DAEMON_ENV",
        "API_AUTH_TOKEN",
        "WORKER_AUTH_TOKEN",
        "JWT_SECRET_KEY",
        "JOB_TOKEN_SECRET",
        "FRONTEND_URL",
        "MAX_UPLOAD_SIZE_BYTES",
        "TRUST_PROXY_HEADERS",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
    ):
        monkeypatch.delenv(k, raising=False)

    monkeypatch.setenv("DAEMON_ENV", "development")
    monkeypatch.setenv("JWT_SECRET_KEY", "phase8-jwt-secret-key-at-least-32-characters")
    monkeypatch.setenv("JOB_TOKEN_SECRET", "phase8-job-hmac-secret-at-least-32-characters")
    monkeypatch.setenv("API_AUTH_TOKEN", "phase8-admin-api-token-123456")
    monkeypatch.setenv("FRONTEND_URL", "https://studio.daemon.example")
    reset_settings_cache()

    fake_db = _FakeDBWrapper()
    fake_storage = _FakeStorage()
    fake_rmq = _FakeRMQ()
    mem_redis = RedisManager()
    mem_redis.client = None

    monkeypatch.setattr("core.security.db", fake_db)
    monkeypatch.setattr(auth_routes, "db", fake_db)
    monkeypatch.setattr(auth_routes, "redis_manager", mem_redis)
    monkeypatch.setattr(routes_mod, "db", fake_db)
    monkeypatch.setattr(routes_mod, "storage", fake_storage)
    monkeypatch.setattr(routes_mod, "rabbitmq_client", fake_rmq)
    monkeypatch.setattr(routes_mod, "redis_manager", mem_redis)
    monkeypatch.setattr("core.rate_limit.redis_manager", mem_redis)
    monkeypatch.setattr(text_splitter_mod, "storage", fake_storage)

    app = FastAPI()
    app.include_router(routes_mod.router)
    app.include_router(auth_routes.router)
    yield TestClient(app), fake_db, fake_storage, fake_rmq, mem_redis
    reset_settings_cache()


def test_config_production_validation_and_upload_cap(monkeypatch):
    for k in (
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
        "MAX_UPLOAD_SIZE_BYTES",
    ):
        monkeypatch.delenv(k, raising=False)

    dev = get_settings(force_reload=True)
    assert dev.effective_max_upload_size_bytes == 2 * 1024 * 1024 * 1024
    assert dev.coordinator_idle_poll_seconds == 30
    assert dev.expose_worker_command_token is True

    monkeypatch.setenv("DAEMON_ENV", "production")
    monkeypatch.setenv("MONGO_URI", "mongodb+srv://user:pw@cluster.mongodb.net/daemon")
    monkeypatch.setenv("REDIS_URL", "rediss://default:pw@upstash.io:6379")
    monkeypatch.setenv("RABBITMQ_URL", "amqps://user:pw@cloudamqp.com/vhost")
    monkeypatch.setenv("MINIO_URL", "https://r2.cloudflarestorage.com")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "prod_access_key_123")
    monkeypatch.setenv("MINIO_SECRET_KEY", "prod_secret_key_123456")
    monkeypatch.setenv("API_AUTH_TOKEN", "api_prod_token_1234567890")
    monkeypatch.setenv("WORKER_AUTH_TOKEN", "worker_prod_token_1234567890")
    monkeypatch.setenv("CORS_ORIGINS", "https://daemon.vercel.app")
    monkeypatch.setenv("JWT_SECRET_KEY", "CHANGE_ME_RANDOM_JWT_SECRET_AT_LEAST_32_CHARS")
    monkeypatch.setenv("JOB_TOKEN_SECRET", "short")
    monkeypatch.setenv("FRONTEND_URL", "http://localhost:5555")

    prod_bad = get_settings(force_reload=True)
    assert prod_bad.effective_max_upload_size_bytes == 250 * 1024 * 1024
    with pytest.raises(RuntimeError) as exc_info:
        validate_production_settings(prod_bad)
    msg = str(exc_info.value)
    assert "JWT_SECRET_KEY" in msg
    assert "JOB_TOKEN_SECRET" in msg
    assert "FRONTEND_URL" in msg

    monkeypatch.setenv("JWT_SECRET_KEY", "prod_jwt_secret_key_at_least_32_characters_ok")
    monkeypatch.setenv("JOB_TOKEN_SECRET", "prod_job_hmac_secret_at_least_32_characters_ok")
    monkeypatch.setenv("FRONTEND_URL", "https://daemon.vercel.app")
    monkeypatch.setenv("MAX_UPLOAD_SIZE_BYTES", "524288000")
    prod_ok = get_settings(force_reload=True)
    assert prod_ok.effective_max_upload_size_bytes == 500 * 1024 * 1024
    assert validate_production_settings(prod_ok) == []


def test_job_endpoints_require_auth_enforce_ownership_and_mask_pii(phase8_env):
    client, fake_db, _, _ , _ = phase8_env

    user_a = {"user_id": "usr-alice", "email": "alice@example.com", "first_name": "Alice", "last_name": "A"}
    user_b = {"user_id": "usr-bob", "email": "bob@example.com", "first_name": "Bob", "last_name": "B"}
    fake_db.db.users.docs.extend([user_a, user_b])
    tok_a, _ = create_user_jwt(user_a)
    tok_b, _ = create_user_jwt(user_b)
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}
    hdr_admin = {"X-API-Token": "phase8-admin-api-token-123456"}

    # Upload protected job as Alice
    up = client.post(
        "/api/v1/jobs/upload_and_submit",
        headers=hdr_a,
        data={
            "job_name": "Alice Private Corpus",
            "job_type": "text_cleaning",
            "pool_id": "private_pool",
            "split_count": "1",
            "password": "secret-job-pw",
        },
        files={"file": ("corpus.jsonl", b'{"text":"alice private corpus document"}\n', "application/x-ndjson")},
    )
    assert up.status_code == 202
    job_id = up.json()["job_id"]
    job_token = up.json()["access_token"]

    # Unauthenticated calls rejected across all job endpoints
    for method, path in (
        ("GET", "/api/v1/jobs"),
        ("GET", f"/api/v1/jobs/{job_id}"),
        ("GET", f"/api/v1/jobs/{job_id}/preview"),
        ("GET", f"/api/v1/jobs/{job_id}/events"),
        ("GET", f"/api/v1/jobs/{job_id}/results"),
        ("GET", f"/api/v1/jobs/{job_id}/download"),
        ("GET", f"/api/v1/jobs/{job_id}/report.json"),
        ("PUT", f"/api/v1/jobs/{job_id}/halt"),
        ("DELETE", f"/api/v1/jobs/{job_id}"),
    ):
        assert client.request(method, path).status_code == 401

    assert client.post("/api/v1/jobs/submit", json={
        "job_name": "Anon",
        "job_type": "image",
        "pool_id": "public_pool",
        "raw_data_url": "minio://daemon-jobs/raw/x.zip",
    }).status_code == 401

    # Bob sees job in list without creator_email or sensitive URLs/rules
    list_b = client.get("/api/v1/jobs", headers=hdr_b).json()["jobs"][0]
    assert "creator_email" not in list_b
    assert "raw_data_url" not in list_b
    assert "rules" not in list_b
    assert list_b["requires_password"] is True

    # Alice & Admin still see creator_email
    list_a = client.get("/api/v1/jobs", headers=hdr_a).json()["jobs"][0]
    assert list_a["creator_email"] == "alice@example.com"
    list_admin = client.get("/api/v1/jobs", headers=hdr_admin).json()["jobs"][0]
    assert list_admin["creator_email"] == "alice@example.com"

    # Bob without job access token cannot read detail or events; succeeds with X-Job-Token
    assert client.get(f"/api/v1/jobs/{job_id}", headers=hdr_b).status_code == 401
    assert client.get(f"/api/v1/jobs/{job_id}/events", headers=hdr_b).status_code == 401
    detail_b = client.get(f"/api/v1/jobs/{job_id}", headers={**hdr_b, "X-Job-Token": job_token})
    assert detail_b.status_code == 200
    assert "creator_email" not in detail_b.json()
    assert client.get(f"/api/v1/jobs/{job_id}/events", headers={**hdr_b, "X-Job-Token": job_token}).status_code == 200

    # Non-existent job on /results and /download returns 404
    assert client.get("/api/v1/jobs/job-does-not-exist/results", headers=hdr_b).status_code == 404
    assert client.get("/api/v1/jobs/job-does-not-exist/download", headers=hdr_b).status_code == 404

    # Bob cannot halt/delete Alice's job OR an unowned legacy job
    fake_db.db.jobs.docs.append({"job_id": "job-legacy-unowned", "job_name": "Legacy", "job_type": "image", "status": "processing"})
    assert client.put(f"/api/v1/jobs/{job_id}/halt", headers=hdr_b).status_code == 403
    assert client.delete(f"/api/v1/jobs/{job_id}", headers=hdr_b).status_code == 403
    assert client.put("/api/v1/jobs/job-legacy-unowned/halt", headers=hdr_b).status_code == 403
    assert client.delete("/api/v1/jobs/job-legacy-unowned", headers=hdr_b).status_code == 403

    # Admin can halt/delete legacy unowned job; Alice can halt/delete her own
    assert client.put("/api/v1/jobs/job-legacy-unowned/halt", headers=hdr_admin).status_code == 200
    assert client.delete("/api/v1/jobs/job-legacy-unowned", headers=hdr_admin).status_code == 200
    assert client.put(f"/api/v1/jobs/{job_id}/halt", headers=hdr_a).status_code == 200
    assert client.delete(f"/api/v1/jobs/{job_id}", headers=hdr_a).status_code == 200


def test_job_submission_validation_guards(phase8_env):
    client, fake_db, _, _, _ = phase8_env
    user_a = {"user_id": "usr-alice", "email": "alice@example.com", "first_name": "Alice", "last_name": "A"}
    user_b = {"user_id": "usr-bob", "email": "bob@example.com", "first_name": "Bob", "last_name": "B"}
    fake_db.db.users.docs.extend([user_a, user_b])
    fake_db.db.jobs.docs.append({"job_id": "job-alice00001", "created_by": "usr-alice", "status": "completed"})

    tok_a, _ = create_user_jwt(user_a)
    tok_b, _ = create_user_jwt(user_b)
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}
    hdr_admin = {"X-API-Token": "phase8-admin-api-token-123456"}

    # Coordinator queue targeting blocked
    coord_q = get_settings().coordinator_queue
    bad_pool = client.post(
        "/api/v1/jobs/upload_and_submit",
        headers=hdr_a,
        data={"job_name": "Queue Inject", "job_type": "text_cleaning", "pool_id": coord_q, "split_count": "1"},
        files={"file": ("a.jsonl", b'{"text":"hello"}\n', "application/x-ndjson")},
    )
    assert bad_pool.status_code == 400

    # split_count bounds (1..200)
    for bad_split in ("0", "201"):
        resp = client.post(
            "/api/v1/jobs/upload_and_submit",
            headers=hdr_a,
            data={"job_name": "Bad Split", "job_type": "text_cleaning", "pool_id": "public_pool", "split_count": bad_split},
            files={"file": ("a.jsonl", b'{"text":"hello"}\n', "application/x-ndjson")},
        )
        assert resp.status_code == 400

    # submit_job raw_data_url tenant isolation
    assert client.post(
        "/api/v1/jobs/submit",
        headers=hdr_b,
        json={
            "job_name": "SSRF",
            "job_type": "image",
            "pool_id": "public_pool",
            "raw_data_url": "http://169.254.169.254/latest/meta-data",
            "split_count": 1,
        },
    ).status_code == 400

    assert client.post(
        "/api/v1/jobs/submit",
        headers=hdr_b,
        json={
            "job_name": "Cross Tenant",
            "job_type": "image",
            "pool_id": "public_pool",
            "raw_data_url": "minio://daemon-jobs/job-alice00001/secret.zip",
            "split_count": 1,
        },
    ).status_code == 403

    assert client.post(
        "/api/v1/jobs/submit",
        headers=hdr_a,
        json={
            "job_name": "Own Dataset",
            "job_type": "image",
            "pool_id": "public_pool",
            "raw_data_url": "minio://daemon-jobs/job-alice00001/imgs.zip",
            "split_count": 1,
        },
    ).status_code == 202

    assert client.post(
        "/api/v1/jobs/submit",
        headers=hdr_admin,
        json={
            "job_name": "Admin Dataset",
            "job_type": "image",
            "pool_id": "public_pool",
            "raw_data_url": "minio://daemon-jobs/raw/imgs.zip",
            "split_count": 1,
        },
    ).status_code == 202

    # Custom model_file size > 1 MB rejected with 413
    oversize_model = b"#" * (1024 * 1024 + 5)
    too_big_model = client.post(
        "/api/v1/jobs/upload_and_submit",
        headers=hdr_a,
        data={
            "job_name": "Oversize Model",
            "job_type": "model_training",
            "pool_id": "private_pool",
            "password": "pw",
            "split_count": "1",
            "rules_json": json.dumps({"training_mode": "custom"}),
        },
        files=[
            ("file", ("d.csv", b"f1,label\n1,a\n2,b\n", "text/csv")),
            ("model_file", ("model.py", oversize_model, "text/x-python")),
        ],
    )
    assert too_big_model.status_code == 413


def test_rate_limit_rightmost_xff_and_async_offload(phase8_env, monkeypatch):
    client, _, _, _, mem_redis = phase8_env

    req = MagicMock()
    req.headers = {"X-Forwarded-For": "198.51.100.77, 203.0.113.9, 10.0.0.5"}
    req.client = MagicMock(host="127.0.0.1")

    monkeypatch.setenv("TRUST_PROXY_HEADERS", "false")
    reset_settings_cache()
    assert _extract_client_ip(req) == "127.0.0.1"

    monkeypatch.setenv("TRUST_PROXY_HEADERS", "true")
    reset_settings_cache()
    assert _extract_client_ip(req) == "10.0.0.5"

    to_thread_calls = []
    orig_to_thread = asyncio.to_thread

    async def _spy_to_thread(fn, *args, **kwargs):
        to_thread_calls.append(getattr(fn, "__name__", str(fn)))
        return await orig_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr("core.rate_limit.asyncio.to_thread", _spy_to_thread)
    res = client.get("/api/v1/workers")
    assert res.status_code == 200
    assert "increment_rate_limit" in to_thread_calls


def test_otp_atomic_attempts_preserve_ttl_cooldown_and_dup_key(phase8_env, monkeypatch):
    client, fake_db, _, _, mem_redis = phase8_env
    captured_otps = []

    async def _fake_send(to_email: str, first_name: str, otp_code: str, purpose: str = "signup") -> str:
        captured_otps.append(otp_code)
        return "smtp"

    monkeypatch.setattr(auth_routes, "send_otp_email", _fake_send)

    signup_body = {
        "first_name": "Sec",
        "last_name": "Tester",
        "email": "sec@example.com",
        "password": "Password123!",
        "confirm_password": "Password123!",
        "default_role": "orchestrator",
    }
    res = client.post("/api/v1/auth/signup", json=signup_body)
    assert res.status_code == 202
    otp = captured_otps[-1]

    otp_key = "daemon:auth:otp:sec@example.com"
    initial_exp = mem_redis._memory_ephemeral[otp_key][1]
    stored_payload = mem_redis.get_json_ephemeral(otp_key)
    initial_payload_exp = stored_payload["expires_at"]

    # Wrong OTP guesses do not extend OTP expiry and lock out on 5th failure
    wrong = "000000" if otp != "000000" else "111111"
    for attempt in range(1, 5):
        r = client.post("/api/v1/auth/verify-otp", json={"email": "sec@example.com", "otp": wrong})
        assert r.status_code == 400
        assert f"{5 - attempt} attempts remaining" in r.json()["detail"]
        assert mem_redis._memory_ephemeral[otp_key][1] == initial_exp
        assert mem_redis.get_json_ephemeral(otp_key)["expires_at"] == initial_payload_exp

    lockout = client.post("/api/v1/auth/verify-otp", json={"email": "sec@example.com", "otp": wrong})
    assert lockout.status_code == 400
    assert "Too many incorrect codes" in lockout.json()["detail"]
    assert mem_redis.get_json_ephemeral(otp_key) is None

    # DuplicateKeyError during concurrent /verify-otp returns clean 409
    mem_redis.delete_ephemeral("daemon:auth:otp_cooldown:dup@example.com")
    dup_body = dict(signup_body, email="dup@example.com")
    assert client.post("/api/v1/auth/signup", json=dup_body).status_code == 202
    dup_otp = captured_otps[-1]
    fake_db.db.users.raise_duplicate_on_insert = True
    dup_verify = client.post("/api/v1/auth/verify-otp", json={"email": "dup@example.com", "otp": dup_otp})
    assert dup_verify.status_code == 409
    fake_db.db.users.raise_duplicate_on_insert = False

    # Failed send_otp_email rolls back cooldown so user is not locked out
    async def _failing_send(*args, **kwargs):
        raise RuntimeError("SMTP down")

    monkeypatch.setattr(auth_routes, "send_otp_email", _failing_send)
    with pytest.raises(RuntimeError):
        client.post("/api/v1/auth/signup", json=dict(signup_body, email="retry@example.com"))
    assert mem_redis.get_json_ephemeral("daemon:auth:otp_cooldown:retry@example.com") is None

    # Google login unconfigured error redirect uses clean {fe_base}/login?error=...
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "")
    reset_settings_cache()
    redir = client.get("/api/v1/auth/google/login", follow_redirects=False)
    assert redir.status_code in (302, 307)
    parsed = urlparse(redir.headers["location"])
    assert parsed.path == "/login"
    assert "Google OAuth is not configured" in parse_qs(parsed.query).get("error", [""])[0]


@pytest.mark.parametrize(
    "bad_snippet",
    [
        '"{0.__class__}".format(model)',
        '"{0}".format_map({"0": model})',
        'fn = "".format',
        "import torch.hub",
        "from torch import hub",
        "import torch\ntorch.hub.load('repo', 'model')",
        "import torch\ntorch.load('weights.pt')",
        "from torch import load",
        "import torch\ntorch.jit.load('m.pt')",
        "from torch.jit import load",
        "import torch.utils.cpp_extension",
        "from torch.utils import cpp_extension",
        "from PIL import Image\nImage.open('/etc/passwd')",
        "import PIL.Image\nPIL.Image.open('secret.png')",
    ],
)
def test_ast_sandbox_blocks_format_and_dangerous_torch_and_pil_paths(bad_snippet):
    source = f"""
{bad_snippet}
def build_model(config):
    return None
def train_shard(model, shard_path, config, device):
    return {{"sample_count": 1, "loss": 0.0}}
"""
    with pytest.raises(ASTSecurityError):
        validate_custom_model_ast(source)


def test_runtime_pil_image_open_blocks_escape_outside_shard_dir():
    from PIL import Image

    parent = tempfile.mkdtemp(prefix="daemon_p8_pil_")
    try:
        shard_dir = os.path.join(parent, "shard")
        os.makedirs(shard_dir, exist_ok=True)
        outside_img = os.path.join(parent, "outside.png")
        Image.new("RGB", (4, 4), color=(255, 0, 0)).save(outside_img)

        safe_globals = build_restricted_globals(shard_dir)
        pil_mod = safe_globals["__builtins__"]["__import__"]("PIL", {}, {}, ("Image",), 0)
        with pytest.raises(PermissionError):
            pil_mod.Image.open(outside_img)
    finally:
        import shutil
        shutil.rmtree(parent, ignore_errors=True)


def test_mongo_atlas_timeouts_ttl_conflict_and_mailer_ssl_465(monkeypatch):
    captured_client_kwargs = {}

    class _FakeMotorClient:
        def __init__(self, uri, **kwargs):
            captured_client_kwargs["uri"] = uri
            captured_client_kwargs.update(kwargs)

        def __getitem__(self, name):
            fake = MagicMock()
            fake.jobs.create_index = AsyncMock()
            fake.workers.create_index = AsyncMock()
            fake.users.create_index = AsyncMock()
            fake.job_events.create_index = AsyncMock(
                side_effect=[None, OperationFailure("IndexOptionsConflict", code=85)]
            )
            return fake

    monkeypatch.setattr(db_mod, "AsyncIOMotorClient", _FakeMotorClient)
    monkeypatch.setenv("DAEMON_ENV", "production")
    monkeypatch.setenv("MONGO_URI", "mongodb+srv://user:pw@cluster.mongodb.net/daemon")
    reset_settings_cache()

    orig_client, orig_db = db_mod.db.client, db_mod.db.db
    try:
        asyncio.run(db_mod.connect_to_mongo())
        assert captured_client_kwargs["serverSelectionTimeoutMS"] == 10000
        assert captured_client_kwargs["connectTimeoutMS"] == 10000
    finally:
        db_mod.db.client, db_mod.db.db = orig_client, orig_db
        reset_settings_cache()

    # Mailer port 465 uses SMTP_SSL; port 587 uses SMTP + STARTTLS
    ssl_calls = []
    starttls_calls = []

    class _FakeSMTPSSL:
        def __init__(self, host, port, timeout=12):
            ssl_calls.append((host, port, timeout))
            self.server = MagicMock()

        def __enter__(self):
            return self.server

        def __exit__(self, *args):
            return False

    class _FakeSMTP:
        def __init__(self, host, port, timeout=12):
            starttls_calls.append((host, port, timeout))
            self.server = MagicMock()

        def __enter__(self):
            return self.server

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(mailer_mod.smtplib, "SMTP_SSL", _FakeSMTPSSL)
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", _FakeSMTP)

    mailer_mod._send_smtp_sync("smtp.example.com", 465, "u", "p", "from@example.com", "to@example.com", "Ada", "123456", 10)
    assert ssl_calls == [("smtp.example.com", 465, 12)]
    assert starttls_calls == []

    mailer_mod._send_smtp_sync("smtp.example.com", 587, "u", "p", "from@example.com", "to@example.com", "Ada", "123456", 10)
    assert starttls_calls == [("smtp.example.com", 587, 12)]
