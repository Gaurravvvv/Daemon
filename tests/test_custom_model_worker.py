import io
import json
import math
import os
import sys
import zipfile

from PIL import Image
import pytest

torch = pytest.importorskip("torch")

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))
sys.path.insert(0, os.path.join(BASE_DIR, "worker"))

from core.training_splitter import STARTER_MODEL_PY
from strategies.ast_sandbox import ASTSecurityError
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


def test_starter_model_executes_on_csv_shard():
    buckets = {}
    job_id = "job-custom-csv"
    preprocessor = {
        "training_mode": "custom",
        "format": "csv",
        "target_column": "target",
        "numeric_columns": ["x1", "x2"],
        "categorical_columns": [],
        "num_stats": {
            "x1": {"mean": 0.0, "std": 1.0, "fill": 0.0},
            "x2": {"mean": 0.0, "std": 1.0, "fill": 0.0},
        },
        "cat_vocabs": {},
        "input_dim": 2,
        "class_to_idx": {"0": 0, "1": 1},
        "num_classes": 2,
    }
    csv_lines = [
        "x1,x2,target",
        "-1.0,-1.0,0",
        "-0.8,-0.5,0",
        "1.0,1.0,1",
        "0.8,0.9,1",
    ]
    buckets[f"daemon-jobs/{job_id}/code/model.py"] = STARTER_MODEL_PY.encode("utf-8")
    buckets[f"daemon-jobs/{job_id}/dataset/preprocessor.json"] = json.dumps(preprocessor).encode("utf-8")
    buckets[f"daemon-jobs/{job_id}/shards/chunk_0.csv"] = ("\n".join(csv_lines) + "\n").encode("utf-8")

    payload = {
        "task_id": f"{job_id}-r1-task-0",
        "job_id": job_id,
        "chunk_index": 0,
        "round": 1,
        "compute_mode": "cpu_only",
        "training_mode": "custom",
        "raw_data_url": f"minio://daemon-jobs/{job_id}/shards/chunk_0.csv",
        "preprocessor_url": f"minio://daemon-jobs/{job_id}/dataset/preprocessor.json",
        "custom_model_url": f"minio://daemon-jobs/{job_id}/code/model.py",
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
    assert isinstance(sd, dict) and len(sd) > 0
    metrics = json.loads(buckets[m_key].decode("utf-8"))
    assert metrics["sample_count"] == 4


def test_custom_model_zip_shard_receives_shard_files():
    buckets = {}
    job_id = "job-custom-zip"
    custom_zip_script = '''
from PIL import Image
import torch
import torch.nn as nn


def build_model(config):
    num_classes = int(config.get("num_classes", 2))
    return nn.Sequential(
        nn.Conv2d(3, 8, kernel_size=3, padding=1),
        nn.GroupNorm(2, 8),
        nn.ReLU(),
        nn.AdaptiveAvgPool2d((1, 1)),
        nn.Flatten(),
        nn.Linear(8, num_classes),
    )


def train_shard(model, shard_path, config, device):
    shard_files = config.get("shard_files") or []
    assert len(shard_files) == 2
    class_to_idx = config["class_to_idx"]
    xs = []
    ys = []
    for item in shard_files:
        with open(item["path"], "rb") as fh:
            img = Image.open(fh).convert("RGB").resize((16, 16))
            raw = list(img.getdata())
        flat = torch.tensor(raw, dtype=torch.float32) / 255.0
        xs.append(flat.view(16, 16, 3).permute(2, 0, 1))
        ys.append(int(class_to_idx[item["label"]]))

    x_tensor = torch.stack(xs, dim=0).to(device)
    y_tensor = torch.tensor(ys, dtype=torch.long).to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=0.01)
    criterion = nn.CrossEntropyLoss()
    model.train()
    optimizer.zero_grad()
    logits = model(x_tensor)
    loss = criterion(logits, y_tensor)
    loss.backward()
    optimizer.step()
    acc = float((logits.argmax(dim=1) == y_tensor).float().mean().item())
    return {
        "sample_count": len(shard_files),
        "loss": float(loss.item()),
        "accuracy": acc,
        "val_loss": float(loss.item()),
        "val_accuracy": acc,
    }
'''
    preprocessor = {
        "training_mode": "custom",
        "format": "zip",
        "image_size": 16,
        "class_to_idx": {"alpha": 0, "beta": 1},
        "num_classes": 2,
    }

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for lbl, color in (("alpha", (200, 50, 50)), ("beta", (50, 200, 50))):
            img_buf = io.BytesIO()
            Image.new("RGB", (16, 16), color=color).save(img_buf, format="PNG")
            zf.writestr(f"{lbl}/img.png", img_buf.getvalue())

    buckets[f"daemon-jobs/{job_id}/code/model.py"] = custom_zip_script.encode("utf-8")
    buckets[f"daemon-jobs/{job_id}/dataset/preprocessor.json"] = json.dumps(preprocessor).encode("utf-8")
    buckets[f"daemon-jobs/{job_id}/shards/chunk_0.zip"] = zip_buf.getvalue()

    payload = {
        "task_id": f"{job_id}-r1-task-0",
        "job_id": job_id,
        "chunk_index": 0,
        "round": 1,
        "compute_mode": "cpu_only",
        "training_mode": "custom",
        "raw_data_url": f"minio://daemon-jobs/{job_id}/shards/chunk_0.zip",
        "preprocessor_url": f"minio://daemon-jobs/{job_id}/dataset/preprocessor.json",
        "custom_model_url": f"minio://daemon-jobs/{job_id}/code/model.py",
        "rules": {"local_epochs": 1, "batch_size": 2, "learning_rate": 0.01},
    }
    res = _run_with_mock_s3(buckets, payload)
    assert res["status"] == "success"
    assert res["sample_count"] == 2
    assert math.isfinite(res["val_loss"])
    w_key = f"daemon-jobs/{job_id}/rounds/round_1/weights_chunk_0.pt"
    assert w_key in buckets


@pytest.mark.parametrize(
    "malicious_code,expected_exc",
    [
        (
            """
import subprocess
import torch.nn as nn

def build_model(config):
    return nn.Linear(2, 2)

def train_shard(model, shard_path, config, device):
    subprocess.run(["echo", "pwned"])
    return {"sample_count": 1, "loss": 0.0, "accuracy": 1.0}
""",
            ASTSecurityError,
        ),
        (
            """
import torch.nn as nn

def build_model(config):
    return nn.Linear(2, 2)

def train_shard(model, shard_path, config, device):
    eval("1 + 1")
    return {"sample_count": 1, "loss": 0.0, "accuracy": 1.0}
""",
            ASTSecurityError,
        ),
        (
            """
import torch.nn as nn

def build_model(config):
    return nn.Linear(2, 2)

def train_shard(model, shard_path, config, device):
    with open("/etc/passwd", "r") as fh:
        fh.read()
    return {"sample_count": 1, "loss": 0.0, "accuracy": 1.0}
""",
            PermissionError,
        ),
    ],
)
def test_malicious_custom_model_rejected_at_worker(malicious_code, expected_exc):
    buckets = {}
    job_id = "job-custom-malicious"
    buckets[f"daemon-jobs/{job_id}/code/model.py"] = malicious_code.encode("utf-8")
    buckets[f"daemon-jobs/{job_id}/shards/chunk_0.csv"] = b"x1,x2,y\n1.0,2.0,0\n"

    payload = {
        "task_id": f"{job_id}-r1-task-0",
        "job_id": job_id,
        "chunk_index": 0,
        "round": 1,
        "compute_mode": "cpu_only",
        "training_mode": "custom",
        "raw_data_url": f"minio://daemon-jobs/{job_id}/shards/chunk_0.csv",
        "custom_model_url": f"minio://daemon-jobs/{job_id}/code/model.py",
        "rules": {"local_epochs": 1, "batch_size": 1},
    }
    with pytest.raises(expected_exc):
        _run_with_mock_s3(buckets, payload)
