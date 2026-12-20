import asyncio
import copy
import csv
import io
import json
import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

from botocore.exceptions import ClientError
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))

import api.routes as routes_mod  # noqa: E402
import coordinator_main  # noqa: E402
import core.aggregator as agg_mod  # noqa: E402
from core.config import reset_settings_cache  # noqa: E402
from core.csv_splitter import CSVSplitter  # noqa: E402
import core.csv_splitter as csv_splitter_mod  # noqa: E402
from models.schemas import JobSubmitRequest, TaskCompleteRequest  # noqa: E402
from services.rabbitmq import RabbitMQClient  # noqa: E402
from services.redis_client import RedisManager  # noqa: E402
from services.storage import MinioStorage  # noqa: E402


class _FakeCursor:
    def __init__(self, docs: list) -> None:
        self._docs = list(docs)

    def sort(self, field: str, direction: int):
        self._docs.sort(key=lambda d: str(d.get(field) or ""), reverse=(direction < 0))
        return self

    def __aiter__(self):
        self._iter = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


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


class _FakeCollection:
    def __init__(self) -> None:
        self.docs: list[dict] = []

    @staticmethod
    def _matches(doc: dict, query: dict) -> bool:
        for key, cond in (query or {}).items():
            val = doc.get(key)
            if isinstance(cond, dict):
                if "$ne" in cond:
                    target = cond["$ne"]
                    if isinstance(val, list):
                        if target in val:
                            return False
                    elif val == target:
                        return False
                if "$in" in cond and val not in cond["$in"]:
                    return False
            elif val != cond:
                return False
        return True

    @staticmethod
    def _apply_update(doc: dict, update: dict) -> None:
        if "$setOnInsert" in update and doc.get("_just_inserted"):
            for k, v in update["$setOnInsert"].items():
                doc.setdefault(k, copy.deepcopy(v))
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
        matched = [copy.deepcopy(d) for d in self.docs if self._matches(d, query or {})]
        return _FakeCursor(matched)

    async def find_one(self, query: dict):
        for doc in self.docs:
            if self._matches(doc, query):
                return copy.deepcopy(doc)
        return None

    async def insert_one(self, doc: dict):
        stored = copy.deepcopy(doc)
        stored.setdefault("_id", f"oid-{len(self.docs) + 1}")
        self.docs.append(stored)

    async def update_one(self, query: dict, update: dict, upsert: bool = False):
        for doc in self.docs:
            if self._matches(doc, query):
                self._apply_update(doc, update)
                return
        if upsert:
            doc = dict(query)
            doc["_just_inserted"] = True
            self._apply_update(doc, update)
            doc.pop("_just_inserted", None)
            self.docs.append(doc)

    async def find_one_and_update(self, query: dict, update: dict, return_document: bool = False):
        for doc in self.docs:
            if not self._matches(doc, query):
                continue
            before = copy.deepcopy(doc)
            self._apply_update(doc, update)
            return copy.deepcopy(doc) if return_document else before
        return None

    async def delete_one(self, query: dict):
        self.docs = [d for d in self.docs if not self._matches(d, query or {})]

    async def delete_many(self, query: dict):
        self.docs = [d for d in self.docs if not self._matches(d, query or {})]


class _FakeDBWrapper:
    def __init__(self) -> None:
        self.db = SimpleNamespace(
            jobs=_FakeCollection(),
            workers=_FakeCollection(),
            job_events=_FakeCollection(),
            users=_FakeCollection(),
        )


def test_redis_auto_reconnect_batched_mget_and_memory_pruning(monkeypatch):
    captured_from_url_kwargs = {}

    class _FakeRedisClient:
        def __init__(self, fail_next_get: bool = False):
            self.fail_next_get = fail_next_get
            self.closed = False
            self.mget_calls = []
            self.srem_calls = []

        def ping(self):
            return True

        def close(self):
            self.closed = True

        def get(self, key):
            if self.fail_next_get:
                raise ConnectionError("TLS reset")
            return json.dumps({"ok": True})

        def smembers(self, key):
            return {"w-alive", "w-dead"}

        def mget(self, keys):
            self.mget_calls.append(list(keys))
            return ["public_pool:1" if k == "worker:w-alive:lease" else None for k in keys]

        def srem(self, key, *members):
            self.srem_calls.append((key, members))

        def exists(self, _key):
            raise AssertionError("get_active_workers must batch with mget instead of serial exists")

    healed_client = _FakeRedisClient()

    def _fake_from_url(url, **kwargs):
        captured_from_url_kwargs["url"] = url
        captured_from_url_kwargs.update(kwargs)
        return healed_client

    fake_redis_mod = SimpleNamespace(Redis=SimpleNamespace(from_url=_fake_from_url))
    monkeypatch.setitem(sys.modules, "redis", fake_redis_mod)
    monkeypatch.setenv("REDIS_URL", "rediss://default:secret@upstash.example.io:6379")
    reset_settings_cache()

    rm = RedisManager()
    rm.connect()
    assert captured_from_url_kwargs["health_check_interval"] == 30
    assert captured_from_url_kwargs["socket_keepalive"] is True
    assert captured_from_url_kwargs["retry_on_timeout"] is True

    # Simulate transient disconnect -> preserves redis_url, falls back once, then heals after cooldown
    broken_client = _FakeRedisClient(fail_next_get=True)
    rm.client = broken_client
    assert rm.get_json_ephemeral("missing-key") is None
    assert rm.redis_url == "rediss://default:secret@upstash.example.io:6379"
    assert broken_client.closed is True

    # Force cooldown elapsed -> _get_client() auto-reconnects to healed_client
    rm._last_reconnect_attempt = time.monotonic() - 15.0
    val = rm.get_json_ephemeral("any-key")
    assert val == {"ok": True}
    assert rm.client is healed_client

    # Batched get_active_workers uses MGET + SREM
    active = rm.get_active_workers()
    assert active == ["w-alive"]
    assert len(healed_client.mget_calls) == 1
    assert set(healed_client.mget_calls[0]) == {"worker:w-alive:lease", "worker:w-dead:lease"}
    assert healed_client.srem_calls == [("active_workers_set", ("w-dead",))]

    # Memory fallback caches prune expired entries on mutation
    rm.redis_url = ""
    rm.client = None
    rm._memory_ephemeral["stale"] = ('{"a":1}', time.time() - 5)
    rm.set_json_ephemeral("fresh", {"b": 2}, ttl_seconds=60)
    assert "stale" not in rm._memory_ephemeral
    assert "fresh" in rm._memory_ephemeral

    rm._memory_rate_limits["rl:stale"] = (3, time.time() - 5)
    cnt, _ = rm.increment_rate_limit("rl:fresh", window_seconds=60)
    assert cnt == 1
    assert "rl:stale" not in rm._memory_rate_limits
    reset_settings_cache()


def test_storage_r2_b2_checksums_pagination_403_health_and_none_content_type(monkeypatch):
    monkeypatch.setenv("MINIO_URL", "https://s3.us-west-004.backblazeb2.com")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "b2-key-id")
    monkeypatch.setenv("MINIO_SECRET_KEY", "b2-app-key")
    reset_settings_cache()

    captured_configs = []

    def _fake_boto3_client(service, **kwargs):
        captured_configs.append(kwargs["config"])
        return MagicMock()

    monkeypatch.setattr("services.storage.boto3.client", _fake_boto3_client)
    ms = MinioStorage()
    cfg = captured_configs[0]
    assert cfg.request_checksum_calculation == "when_required"
    assert cfg.response_checksum_validation == "when_required"

    # check_health treats 403 / AccessDenied as reachable
    ms.s3.head_bucket.side_effect = ClientError(
        {"Error": {"Code": "403", "Message": "Forbidden"}},
        "HeadBucket",
    )
    assert ms.check_health() is True
    ms.s3.head_bucket.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "Denied"}},
        "HeadBucket",
    )
    assert ms.check_health() is True

    # list_results paginates across ContinuationToken pages (>1000 objects)
    page_1 = {
        "Contents": [{"Key": f"job-big/results/file_{i}.csv", "Size": 10} for i in range(1000)],
        "IsTruncated": True,
        "NextContinuationToken": "tok-page-2",
    }
    page_2 = {
        "Contents": [{"Key": f"job-big/results/file_{i}.csv", "Size": 10} for i in range(1000, 1205)],
        "IsTruncated": False,
    }
    ms.s3.list_objects_v2.side_effect = [page_1, page_2]
    results = ms.list_results("job-big")
    assert len(results) == 1205
    assert ms.s3.list_objects_v2.call_count == 2
    assert ms.s3.list_objects_v2.call_args_list[1].kwargs["ContinuationToken"] == "tok-page-2"

    # upload_file omits ContentType when None, upload_file_path omits ExtraArgs when None
    ms._bucket_checked = True
    fake_upload = MagicMock()
    fake_upload.content_type = None

    async def _read_bytes():
        return b"abc"

    fake_upload.read = _read_bytes
    asyncio.run(ms.upload_file(fake_upload, "job-big/raw.bin"))
    assert "ContentType" not in ms.s3.put_object.call_args.kwargs

    ms.upload_file_path("dummy.bin", "job-big/dummy.bin", content_type=None)
    assert "ExtraArgs" not in ms.s3.upload_file.call_args.kwargs
    reset_settings_cache()


def test_rabbitmq_url_heartbeat_heartbeat_pump_poison_cap_and_health(monkeypatch):
    # 1. Respect ?heartbeat= in RABBITMQ_URL rather than overwriting
    rmq = RabbitMQClient()
    p_explicit = rmq._build_parameters("amqps://user:pw@cloudamqp.example/vh?heartbeat=25", 60)
    assert p_explicit.heartbeat == 25
    p_default = rmq._build_parameters("amqps://user:pw@cloudamqp.example/vh", 60)
    assert p_default.heartbeat == 60

    # 2. check_health probes process_data_events(time_limit=0) and handles dropped sockets
    dead_conn = MagicMock()
    dead_conn.is_closed = False
    dead_conn.process_data_events.side_effect = OSError("idle socket reset")
    open_ch = MagicMock()
    open_ch.is_closed = False
    rmq.connection = dead_conn
    rmq.channel = open_ch
    monkeypatch.setattr(rmq, "_connect_unlocked", lambda: False)
    assert rmq.check_health() is False

    # 3. consume_coordinator_tasks pumps process_data_events during slow handlers and caps retries at 3
    monkeypatch.setenv("RABBITMQ_URL", "amqp://guest:guest@localhost:5672/")
    reset_settings_cache()

    stop_event = threading.Event()
    exhausted_calls = []

    class _FakeChannel:
        def __init__(self, deliveries):
            self._deliveries = deliveries
            self.acks = []
            self.nacks = []
            self.published = []

        def queue_declare(self, **_kw):
            pass

        def basic_qos(self, **_kw):
            pass

        def consume(self, **_kw):
            for item in self._deliveries:
                yield item
            stop_event.set()
            yield (None, None, b"")

        def basic_ack(self, delivery_tag):
            self.acks.append(delivery_tag)

        def basic_nack(self, delivery_tag, requeue=True):
            self.nacks.append((delivery_tag, requeue))

        def basic_publish(self, exchange="", routing_key="", body=b"", properties=None):
            self.published.append((routing_key, body, properties))

    # Case A: Slow handler triggers process_data_events(time_limit=0)
    slow_method = SimpleNamespace(delivery_tag=1)
    slow_props = SimpleNamespace(headers={})
    slow_body = json.dumps({"action": "stitch_job", "job_id": "job-slow"}).encode("utf-8")
    slow_ch = _FakeChannel([(slow_method, slow_props, slow_body)])
    slow_conn = MagicMock()
    slow_conn.is_closed = False
    slow_conn.channel.return_value = slow_ch

    monkeypatch.setattr("services.rabbitmq.pika.BlockingConnection", lambda _p: slow_conn)

    def _slow_handler(_payload):
        time.sleep(1.7)

    stop_event.clear()
    rmq.consume_coordinator_tasks(_slow_handler, stop_event)
    assert slow_conn.process_data_events.call_count >= 1
    slow_conn.process_data_events.assert_called_with(time_limit=0)
    assert slow_ch.acks == [1]

    # Case B: Poison message retries up to 3 and then invokes on_exhausted + basic_ack (never basic_nack)
    m1 = SimpleNamespace(delivery_tag=10)
    p1 = SimpleNamespace(headers={})
    m2 = SimpleNamespace(delivery_tag=11)
    p2 = SimpleNamespace(headers={"x-daemon-retries": 3})
    body_poison = json.dumps({"action": "stitch_job", "job_id": "job-poison"}).encode("utf-8")
    poison_ch = _FakeChannel([(m1, p1, body_poison), (m2, p2, body_poison)])
    poison_conn = MagicMock()
    poison_conn.is_closed = False
    poison_conn.channel.return_value = poison_ch
    monkeypatch.setattr("services.rabbitmq.pika.BlockingConnection", lambda _p: poison_conn)

    def _failing_handler(_payload):
        raise RuntimeError("corrupt payload")

    stop_event.clear()
    rmq.consume_coordinator_tasks(
        _failing_handler,
        stop_event,
        on_exhausted=lambda payload, err: exhausted_calls.append((payload["job_id"], str(err))),
    )
    assert len(poison_ch.published) == 1
    assert poison_ch.published[0][2].headers["x-daemon-retries"] == 1
    assert poison_ch.acks == [10, 11]
    assert poison_ch.nacks == []
    assert exhausted_calls == [("job-poison", "corrupt payload")]
    reset_settings_cache()


def test_coordinator_healthz_returns_503_on_dead_consumer_or_done_monitor():
    client = TestClient(coordinator_main.app)
    orig_started = getattr(coordinator_main.app.state, "started", False)
    orig_thread = getattr(coordinator_main.app.state, "consumer_thread", None)
    orig_monitor = getattr(coordinator_main.app.state, "monitor_task", None)

    try:
        coordinator_main.app.state.started = True
        coordinator_main.app.state.consumer_thread = SimpleNamespace(is_alive=lambda: False)
        coordinator_main.app.state.monitor_task = SimpleNamespace(done=lambda: False)
        assert client.get("/healthz").status_code == 503

        coordinator_main.app.state.consumer_thread = SimpleNamespace(is_alive=lambda: True)
        coordinator_main.app.state.monitor_task = SimpleNamespace(done=lambda: True)
        assert client.get("/healthz").status_code == 503

        coordinator_main.app.state.consumer_thread = SimpleNamespace(is_alive=lambda: True)
        coordinator_main.app.state.monitor_task = SimpleNamespace(done=lambda: False)
        assert client.get("/healthz").status_code == 200
    finally:
        coordinator_main.app.state.started = orig_started
        coordinator_main.app.state.consumer_thread = orig_thread
        coordinator_main.app.state.monitor_task = orig_monitor


def test_stitching_lifecycle_idle_monitor_and_reaper_round_guard(monkeypatch):
    fake_db = _FakeDBWrapper()
    fake_storage = MagicMock()
    fake_storage.objects = {}

    def _upload_bytes(data, key, content_type="application/octet-stream"):
        fake_storage.objects[key] = data
        return f"minio://daemon-jobs/{key}"

    fake_storage.upload_bytes = _upload_bytes
    fake_storage.upload_file_path = lambda p, k, content_type="application/octet-stream": _upload_bytes(open(p, "rb").read(), k, content_type)
    fake_storage.list_results = lambda jid: [
        {"key": k, "filename": k.split("/")[-1], "size": len(v)}
        for k, v in fake_storage.objects.items()
        if k.startswith(f"{jid}/results/")
    ]
    fake_storage.download_file = lambda k: fake_storage.objects[k]
    del fake_storage.open_download_stream  # use download_file path

    fake_rmq = MagicMock()
    coord_queue = []
    fake_rmq.publish_coordinator_task = lambda payload: coord_queue.append(payload)
    fake_rmq.publish_task = MagicMock()

    monkeypatch.setattr(routes_mod, "db", fake_db)
    monkeypatch.setattr(agg_mod, "db", fake_db)
    monkeypatch.setattr(routes_mod, "storage", fake_storage)
    monkeypatch.setattr(agg_mod, "storage", fake_storage)
    monkeypatch.setattr(routes_mod, "rabbitmq_client", fake_rmq)
    monkeypatch.setattr(agg_mod, "rabbitmq_client", fake_rmq)
    monkeypatch.setenv("COORDINATOR_ASYNC_DISPATCH", "true")
    monkeypatch.setenv("COORDINATOR_IDLE_POLL_SECONDS", "30")
    monkeypatch.setenv("COORDINATOR_POLL_INTERVAL_SECONDS", "4")
    monkeypatch.setenv("MAX_CHUNK_RETRIES", "1")
    reset_settings_cache()

    # 1. Async task_complete sets status='stitching' (NOT 'completed') until stitch_results finishes
    job_id = "job-stitch-1"
    asyncio.run(fake_db.db.jobs.insert_one({
        "job_id": job_id,
        "job_name": "Stitch Lifecycle",
        "job_type": "csv_cleaning",
        "status": "processing",
        "total_chunks": 1,
        "completed_chunks": 0,
        "failed_chunks": 0,
        "stitched": False,
    }))
    fake_storage.upload_bytes(b"id,val\n1,ok\n", f"{job_id}/results/cleaned_chunk_0.csv")

    asyncio.run(routes_mod.task_complete(
        job_id,
        TaskCompleteRequest(total_chunks=1, status="success", chunk_index=0, worker_id="w1"),
    ))
    mid_job = asyncio.run(fake_db.db.jobs.find_one({"job_id": job_id}))
    assert mid_job["status"] == "stitching"
    assert mid_job["stitched"] is False
    assert mid_job["progress"] == 100
    assert coord_queue == [{"action": "stitch_job", "job_id": job_id}]

    # 2. monitor_jobs recovers stalled 'stitching' job and sets status='completed'
    redis_calls = []

    class _SpyRedis:
        def connect(self):
            redis_calls.append("connect")

        def acquire_leader_lock(self, *_a, **_kw):
            redis_calls.append("acquire_leader_lock")
            return True

        def get_active_workers(self):
            redis_calls.append("get_active_workers")
            return []

    monkeypatch.setattr(agg_mod, "redis_manager", _SpyRedis())
    sleep_durations = []

    async def _fake_sleep(secs):
        sleep_durations.append(secs)
        if len(sleep_durations) >= 2:
            raise asyncio.CancelledError()

    monkeypatch.setattr(agg_mod.asyncio, "sleep", _fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(agg_mod.monitor_jobs())

    finished = asyncio.run(fake_db.db.jobs.find_one({"job_id": job_id}))
    assert finished["status"] == "completed"
    assert finished["stitched"] is True
    assert sleep_durations == [4, 30]  # pass 1 had active/stitching job (4s); pass 2 was idle (30s)
    # Pass 2 was idle -> acquire_leader_lock and get_active_workers called ONLY on pass 1!
    assert redis_calls.count("acquire_leader_lock") == 1
    assert redis_calls.count("get_active_workers") == 1

    # 3. _requeue_orphaned_chunks skips stale round entries and finalizes exhausted chunks
    asyncio.run(fake_db.db.jobs.insert_one({
        "job_id": "job-train-stale",
        "job_type": "model_training",
        "status": "processing",
        "current_round": 2,
        "total_rounds": 2,
        "shards_per_round": 1,
        "total_chunks": 2,
        "completed_chunks": 1,
        "round_completed_chunks": 0,
        "round_failed_chunks": 0,
        "in_flight_chunks": {
            "1:0": {"worker_id": "dead-w", "chunk_index": 0, "round": 1},
        },
        "completed_chunk_keys": [],
    }))
    asyncio.run(fake_db.db.jobs.insert_one({
        "job_id": "job-exhaust-fail",
        "job_type": "csv_cleaning",
        "status": "processing",
        "total_chunks": 1,
        "completed_chunks": 0,
        "failed_chunks": 0,
        "requeue_counts": {"1:0": 1},
        "in_flight_chunks": {
            "1:0": {"worker_id": "dead-w", "chunk_index": 0, "round": 1},
        },
        "completed_chunk_keys": [],
    }))

    asyncio.run(agg_mod._requeue_orphaned_chunks({"dead-w"}))
    stale_job = asyncio.run(fake_db.db.jobs.find_one({"job_id": "job-train-stale"}))
    assert stale_job["in_flight_chunks"] == {}
    assert stale_job["round_failed_chunks"] == 0  # stale round 1 did NOT taint round 2

    exhaust_job = asyncio.run(fake_db.db.jobs.find_one({"job_id": "job-exhaust-fail"}))
    assert exhaust_job["failed_chunks"] == 1
    assert exhaust_job["status"] == "failed"

    # 4. Training task_complete clears round_aggregating if publish_coordinator_task raises
    asyncio.run(fake_db.db.jobs.insert_one({
        "job_id": "job-agg-lock",
        "job_type": "model_training",
        "status": "processing",
        "current_round": 1,
        "total_rounds": 2,
        "shards_per_round": 1,
        "total_chunks": 2,
        "completed_chunks": 0,
        "round_completed_chunks": 0,
        "round_failed_chunks": 0,
        "completed_chunk_keys": [],
    }))

    def _boom_publish(_payload):
        raise RuntimeError("RabbitMQ offline")

    fake_rmq.publish_coordinator_task = _boom_publish
    with pytest.raises(Exception):
        asyncio.run(routes_mod.task_complete(
            "job-agg-lock",
            TaskCompleteRequest(total_chunks=2, status="success", chunk_index=0, worker_id="w1", round=1),
        ))
    unlocked = asyncio.run(fake_db.db.jobs.find_one({"job_id": "job-agg-lock"}))
    assert unlocked["round_aggregating"] is None
    reset_settings_cache()


def test_routes_hardening_rollback_projections_heartbeat_redirect_network_info_and_csv_newlines(monkeypatch):
    fake_db = _FakeDBWrapper()
    deleted_prefixes = []

    class _StreamAndPresignStorage:
        def __init__(self):
            self.objects = {}

        def upload_file_path(self, path, obj, content_type="application/octet-stream"):
            with open(path, "rb") as fh:
                self.objects[obj] = fh.read()
            return f"minio://daemon-jobs/{obj}"

        def upload_bytes(self, data, obj, content_type="application/octet-stream"):
            self.objects[obj] = data
            return f"minio://daemon-jobs/{obj}"

        def delete_prefix(self, prefix: str):
            deleted_prefixes.append(prefix)
            for k in [key for key in self.objects if key.startswith(prefix)]:
                self.objects.pop(k, None)

        def list_results(self, job_id: str):
            prefix = f"{job_id}/results/"
            return [{"key": k, "filename": k.split("/")[-1], "size": len(v)} for k, v in self.objects.items() if k.startswith(prefix)]

        def open_download_stream(self, object_key: str):
            raise AssertionError("Should redirect to presigned URL in remote/prod mode")

        def generate_presigned_get(self, object_key: str, expires_in: int = 300):
            return f"https://r2.example.com/signed/{object_key}?ttl={expires_in}"

    fake_storage = _StreamAndPresignStorage()
    fake_rmq = MagicMock()
    fake_rmq.publish_tasks.side_effect = RuntimeError("broker unreachable")
    fake_redis = RedisManager()
    fake_redis.client = None
    fake_redis.redis_url = ""

    monkeypatch.setattr(routes_mod, "db", fake_db)
    monkeypatch.setattr(routes_mod, "storage", fake_storage)
    monkeypatch.setattr(csv_splitter_mod, "storage", fake_storage)
    monkeypatch.setattr(routes_mod, "rabbitmq_client", fake_rmq)
    monkeypatch.setattr(routes_mod, "redis_manager", fake_redis)
    monkeypatch.setattr("core.rate_limit.redis_manager", fake_redis)

    monkeypatch.setenv("API_AUTH_TOKEN", "phase8-w2-api-token-123456")
    monkeypatch.setenv("WORKER_AUTH_TOKEN", "phase8-w2-worker-token-123456")
    monkeypatch.setenv("WORKER_PUBLIC_RABBITMQ_URL", "amqps://worker:pw@cloudamqp.example/vh")
    monkeypatch.setenv("EXPOSE_WORKER_COMMAND_TOKEN", "true")
    monkeypatch.setenv("MINIO_URL", "http://minio:9000")
    monkeypatch.setenv("MINIO_PUBLIC_URL", "https://r2.example.com")
    reset_settings_cache()

    app = FastAPI()
    app.include_router(routes_mod.router)
    client = TestClient(app)
    admin_hdr = {"X-API-Token": "phase8-w2-api-token-123456"}
    worker_hdr = {"X-Worker-Token": "phase8-w2-worker-token-123456"}

    # 1. JobSubmitRequest bounds 1..200
    with pytest.raises(Exception):
        JobSubmitRequest(job_name="x", job_type="image", pool_id="public_pool", raw_data_url="minio://b/k", split_count=0)
    with pytest.raises(Exception):
        JobSubmitRequest(job_name="x", job_type="image", pool_id="public_pool", raw_data_url="minio://b/k", split_count=201)

    # 2. Failed publish in upload_and_submit & submit_job cleans up orphaned DB job doc + S3 objects
    no_raise_client = TestClient(app, raise_server_exceptions=False)
    fail_up = no_raise_client.post(
        "/api/v1/jobs/upload_and_submit",
        headers=admin_hdr,
        data={"job_name": "Rollback", "job_type": "csv", "pool_id": "public_pool", "split_count": "1"},
        files={"file": ("data.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert fail_up.status_code == 500
    assert fake_db.db.jobs.docs == []
    assert len(deleted_prefixes) == 1
    assert fake_storage.objects == {}

    fail_sub = no_raise_client.post(
        "/api/v1/jobs/submit",
        headers=admin_hdr,
        json={"job_name": "RollbackSub", "job_type": "image", "pool_id": "public_pool", "raw_data_url": "minio://daemon-jobs/raw/a.zip", "split_count": 1},
    )
    assert fail_sub.status_code == 500
    assert fake_db.db.jobs.docs == []

    # 3. GET /jobs projects out chunk_manifests & chunk_details
    asyncio.run(fake_db.db.jobs.insert_one({
        "job_id": "job-proj-1",
        "job_name": "Projected",
        "job_type": "csv_cleaning",
        "status": "completed",
        "chunk_manifests": {"1:0": {"big": "payload"}},
        "chunk_details": [{"chunk_index": 0}],
    }))
    jobs_list = client.get("/api/v1/jobs", headers=admin_hdr).json()["jobs"]
    assert len(jobs_list) == 1
    assert "chunk_manifests" not in jobs_list[0]
    assert "chunk_details" not in jobs_list[0]

    # 4. POST /workers/{worker_id}/heartbeat upserts missing worker doc cleanly
    hb = client.post("/api/v1/workers/worker-new-99/heartbeat?pool_id=custom_pool", headers=worker_hdr)
    assert hb.status_code == 200
    w_doc = asyncio.run(fake_db.db.workers.find_one({"worker_id": "worker-new-99"}))
    assert w_doc is not None
    assert w_doc["pool_id"] == "custom_pool"
    assert w_doc["status"] == "online"
    assert w_doc["last_heartbeat"]

    # 5. /download redirects (307) to short-lived presigned GET when remote public URL is configured
    fake_storage.upload_bytes(b"ZIPDATA", "job-proj-1/results/job-proj-1_master_results.zip")
    dl = client.get("/api/v1/jobs/job-proj-1/download", headers=admin_hdr, follow_redirects=False)
    assert dl.status_code == 307
    assert dl.headers["location"].startswith("https://r2.example.com/signed/job-proj-1/results/job-proj-1_master_results.zip")

    # 6. /network-info returns worker_rabbitmq_url, worker_auth_token (when enabled), and cloud_mode
    net = client.get("/api/v1/network-info", headers=admin_hdr)
    assert net.status_code == 200
    net_body = net.json()
    assert net_body["worker_rabbitmq_url"] == "amqps://worker:pw@cloudamqp.example/vh"
    assert net_body["worker_auth_token"] == "phase8-w2-worker-token-123456"
    assert net_body["cloud_mode"] is False

    monkeypatch.setenv("EXPOSE_WORKER_COMMAND_TOKEN", "false")
    reset_settings_cache()
    net_hidden = client.get("/api/v1/network-info", headers=admin_hdr).json()
    assert net_hidden["worker_auth_token"] is None

    # 7. CSVSplitter preserves quoted newlines intact across chunks
    tmp_dir = tempfile.mkdtemp(prefix="daemon_csv_nl_")
    try:
        csv_path = os.path.join(tmp_dir, "quoted_nl.csv")
        with open(csv_path, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "notes"])
            w.writerow(["1", "first line\nsecond line inside quote"])
            w.writerow(["2", "another\nmultiline\ncell"])

        tasks = CSVSplitter.partition_csv("job-nl-1", csv_path, split_count=2)
        assert len(tasks) == 2
        rows0 = list(csv.reader(io.StringIO(fake_storage.objects["job-nl-1/chunks/chunk_0.csv"].decode("utf-8"))))
        rows1 = list(csv.reader(io.StringIO(fake_storage.objects["job-nl-1/chunks/chunk_1.csv"].decode("utf-8"))))
        assert rows0 == [["id", "notes"], ["1", "first line\nsecond line inside quote"]]
        assert rows1 == [["id", "notes"], ["2", "another\nmultiline\ncell"]]
    finally:
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)
        reset_settings_cache()
