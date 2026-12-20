import asyncio
import copy
import io
import json
import os
import sys
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))
sys.path.insert(0, os.path.join(BASE_DIR, "worker"))

import api.routes as routes_mod  # noqa: E402
import core.aggregator as agg_mod  # noqa: E402
import core.csv_splitter as csv_splitter_mod  # noqa: E402
import core.splitter as splitter_mod  # noqa: E402
import core.text_splitter as text_splitter_mod  # noqa: E402
from api.routes import _normalize_job_type, router as api_router  # noqa: E402
from core.aggregator import StateAggregator  # noqa: E402
from core.config import reset_settings_cache  # noqa: E402
import consumer as worker_consumer_mod  # noqa: E402
from consumer import TaskConsumer, UnsupportedStrategyError  # noqa: E402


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

    async def find_one_and_update(self, query: dict, update: dict, return_document: bool = False):
        key_val = query.get(self.key_field)
        for doc in self.docs:
            if doc.get(self.key_field) != key_val:
                continue
            if "stitched" in query and isinstance(query["stitched"], dict) and "$ne" in query["stitched"]:
                if doc.get("stitched") == query["stitched"]["$ne"]:
                    return None
            before = copy.deepcopy(doc)
            if "$set" in update:
                doc.update(copy.deepcopy(update["$set"]))
            return copy.deepcopy(doc) if return_document else before
        return None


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

    def publish_tasks(self, pool_id: str, task_payloads: list):
        for payload in task_payloads:
            self.publish_task(pool_id, payload)


@pytest.fixture
def phase5_env(monkeypatch):
    for key in ("DAEMON_ENV", "API_AUTH_TOKEN", "WORKER_AUTH_TOKEN", "JOB_TOKEN_SECRET"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("API_AUTH_TOKEN", "phase5-test-api-token-123456")
    reset_settings_cache()

    fake_db = _FakeDBWrapper()
    fake_storage = _FakeStorage()
    fake_rmq = _FakeRabbitMQ()

    monkeypatch.setattr(routes_mod, "db", fake_db)
    monkeypatch.setattr(routes_mod, "storage", fake_storage)
    monkeypatch.setattr(routes_mod, "rabbitmq_client", fake_rmq)
    monkeypatch.setattr(splitter_mod, "storage", fake_storage)
    monkeypatch.setattr(csv_splitter_mod, "storage", fake_storage)
    monkeypatch.setattr(text_splitter_mod, "storage", fake_storage)
    monkeypatch.setattr(agg_mod, "db", fake_db)
    monkeypatch.setattr(agg_mod, "storage", fake_storage)
    monkeypatch.setattr(agg_mod, "rabbitmq_client", fake_rmq)

    app = FastAPI()
    app.include_router(api_router)
    yield TestClient(app, headers={"X-API-Token": "phase5-test-api-token-123456"}), fake_db, fake_storage, fake_rmq
    reset_settings_cache()


@pytest.mark.parametrize(
    "bad_type",
    ["math", "matrix", "matrix_multiplication", "crypto", "cryptography", "pow", "unknown_job"],
)
def test_legacy_and_unknown_job_types_rejected_with_http_400(phase5_env, bad_type):
    client, fake_db, _, fake_rmq = phase5_env

    submit_resp = client.post(
        "/api/v1/jobs/submit",
        json={
            "job_name": f"Bad {bad_type}",
            "job_type": bad_type,
            "pool_id": "public_pool",
            "raw_data_url": "minio://daemon-jobs/raw/input.zip",
            "split_count": 2,
        },
    )
    assert submit_resp.status_code == 400
    assert "Unsupported job_type" in submit_resp.json()["detail"]

    upload_resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": f"Bad Upload {bad_type}",
            "job_type": bad_type,
            "pool_id": "public_pool",
            "split_count": "2",
        },
        files={"file": ("input.zip", b"PK\x05\x06" + b"\x00" * 18, "application/zip")},
    )
    assert upload_resp.status_code == 400
    assert "Unsupported job_type" in upload_resp.json()["detail"]
    assert fake_db.db.jobs.docs == []
    assert fake_rmq.published == []


def test_supported_job_types_and_image_upload_accepted(phase5_env):
    client, _, _, fake_rmq = phase5_env

    assert _normalize_job_type("csv_cleaning") == "csv_cleaning"
    assert _normalize_job_type("structured") == "csv_cleaning"
    assert _normalize_job_type("text_cleaning") == "text_cleaning"
    assert _normalize_job_type("model_training") == "model_training"
    assert _normalize_job_type("image") == "image"

    with pytest.raises(HTTPException) as exc_info:
        _normalize_job_type("math")
    assert exc_info.value.status_code == 400

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("sample.png", b"\x89PNG\r\n\x1a\n")

    resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Image Retention Job",
            "job_type": "image",
            "pool_id": "public_pool",
            "split_count": "1",
        },
        files={"file": ("images.zip", zip_buf.getvalue(), "application/zip")},
    )
    assert resp.status_code == 202
    assert len(fake_rmq.published) == 1
    assert fake_rmq.published[0]["task"]["job_type"] == "image"


def test_aggregator_structured_alias_and_image_bundle_stitching(phase5_env):
    _, fake_db, fake_storage, _ = phase5_env

    # 1. "structured" stitches identically to CSV cleaning
    csv_job_id = "job-struct01"
    fake_db.db.jobs.docs.append({
        "job_id": csv_job_id,
        "job_name": "Structured Alias Job",
        "job_type": "structured",
        "total_chunks": 1,
        "completed_chunks": 1,
        "workers_participated": ["NODE-CSV1"],
        "worker_chunks": {"NODE-CSV1": 1},
        "worker_times": {"NODE-CSV1": 0.4},
    })
    fake_storage.objects[f"{csv_job_id}/results/cleaned_chunk_0.csv"] = b"id,name\n1,Alice\n2,Bob\n"
    fake_storage.objects[f"{csv_job_id}/results/audit_chunk_0.json"] = json.dumps({
        "input_rows": 2,
        "duplicates_removed": 0,
        "null_cells_cleaned": 0,
        "pii_masked": 0,
        "corrupt_rows_dropped": 0,
        "duration_seconds": 0.4,
        "column_names": ["id", "name"],
    }).encode("utf-8")

    asyncio.run(StateAggregator.stitch_results(csv_job_id))
    csv_zip_bytes = fake_storage.objects[f"{csv_job_id}/results/{csv_job_id}_master_results.zip"]
    with zipfile.ZipFile(io.BytesIO(csv_zip_bytes), "r") as zf:
        names = set(zf.namelist())
        assert f"cleaned_master_{csv_job_id}.csv" in names
        assert "cleaning_audit_summary.json" in names
        assert not any(n.startswith("raw/") for n in names)

    # 2. "image" retains edges/ and enhanced/ bundle organization
    img_job_id = "job-image01"
    fake_db.db.jobs.docs.append({
        "job_id": img_job_id,
        "job_name": "Image Stitch Job",
        "job_type": "image",
        "total_chunks": 1,
        "completed_chunks": 1,
        "workers_participated": ["NODE-IMG1"],
        "worker_chunks": {"NODE-IMG1": 1},
    })
    fake_storage.objects[f"{img_job_id}/results/edges_0.png"] = b"edge-bytes"
    fake_storage.objects[f"{img_job_id}/results/enhanced_0.png"] = b"enhanced-bytes"

    asyncio.run(StateAggregator.stitch_results(img_job_id))
    img_zip_bytes = fake_storage.objects[f"{img_job_id}/results/{img_job_id}_master_results.zip"]
    with zipfile.ZipFile(io.BytesIO(img_zip_bytes), "r") as zf:
        names = set(zf.namelist())
        assert "edges/edges_0.png" in names
        assert "enhanced/enhanced_0.png" in names


@pytest.mark.parametrize("bad_strategy", ["math", "crypto", "unknown"])
def test_task_consumer_unsupported_strategy_fast_fails_without_requeue(monkeypatch, bad_strategy):
    consumer = TaskConsumer("public_pool", "http://orchestrator.test")
    assert issubclass(UnsupportedStrategyError, ValueError)

    posted_calls = []

    def _mock_get(url, **kwargs):
        return SimpleNamespace(ok=True, json=lambda: {"status": "processing"})

    def _mock_post(url, **kwargs):
        posted_calls.append({"url": url, "json": kwargs.get("json")})
        return SimpleNamespace(ok=True, status_code=200, json=lambda: {})

    monkeypatch.setattr(worker_consumer_mod.requests, "get", _mock_get)
    monkeypatch.setattr(worker_consumer_mod.requests, "post", _mock_post)

    ch = MagicMock()
    method = SimpleNamespace(delivery_tag=42)
    payload = {
        "task_id": "t-bad-1",
        "job_id": "job-bad-1",
        "chunk_index": 0,
        "total_chunks": 1,
        "job_type": bad_strategy,
        "compute_mode": "any",
        "retry_count": 0,
        "round": 1,
    }

    consumer.process_message(ch, method, None, json.dumps(payload).encode("utf-8"))

    ch.basic_ack.assert_called_once_with(delivery_tag=42)
    ch.basic_nack.assert_not_called()
    ch.basic_publish.assert_not_called()

    complete_calls = [c for c in posted_calls if c["url"].endswith("/api/v1/jobs/job-bad-1/task_complete")]
    assert len(complete_calls) == 1
    assert complete_calls[0]["json"]["status"] == "failed"
    assert "Unsupported job strategy" in complete_calls[0]["json"]["error_message"]


def test_creation_time_access_token_returned_only_with_password(phase5_env):
    client, _, fake_storage, _ = phase5_env

    # 1. upload_and_submit with password returns access_token + expires_in and unlocks endpoints
    up_pw = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Protected Upload",
            "job_type": "text_cleaning",
            "pool_id": "public_pool",
            "split_count": "1",
            "password": "secret123",
        },
        files={"file": ("corpus.jsonl", b'{"text":"sample corpus doc for token test"}\n', "application/x-ndjson")},
    )
    assert up_pw.status_code == 202
    up_body = up_pw.json()
    up_job_id = up_body["job_id"]
    assert up_body.get("access_token")
    assert isinstance(up_body.get("expires_in"), int) and up_body["expires_in"] > 0

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("cleaned.jsonl", '{"text":"clean"}\n')
    fake_storage.objects[f"{up_job_id}/results/{up_job_id}_master_results.zip"] = zip_buf.getvalue()

    token = up_body["access_token"]
    assert client.get(f"/api/v1/jobs/{up_job_id}/preview?access_token={token}").status_code == 200
    assert client.get(f"/api/v1/jobs/{up_job_id}/report.json", headers={"X-Job-Token": token}).status_code == 200
    assert client.get(f"/api/v1/jobs/{up_job_id}/download?access_token={token}").status_code == 200

    # 2. submit_job with password returns access_token + expires_in and unlocks endpoints
    sub_pw = client.post(
        "/api/v1/jobs/submit",
        json={
            "job_name": "Protected Submit",
            "job_type": "image",
            "pool_id": "public_pool",
            "raw_data_url": "minio://daemon-jobs/raw/imgs.zip",
            "split_count": 1,
            "password": "secret123",
        },
    )
    assert sub_pw.status_code == 202
    sub_body = sub_pw.json()
    sub_job_id = sub_body["job_id"]
    assert sub_body.get("access_token")
    assert isinstance(sub_body.get("expires_in"), int) and sub_body["expires_in"] > 0
    fake_storage.objects[f"{sub_job_id}/results/{sub_job_id}_master_results.zip"] = zip_buf.getvalue()

    sub_token = sub_body["access_token"]
    assert client.get(f"/api/v1/jobs/{sub_job_id}/preview", headers={"X-Job-Token": sub_token}).status_code == 200
    assert client.get(f"/api/v1/jobs/{sub_job_id}/report.json?access_token={sub_token}").status_code == 200
    assert client.get(f"/api/v1/jobs/{sub_job_id}/download", headers={"X-Job-Token": sub_token}).status_code == 200

    # 3. Creating jobs without password omits access_token
    up_open = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Open Upload",
            "job_type": "text_cleaning",
            "pool_id": "public_pool",
            "split_count": "1",
        },
        files={"file": ("open.jsonl", b'{"text":"open corpus doc"}\n', "application/x-ndjson")},
    )
    assert up_open.status_code == 202
    assert "access_token" not in up_open.json()
    assert "expires_in" not in up_open.json()

    sub_open = client.post(
        "/api/v1/jobs/submit",
        json={
            "job_name": "Open Submit",
            "job_type": "image",
            "pool_id": "public_pool",
            "raw_data_url": "minio://daemon-jobs/raw/imgs.zip",
            "split_count": 1,
        },
    )
    assert sub_open.status_code == 202
    assert sub_open.json().get("access_token") is None
    assert sub_open.json().get("expires_in") is None
