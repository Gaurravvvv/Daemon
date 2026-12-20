import asyncio
import copy
import io
import json
import os
import sys
import threading
import zipfile

import pytest

torch = pytest.importorskip("torch")
fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))

import api.routes as routes_mod
import core.aggregator as agg_mod
import core.fedavg as fedavg_mod
import core.training_splitter as training_splitter_mod
from api.routes import router as api_router
from core.config import reset_settings_cache
from core.nn_presets import build_preset_model
from core.security import create_user_jwt
from core.training_splitter import STARTER_MODEL_PY
from models.schemas import TaskCompleteRequest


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


class _FakeJobsCollection:
    """Thread-safe in-memory Mongo collection supporting multi-field equality and $ne locks."""

    def __init__(self):
        self.docs = []
        self._lock = threading.Lock()

    @staticmethod
    def _matches(doc: dict, query: dict) -> bool:
        for key, cond in query.items():
            val = doc.get(key)
            if isinstance(cond, dict):
                if "$ne" in cond and val == cond["$ne"]:
                    return False
            elif val != cond:
                return False
        return True

    @staticmethod
    def _apply_update(doc: dict, update: dict) -> None:
        if "$set" in update:
            for key, val in update["$set"].items():
                doc[key] = copy.deepcopy(val)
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

    async def update_one(self, query: dict, update: dict):
        with self._lock:
            for doc in self.docs:
                if self._matches(doc, query):
                    self._apply_update(doc, update)
                    return

    async def find_one_and_update(self, query: dict, update: dict, return_document: bool = False):
        with self._lock:
            for doc in self.docs:
                if not self._matches(doc, query):
                    continue
                before = copy.deepcopy(doc)
                self._apply_update(doc, update)
                return copy.deepcopy(doc) if return_document else before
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
        self.published.append({"pool_id": pool_id, "task": copy.deepcopy(task_payload)})


@pytest.fixture
def training_route_env(monkeypatch):
    monkeypatch.setenv("DAEMON_ENV", "development")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-train-routes-jwt-secret-at-least-32-chars")
    reset_settings_cache()

    fake_db = _FakeDBWrapper()
    fake_storage = _FakeStorage()
    fake_rmq = _FakeRabbitMQ()

    orig_routes_db = routes_mod.db
    orig_routes_storage = routes_mod.storage
    orig_routes_rmq = routes_mod.rabbitmq_client
    orig_splitter_storage = training_splitter_mod.storage
    orig_fedavg_storage = fedavg_mod.storage
    orig_agg_db = agg_mod.db
    orig_agg_storage = agg_mod.storage

    try:
        routes_mod.db = fake_db
        routes_mod.storage = fake_storage
        routes_mod.rabbitmq_client = fake_rmq
        training_splitter_mod.storage = fake_storage
        fedavg_mod.storage = fake_storage
        agg_mod.db = fake_db
        agg_mod.storage = fake_storage

        token, _ = create_user_jwt({"user_id": "usr-train-route", "email": "train@example.com"})
        test_app = FastAPI()
        test_app.include_router(api_router)
        client = TestClient(test_app, headers={"Authorization": f"Bearer {token}"})
        yield client, fake_db, fake_storage, fake_rmq
    finally:
        routes_mod.db = orig_routes_db
        routes_mod.storage = orig_routes_storage
        routes_mod.rabbitmq_client = orig_routes_rmq
        training_splitter_mod.storage = orig_splitter_storage
        fedavg_mod.storage = orig_fedavg_storage
        agg_mod.db = orig_agg_db
        agg_mod.storage = orig_agg_storage
        reset_settings_cache()


def _make_sample_csv(num_rows: int = 20) -> bytes:
    lines = ["f1,f2,cat,label"]
    for i in range(num_rows):
        cls = "alpha" if i % 2 == 0 else "beta"
        cat = "red" if i % 2 == 0 else "blue"
        f1 = round(0.1 * (i % 5) + (1.0 if cls == "beta" else 0.0), 3)
        f2 = round(0.2 * (i % 4), 3)
        lines.append(f"{f1},{f2},{cat},{cls}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _make_sample_jsonl(num_rows: int = 16) -> bytes:
    lines = []
    for i in range(num_rows):
        cls = "pos" if i % 2 == 0 else "neg"
        txt = f"sample training document {i} with class {cls} sentiment signal"
        lines.append(json.dumps({"text": txt, "label": cls}))
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_starter_model_endpoint(training_route_env):
    client, _, _, _ = training_route_env
    resp = client.get("/api/v1/training/starter_model.py")
    assert resp.status_code == 200
    assert "attachment; filename=model.py" in resp.headers.get("content-disposition", "")
    assert "def build_model" in resp.text
    assert "def train_shard" in resp.text


def test_upload_preserves_model_training_on_csv_and_jsonl(training_route_env):
    client, fake_db, fake_storage, fake_rmq = training_route_env

    csv_resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Tabular Train Job",
            "job_type": "model_training",
            "pool_id": "public_pool",
            "split_count": "2",
            "compute_mode": "gpu_only",
            "rules_json": json.dumps({
                "training_mode": "preset",
                "preset": "tabular_classifier",
                "target_column": "label",
                "rounds": 3,
                "local_epochs": 2,
                "batch_size": 8,
            }),
        },
        files={"file": ("train.csv", _make_sample_csv(20), "text/csv")},
    )
    assert csv_resp.status_code == 202
    csv_job = fake_db.db.jobs.docs[0]
    assert csv_job["job_type"] == "model_training"
    assert csv_job["compute_mode"] == "gpu_only"
    assert csv_job["total_rounds"] == 3
    assert csv_job["shards_per_round"] == 2
    assert csv_job["total_chunks"] == 6
    assert csv_job["current_round"] == 1
    assert len(fake_rmq.published) == 2
    assert all(m["task"]["job_type"] == "model_training" for m in fake_rmq.published)
    assert f"{csv_job['job_id']}/dataset/preprocessor.json" in fake_storage.objects

    fake_rmq.published.clear()

    jsonl_resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Text Train Job",
            "job_type": "pytorch",
            "pool_id": "public_pool",
            "split_count": "2",
            "compute_mode": "any",
            "rules_json": json.dumps({
                "training_mode": "preset",
                "preset": "text_classifier",
                "rounds": 2,
            }),
        },
        files={"file": ("corpus.jsonl", _make_sample_jsonl(16), "application/x-ndjson")},
    )
    assert jsonl_resp.status_code == 202
    text_job = fake_db.db.jobs.docs[1]
    assert text_job["job_type"] == "model_training"
    assert text_job["compute_mode"] == "gpu_only"
    assert text_job["preset"] == "text_classifier"
    assert text_job["total_chunks"] == 4
    assert len(fake_rmq.published) == 2


def test_custom_model_requires_private_pool_and_password(training_route_env):
    client, fake_db, fake_storage, _ = training_route_env
    starter_bytes = STARTER_MODEL_PY.encode("utf-8")

    # 1. public_pool without password -> 403
    denied_public = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Denied Custom Job",
            "job_type": "model_training",
            "pool_id": "public_pool",
            "split_count": "2",
            "compute_mode": "gpu_only",
            "rules_json": json.dumps({"training_mode": "custom", "rounds": 2}),
        },
        files=[
            ("file", ("train.csv", _make_sample_csv(20), "text/csv")),
            ("model_file", ("model.py", starter_bytes, "text/x-python")),
        ],
    )
    assert denied_public.status_code == 403

    # 2. public_pool even with password -> 403
    denied_public_pw = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Denied Public Password Custom Job",
            "job_type": "model_training",
            "pool_id": "public_pool",
            "password": "team-secret-password",
            "split_count": "2",
            "compute_mode": "gpu_only",
            "rules_json": json.dumps({"training_mode": "custom", "rounds": 2}),
        },
        files=[
            ("file", ("train.csv", _make_sample_csv(20), "text/csv")),
            ("model_file", ("model.py", starter_bytes, "text/x-python")),
        ],
    )
    assert denied_public_pw.status_code == 403

    # 3. private_cluster_01 without password -> 403
    denied_no_pw = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Denied Private No-Password Custom Job",
            "job_type": "model_training",
            "pool_id": "private_cluster_01",
            "split_count": "2",
            "compute_mode": "gpu_only",
            "rules_json": json.dumps({"training_mode": "custom", "rounds": 2}),
        },
        files=[
            ("file", ("train.csv", _make_sample_csv(20), "text/csv")),
            ("model_file", ("model.py", starter_bytes, "text/x-python")),
        ],
    )
    assert denied_no_pw.status_code == 403
    assert len(fake_storage.objects) == 0
    assert len(fake_db.db.jobs.docs) == 0

    # 4. Private pool + non-empty password succeeds
    priv_resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Private Pool Custom Job",
            "job_type": "model_training",
            "pool_id": "private_cluster_01",
            "password": "team-secret-password",
            "split_count": "2",
            "compute_mode": "gpu_only",
            "rules_json": json.dumps({"training_mode": "custom", "rounds": 2}),
        },
        files=[
            ("file", ("train.csv", _make_sample_csv(20), "text/csv")),
            ("model_file", ("model.py", starter_bytes, "text/x-python")),
        ],
    )
    assert priv_resp.status_code == 202
    priv_id = priv_resp.json()["job_id"]
    assert f"{priv_id}/code/model.py" in fake_storage.objects


def test_custom_model_rejects_unsafe_ast(training_route_env):
    client, fake_db, fake_storage, _ = training_route_env
    unsafe_code = (
        "import os\n"
        "def build_model(config):\n"
        "    return None\n"
        "def train_shard(model, shard_path, config, device):\n"
        "    return {}\n"
    ).encode("utf-8")

    resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Unsafe AST Job",
            "job_type": "model_training",
            "pool_id": "private_cluster_01",
            "password": "team-secret-password",
            "split_count": "2",
            "rules_json": json.dumps({"training_mode": "custom", "rounds": 2}),
        },
        files=[
            ("file", ("train.csv", _make_sample_csv(20), "text/csv")),
            ("model_file", ("model.py", unsafe_code, "text/x-python")),
        ],
    )
    assert resp.status_code == 400
    assert "os" in resp.json()["detail"]
    assert len(fake_storage.objects) == 0
    assert len(fake_db.db.jobs.docs) == 0


def test_concurrent_round_completion_triggers_fedavg_once(training_route_env, monkeypatch):
    client, fake_db, fake_storage, fake_rmq = training_route_env

    submit_resp = client.post(
        "/api/v1/jobs/upload_and_submit",
        data={
            "job_name": "Concurrent FedAvg Job",
            "job_type": "model_training",
            "pool_id": "public_pool",
            "split_count": "2",
            "compute_mode": "gpu_only",
            "rules_json": json.dumps({
                "training_mode": "preset",
                "preset": "tabular_classifier",
                "target_column": "label",
                "rounds": 2,
                "local_epochs": 1,
                "batch_size": 8,
            }),
        },
        files={"file": ("train.csv", _make_sample_csv(24), "text/csv")},
    )
    assert submit_resp.status_code == 202
    job_id = submit_resp.json()["job_id"]
    job_doc = fake_db.db.jobs.docs[0]
    preproc = json.loads(fake_storage.objects[f"{job_id}/dataset/preprocessor.json"].decode("utf-8"))

    def _stage_round_outputs(round_num: int):
        for chunk_idx in range(2):
            model = build_preset_model("tabular_classifier", preproc)
            buf = io.BytesIO()
            torch.save({k: v.detach().cpu().clone() for k, v in model.state_dict().items()}, buf)
            fake_storage.upload_bytes(
                buf.getvalue(),
                f"{job_id}/rounds/round_{round_num}/weights_chunk_{chunk_idx}.pt",
            )
            fake_storage.upload_bytes(
                json.dumps({
                    "sample_count": 10,
                    "loss": round(0.7 - 0.15 * round_num, 4),
                    "accuracy": round(0.6 + 0.15 * round_num, 4),
                    "device": f"GPU (RTX 2050 #{chunk_idx})",
                    "duration_seconds": 0.45,
                }).encode("utf-8"),
                f"{job_id}/rounds/round_{round_num}/metrics_chunk_{chunk_idx}.json",
            )

    agg_calls = []
    orig_agg = fedavg_mod.FedAvgCoordinator.aggregate_round

    def _spy_agg(job: dict, round_num: int) -> dict:
        agg_calls.append(round_num)
        return orig_agg(job, round_num)

    monkeypatch.setattr(routes_mod.FedAvgCoordinator, "aggregate_round", staticmethod(_spy_agg))

    # Stage Round 1 shard checkpoints and trigger concurrent completions
    _stage_round_outputs(1)
    fake_rmq.published.clear()

    async def _run_concurrent_round_1():
        req0 = TaskCompleteRequest(
            total_chunks=4,
            status="success",
            chunk_index=0,
            worker_id="gpu-node-0",
            execution_time_s=0.45,
            device="GPU (RTX 2050 #0)",
            round=1,
            num_samples=10,
            train_loss=0.55,
            train_acc=0.75,
        )
        req1 = TaskCompleteRequest(
            total_chunks=4,
            status="success",
            chunk_index=1,
            worker_id="gpu-node-1",
            execution_time_s=0.45,
            device="GPU (RTX 2050 #1)",
            round=1,
            num_samples=10,
            train_loss=0.55,
            train_acc=0.75,
        )
        return await asyncio.gather(
            routes_mod.task_complete(job_id, req0),
            routes_mod.task_complete(job_id, req1),
        )

    r1_results = asyncio.run(_run_concurrent_round_1())
    assert len(r1_results) == 2
    assert agg_calls == [1]
    assert len(fake_rmq.published) == 2
    assert all(item["task"]["round"] == 2 for item in fake_rmq.published)
    assert all(
        item["task"]["global_weights_url"] == f"minio://daemon-jobs/{job_id}/rounds/round_1/global_model.pt"
        for item in fake_rmq.published
    )

    stored_after_r1 = asyncio.run(fake_db.db.jobs.find_one({"job_id": job_id}))
    assert stored_after_r1["current_round"] == 2
    assert stored_after_r1["round_completed_chunks"] == 0
    assert len(stored_after_r1["round_history"]) == 1

    # Stale Round 1 callback must be ignored cleanly
    stale_resp = client.post(
        f"/api/v1/jobs/{job_id}/task_complete",
        json={
            "total_chunks": 4,
            "status": "success",
            "chunk_index": 0,
            "worker_id": "gpu-node-late",
            "round": 1,
        },
    )
    assert stale_resp.status_code == 200
    assert stale_resp.json()["status"] == "ignored_stale_round"
    assert stale_resp.json()["current_round"] == 2

    # Stage Round 2 outputs and complete both shards concurrently
    _stage_round_outputs(2)

    async def _run_concurrent_round_2():
        req0 = TaskCompleteRequest(
            total_chunks=4,
            status="success",
            chunk_index=0,
            worker_id="gpu-node-0",
            execution_time_s=0.45,
            device="GPU (RTX 2050 #0)",
            round=2,
            num_samples=10,
            train_loss=0.40,
            train_acc=0.90,
        )
        req1 = TaskCompleteRequest(
            total_chunks=4,
            status="success",
            chunk_index=1,
            worker_id="gpu-node-1",
            execution_time_s=0.45,
            device="GPU (RTX 2050 #1)",
            round=2,
            num_samples=10,
            train_loss=0.40,
            train_acc=0.90,
        )
        return await asyncio.gather(
            routes_mod.task_complete(job_id, req0),
            routes_mod.task_complete(job_id, req1),
        )

    asyncio.run(_run_concurrent_round_2())
    assert agg_calls == [1, 2]

    final_job = asyncio.run(fake_db.db.jobs.find_one({"job_id": job_id}))
    assert final_job["status"] == "completed"
    assert final_job["progress"] == 100
    assert final_job["stitched"] is True
    assert len(final_job["round_history"]) == 2

    master_zip_key = f"{job_id}/results/{job_id}_master_results.zip"
    assert master_zip_key in fake_storage.objects
    with zipfile.ZipFile(io.BytesIO(fake_storage.objects[master_zip_key]), "r") as zf:
        assert {"model.pt", "preprocessor.json", "training_report.json", "MANIFEST.json"} <= set(zf.namelist())

    report_resp = client.get(f"/api/v1/jobs/{job_id}/report.json")
    assert report_resp.status_code == 200
    report = report_resp.json()
    assert report["training_mode"] == "preset"
    assert report["preset"] == "tabular_classifier"
    assert report["total_rounds"] == 2
    assert len(report["round_history"]) == 2
    assert set(report["gpus_used"]) == {"GPU (RTX 2050 #0)", "GPU (RTX 2050 #1)"}
