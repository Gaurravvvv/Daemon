import asyncio
import copy
import io
import json
import os
import sys
import zipfile

import pytest

torch = pytest.importorskip("torch")

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))

import core.aggregator as agg_mod
from core.aggregator import StateAggregator, monitor_jobs
from core.fedavg import FedAvgCoordinator, fedavg_state_dicts
from services.database import db
from services.storage import storage as orch_storage


class _FakeJobsCollection:
    def __init__(self, docs: list):
        self.docs = [copy.deepcopy(d) for d in docs]

    @staticmethod
    def _matches(doc: dict, query: dict) -> bool:
        for key, cond in query.items():
            val = doc.get(key)
            if isinstance(cond, dict) and "$ne" in cond:
                if val == cond["$ne"]:
                    return False
            elif val != cond:
                return False
        return True

    async def find_one(self, query: dict):
        for doc in self.docs:
            if self._matches(doc, query):
                return copy.deepcopy(doc)
        return None

    async def update_one(self, query: dict, update: dict):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                return

    async def find_one_and_update(self, query: dict, update: dict, return_document: bool = False):
        for doc in self.docs:
            if not self._matches(doc, query):
                continue
            before = copy.deepcopy(doc)
            if "$set" in update:
                doc.update(copy.deepcopy(update["$set"]))
            return copy.deepcopy(doc) if return_document else before
        return None


class _FakeEventsCollection:
    def __init__(self):
        self.events = []

    async def insert_one(self, event: dict):
        self.events.append(dict(event))


class _FakeDB:
    def __init__(self, docs: list):
        self.jobs = _FakeJobsCollection(docs)
        self.job_events = _FakeEventsCollection()


def test_fedavg_weighted_float_and_int64_buffers():
    sd1 = {
        "linear.weight": torch.tensor([[1.0, 3.0], [5.0, 7.0]], dtype=torch.float32),
        "bn.num_batches_tracked": torch.tensor(5, dtype=torch.int64),
        "mask": torch.tensor([True, False], dtype=torch.bool),
    }
    sd2 = {
        "linear.weight": torch.tensor([[5.0, 7.0], [9.0, 11.0]], dtype=torch.float32),
        "bn.num_batches_tracked": torch.tensor(12, dtype=torch.int64),
        "mask": torch.tensor([False, True], dtype=torch.bool),
    }

    avg = fedavg_state_dicts([(10, sd1), (30, sd2)])
    expected_w = torch.tensor([[4.0, 6.0], [8.0, 10.0]], dtype=torch.float32)
    assert torch.allclose(avg["linear.weight"], expected_w)
    assert avg["linear.weight"].dtype == torch.float32
    assert avg["bn.num_batches_tracked"].dtype == torch.int64
    assert int(avg["bn.num_batches_tracked"].item()) == 5
    assert avg["mask"].dtype == torch.bool

    equal_avg = fedavg_state_dicts([(0, sd1), (0, sd2)])
    assert torch.allclose(equal_avg["linear.weight"], torch.tensor([[3.0, 5.0], [7.0, 9.0]]))

    with pytest.raises(ValueError):
        fedavg_state_dicts([])

    with pytest.raises(ValueError):
        fedavg_state_dicts([(1, {"a": torch.tensor([1.0])}), (1, {"b": torch.tensor([1.0])})])


def test_state_aggregator_preset_and_custom_zips():
    orig_upload_bytes = orch_storage.upload_bytes
    orig_list_results = orch_storage.list_results
    orig_download_file = orch_storage.download_file
    orig_db = db.db
    orig_agg_db = agg_mod.db
    orig_agg_storage = agg_mod.storage

    try:
        minio_objects = {}

        def mock_upload_bytes(data: bytes, object_name: str, content_type: str = "application/octet-stream") -> str:
            minio_objects[object_name] = data
            return f"minio://daemon-jobs/{object_name}"

        def mock_list_results(job_id: str) -> list:
            prefix = f"{job_id}/results/"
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
        agg_mod.storage = orch_storage

        pt_buf = io.BytesIO()
        torch.save({"fc.weight": torch.tensor([[0.25, -0.5]])}, pt_buf)
        pt_bytes = pt_buf.getvalue()

        preset_job_id = "job-preset-zip"
        custom_job_id = "job-custom-zip"

        minio_objects[f"{preset_job_id}/rounds/round_2/global_model.pt"] = pt_bytes
        minio_objects[f"{preset_job_id}/dataset/preprocessor.json"] = json.dumps(
            {"preset": "tabular_classifier", "input_dim": 2, "num_classes": 2}
        ).encode("utf-8")
        minio_objects[f"{custom_job_id}/rounds/round_1/global_model.pt"] = pt_bytes

        preset_doc = {
            "job_id": preset_job_id,
            "job_name": "Preset Training",
            "job_type": "model_training",
            "training_mode": "preset",
            "preset": "tabular_classifier",
            "current_round": 2,
            "total_rounds": 2,
            "total_chunks": 4,
            "completed_chunks": 4,
            "preprocessor_url": f"minio://daemon-jobs/{preset_job_id}/dataset/preprocessor.json",
            "latest_global_weights_url": f"minio://daemon-jobs/{preset_job_id}/rounds/round_2/global_model.pt",
            "round_history": [
                {"round": 1, "train_loss": 0.65, "val_loss": 0.61, "val_accuracy": 0.72, "samples": 40, "shards_succeeded": 2},
                {"round": 2, "train_loss": 0.35, "val_loss": 0.33, "val_accuracy": 0.88, "samples": 40, "shards_succeeded": 2},
            ],
            "workers_participated": ["gpu-node-1"],
            "worker_chunks": {"gpu-node-1": 4},
            "worker_times": {"gpu-node-1": 2.4},
            "chunk_details": [{"chunk_index": 0, "device": "GPU (NVIDIA GeForce RTX 2050)", "execution_time_s": 1.2}],
            "stitched": False,
        }
        custom_doc = {
            "job_id": custom_job_id,
            "job_name": "Custom Training",
            "job_type": "model_training",
            "training_mode": "custom",
            "preset": None,
            "current_round": 1,
            "total_rounds": 1,
            "total_chunks": 2,
            "completed_chunks": 2,
            "latest_global_weights_url": f"minio://daemon-jobs/{custom_job_id}/rounds/round_1/global_model.pt",
            "round_history": [
                {"round": 1, "train_loss": 0.42, "train_accuracy": 0.81, "samples": 20, "shards_succeeded": 2},
            ],
            "workers_participated": ["gpu-node-2"],
            "worker_chunks": {"gpu-node-2": 2},
            "worker_times": {"gpu-node-2": 1.5},
            "chunk_details": [{"chunk_index": 0, "device": "GPU (RTX 2050)", "execution_time_s": 0.75}],
            "stitched": False,
        }

        fake_db = _FakeDB([preset_doc, custom_doc])
        db.db = fake_db
        agg_mod.db = db

        asyncio.run(StateAggregator.stitch_results(preset_job_id))
        preset_zip_key = f"{preset_job_id}/results/{preset_job_id}_master_results.zip"
        assert preset_zip_key in minio_objects
        with zipfile.ZipFile(io.BytesIO(minio_objects[preset_zip_key]), "r") as zf:
            names = set(zf.namelist())
            assert names == {"model.pt", "preprocessor.json", "training_report.json", "MANIFEST.json"}
            loaded = torch.load(io.BytesIO(zf.read("model.pt")), map_location="cpu", weights_only=True)
            assert torch.allclose(loaded["fc.weight"], torch.tensor([[0.25, -0.5]]))
            report = json.loads(zf.read("training_report.json").decode("utf-8"))
            assert report["rounds_completed"] == 2
            assert report["gpus_used"] == ["GPU (NVIDIA GeForce RTX 2050)"]

        events_after_first = len(fake_db.job_events.events)
        # Second stitch call must atomically skip without overwriting or emitting a duplicate event
        minio_objects[preset_zip_key] = b"SENTINEL_UNTOUCHED"
        asyncio.run(StateAggregator.stitch_results(preset_job_id))
        assert minio_objects[preset_zip_key] == b"SENTINEL_UNTOUCHED"
        assert len(fake_db.job_events.events) == events_after_first

        asyncio.run(StateAggregator.stitch_results(custom_job_id))
        custom_zip_key = f"{custom_job_id}/results/{custom_job_id}_master_results.zip"
        assert custom_zip_key in minio_objects
        with zipfile.ZipFile(io.BytesIO(minio_objects[custom_zip_key]), "r") as zf:
            names = set(zf.namelist())
            assert names == {"trained_weights.pt", "training_report.json", "MANIFEST.json"}
            loaded = torch.load(io.BytesIO(zf.read("trained_weights.pt")), map_location="cpu", weights_only=True)
            assert torch.allclose(loaded["fc.weight"], torch.tensor([[0.25, -0.5]]))
            report = json.loads(zf.read("training_report.json").decode("utf-8"))
            assert report["training_mode"] == "custom"
            assert report["final_metrics"]["train_accuracy"] == 0.81
    finally:
        orch_storage.upload_bytes = orig_upload_bytes
        orch_storage.list_results = orig_list_results
        orch_storage.download_file = orig_download_file
        db.db = orig_db
        agg_mod.db = orig_agg_db
        agg_mod.storage = orig_agg_storage


def test_monitor_jobs_skips_unfinished_training_rounds():
    orig_db = db.db
    orig_agg_db = agg_mod.db
    orig_redis = agg_mod.redis_manager
    orig_stitch = agg_mod.StateAggregator.stitch_results
    orig_sleep = agg_mod.asyncio.sleep

    class _FakeCursor:
        def __init__(self, docs: list):
            self._docs = docs

        def __aiter__(self):
            self._iter = iter(self._docs)
            return self

        async def __anext__(self):
            try:
                return next(self._iter)
            except StopIteration as exc:
                raise StopAsyncIteration from exc

    class _FakeWorkers:
        def find(self, query: dict = None):
            return _FakeCursor([])

    class _MonitorDB(_FakeDB):
        def __init__(self, docs: list):
            super().__init__(docs)
            self.workers = _FakeWorkers()

        def find_jobs(self, query: dict):
            matched = [d for d in self.jobs.docs if d.get("status") == query.get("status")]
            return _FakeCursor(matched)

    class _FakeJobsWithFind(_FakeJobsCollection):
        def find(self, query: dict = None, projection: dict = None):
            matched = [copy.deepcopy(d) for d in self.docs if self._matches(d, query or {})]
            return _FakeCursor(matched)

    class _FakeRedis:
        def connect(self):
            pass

        def get_active_workers(self):
            return []

    stitched_calls = []

    async def _spy_stitch(jid: str):
        stitched_calls.append(jid)

    async def _stop_after_one_pass(_seconds: float):
        raise asyncio.CancelledError()

    try:
        fake_db = _MonitorDB([
            {
                "job_id": "job-r1-unfinished",
                "job_type": "model_training",
                "status": "processing",
                "current_round": 1,
                "total_rounds": 3,
                "total_chunks": 2,
                "completed_chunks": 2,
                "stitched": False,
            },
            {
                "job_id": "job-r3-finished",
                "job_type": "model_training",
                "status": "processing",
                "current_round": 3,
                "total_rounds": 3,
                "total_chunks": 6,
                "completed_chunks": 6,
                "stitched": False,
            },
        ])
        fake_db.jobs = _FakeJobsWithFind(fake_db.jobs.docs)
        db.db = fake_db
        agg_mod.db = db
        agg_mod.redis_manager = _FakeRedis()
        agg_mod.StateAggregator.stitch_results = staticmethod(_spy_stitch)
        agg_mod.asyncio.sleep = _stop_after_one_pass

        with pytest.raises(asyncio.CancelledError):
            asyncio.run(monitor_jobs())

        assert stitched_calls == ["job-r3-finished"]
    finally:
        db.db = orig_db
        agg_mod.db = orig_agg_db
        agg_mod.redis_manager = orig_redis
        agg_mod.StateAggregator.stitch_results = orig_stitch
        agg_mod.asyncio.sleep = orig_sleep
