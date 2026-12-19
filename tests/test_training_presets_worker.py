import io
import json
import math
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock
import zipfile

from PIL import Image
import pytest

torch = pytest.importorskip("torch")

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "worker"))

import consumer as worker_consumer
from strategies.model_training import ModelTrainingStrategy


class _InMemoryS3Client:
    """In-memory S3 mock implementing download_file and upload_file over a shared bucket dict."""

    def __init__(self, buckets: dict) -> None:
        self.buckets = buckets

    def download_file(self, bucket: str, object_name: str, file_path: str) -> None:
        key = f"{bucket}/{object_name}"
        if key not in self.buckets:
            raise FileNotFoundError(f"Mock MinIO object not found: {key}")
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        with open(file_path, "wb") as fh:
            fh.write(self.buckets[key])

    def upload_file(self, file_path: str, bucket: str, object_name: str) -> None:
        with open(file_path, "rb") as fh:
            self.buckets[f"{bucket}/{object_name}"] = fh.read()


def _run_with_mock_s3(buckets: dict, task_payload: dict) -> dict:
    orig_get_s3 = ModelTrainingStrategy._get_s3_client
    ModelTrainingStrategy._get_s3_client = staticmethod(lambda: _InMemoryS3Client(buckets))
    try:
        return ModelTrainingStrategy.execute(task_payload)
    finally:
        ModelTrainingStrategy._get_s3_client = orig_get_s3


def test_tabular_classifier_round_1_and_round_2_resume():
    buckets = {}
    job_id = "job-tab-cls"
    preprocessor = {
        "preset": "tabular_classifier",
        "format": "csv",
        "target_column": "label",
        "feature_columns": ["f1", "f2", "cat"],
        "numeric_columns": ["f1", "f2"],
        "categorical_columns": ["cat"],
        "num_stats": {
            "f1": {"mean": 0.5, "std": 0.5, "fill": 0.5},
            "f2": {"mean": 1.0, "std": 1.0, "fill": 1.0},
        },
        "cat_vocabs": {"cat": {"<UNK>": 0, "red": 1, "blue": 2}},
        "input_dim": 5,
        "class_to_idx": {"no": 0, "yes": 1},
        "idx_to_class": {"0": "no", "1": "yes"},
        "num_classes": 2,
    }
    csv_lines = [
        "f1,f2,cat,label",
        "0.1,0.2,red,no",
        "0.2,0.3,red,no",
        "0.9,1.8,blue,yes",
        "1.0,2.0,blue,yes",
        "0.15,0.25,red,no",
        "0.95,1.9,blue,yes",
    ]
    buckets[f"daemon-jobs/{job_id}/dataset/preprocessor.json"] = json.dumps(preprocessor).encode("utf-8")
    buckets[f"daemon-jobs/{job_id}/shards/chunk_0.csv"] = ("\n".join(csv_lines) + "\n").encode("utf-8")

    r1_payload = {
        "task_id": f"{job_id}-r1-task-0",
        "job_id": job_id,
        "chunk_index": 0,
        "round": 1,
        "compute_mode": "cpu_only",
        "training_mode": "preset",
        "preset": "tabular_classifier",
        "raw_data_url": f"minio://daemon-jobs/{job_id}/shards/chunk_0.csv",
        "preprocessor_url": f"minio://daemon-jobs/{job_id}/dataset/preprocessor.json",
        "global_weights_url": None,
        "rules": {"local_epochs": 2, "batch_size": 4, "learning_rate": 0.01},
    }
    res1 = _run_with_mock_s3(buckets, r1_payload)

    assert res1["status"] == "success"
    assert res1["round"] == 1
    assert res1["sample_count"] == 6
    assert math.isfinite(res1["loss"])
    assert 0.0 <= res1["accuracy"] <= 1.0

    w1_key = f"daemon-jobs/{job_id}/rounds/round_1/weights_chunk_0.pt"
    m1_key = f"daemon-jobs/{job_id}/rounds/round_1/metrics_chunk_0.json"
    assert w1_key in buckets and m1_key in buckets

    loaded_sd1 = torch.load(io.BytesIO(buckets[w1_key]), map_location="cpu", weights_only=True)
    assert isinstance(loaded_sd1, dict) and len(loaded_sd1) > 0
    metrics1 = json.loads(buckets[m1_key].decode("utf-8"))
    assert metrics1["sample_count"] == 6
    assert metrics1["loss"] == res1["loss"]
    assert metrics1["accuracy"] == res1["accuracy"]

    # Stage Round 1 weights as global_model.pt for Round 2
    buckets[f"daemon-jobs/{job_id}/rounds/round_1/global_model.pt"] = buckets[w1_key]

    r2_payload = {
        **r1_payload,
        "task_id": f"{job_id}-r2-task-0",
        "round": 2,
        "global_weights_url": f"minio://daemon-jobs/{job_id}/rounds/round_1/global_model.pt",
    }
    res2 = _run_with_mock_s3(buckets, r2_payload)
    assert res2["status"] == "success"
    assert res2["round"] == 2
    w2_key = f"daemon-jobs/{job_id}/rounds/round_2/weights_chunk_0.pt"
    m2_key = f"daemon-jobs/{job_id}/rounds/round_2/metrics_chunk_0.json"
    assert w2_key in buckets and m2_key in buckets
    loaded_sd2 = torch.load(io.BytesIO(buckets[w2_key]), map_location="cpu", weights_only=True)
    assert set(loaded_sd2.keys()) == set(loaded_sd1.keys())


def test_tabular_regressor_mse_execution():
    buckets = {}
    job_id = "job-tab-reg"
    preprocessor = {
        "preset": "tabular_regressor",
        "format": "csv",
        "target_column": "price",
        "numeric_columns": ["sqft", "rooms"],
        "categorical_columns": [],
        "num_stats": {
            "sqft": {"mean": 1000.0, "std": 500.0, "fill": 1000.0},
            "rooms": {"mean": 3.0, "std": 1.0, "fill": 3.0},
        },
        "cat_vocabs": {},
        "input_dim": 2,
        "target_mean": 250.0,
        "target_std": 50.0,
        "output_dim": 1,
    }
    csv_lines = [
        "sqft,rooms,price",
        "800,2,200",
        "1000,3,250",
        "1200,4,300",
        "1400,4,330",
    ]
    buckets[f"daemon-jobs/{job_id}/dataset/preprocessor.json"] = json.dumps(preprocessor).encode("utf-8")
    buckets[f"daemon-jobs/{job_id}/shards/chunk_0.csv"] = ("\n".join(csv_lines) + "\n").encode("utf-8")

    payload = {
        "task_id": f"{job_id}-r1-task-0",
        "job_id": job_id,
        "chunk_index": 0,
        "round": 1,
        "compute_mode": "any",
        "training_mode": "preset",
        "preset": "tabular_regressor",
        "raw_data_url": f"minio://daemon-jobs/{job_id}/shards/chunk_0.csv",
        "preprocessor_url": f"minio://daemon-jobs/{job_id}/dataset/preprocessor.json",
        "rules": {"local_epochs": 2, "batch_size": 2, "learning_rate": 0.005},
    }
    res = _run_with_mock_s3(buckets, payload)
    assert res["status"] == "success"
    assert res["accuracy"] is None
    assert math.isfinite(res["loss"])
    assert res["sample_count"] == 4
    w_key = f"daemon-jobs/{job_id}/rounds/round_1/weights_chunk_0.pt"
    sd = torch.load(io.BytesIO(buckets[w_key]), map_location="cpu", weights_only=True)
    assert len(sd) > 0


def test_text_classifier_shard_execution():
    buckets = {}
    job_id = "job-txt-cls"
    preprocessor = {
        "preset": "text_classifier",
        "format": "jsonl",
        "text_field": "text",
        "label_field": "label",
        "vocab": {
            "<PAD>": 0,
            "<UNK>": 1,
            "gpu": 2,
            "cuda": 3,
            "fast": 4,
            "slow": 5,
            "error": 6,
            "crash": 7,
        },
        "vocab_size": 8,
        "max_seq_len": 16,
        "class_to_idx": {"negative": 0, "positive": 1},
        "idx_to_class": {"0": "negative", "1": "positive"},
        "num_classes": 2,
    }
    records = [
        {"text": "gpu cuda fast", "label": "positive"},
        {"text": "fast gpu training", "label": "positive"},
        {"text": "slow error crash", "label": "negative"},
        {"text": "crash error slow", "label": "negative"},
    ]
    buckets[f"daemon-jobs/{job_id}/dataset/preprocessor.json"] = json.dumps(preprocessor).encode("utf-8")
    buckets[f"daemon-jobs/{job_id}/shards/chunk_0.jsonl"] = (
        "\n".join(json.dumps(r) for r in records) + "\n"
    ).encode("utf-8")

    payload = {
        "task_id": f"{job_id}-r1-task-0",
        "job_id": job_id,
        "chunk_index": 0,
        "round": 1,
        "compute_mode": "cpu_only",
        "training_mode": "preset",
        "preset": "text_classifier",
        "raw_data_url": f"minio://daemon-jobs/{job_id}/shards/chunk_0.jsonl",
        "preprocessor_url": f"minio://daemon-jobs/{job_id}/dataset/preprocessor.json",
        "rules": {"local_epochs": 2, "batch_size": 2, "learning_rate": 0.01},
    }
    res = _run_with_mock_s3(buckets, payload)
    assert res["status"] == "success"
    assert res["sample_count"] == 4
    assert math.isfinite(res["loss"])
    assert 0.0 <= res["accuracy"] <= 1.0
    w_key = f"daemon-jobs/{job_id}/rounds/round_1/weights_chunk_0.pt"
    m_key = f"daemon-jobs/{job_id}/rounds/round_1/metrics_chunk_0.json"
    assert w_key in buckets and m_key in buckets
    sd = torch.load(io.BytesIO(buckets[w_key]), map_location="cpu", weights_only=True)
    assert "fc.weight" in sd


def test_image_cnn_zip_shard_and_batch1_safety():
    buckets = {}
    job_id = "job-img-cls"
    preprocessor = {
        "preset": "image_classifier",
        "format": "zip",
        "image_size": 32,
        "channels": 3,
        "norm_mean": [0.485, 0.456, 0.406],
        "norm_std": [0.229, 0.224, 0.225],
        "class_to_idx": {"cat": 0, "dog": 1},
        "idx_to_class": {"0": "cat", "1": "dog"},
        "num_classes": 2,
    }

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for cls_name, color in (("cat", (220, 40, 40)), ("dog", (40, 40, 220))):
            img_buf = io.BytesIO()
            Image.new("RGB", (24, 24), color=color).save(img_buf, format="PNG")
            zf.writestr(f"{cls_name}/sample.png", img_buf.getvalue())

    buckets[f"daemon-jobs/{job_id}/dataset/preprocessor.json"] = json.dumps(preprocessor).encode("utf-8")
    buckets[f"daemon-jobs/{job_id}/shards/chunk_0.zip"] = zip_buf.getvalue()

    payload = {
        "task_id": f"{job_id}-r1-task-0",
        "job_id": job_id,
        "chunk_index": 0,
        "round": 1,
        "compute_mode": "cpu_only",
        "training_mode": "preset",
        "preset": "image_classifier",
        "raw_data_url": f"minio://daemon-jobs/{job_id}/shards/chunk_0.zip",
        "preprocessor_url": f"minio://daemon-jobs/{job_id}/dataset/preprocessor.json",
        "rules": {"local_epochs": 1, "batch_size": 1, "learning_rate": 0.005},
    }
    res = _run_with_mock_s3(buckets, payload)
    assert res["status"] == "success"
    assert res["sample_count"] == 2
    assert math.isfinite(res["loss"])
    assert 0.0 <= res["accuracy"] <= 1.0
    w_key = f"daemon-jobs/{job_id}/rounds/round_1/weights_chunk_0.pt"
    sd = torch.load(io.BytesIO(buckets[w_key]), map_location="cpu", weights_only=True)
    assert "classifier.2.weight" in sd


def test_consumer_training_telemetry_and_base_worker_requeue():
    cons = worker_consumer.TaskConsumer(
        pool_id="public_pool",
        orchestrator_url="http://localhost:8000",
        gpu_info={"has_gpu": True, "device_name": "Test GPU", "vram_gb": 4.0},
    )
    ch = MagicMock()
    method = SimpleNamespace(delivery_tag=99)
    payload = {
        "task_id": "train-task-1",
        "job_id": "job-train-cons",
        "chunk_index": 0,
        "total_chunks": 4,
        "round": 2,
        "job_type": "model_training",
        "compute_mode": "gpu_only",
        "raw_data_url": "minio://daemon-jobs/job-train-cons/shards/chunk_0.csv",
    }

    orig_strategy = worker_consumer.ModelTrainingStrategy
    orig_get = worker_consumer.requests.get
    orig_post = worker_consumer.requests.post
    orig_sleep = worker_consumer.time.sleep
    posted_complete = []
    emitted_events = []

    def mock_get(url, timeout=5):
        resp = MagicMock()
        resp.ok = True
        resp.json.return_value = {"status": "processing"}
        return resp

    def mock_post(url, json=None, timeout=5):
        if url.endswith("/events"):
            emitted_events.append(json)
        elif url.endswith("/task_complete"):
            posted_complete.append(json)
        resp = MagicMock()
        resp.ok = True
        resp.json.return_value = {"progress": 50}
        return resp

    worker_consumer.requests.get = mock_get
    worker_consumer.requests.post = mock_post
    worker_consumer.time.sleep = lambda _s: None
    try:
        # 1. Base worker without PyTorch runtime must NACK + requeue
        worker_consumer.ModelTrainingStrategy = None
        cons.process_message(ch, method, None, json.dumps(payload).encode("utf-8"))
        ch.basic_nack.assert_called_once_with(delivery_tag=99, requeue=True)
        ch.basic_ack.assert_not_called()
        assert any("daemon-worker-train" in e["message"] for e in emitted_events)

        # 2. Training worker forwards round, num_samples, train_loss, train_acc
        ch.reset_mock()
        emitted_events.clear()
        mock_strat = MagicMock()
        mock_strat.execute.return_value = {
            "task_id": "train-task-1",
            "status": "success",
            "round": 2,
            "device": "GPU (Test GPU)",
            "sample_count": 32,
            "loss": 0.42,
            "accuracy": 0.875,
        }
        worker_consumer.ModelTrainingStrategy = mock_strat
        cons.process_message(ch, method, None, json.dumps(payload).encode("utf-8"))
        ch.basic_ack.assert_called_once_with(delivery_tag=99)
        assert len(posted_complete) == 1
        assert posted_complete[0]["round"] == 2
        assert posted_complete[0]["num_samples"] == 32
        assert posted_complete[0]["train_loss"] == 0.42
        assert posted_complete[0]["train_acc"] == 0.875
    finally:
        worker_consumer.ModelTrainingStrategy = orig_strategy
        worker_consumer.requests.get = orig_get
        worker_consumer.requests.post = orig_post
        worker_consumer.time.sleep = orig_sleep
