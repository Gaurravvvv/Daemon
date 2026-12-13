import asyncio
import copy
import io
import json
import math
import os
import shutil
import sys
import tempfile
import zipfile

import pytest

torch = pytest.importorskip("torch")

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))
sys.path.insert(0, os.path.join(BASE_DIR, "worker"))

import core.aggregator as agg_mod
import core.fedavg as fedavg_mod
import core.training_splitter as training_splitter_mod
from core.aggregator import StateAggregator
from core.fedavg import FedAvgCoordinator
from core.nn_presets import build_preset_model
from core.training_splitter import TrainingSplitter
from services.database import db
from services.storage import storage as orch_storage
from strategies.model_training import ModelTrainingStrategy


class _InMemoryS3Client:
    """In-memory S3 client backed by the shared minio_objects dictionary."""

    def __init__(self, objects_map: dict, bucket_name: str = "daemon-jobs") -> None:
        self.objects_map = objects_map
        self.bucket_name = bucket_name

    def download_file(self, bucket: str, object_name: str, file_path: str) -> None:
        if object_name not in self.objects_map:
            raise FileNotFoundError(f"Missing mock object: {bucket}/{object_name}")
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        with open(file_path, "wb") as fh:
            fh.write(self.objects_map[object_name])

    def upload_file(self, file_path: str, bucket: str, object_name: str) -> None:
        with open(file_path, "rb") as fh:
            self.objects_map[object_name] = fh.read()


class _FakeJobsCollection:
    def __init__(self, initial_job: dict):
        self.jobs = {initial_job["job_id"]: copy.deepcopy(initial_job)}

    async def find_one(self, query: dict):
        doc = self.jobs.get(query.get("job_id"))
        return copy.deepcopy(doc) if doc else None

    async def update_one(self, query: dict, update: dict):
        doc = self.jobs.get(query.get("job_id"))
        if doc and "$set" in update:
            doc.update(copy.deepcopy(update["$set"]))

    async def find_one_and_update(self, query: dict, update: dict, return_document: bool = False):
        doc = self.jobs.get(query.get("job_id"))
        if not doc:
            return None
        for key, cond in query.items():
            if isinstance(cond, dict) and "$ne" in cond:
                if doc.get(key) == cond["$ne"]:
                    return None
            elif doc.get(key) != cond:
                return None
        before = copy.deepcopy(doc)
        if "$set" in update:
            doc.update(copy.deepcopy(update["$set"]))
        return copy.deepcopy(doc) if return_document else before


class _FakeEventsCollection:
    def __init__(self):
        self.events = []

    async def insert_one(self, event: dict):
        self.events.append(dict(event))


class _FakeDB:
    def __init__(self, initial_job: dict):
        self.jobs = _FakeJobsCollection(initial_job)
        self.job_events = _FakeEventsCollection()


def test_model_training_two_round_fedavg_e2e():
    test_dir = tempfile.mkdtemp(prefix="daemon_test_train_e2e_")
    job_id = "job-e2e-train-301"

    orig_upload_bytes = orch_storage.upload_bytes
    orig_list_results = orch_storage.list_results
    orig_download_file = orch_storage.download_file
    orig_splitter_storage = training_splitter_mod.storage
    orig_fedavg_storage = fedavg_mod.storage
    orig_agg_storage = agg_mod.storage
    orig_db = db.db
    orig_agg_db = agg_mod.db
    orig_get_s3 = ModelTrainingStrategy._get_s3_client

    try:
        minio_objects = {}

        def mock_upload_bytes(data: bytes, object_name: str, content_type: str = "application/octet-stream") -> str:
            minio_objects[object_name] = data
            return f"minio://daemon-jobs/{object_name}"

        def mock_list_results(target_job_id: str) -> list:
            prefix = f"{target_job_id}/results/"
            return [
                {"key": k, "filename": k.split("/")[-1], "size": len(v)}
                for k, v in minio_objects.items()
                if k.startswith(prefix)
            ]

        def mock_download_file(object_key: str) -> bytes:
            if object_key not in minio_objects:
                raise KeyError(object_key)
            return minio_objects[object_key]

        orch_storage.upload_bytes = mock_upload_bytes
        orch_storage.list_results = mock_list_results
        orch_storage.download_file = mock_download_file
        training_splitter_mod.storage = orch_storage
        fedavg_mod.storage = orch_storage
        agg_mod.storage = orch_storage
        ModelTrainingStrategy._get_s3_client = staticmethod(lambda: _InMemoryS3Client(minio_objects))

        # Build a clean 30-row CSV dataset with separable numeric/categorical signals
        csv_path = os.path.join(test_dir, "tabular_30.csv")
        rows = ["num_a,num_b,tier,target"]
        for idx in range(30):
            if idx % 2 == 0:
                rows.append(f"{0.1 + (idx % 5) * 0.05:.3f},{0.2:.3f},low,class_a")
            else:
                rows.append(f"{1.5 + (idx % 5) * 0.05:.3f},{1.8:.3f},high,class_b")
        with open(csv_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(rows) + "\n")

        rules = {
            "training_mode": "preset",
            "preset": "tabular_classifier",
            "target_column": "target",
            "rounds": 2,
            "local_epochs": 2,
            "batch_size": 8,
            "learning_rate": 0.01,
            "val_split_ratio": 0.15,
        }

        split_out = TrainingSplitter.partition_training_data(
            job_id=job_id,
            file_path=csv_path,
            split_count=2,
            rules=rules,
            compute_mode="cpu_only",
        )
        assert split_out["total_rounds"] == 2
        assert split_out["shards_per_round"] == 2
        assert split_out["total_chunks"] == 4
        assert len(split_out["tasks"]) == 2

        job_state = {
            "job_id": job_id,
            "job_name": "E2E Tabular FedAvg",
            "job_type": "model_training",
            "status": "processing",
            "training_mode": "preset",
            "preset": "tabular_classifier",
            "total_rounds": 2,
            "current_round": 1,
            "shards_per_round": 2,
            "total_chunks": 4,
            "completed_chunks": 0,
            "preprocessor_url": split_out["preprocessor_url"],
            "val_split_url": split_out["val_split_url"],
            "shard_manifest_template": split_out["shard_manifest_template"],
            "rules": rules,
            "round_history": [],
            "workers_participated": ["worker-e2e-1", "worker-e2e-2"],
            "worker_chunks": {"worker-e2e-1": 2, "worker-e2e-2": 2},
            "worker_times": {},
            "chunk_details": [],
            "stitched": False,
        }

        # Round 1 execution on both worker shards
        for task in split_out["tasks"]:
            res = ModelTrainingStrategy.execute(task)
            assert res["status"] == "success"
            assert res["round"] == 1
            job_state["completed_chunks"] += 1
            job_state["chunk_details"].append(
                {"chunk_index": task["chunk_index"], "round": 1, "device": res["device"], "execution_time_s": res["duration"]}
            )

        agg_r1 = FedAvgCoordinator.aggregate_round(job_state, 1)
        assert agg_r1["round_entry"]["round"] == 1
        assert math.isfinite(agg_r1["round_entry"]["val_loss"])
        assert 0.0 <= agg_r1["round_entry"]["val_accuracy"] <= 1.0
        job_state["round_history"].append(agg_r1["round_entry"])
        job_state["latest_global_weights_url"] = agg_r1["global_weights_url"]
        job_state["current_round"] = 2

        # Round 2 execution carrying Round 1 global_weights_url
        r2_tasks = [
            {
                **t,
                "task_id": f"{job_id}-r2-task-{t['chunk_index']}",
                "round": 2,
                "global_weights_url": agg_r1["global_weights_url"],
            }
            for t in split_out["tasks"]
        ]
        for task in r2_tasks:
            res = ModelTrainingStrategy.execute(task)
            assert res["status"] == "success"
            assert res["round"] == 2
            job_state["completed_chunks"] += 1
            job_state["chunk_details"].append(
                {"chunk_index": task["chunk_index"], "round": 2, "device": res["device"], "execution_time_s": res["duration"]}
            )

        agg_r2 = FedAvgCoordinator.aggregate_round(job_state, 2)
        assert agg_r2["round_entry"]["round"] == 2
        assert math.isfinite(agg_r2["round_entry"]["val_loss"])
        job_state["round_history"].append(agg_r2["round_entry"])
        job_state["latest_global_weights_url"] = agg_r2["global_weights_url"]

        fake_db = _FakeDB(job_state)
        db.db = fake_db
        agg_mod.db = db

        asyncio.run(StateAggregator.stitch_results(job_id))

        master_key = f"{job_id}/results/{job_id}_master_results.zip"
        assert master_key in minio_objects
        with zipfile.ZipFile(io.BytesIO(minio_objects[master_key]), "r") as zf:
            names = set(zf.namelist())
            assert {"model.pt", "preprocessor.json", "training_report.json", "MANIFEST.json"} <= names

            loaded_preproc = json.loads(zf.read("preprocessor.json").decode("utf-8"))
            loaded_sd = torch.load(io.BytesIO(zf.read("model.pt")), map_location="cpu", weights_only=True)
            rebuilt_model = build_preset_model("tabular_classifier", loaded_preproc)
            rebuilt_model.load_state_dict(loaded_sd, strict=True)

            report = json.loads(zf.read("training_report.json").decode("utf-8"))
            assert report["rounds_completed"] == 2
            assert len(report["round_history"]) == 2
            assert report["round_history"][0]["round"] == 1
            assert report["round_history"][1]["round"] == 2
    finally:
        orch_storage.upload_bytes = orig_upload_bytes
        orch_storage.list_results = orig_list_results
        orch_storage.download_file = orig_download_file
        training_splitter_mod.storage = orig_splitter_storage
        fedavg_mod.storage = orig_fedavg_storage
        agg_mod.storage = orig_agg_storage
        db.db = orig_db
        agg_mod.db = orig_agg_db
        ModelTrainingStrategy._get_s3_client = orig_get_s3
        shutil.rmtree(test_dir, ignore_errors=True)
