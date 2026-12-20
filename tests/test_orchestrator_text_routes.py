import io
import json
import os
import sys
import zipfile

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))

import api.routes as routes_mod
import core.text_splitter as text_splitter_mod
from api.routes import _normalize_job_type, router as api_router
from core.config import reset_settings_cache
from core.security import create_user_jwt


class _FakeCursor:
    def __init__(self, docs: list):
        self._docs = docs

    def sort(self, field: str, direction: int):
        reverse = direction < 0
        self._docs.sort(key=lambda d: d.get(field, 0), reverse=reverse)
        return self

    def __aiter__(self):
        self._iter = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


def _apply_exclusion_projection(doc: dict, projection: dict) -> dict:
    """Apply simple Mongo-style exclusion projection for tests."""
    cloned = json.loads(json.dumps(doc))
    if not projection:
        return cloned
    for key, include in projection.items():
        if include != 0:
            continue
        if "." in key:
            parent, child = key.split(".", 1)
            if isinstance(cloned.get(parent), dict):
                cloned[parent].pop(child, None)
        else:
            cloned.pop(key, None)
    return cloned


class _FakeJobsCollection:
    def __init__(self):
        self.docs = []
        self.last_find_projection = None

    def find(self, query: dict = None, projection: dict = None):
        self.last_find_projection = projection
        docs = [_apply_exclusion_projection(d, projection) for d in self.docs]
        return _FakeCursor(docs)

    async def find_one(self, query: dict):
        job_id = query.get("job_id")
        for doc in self.docs:
            if doc.get("job_id") == job_id:
                return dict(doc)
        return None

    async def insert_one(self, doc: dict):
        stored = dict(doc)
        stored.setdefault("_id", f"oid-{len(self.docs) + 1}")
        self.docs.append(stored)

    async def update_one(self, query: dict, update: dict):
        job_id = query.get("job_id")
        for doc in self.docs:
            if doc.get("job_id") != job_id:
                continue
            if "$set" in update:
                doc.update(update["$set"])
            if "$inc" in update:
                for key, delta in update["$inc"].items():
                    if "." in key:
                        parent, child = key.split(".", 1)
                        nested = doc.setdefault(parent, {})
                        nested[child] = nested.get(child, 0) + delta
                    else:
                        doc[key] = doc.get(key, 0) + delta
            if "$addToSet" in update:
                for key, val in update["$addToSet"].items():
                    arr = doc.setdefault(key, [])
                    if val not in arr:
                        arr.append(val)
            if "$push" in update:
                for key, val in update["$push"].items():
                    arr = doc.setdefault(key, [])
                    arr.append(val)

    async def find_one_and_update(self, query: dict, update: dict, return_document: bool = False):
        await self.update_one(query, update)
        return await self.find_one(query)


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


class _FakeStorage:
    def __init__(self):
        self.objects = {}
        self.content_types = {}

    def upload_bytes(self, data: bytes, object_name: str, content_type: str = "application/octet-stream") -> str:
        self.objects[object_name] = data
        self.content_types[object_name] = content_type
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


@pytest.fixture
def route_client(monkeypatch):
    monkeypatch.setenv("DAEMON_ENV", "development")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-text-routes-jwt-secret-at-least-32-chars")
    reset_settings_cache()

    fake_db = _FakeDBWrapper()
    fake_storage = _FakeStorage()
    fake_rmq = _FakeRabbitMQ()

    monkeypatch.setattr(routes_mod, "db", fake_db)
    monkeypatch.setattr(routes_mod, "storage", fake_storage)
    monkeypatch.setattr(routes_mod, "rabbitmq_client", fake_rmq)
    monkeypatch.setattr(text_splitter_mod, "storage", fake_storage)

    token, _ = create_user_jwt({"user_id": "usr-text-route", "email": "text@example.com"})
    test_app = FastAPI()
    test_app.include_router(api_router)
    client = TestClient(test_app, headers={"Authorization": f"Bearer {token}"})
    try:
        yield client, fake_db, fake_storage, fake_rmq
    finally:
        reset_settings_cache()


def test_normalize_job_type_aliases():
    for alias in ("text", "text_cleaning", "jsonl", "ndjson", "unstructured", "corpus", "llm_prep"):
        assert _normalize_job_type(alias) == "text_cleaning"
    assert _normalize_job_type("csv") == "csv_cleaning"


def test_upload_and_submit_jsonl_and_rules_validation(route_client):
    client, fake_db, fake_storage, fake_rmq = route_client

    # Non-dict or malformed rules_json must return HTTP 400
    bad_resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Bad Rules",
            "job_type": "text_cleaning",
            "pool_id": "public_pool",
            "rules_json": '["not", "a", "dict"]',
        },
        files={"file": ("corpus.jsonl", b'{"text": "sample document"}\n', "application/x-ndjson")},
    )
    assert bad_resp.status_code == 400
    assert "JSON object" in bad_resp.json()["detail"]

    malformed_resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Malformed Rules",
            "job_type": "text_cleaning",
            "pool_id": "public_pool",
            "rules_json": "{broken_json",
        },
        files={"file": ("corpus.jsonl", b'{"text": "sample document"}\n', "application/x-ndjson")},
    )
    assert malformed_resp.status_code == 400

    # Valid .jsonl upload overrides non-text form job_type -> text_cleaning and persists rules
    jsonl_payload = "\n".join(
        json.dumps({"id": f"d-{i}", "body": f"Document {i} unstructured corpus payload."})
        for i in range(4)
    ).encode("utf-8")
    rules_dict = {"strip_html": True, "deduplicate": False, "text_field": "body", "min_words": 15}

    resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Text JSONL Job",
            "job_type": "image",
            "pool_id": "public_pool",
            "split_count": "2",
            "compute_mode": "cpu_only",
            "rules_json": json.dumps(rules_dict),
        },
        files={"file": ("../../nested/corpus.jsonl", jsonl_payload, "application/x-ndjson")},
    )
    assert resp.status_code == 202
    body = resp.json()
    job_id = body["job_id"]
    assert body["partitions"] == 2
    assert len(fake_rmq.published) == 2
    assert all(item["task"]["job_type"] == "text_cleaning" for item in fake_rmq.published)
    assert all(item["task"]["compute_mode"] == "cpu_only" for item in fake_rmq.published)

    stored_job = fake_db.db.jobs.docs[0]
    assert stored_job["job_type"] == "text_cleaning"
    assert stored_job["rules"] == rules_dict
    assert f"{job_id}/corpus.jsonl" in fake_storage.objects


def test_upload_and_submit_txt_and_zip_auto_detection(route_client):
    client, fake_db, _, fake_rmq = route_client

    txt_payload = b"First paragraph of raw corpus.\n\nSecond paragraph of raw corpus."
    txt_resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Plain Text Job",
            "job_type": "text_cleaning",
            "pool_id": "public_pool",
            "split_count": "2",
        },
        files={"file": ("notes.txt", txt_payload, "text/plain")},
    )
    assert txt_resp.status_code == 202
    assert fake_db.db.jobs.docs[0]["job_type"] == "text_cleaning"
    assert len(fake_rmq.published) == 2

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("part1.txt", "Archive document one.\n\nArchive document two.")
    zip_resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Zipped Corpus Job",
            "job_type": "corpus",
            "pool_id": "public_pool",
            "split_count": "2",
        },
        files={"file": ("bundle.zip", buf.getvalue(), "application/zip")},
    )
    assert zip_resp.status_code == 202
    assert fake_db.db.jobs.docs[1]["job_type"] == "text_cleaning"


def test_jobs_list_projection_preview_and_download_routes(route_client):
    client, fake_db, fake_storage, _ = route_client

    sample_preview = [
        {
            "doc_id": "doc-1",
            "status": "retained",
            "drop_reason": None,
            "dirty_snippet": "<p>Dirty</p>",
            "clean_snippet": "Dirty",
        }
    ]
    drop_reasons = {"below_min_words": 2, "duplicate": 1}

    fake_db.db.jobs.docs.append({
        "_id": "oid-1",
        "job_id": "job-9999",
        "job_name": "Preview Test Job",
        "job_type": "text_cleaning",
        "status": "completed",
        "preview_samples": sample_preview,
        "audit_summary": {
            "dataset_type": "Unstructured (Text/JSONL)",
            "documents_retained": 5,
            "drop_reasons": drop_reasons,
            "preview_samples": sample_preview,
        },
    })

    # GET /api/v1/jobs must exclude preview_samples, audit_summary.preview_samples, chunk_manifests, and chunk_details
    list_resp = client.get("/api/v1/jobs")
    assert list_resp.status_code == 200
    assert fake_db.db.jobs.last_find_projection == {
        "preview_samples": 0,
        "audit_summary.preview_samples": 0,
        "chunk_manifests": 0,
        "chunk_details": 0,
    }
    listed_job = list_resp.json()["jobs"][0]
    assert "preview_samples" not in listed_job
    assert "preview_samples" not in listed_job["audit_summary"]

    # GET /api/v1/jobs/{job_id}/preview returns bounded preview samples & drop reasons
    preview_resp = client.get("/api/v1/jobs/job-9999/preview")
    assert preview_resp.status_code == 200
    preview_body = preview_resp.json()
    assert preview_body["job_id"] == "job-9999"
    assert preview_body["job_type"] == "text_cleaning"
    assert preview_body["preview_samples"] == sample_preview
    assert preview_body["drop_reasons"] == drop_reasons

    assert client.get("/api/v1/jobs/missing-job/preview").status_code == 404

    # GET /api/v1/jobs/{job_id}/download streams canonical _master_results.zip
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("cleaned_corpus_job-9999.jsonl", '{"doc_id":"doc-1","text":"Clean"}\n')
    fake_storage.objects["job-9999/results/job-9999_master_results.zip"] = zip_buf.getvalue()

    dl_resp = client.get("/api/v1/jobs/job-9999/download")
    assert dl_resp.status_code == 200
    assert dl_resp.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(dl_resp.content), "r") as zf:
        assert "cleaned_corpus_job-9999.jsonl" in zf.namelist()


def test_task_complete_tracks_systems_and_wall_time(route_client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import core.aggregator as agg_mod

    client, fake_db, _, _ = route_client
    stitched_jobs = []

    async def _fake_stitch(jid: str):
        stitched_jobs.append(jid)

    monkeypatch.setattr(agg_mod.StateAggregator, "stitch_results", staticmethod(_fake_stitch))

    started_at = (datetime.now(timezone.utc) - timedelta(seconds=4)).isoformat()
    fake_db.db.jobs.docs.append({
        "_id": "oid-stats-1",
        "job_id": "job-stats-1",
        "job_name": "Multi-Node Evaluation Job",
        "job_type": "text_cleaning",
        "pool_id": "public_pool",
        "status": "processing",
        "total_chunks": 3,
        "completed_chunks": 0,
        "failed_chunks": 0,
        "workers_participated": [],
        "worker_chunks": {},
        "worker_times": {},
        "chunk_details": [],
        "created_at": started_at,
    })

    resp = None
    for idx, (wid, dur_s) in enumerate((("node-alpha.local", 1.2), ("node-beta", 1.5), ("node-alpha.local", 0.8))):
        resp = client.post(
            "/api/v1/jobs/job-stats-1/task_complete",
            json={
                "total_chunks": 3,
                "chunk_index": idx,
                "status": "success",
                "worker_id": wid,
                "execution_time_s": dur_s,
                "device": "CPU",
            },
        )
        assert resp.status_code == 200

    assert resp is not None
    final_body = resp.json()
    assert final_body["progress"] == 100
    assert final_body["total_systems_used"] == 2
    assert stitched_jobs == ["job-stats-1"]

    job_resp = client.get("/api/v1/jobs/job-stats-1")
    assert job_resp.status_code == 200
    stored = job_resp.json()
    assert stored["completed_chunks"] == 3
    assert stored["total_systems_used"] == 2
    assert set(stored["workers_participated"]) == {"node-alpha.local", "node-beta"}
    assert stored["worker_chunks"] == {"node-alpha_local": 2, "node-beta": 1}
    assert stored["worker_times"] == {"node-alpha_local": 2.0, "node-beta": 1.5}
    assert stored["completed_at"] is not None
    assert stored["wall_time_seconds"] >= 3.0

    report_resp = client.get("/api/v1/jobs/job-stats-1/report.json")
    assert report_resp.status_code == 200
    assert report_resp.headers["content-type"].startswith("application/json")
    assert "job-stats-1_execution_report.json" in report_resp.headers["content-disposition"]
    report = report_resp.json()
    assert report["total_workers"] == 2
    assert report["total_compute_time_seconds"] == 3.5
    assert report["total_wall_time_seconds"] >= 3.0
    assert len(report["chunk_details"]) == 3
    workers_map = {w["worker_id"]: w for w in report["workers"]}
    assert workers_map["node-alpha.local"]["chunks_completed"] == 2
    assert workers_map["node-alpha.local"]["total_time_seconds"] == 2.0
    assert workers_map["node-alpha.local"]["avg_chunk_time_seconds"] == 1.0
    assert workers_map["node-beta"]["chunks_completed"] == 1
    assert workers_map["node-beta"]["total_time_seconds"] == 1.5
    assert client.get("/api/v1/jobs/missing-job/report.json").status_code == 404


def test_network_info_endpoint(route_client, monkeypatch):
    client, _, _, _ = route_client
    resp = client.get("/api/v1/network-info")
    assert resp.status_code == 200
    body = resp.json()
    assert "master_ip" in body and body["master_ip"]

    monkeypatch.setenv("MASTER_PUBLIC_IP", "100.99.88.77")
    override_resp = client.get("/api/v1/network-info")
    assert override_resp.status_code == 200
    assert override_resp.json()["master_ip"] == "100.99.88.77"
