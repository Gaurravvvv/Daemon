import asyncio
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT_DIR / "orchestrator"
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

from api import routes as routes_mod  # noqa: E402
from core import aggregator as agg_mod  # noqa: E402
from core import coordinator_tasks as coord_tasks_mod  # noqa: E402
from core import fedavg as fedavg_mod  # noqa: E402
from core.config import reset_settings_cache  # noqa: E402
from models.schemas import TaskCompleteRequest  # noqa: E402
import coordinator_main  # noqa: E402


class _FakeCollection:
    def __init__(self, key_field: str = "job_id") -> None:
        self.key_field = key_field
        self.docs: List[Dict[str, Any]] = []

    def _matches(self, doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
        for k, v in (query or {}).items():
            val = doc.get(k)
            if isinstance(v, dict):
                if "$ne" in v and val == v["$ne"]:
                    return False
            elif val != v:
                return False
        return True

    async def find_one(self, query: Dict[str, Any]):
        for d in self.docs:
            if self._matches(d, query):
                return copy.deepcopy(d)
        return None

    async def insert_one(self, doc: Dict[str, Any]):
        stored = copy.deepcopy(doc)
        stored.setdefault("_id", f"oid-{len(self.docs) + 1}")
        self.docs.append(stored)

    async def update_one(self, query: Dict[str, Any], update: Dict[str, Any]):
        for d in self.docs:
            if not self._matches(d, query):
                continue
            if "$set" in update:
                d.update(copy.deepcopy(update["$set"]))
            if "$push" in update:
                for k, v in update["$push"].items():
                    d.setdefault(k, []).append(copy.deepcopy(v))
            return

    async def find_one_and_update(self, query: Dict[str, Any], update: Dict[str, Any], return_document: bool = False):
        for d in self.docs:
            if not self._matches(d, query):
                continue
            if "$inc" in update:
                for k, v in update["$inc"].items():
                    if "." in k:
                        parent, child = k.split(".", 1)
                        d.setdefault(parent, {})
                        d[parent][child] = d[parent].get(child, 0) + v
                    else:
                        d[k] = d.get(k, 0) + v
            if "$addToSet" in update:
                for k, v in update["$addToSet"].items():
                    arr = d.setdefault(k, [])
                    if v not in arr:
                        arr.append(v)
            if "$push" in update:
                for k, v in update["$push"].items():
                    d.setdefault(k, []).append(copy.deepcopy(v))
            if "$set" in update:
                d.update(copy.deepcopy(update["$set"]))
            if "$unset" in update:
                for k in update["$unset"]:
                    if "." in k:
                        parent, child = k.split(".", 1)
                        if isinstance(d.get(parent), dict):
                            d[parent].pop(child, None)
            return copy.deepcopy(d)
        return None


class _FakeDB:
    def __init__(self) -> None:
        self.jobs = _FakeCollection("job_id")
        self.workers = _FakeCollection("worker_id")
        self.job_events = _FakeCollection("_id")


class _FakeDBWrapper:
    def __init__(self) -> None:
        self.db = _FakeDB()


class _MemoryStorage:
    def __init__(self) -> None:
        self.objects: Dict[str, bytes] = {}

    def upload_bytes(self, data: bytes, object_name: str, content_type: str = "application/octet-stream") -> str:
        self.objects[object_name] = data
        return f"minio://daemon-jobs/{object_name}"

    def upload_file_path(self, file_path: str, object_name: str, content_type: str = "application/octet-stream") -> str:
        with open(file_path, "rb") as fh:
            self.objects[object_name] = fh.read()
        return f"minio://daemon-jobs/{object_name}"

    def download_file(self, object_name: str) -> bytes:
        return self.objects[object_name]

    def list_results(self, job_id: str) -> List[Dict[str, Any]]:
        prefix = f"{job_id}/results/"
        return [{"key": k, "filename": k.split("/")[-1], "size": len(v)} for k, v in self.objects.items() if k.startswith(prefix)]

    def generate_presigned_get(self, object_name: str, expires: int = 3600) -> str:
        return f"https://s3.example.com/get/{object_name}"

    def generate_presigned_put(self, object_name: str, expires: int = 3600) -> str:
        return f"https://s3.example.com/put/{object_name}"


class _FakeCoordinatorRabbitMQ:
    def __init__(self) -> None:
        self.pool_tasks: List[Dict[str, Any]] = []
        self.coordinator_tasks: List[Dict[str, Any]] = []

    def publish_tasks(self, pool_id: str, tasks: List[Dict[str, Any]]) -> None:
        for t in tasks:
            self.pool_tasks.append({"pool_id": pool_id, "task": t})

    def publish_task(self, pool_id: str, task_payload: Dict[str, Any]) -> None:
        self.pool_tasks.append({"pool_id": pool_id, "task": task_payload})

    def publish_coordinator_task(self, task_payload: Dict[str, Any]) -> None:
        self.coordinator_tasks.append(copy.deepcopy(task_payload))


def test_api_entrypoint_imports_zero_torch_in_subprocess():
    env = dict(os.environ)
    env["ORCHESTRATOR_ROLE"] = "api"
    code = (
        "import sys; sys.path.insert(0, r'" + str(ORCH_DIR) + "'); "
        "import api_main; "
        "assert 'torch' not in sys.modules, 'torch unexpectedly imported by api_main'; "
        "print('ZERO_TORCH_API_OK')"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert "ZERO_TORCH_API_OK" in proc.stdout


def test_coordinator_healthz_endpoint():
    client = TestClient(coordinator_main.app)
    res = client.get("/healthz")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["service"] == "orchestrator-coordinator"


def test_async_microservice_handoff_for_stitch_and_fedavg(monkeypatch):
    monkeypatch.setenv("DAEMON_ENV", "development")
    monkeypatch.setenv("ORCHESTRATOR_ROLE", "api")
    monkeypatch.setenv("COORDINATOR_ASYNC_DISPATCH", "true")
    reset_settings_cache()

    fake_db = _FakeDBWrapper()
    fake_storage = _MemoryStorage()
    fake_rmq = _FakeCoordinatorRabbitMQ()

    monkeypatch.setattr(routes_mod, "db", fake_db)
    monkeypatch.setattr(agg_mod, "db", fake_db)
    monkeypatch.setattr(coord_tasks_mod, "db", fake_db)
    monkeypatch.setattr(routes_mod, "storage", fake_storage)
    monkeypatch.setattr(agg_mod, "storage", fake_storage)
    monkeypatch.setattr(fedavg_mod, "storage", fake_storage)
    monkeypatch.setattr(coord_tasks_mod, "storage", fake_storage)
    monkeypatch.setattr(routes_mod, "rabbitmq_client", fake_rmq)
    monkeypatch.setattr(coord_tasks_mod, "rabbitmq_client", fake_rmq)

    # 1. Non-training job in API mode enqueues stitch_job onto coordinator_tasks without blocking
    csv_job_id = "job-ms-csv-1"
    asyncio.run(
        fake_db.db.jobs.insert_one(
            {
                "job_id": csv_job_id,
                "job_name": "MS CSV",
                "job_type": "csv_cleaning",
                "status": "processing",
                "total_chunks": 1,
                "completed_chunks": 0,
                "failed_chunks": 0,
                "stitched": False,
            }
        )
    )
    fake_storage.upload_bytes(b"id,val\n1,ok\n", f"{csv_job_id}/results/cleaned_chunk_0.csv")
    fake_storage.upload_bytes(json.dumps({"input_rows": 1, "duration_seconds": 0.1}).encode("utf-8"), f"{csv_job_id}/results/audit_chunk_0.json")

    res = asyncio.run(
        routes_mod.task_complete(
            csv_job_id,
            TaskCompleteRequest(total_chunks=1, status="success", chunk_index=0, worker_id="cpu-w1", execution_time_s=0.1),
        )
    )
    assert res["status"] == "success"
    assert len(fake_rmq.coordinator_tasks) == 1
    assert fake_rmq.coordinator_tasks[0] == {"action": "stitch_job", "job_id": csv_job_id}
    assert f"{csv_job_id}/results/{csv_job_id}_master_results.zip" not in fake_storage.objects

    # Coordinator consumes the stitch_job message and produces the master ZIP
    coord_res = asyncio.run(coord_tasks_mod.handle_coordinator_payload(fake_rmq.coordinator_tasks.pop(0)))
    assert coord_res["status"] == "stitched"
    zip_key = f"{csv_job_id}/results/{csv_job_id}_master_results.zip"
    assert zip_key in fake_storage.objects
    with zipfile.ZipFile(io.BytesIO(fake_storage.objects[zip_key]), "r") as zf:
        assert f"cleaned_master_{csv_job_id}.csv" in zf.namelist()

    # 2. Training round in API mode enqueues aggregate_round -> coordinator executes FedAvg & dispatches Round 2
    import torch

    train_job_id = "job-ms-train-1"
    w1_buf = io.BytesIO()
    torch.save({"w": torch.tensor([2.0, 4.0])}, w1_buf)
    w2_buf = io.BytesIO()
    torch.save({"w": torch.tensor([4.0, 8.0])}, w2_buf)
    fake_storage.upload_bytes(w1_buf.getvalue(), f"{train_job_id}/rounds/round_1/weights_chunk_0.pt")
    fake_storage.upload_bytes(w2_buf.getvalue(), f"{train_job_id}/rounds/round_1/weights_chunk_1.pt")

    asyncio.run(
        fake_db.db.jobs.insert_one(
            {
                "job_id": train_job_id,
                "job_name": "MS FedAvg",
                "job_type": "model_training",
                "pool_id": "private_cluster_01",
                "training_mode": "custom",
                "status": "processing",
                "total_chunks": 4,
                "shards_per_round": 2,
                "total_rounds": 2,
                "current_round": 1,
                "completed_chunks": 0,
                "round_completed_chunks": 0,
                "round_failed_chunks": 0,
                "shard_manifest_template": [
                    {"chunk_index": 0, "raw_data_url": f"minio://daemon-jobs/{train_job_id}/shards/chunk_0.csv", "sample_count": 10},
                    {"chunk_index": 1, "raw_data_url": f"minio://daemon-jobs/{train_job_id}/shards/chunk_1.csv", "sample_count": 10},
                ],
                "stitched": False,
            }
        )
    )

    asyncio.run(
        routes_mod.task_complete(
            train_job_id,
            TaskCompleteRequest(total_chunks=4, status="success", chunk_index=0, worker_id="gpu-1", round=1, num_samples=10, train_loss=0.4, train_acc=0.8),
        )
    )
    asyncio.run(
        routes_mod.task_complete(
            train_job_id,
            TaskCompleteRequest(total_chunks=4, status="success", chunk_index=1, worker_id="gpu-2", round=1, num_samples=10, train_loss=0.3, train_acc=0.9),
        )
    )
    assert len(fake_rmq.coordinator_tasks) == 1
    assert fake_rmq.coordinator_tasks[0] == {"action": "aggregate_round", "job_id": train_job_id, "round": 1}

    agg_res = asyncio.run(coord_tasks_mod.handle_coordinator_payload(fake_rmq.coordinator_tasks.pop(0)))
    assert agg_res["status"] == "dispatched_next_round"
    assert agg_res["next_round"] == 2
    assert len(fake_rmq.pool_tasks) == 2
    assert fake_rmq.pool_tasks[0]["pool_id"] == "private_cluster_01"
    assert fake_rmq.pool_tasks[0]["task"]["round"] == 2
