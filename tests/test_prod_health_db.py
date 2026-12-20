import asyncio
import copy
from datetime import datetime, timezone
import os
import sys
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))

import api.routes as routes_mod
import core.aggregator as agg_mod
import main as main_mod
from core.config import reset_settings_cache
from services import database as db_mod


def test_ensure_indexes_creates_unique_compound_and_bson_ttl(monkeypatch):
    monkeypatch.setenv("EVENT_TTL_SECONDS", "86400")
    reset_settings_cache()

    fake_jobs = MagicMock()
    fake_jobs.create_index = AsyncMock()
    fake_workers = MagicMock()
    fake_workers.create_index = AsyncMock()
    fake_users = MagicMock()
    fake_users.create_index = AsyncMock()
    fake_events = MagicMock()
    fake_events.create_index = AsyncMock()

    fake_db = MagicMock()
    fake_db.jobs = fake_jobs
    fake_db.workers = fake_workers
    fake_db.users = fake_users
    fake_db.job_events = fake_events

    orig_db = db_mod.db.db
    db_mod.db.db = fake_db
    try:
        asyncio.run(db_mod.ensure_indexes())
    finally:
        db_mod.db.db = orig_db
        reset_settings_cache()

    assert fake_jobs.create_index.await_count == 2
    fake_jobs.create_index.assert_any_await("job_id", unique=True)
    fake_jobs.create_index.assert_any_await("created_by")
    fake_workers.create_index.assert_awaited_once_with("worker_id", unique=True)
    assert fake_users.create_index.await_count == 2
    fake_users.create_index.assert_any_await("user_id", unique=True)
    fake_users.create_index.assert_any_await("email", unique=True)
    assert fake_events.create_index.await_count == 2
    fake_events.create_index.assert_any_await([("job_id", 1), ("timestamp", 1)])
    fake_events.create_index.assert_any_await("created_at_dt", expireAfterSeconds=86400)


def test_emit_event_and_stitch_results_record_bson_date_created_at_dt(monkeypatch):
    inserted_events = []

    class _FakeEvents:
        async def insert_one(self, doc: dict):
            inserted_events.append(copy.deepcopy(doc))

    class _FakeJobs:
        def __init__(self):
            self.doc = {
                "job_id": "job-ttl-1",
                "job_name": "TTL Event Job",
                "job_type": "image",
                "status": "processing",
                "total_chunks": 1,
                "completed_chunks": 1,
                "workers_participated": ["w1"],
                "worker_chunks": {"w1": 1},
                "stitched": False,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }

        async def find_one_and_update(self, query, update, return_document=False):
            if self.doc.get("stitched") is True:
                return None
            self.doc.update(update.get("$set", {}))
            return copy.deepcopy(self.doc)

        async def update_one(self, query, update):
            if "$set" in update:
                self.doc.update(update["$set"])

    class _FakeStorage:
        def list_results(self, job_id: str):
            return [{"key": f"{job_id}/results/edges_0.png", "filename": "edges_0.png", "size": 4}]

        def download_file(self, object_key: str) -> bytes:
            return b"PNG!"

        def upload_bytes(self, data: bytes, object_name: str, content_type: str = "application/octet-stream") -> str:
            return f"minio://daemon-jobs/{object_name}"

    fake_db_wrapper = MagicMock()
    fake_db_wrapper.db = MagicMock()
    fake_db_wrapper.db.jobs = _FakeJobs()
    fake_db_wrapper.db.job_events = _FakeEvents()

    monkeypatch.setattr(routes_mod, "db", fake_db_wrapper)
    monkeypatch.setattr(agg_mod, "db", fake_db_wrapper)
    monkeypatch.setattr(agg_mod, "storage", _FakeStorage())

    asyncio.run(routes_mod._emit_event("job-ttl-1", "ORCHESTRATOR", "INFO", "Event one"))
    asyncio.run(agg_mod.StateAggregator.stitch_results("job-ttl-1"))

    assert len(inserted_events) == 2
    for ev in inserted_events:
        assert isinstance(ev["created_at_dt"], datetime)
        assert ev["created_at_dt"].tzinfo is not None
        assert isinstance(ev["timestamp"], str)


def test_healthz_and_readyz_probes_and_no_exception_leaks(monkeypatch):
    fake_db = MagicMock()
    fake_db.client = MagicMock()
    fake_db.client.admin = MagicMock()
    fake_db.client.admin.command = AsyncMock(return_value={"ok": 1})

    fake_redis = MagicMock()
    fake_redis.ping.return_value = True

    fake_rmq = MagicMock()
    fake_rmq.check_health.return_value = True

    fake_storage = MagicMock()
    fake_storage.check_health.return_value = True

    monkeypatch.setattr(main_mod, "db", fake_db)
    monkeypatch.setattr(main_mod, "redis_manager", fake_redis)
    monkeypatch.setattr(main_mod, "rabbitmq_client", fake_rmq)
    monkeypatch.setattr(main_mod, "storage", fake_storage)
    monkeypatch.setattr(routes_mod, "db", fake_db)
    monkeypatch.setattr(routes_mod, "redis_manager", fake_redis)
    monkeypatch.setattr(routes_mod, "rabbitmq_client", fake_rmq)
    monkeypatch.setattr(routes_mod, "storage", fake_storage)

    # Avoid starting live background connections inside this probe test
    monkeypatch.setattr(main_mod, "connect_to_mongo", AsyncMock())
    monkeypatch.setattr(main_mod, "close_mongo_connection", AsyncMock())

    async def _noop_monitor():
        await asyncio.sleep(60)

    monkeypatch.setattr(main_mod, "monitor_jobs", _noop_monitor)

    with TestClient(main_mod.app) as client:
        hz = client.get("/healthz")
        assert hz.status_code == 200
        assert hz.json()["status"] == "ok"

        hz_api = client.get("/api/v1/healthz")
        assert hz_api.status_code == 200
        assert hz_api.json()["status"] == "ok"

        rz_ok = client.get("/readyz")
        assert rz_ok.status_code == 200
        assert rz_ok.json() == {
            "status": "ready",
            "checks": {"mongo": "ok", "redis": "ok", "rabbitmq": "ok", "minio": "ok"},
        }

        # Simulate failure with sensitive internal exception message -> must return sanitized 503
        fake_rmq.check_health.side_effect = RuntimeError("amqp://secret_user:secret_pass@internal-rmq:5672 failed")
        rz_fail = client.get("/api/v1/readyz")
        assert rz_fail.status_code == 503
        body = rz_fail.json()
        assert body["status"] == "not_ready"
        assert body["checks"]["rabbitmq"] == "unavailable"
        assert "secret_pass" not in rz_fail.text
        assert "RuntimeError" not in rz_fail.text


def test_lifespan_cancels_aggregator_and_closes_all_clients(monkeypatch):
    connect_mongo = AsyncMock()
    close_mongo = AsyncMock()
    fake_redis = MagicMock()
    fake_rmq = MagicMock()

    cancelled_flag = {"cancelled": False}

    async def _blocking_monitor():
        try:
            while True:
                await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled_flag["cancelled"] = True
            raise

    monkeypatch.setattr(main_mod, "connect_to_mongo", connect_mongo)
    monkeypatch.setattr(main_mod, "close_mongo_connection", close_mongo)
    monkeypatch.setattr(main_mod, "redis_manager", fake_redis)
    monkeypatch.setattr(main_mod, "rabbitmq_client", fake_rmq)
    monkeypatch.setattr(main_mod, "monitor_jobs", _blocking_monitor)

    with TestClient(main_mod.app) as client:
        assert client.get("/healthz").status_code == 200
        assert hasattr(main_mod.app.state, "aggregator_task")
        assert not main_mod.app.state.aggregator_task.done()

    assert cancelled_flag["cancelled"] is True
    fake_redis.connect.assert_called_once()
    fake_rmq.connect.assert_called_once()
    fake_rmq.close.assert_called_once()
    fake_redis.close.assert_called_once()
    close_mongo.assert_awaited_once()
