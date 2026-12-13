import asyncio
import copy
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))

import api.routes as routes_mod  # noqa: E402
import core.aggregator as agg_mod  # noqa: E402
import core.csv_splitter as csv_splitter_mod  # noqa: E402
import core.text_splitter as text_splitter_mod  # noqa: E402
from api.routes import router as api_router  # noqa: E402
from core.aggregator import StateAggregator  # noqa: E402
from core.config import reset_settings_cache  # noqa: E402
from services.database import db  # noqa: E402


class _FakeJobsCollection:
    def __init__(self):
        self.docs = []

    async def find_one(self, query: dict):
        jid = query.get("job_id")
        for d in self.docs:
            if d.get("job_id") == jid:
                return copy.deepcopy(d)
        return None

    async def insert_one(self, doc: dict):
        stored = copy.deepcopy(doc)
        stored.setdefault("_id", f"oid-{len(self.docs) + 1}")
        self.docs.append(stored)

    async def update_one(self, query: dict, update: dict):
        jid = query.get("job_id")
        for d in self.docs:
            if d.get("job_id") == jid:
                if "$set" in update:
                    d.update(copy.deepcopy(update["$set"]))
                return

    async def find_one_and_update(self, query: dict, update: dict, return_document: bool = False):
        jid = query.get("job_id")
        for d in self.docs:
            if d.get("job_id") != jid:
                continue
            if "stitched" in query and isinstance(query["stitched"], dict) and "$ne" in query["stitched"]:
                if d.get("stitched") == query["stitched"]["$ne"]:
                    return None
            if "$set" in update:
                d.update(copy.deepcopy(update["$set"]))
            return copy.deepcopy(d)
        return None


class _FakeEventsCollection:
    def __init__(self):
        self.events = []

    async def insert_one(self, doc: dict):
        self.events.append(dict(doc))


class _FakeDB:
    def __init__(self):
        self.jobs = _FakeJobsCollection()
        self.job_events = _FakeEventsCollection()


class _FakeDBWrapper:
    def __init__(self):
        self.db = _FakeDB()


class _FakeStreamingBody:
    def __init__(self, data: bytes):
        self._data = data
        self.closed = False

    def iter_chunks(self, chunk_size: int = 1024 * 1024):
        for i in range(0, len(self._data), chunk_size):
            yield self._data[i : i + chunk_size]

    def close(self):
        self.closed = True


class _StreamingFakeStorage:
    def __init__(self):
        self.objects = {}
        self.upload_file_path_calls = []
        self.opened_streams = []

    def upload_file_path(self, file_path: str, object_name: str, content_type: str = "application/octet-stream") -> str:
        self.upload_file_path_calls.append((file_path, object_name, content_type))
        with open(file_path, "rb") as fh:
            self.objects[object_name] = fh.read()
        return f"minio://daemon-jobs/{object_name}"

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

    def open_download_stream(self, object_key: str):
        if object_key not in self.objects:
            raise KeyError(object_key)
        body = _FakeStreamingBody(self.objects[object_key])
        self.opened_streams.append(body)
        return body, len(self.objects[object_key])


class _FakeRabbitMQ:
    def __init__(self):
        self.published = []

    def publish_task(self, pool_id: str, task_payload: dict):
        self.published.append({"pool_id": pool_id, "task": task_payload})


@pytest.fixture
def streaming_env(monkeypatch):
    fake_db = _FakeDBWrapper()
    fake_storage = _StreamingFakeStorage()
    fake_rmq = _FakeRabbitMQ()

    orig_routes_db = routes_mod.db
    orig_agg_db = agg_mod.db
    orig_db_attr = db.db
    orig_routes_storage = routes_mod.storage
    orig_agg_storage = agg_mod.storage
    orig_csv_storage = csv_splitter_mod.storage
    orig_text_storage = text_splitter_mod.storage
    orig_rmq = routes_mod.rabbitmq_client

    routes_mod.db = fake_db
    agg_mod.db = fake_db
    db.db = fake_db.db
    routes_mod.storage = fake_storage
    agg_mod.storage = fake_storage
    csv_splitter_mod.storage = fake_storage
    text_splitter_mod.storage = fake_storage
    routes_mod.rabbitmq_client = fake_rmq

    app = FastAPI()
    app.include_router(api_router)
    client = TestClient(app)

    try:
        yield client, fake_db, fake_storage, fake_rmq
    finally:
        routes_mod.db = orig_routes_db
        agg_mod.db = orig_agg_db
        db.db = orig_db_attr
        routes_mod.storage = orig_routes_storage
        agg_mod.storage = orig_agg_storage
        csv_splitter_mod.storage = orig_csv_storage
        text_splitter_mod.storage = orig_text_storage
        routes_mod.rabbitmq_client = orig_rmq
        reset_settings_cache()


def test_upload_and_submit_streams_to_disk_cleans_temp_and_enforces_413(streaming_env, monkeypatch):
    client, _, fake_storage, fake_rmq = streaming_env

    csv_bytes = b"id,email\n1,alice@example.com\n2,bob@example.com\n"
    before_dirs = {
        name for name in os.listdir(tempfile.gettempdir()) if name.startswith("daemon_upload_")
    }

    resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={"job_name": "Streaming CSV", "job_type": "csv", "pool_id": "public_pool", "split_count": "2"},
        files={"file": ("input.csv", csv_bytes, "text/csv")},
    )
    assert resp.status_code == 202
    assert len(fake_storage.upload_file_path_calls) >= 3  # raw input + 2 CSV chunks
    assert len(fake_rmq.published) == 2

    after_dirs = {
        name for name in os.listdir(tempfile.gettempdir()) if name.startswith("daemon_upload_")
    }
    assert after_dirs == before_dirs

    # Enforce MAX_UPLOAD_SIZE_BYTES -> HTTP 413
    monkeypatch.setenv("MAX_UPLOAD_SIZE_BYTES", "16")
    reset_settings_cache()

    oversize_resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={"job_name": "Too Big", "job_type": "csv", "pool_id": "public_pool", "split_count": "1"},
        files={"file": ("huge.csv", b"a,b\n" + b"1,2\n" * 20, "text/csv")},
    )
    assert oversize_resp.status_code == 413
    assert {
        name for name in os.listdir(tempfile.gettempdir()) if name.startswith("daemon_upload_")
    } == before_dirs


def test_aggregator_disk_stitch_and_streaming_download(streaming_env):
    client, fake_db, fake_storage, _ = streaming_env

    # 1. CSV Stitch
    csv_job_id = "job-stream-csv"
    asyncio.run(fake_db.db.jobs.insert_one({
        "job_id": csv_job_id,
        "job_name": "Stream CSV Stitch",
        "job_type": "csv_cleaning",
        "status": "completed",
        "total_chunks": 2,
        "completed_chunks": 2,
        "workers_participated": ["w1"],
        "worker_chunks": {"w1": 2},
        "stitched": False,
    }))
    fake_storage.upload_bytes(b"id,val\n1,a\n2,b\n", f"{csv_job_id}/results/cleaned_chunk_0.csv")
    fake_storage.upload_bytes(b"id,val\n2,b\n3,c\n", f"{csv_job_id}/results/cleaned_chunk_1.csv")
    fake_storage.upload_bytes(json.dumps({"input_rows": 2, "duration_seconds": 0.5}).encode("utf-8"), f"{csv_job_id}/results/audit_chunk_0.json")

    before_stitch = {name for name in os.listdir(tempfile.gettempdir()) if name.startswith("daemon_stitch_")}
    asyncio.run(StateAggregator.stitch_results(csv_job_id))
    after_stitch = {name for name in os.listdir(tempfile.gettempdir()) if name.startswith("daemon_stitch_")}
    assert after_stitch == before_stitch

    master_key = f"{csv_job_id}/results/{csv_job_id}_master_results.zip"
    assert any(obj == master_key for _, obj, _ in fake_storage.upload_file_path_calls)
    assert master_key in fake_storage.objects

    dl_resp = client.get(f"/api/v1/jobs/{csv_job_id}/download")
    assert dl_resp.status_code == 200
    assert dl_resp.headers["content-length"] == str(len(fake_storage.objects[master_key]))
    assert fake_storage.opened_streams[-1].closed is True
    with zipfile.ZipFile(io.BytesIO(dl_resp.content), "r") as zf:
        master_csv = zf.read(f"cleaned_master_{csv_job_id}.csv").decode("utf-8").splitlines()
        assert master_csv == ["id,val", "1,a", "2,b", "3,c"]

    # 2. Text Stitch
    text_job_id = "job-stream-text"
    asyncio.run(fake_db.db.jobs.insert_one({
        "job_id": text_job_id,
        "job_name": "Stream Text Stitch",
        "job_type": "text_cleaning",
        "status": "completed",
        "total_chunks": 1,
        "completed_chunks": 1,
        "workers_participated": ["w1"],
        "worker_chunks": {"w1": 1},
        "stitched": False,
        "rules": {"deduplicate": True},
    }))
    fake_storage.upload_bytes(
        (json.dumps({"doc_id": "d1", "text": "hello world"}) + "\n").encode("utf-8"),
        f"{text_job_id}/results/cleaned_chunk_0.jsonl",
    )
    fake_storage.upload_bytes(
        json.dumps({"chunk_index": 0, "input_documents": 1, "duration_seconds": 0.2}).encode("utf-8"),
        f"{text_job_id}/results/audit_chunk_0.json",
    )
    asyncio.run(StateAggregator.stitch_results(text_job_id))
    text_master_key = f"{text_job_id}/results/{text_job_id}_master_results.zip"
    assert text_master_key in fake_storage.objects
    with zipfile.ZipFile(io.BytesIO(fake_storage.objects[text_master_key]), "r") as zf:
        assert f"cleaned_corpus_{text_job_id}.jsonl" in zf.namelist()

    # 3. Fallback dynamic ZIP via SpooledTemporaryFile when master ZIP does not exist
    dyn_job_id = "job-stream-dyn"
    fake_storage.upload_bytes(b"chunk zero bytes", f"{dyn_job_id}/results/part_0.txt")
    fake_storage.upload_bytes(b"chunk one bytes", f"{dyn_job_id}/results/part_1.txt")
    dyn_resp = client.get(f"/api/v1/jobs/{dyn_job_id}/download")
    assert dyn_resp.status_code == 200
    assert "results.zip" in dyn_resp.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(dyn_resp.content), "r") as zf:
        assert zf.read("part_0.txt") == b"chunk zero bytes"
        assert zf.read("part_1.txt") == b"chunk one bytes"
