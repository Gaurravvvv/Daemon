import asyncio
import copy
import json
import os
import re
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))
sys.path.insert(0, os.path.join(BASE_DIR, "worker"))

import api.routes as routes_mod
import consumer as worker_consumer
import core.aggregator as agg_mod
import core.text_splitter as text_splitter_mod
from api.routes import router as api_router
from services.rabbitmq import RabbitMQClient
from services.redis_client import RedisManager


def _set_nested(doc: dict, dotted_key: str, value) -> None:
    parts = dotted_key.split(".")
    cur = doc
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = copy.deepcopy(value)


def _unset_nested(doc: dict, dotted_key: str) -> None:
    parts = dotted_key.split(".")
    cur = doc
    for part in parts[:-1]:
        cur = cur.get(part)
        if not isinstance(cur, dict):
            return
    cur.pop(parts[-1], None)


def _inc_nested(doc: dict, dotted_key: str, delta: float) -> None:
    parts = dotted_key.split(".")
    cur = doc
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = cur.get(parts[-1], 0) + delta


class _FakeCursor:
    def __init__(self, docs: list):
        self._docs = docs

    def sort(self, field: str, direction: int):
        self._docs.sort(key=lambda d: d.get(field, 0), reverse=(direction < 0))
        return self

    def __aiter__(self):
        self._iter = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


class _ChurnFakeCollection:
    def __init__(self, key_field: str = "job_id"):
        self.docs = []
        self.key_field = key_field
        self._lock = threading.Lock()

    @staticmethod
    def _matches(doc: dict, query: dict) -> bool:
        for key, cond in (query or {}).items():
            val = doc.get(key)
            if isinstance(cond, dict) and "$ne" in cond:
                target = cond["$ne"]
                if isinstance(val, list):
                    if target in val:
                        return False
                elif val == target:
                    return False
            elif val != cond:
                return False
        return True

    @staticmethod
    def _apply_update(doc: dict, update: dict) -> None:
        if "$set" in update:
            for k, v in update["$set"].items():
                if "." in k:
                    _set_nested(doc, k, v)
                else:
                    doc[k] = copy.deepcopy(v)
        if "$unset" in update:
            for k in update["$unset"]:
                if "." in k:
                    _unset_nested(doc, k)
                else:
                    doc.pop(k, None)
        if "$inc" in update:
            for k, delta in update["$inc"].items():
                if "." in k:
                    _inc_nested(doc, k, delta)
                else:
                    doc[k] = doc.get(k, 0) + delta
        if "$addToSet" in update:
            for k, val in update["$addToSet"].items():
                arr = doc.setdefault(k, [])
                if val not in arr:
                    arr.append(val)
        if "$push" in update:
            for k, val in update["$push"].items():
                arr = doc.setdefault(k, [])
                arr.append(copy.deepcopy(val))

    def find(self, query: dict = None, projection: dict = None):
        with self._lock:
            matched = [copy.deepcopy(d) for d in self.docs if self._matches(d, query or {})]
        return _FakeCursor(matched)

    async def find_one(self, query: dict):
        with self._lock:
            for doc in self.docs:
                if self._matches(doc, query):
                    return copy.deepcopy(doc)
        return None

    async def insert_one(self, doc: dict):
        with self._lock:
            stored = copy.deepcopy(doc)
            stored.setdefault("_id", f"oid-{len(self.docs) + 1}")
            self.docs.append(stored)

    async def update_one(self, query: dict, update: dict, upsert: bool = False):
        with self._lock:
            for doc in self.docs:
                if self._matches(doc, query):
                    self._apply_update(doc, update)
                    return
            if upsert:
                doc = dict(query)
                self._apply_update(doc, update)
                self.docs.append(doc)

    async def find_one_and_update(self, query: dict, update: dict, return_document: bool = False):
        with self._lock:
            for doc in self.docs:
                if not self._matches(doc, query):
                    continue
                before = copy.deepcopy(doc)
                self._apply_update(doc, update)
                return copy.deepcopy(doc) if return_document else before
        return None


class _ChurnFakeEvents:
    def __init__(self):
        self.events = []

    async def insert_one(self, doc: dict):
        self.events.append(copy.deepcopy(doc))


class _ChurnFakeDB:
    def __init__(self):
        self.jobs = _ChurnFakeCollection("job_id")
        self.workers = _ChurnFakeCollection("worker_id")
        self.job_events = _ChurnFakeEvents()


class _ChurnFakeDBWrapper:
    def __init__(self):
        self.db = _ChurnFakeDB()


class _FakePresigningStorage:
    def __init__(self):
        self.objects = {}
        self.presign_calls = 0

    def upload_bytes(self, data: bytes, object_name: str, content_type: str = "application/octet-stream") -> str:
        self.objects[object_name] = data
        return f"minio://daemon-jobs/{object_name}"

    def generate_presigned_get(self, object_key_or_url: str, expires_in: int = None) -> str:
        self.presign_calls += 1
        return f"https://minio.public.example/get?src={object_key_or_url}&sig={self.presign_calls}"

    def generate_presigned_put(self, object_key: str, expires_in: int = None) -> str:
        self.presign_calls += 1
        return f"https://minio.public.example/put/{object_key}?sig={self.presign_calls}"

    def list_results(self, job_id: str) -> list:
        return []


class _FakeRabbitMQ:
    def __init__(self):
        self.published = []

    def publish_task(self, pool_id: str, task_payload: dict):
        self.published.append({"pool_id": pool_id, "task": copy.deepcopy(task_payload)})


def test_worker_republishes_incremented_retry_and_drops_poisoned_task(monkeypatch):
    cons = worker_consumer.TaskConsumer(
        pool_id="public_pool",
        orchestrator_url="http://localhost:8000",
    )
    monkeypatch.delenv("WORKER_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("MAX_CHUNK_RETRIES", "2")
    monkeypatch.setattr(worker_consumer.time, "sleep", lambda _s: None)

    posted_complete = []

    def mock_get(url, timeout=5):
        resp = MagicMock()
        resp.ok = True
        resp.json.return_value = {"status": "processing"}
        return resp

    def mock_post(url, json=None, timeout=5):
        if url.endswith("/task_complete"):
            posted_complete.append(json)
        resp = MagicMock()
        resp.ok = True
        resp.json.return_value = {"progress": 0}
        return resp

    monkeypatch.setattr(worker_consumer.requests, "get", mock_get)
    monkeypatch.setattr(worker_consumer.requests, "post", mock_post)
    monkeypatch.setattr(
        worker_consumer.ImageProcessingStrategy,
        "execute",
        staticmethod(lambda _payload: (_ for _ in ()).throw(RuntimeError("boom"))),
    )

    base_payload = {
        "task_id": "task-poison-1",
        "job_id": "job-poison-1",
        "chunk_index": 0,
        "total_chunks": 1,
        "job_type": "image",
        "compute_mode": "any",
        "retry_count": 0,
    }

    # Attempt 0 -> republish retry_count=1 and basic_ack (NOT basic_nack)
    ch0 = MagicMock()
    cons.process_message(ch0, SimpleNamespace(delivery_tag=101), None, json.dumps(base_payload).encode("utf-8"))
    ch0.basic_publish.assert_called_once()
    republished_1 = json.loads(ch0.basic_publish.call_args.kwargs["body"])
    assert republished_1["retry_count"] == 1
    ch0.basic_ack.assert_called_once_with(delivery_tag=101)
    ch0.basic_nack.assert_not_called()
    assert posted_complete == []

    # Attempt 1 -> republish retry_count=2 and basic_ack
    ch1 = MagicMock()
    cons.process_message(ch1, SimpleNamespace(delivery_tag=102), None, json.dumps(republished_1).encode("utf-8"))
    ch1.basic_publish.assert_called_once()
    republished_2 = json.loads(ch1.basic_publish.call_args.kwargs["body"])
    assert republished_2["retry_count"] == 2
    ch1.basic_ack.assert_called_once_with(delivery_tag=102)
    ch1.basic_nack.assert_not_called()
    assert posted_complete == []

    # Attempt 2 (retry_count == MAX_CHUNK_RETRIES) -> ack without republish and report failed
    ch2 = MagicMock()
    cons.process_message(ch2, SimpleNamespace(delivery_tag=103), None, json.dumps(republished_2).encode("utf-8"))
    ch2.basic_publish.assert_not_called()
    ch2.basic_ack.assert_called_once_with(delivery_tag=103)
    ch2.basic_nack.assert_not_called()
    assert len(posted_complete) == 1
    assert posted_complete[0]["status"] == "failed"
    assert posted_complete[0]["chunk_index"] == 0


def test_worker_pumps_amqp_heartbeats_during_long_strategy(monkeypatch):
    cons = worker_consumer.TaskConsumer(
        pool_id="public_pool",
        orchestrator_url="http://localhost:8000",
    )
    mock_conn = MagicMock()
    cons.connection = mock_conn
    monkeypatch.setenv("WORKER_AUTH_TOKEN", "secret-worker-token-value")

    observed_headers = []

    def mock_get(url, headers=None, timeout=5):
        observed_headers.append(headers)
        resp = MagicMock()
        resp.ok = True
        resp.json.return_value = {"status": "processing"}
        return resp

    def mock_post(url, json=None, headers=None, timeout=5):
        observed_headers.append(headers)
        resp = MagicMock()
        resp.ok = True
        resp.json.return_value = {"progress": 100}
        return resp

    def slow_strategy(_payload):
        time.sleep(0.18)
        return {"status": "success", "device": "CPU"}

    monkeypatch.setattr(worker_consumer.requests, "get", mock_get)
    monkeypatch.setattr(worker_consumer.requests, "post", mock_post)
    monkeypatch.setattr(worker_consumer.ImageProcessingStrategy, "execute", staticmethod(slow_strategy))

    ch = MagicMock()
    payload = {
        "task_id": "task-slow-1",
        "job_id": "job-slow-1",
        "chunk_index": 0,
        "total_chunks": 1,
        "job_type": "image",
        "compute_mode": "any",
    }
    cons.process_message(ch, SimpleNamespace(delivery_tag=201), None, json.dumps(payload).encode("utf-8"))

    assert mock_conn.process_data_events.call_count >= 1
    mock_conn.process_data_events.assert_called_with(time_limit=0)
    ch.basic_ack.assert_called_once_with(delivery_tag=201)
    assert all(h == {"X-Worker-Token": "secret-worker-token-value"} for h in observed_headers)


def test_rabbitmq_client_lock_and_batch_publish(monkeypatch):
    fake_channel = MagicMock()
    fake_channel.is_closed = False
    fake_conn = MagicMock()
    fake_conn.is_closed = False
    fake_conn.channel.return_value = fake_channel

    captured_params = []

    def fake_blocking_conn(params):
        captured_params.append(params)
        return fake_conn

    monkeypatch.setattr("services.rabbitmq.pika.BlockingConnection", fake_blocking_conn)
    monkeypatch.setenv("RABBITMQ_HEARTBEAT", "45")

    client = RabbitMQClient()
    assert hasattr(client, "_lock")
    client.publish_tasks("pool-a", [{"id": 1}, {"id": 2}, {"id": 3}])

    assert len(captured_params) == 1
    assert captured_params[0].heartbeat == 45
    assert captured_params[0].socket_timeout == 5
    fake_channel.queue_declare.assert_called_once_with(queue="pool-a", durable=True)
    assert fake_channel.basic_publish.call_count == 3
    assert client.check_health() is True
    client.close()
    fake_conn.close.assert_called_once()


def test_uuid_job_ids_chunk_manifests_task_claim_dup_guard_and_orphan_recovery(monkeypatch):
    fake_db = _ChurnFakeDBWrapper()
    fake_storage = _FakePresigningStorage()
    fake_rmq = _FakeRabbitMQ()

    monkeypatch.setattr(routes_mod, "db", fake_db)
    monkeypatch.setattr(routes_mod, "storage", fake_storage)
    monkeypatch.setattr(routes_mod, "rabbitmq_client", fake_rmq)
    monkeypatch.setattr(text_splitter_mod, "storage", fake_storage)
    monkeypatch.setattr(agg_mod, "db", fake_db)
    monkeypatch.setattr(agg_mod, "storage", fake_storage)
    monkeypatch.setattr(agg_mod, "rabbitmq_client", fake_rmq)
    monkeypatch.setenv("MAX_CHUNK_RETRIES", "2")
    monkeypatch.setenv("API_AUTH_TOKEN", "churn-test-api-token-123456")

    app = FastAPI()
    app.include_router(api_router)
    client = TestClient(app, headers={"X-API-Token": "churn-test-api-token-123456"})

    # 1. submit_job uses job-{10-hex} and persists sanitized chunk_manifests
    sub_resp = client.post(
        "/api/v1/jobs/submit",
        json={
            "job_name": "UUID Submit",
            "job_type": "image",
            "pool_id": "public_pool",
            "raw_data_url": "minio://daemon-jobs/raw/input.zip",
            "split_count": 2,
        },
    )
    assert sub_resp.status_code == 202
    sub_job_id = sub_resp.json()["job_id"]
    assert re.match(r"^job-[0-9a-f]{10}$", sub_job_id)

    # 2. upload_and_submit uses job-{10-hex} and strips ephemeral presigned URLs in chunk_manifests
    jsonl_data = b'{"text": "First distributed corpus line for production churn test."}\n{"text": "Second distributed corpus line for production churn test."}\n'
    up_resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Upload Churn Job",
            "job_type": "text_cleaning",
            "pool_id": "public_pool",
            "split_count": "2",
        },
        files={"file": ("corpus.jsonl", jsonl_data, "application/x-ndjson")},
    )
    assert up_resp.status_code == 202
    up_job_id = up_resp.json()["job_id"]
    assert re.match(r"^job-[0-9a-f]{10}$", up_job_id)

    stored_job = asyncio.run(fake_db.db.jobs.find_one({"job_id": up_job_id}))
    assert "1:0" in stored_job["chunk_manifests"]
    assert "raw_data_get_url" not in stored_job["chunk_manifests"]["1:0"]
    assert "result_put_urls" not in stored_job["chunk_manifests"]["1:0"]

    # 3. task_claim records in_flight_chunks["1:0"]
    claim_resp = client.post(
        f"/api/v1/jobs/{up_job_id}/task_claim",
        json={"task_id": "t-0", "chunk_index": 0, "worker_id": "worker-dead", "round": 1},
    )
    assert claim_resp.status_code == 200
    assert claim_resp.json()["status"] == "claimed"
    stored_after_claim = asyncio.run(fake_db.db.jobs.find_one({"job_id": up_job_id}))
    assert stored_after_claim["in_flight_chunks"]["1:0"]["worker_id"] == "worker-dead"

    # 4. _requeue_orphaned_chunks recovers chunk 1:0 with fresh presigned URLs
    fake_rmq.published.clear()
    asyncio.run(agg_mod._requeue_orphaned_chunks({"worker-dead"}))
    assert len(fake_rmq.published) == 1
    rq_task = fake_rmq.published[0]["task"]
    assert rq_task["requeue_count"] == 1
    assert rq_task["retry_count"] == 1
    assert rq_task["raw_data_get_url"].startswith("https://minio.public.example/get?")
    assert "clean" in rq_task["result_put_urls"]
    assert any(
        ev["level"] == "WARNING" and "worker-dead" in ev["message"] and ev.get("created_at_dt") is not None
        for ev in fake_db.db.job_events.events
    )

    stored_after_rq = asyncio.run(fake_db.db.jobs.find_one({"job_id": up_job_id}))
    assert "1:0" not in stored_after_rq.get("in_flight_chunks", {})
    assert stored_after_rq["requeue_counts"]["1:0"] == 1

    # 5. Duplicate completion guard rejects second completion for chunk 1:0
    comp1 = client.post(
        f"/api/v1/jobs/{up_job_id}/task_complete",
        json={"total_chunks": 2, "chunk_index": 0, "status": "success", "worker_id": "worker-live", "round": 1},
    )
    assert comp1.status_code == 200
    assert comp1.json()["status"] == "success"

    comp_dup = client.post(
        f"/api/v1/jobs/{up_job_id}/task_complete",
        json={"total_chunks": 2, "chunk_index": 0, "status": "success", "worker_id": "worker-late", "round": 1},
    )
    assert comp_dup.status_code == 200
    assert comp_dup.json()["status"] == "ignored_duplicate"
    after_dup = asyncio.run(fake_db.db.jobs.find_one({"job_id": up_job_id}))
    assert after_dup["completed_chunks"] == 1

    # 6. Exhausting MAX_CHUNK_RETRIES marks chunk failed instead of republishing
    claim2 = client.post(
        f"/api/v1/jobs/{up_job_id}/task_claim",
        json={"task_id": "t-1", "chunk_index": 1, "worker_id": "worker-dead", "round": 1},
    )
    assert claim2.json()["status"] == "claimed"
    asyncio.run(fake_db.db.jobs.update_one({"job_id": up_job_id}, {"$set": {"requeue_counts.1:1": 2}}))
    fake_rmq.published.clear()
    asyncio.run(agg_mod._requeue_orphaned_chunks({"worker-dead"}))
    assert len(fake_rmq.published) == 0
    after_exhaust = asyncio.run(fake_db.db.jobs.find_one({"job_id": up_job_id}))
    assert after_exhaust["failed_chunks"] == 1
    assert any(ev["level"] == "ERROR" and "exceeded max retries" in ev["message"] for ev in fake_db.db.job_events.events)


def test_redis_acquire_leader_lock_nx_and_renewal():
    class _FakeRedisClient:
        def __init__(self):
            self.store = {}
            self.ttls = {}

        def set(self, key: str, value: str, nx: bool = False, ex: int = None) -> bool:
            if nx and key in self.store:
                return False
            self.store[key] = value
            self.ttls[key] = ex
            return True

        def get(self, key: str):
            return self.store.get(key)

        def expire(self, key: str, ttl: int):
            self.ttls[key] = ttl
            return True

    rm = RedisManager()
    rm.client = _FakeRedisClient()

    assert rm.acquire_leader_lock("monitor_jobs", "orch-1", ttl=12) is True
    assert rm.acquire_leader_lock("monitor_jobs", "orch-2", ttl=12) is False
    assert rm.acquire_leader_lock("monitor_jobs", "orch-1", ttl=15) is True
    assert rm.client.ttls["lock:monitor_jobs"] == 15
