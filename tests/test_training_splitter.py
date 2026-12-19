import csv
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile

from PIL import Image
import pytest

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))
sys.path.insert(0, os.path.join(BASE_DIR, "worker"))

from core.nn_presets import build_preset_model, evaluate_preset_model, load_preset_tensors  # noqa: E402
from core.training_splitter import TrainingSplitter  # noqa: E402
from services.storage import storage  # noqa: E402


@pytest.fixture
def training_splitter_env():
    """Provide isolated temp dir and in-memory MinIO upload mock restored in finally."""
    test_dir = tempfile.mkdtemp(prefix="daemon_test_training_splitter_")
    uploaded = {}
    content_types = {}
    original_upload_bytes = storage.upload_bytes

    def mock_upload_bytes(
        data: bytes,
        object_name: str,
        content_type: str = "application/octet-stream",
    ) -> str:
        uploaded[object_name] = data
        content_types[object_name] = content_type
        return f"minio://daemon-jobs/{object_name}"

    storage.upload_bytes = mock_upload_bytes
    try:
        yield test_dir, uploaded, content_types
    finally:
        storage.upload_bytes = original_upload_bytes
        shutil.rmtree(test_dir, ignore_errors=True)


def test_orchestrator_and_worker_nn_presets_byte_identical():
    orch_path = os.path.join(BASE_DIR, "orchestrator", "core", "nn_presets.py")
    work_path = os.path.join(BASE_DIR, "worker", "strategies", "nn_presets.py")
    with open(orch_path, "rb") as f1, open(work_path, "rb") as f2:
        assert f1.read() == f2.read()


def test_csv_tabular_classifier_global_preprocessor_and_splits(training_splitter_env):
    torch = pytest.importorskip("torch")
    test_dir, uploaded, _ = training_splitter_env
    csv_path = os.path.join(test_dir, "iris_like.csv")

    classes = ["alpha", "beta", "gamma"]
    regions = ["north", "south", "west"]
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["f1", "f2", "region", "species"])
        for i in range(30):
            cls_name = classes[i % 3]
            writer.writerow([round(0.5 + i * 0.1, 3), round(10.0 - i * 0.2, 3), regions[i % 3], cls_name])

    result = TrainingSplitter.partition_training_data(
        job_id="job-csv-cls",
        file_path=csv_path,
        split_count=3,
        rules={
            "training_mode": "preset",
            "preset": "tabular_classifier",
            "target_column": "species",
            "rounds": 4,
            "local_epochs": 2,
            "batch_size": 8,
            "learning_rate": 0.005,
        },
    )

    preproc_key = "job-csv-cls/dataset/preprocessor.json"
    val_key = "job-csv-cls/dataset/val_split.csv"
    assert preproc_key in uploaded
    assert val_key in uploaded

    preproc = json.loads(uploaded[preproc_key].decode("utf-8"))
    assert preproc["input_dim"] == 2 + len(preproc["cat_vocabs"]["region"])
    assert "f1" in preproc["num_stats"]
    assert "f2" in preproc["num_stats"]
    assert "region" in preproc["cat_vocabs"]
    assert preproc["class_to_idx"] == {"alpha": 0, "beta": 1, "gamma": 2}
    assert preproc["num_classes"] == 3

    val_lines = uploaded[val_key].decode("utf-8").strip().splitlines()
    assert len(val_lines) >= 4  # header + >= 3 stratified val rows
    assert val_lines[0] == "f1,f2,region,species"

    tasks = result["tasks"]
    assert len(tasks) == 3
    assert result["total_rounds"] == 4
    assert result["shards_per_round"] == 3
    assert result["total_chunks"] == 12
    for idx, task in enumerate(tasks):
        assert task["job_type"] == "model_training"
        assert task["round"] == 1
        assert task["total_rounds"] == 4
        assert task["shards_per_round"] == 3
        assert task["total_chunks"] == 12
        assert task["compute_mode"] == "gpu_only"
        shard_key = f"job-csv-cls/shards/chunk_{idx}.csv"
        assert shard_key in uploaded
        shard_lines = uploaded[shard_key].decode("utf-8").strip().splitlines()
        assert shard_lines[0] == "f1,f2,region,species"
        assert len(shard_lines) >= 2

    # Verify tensor loading and batch_size=1 inference work with shared preprocessor
    local_val = os.path.join(test_dir, "val.csv")
    with open(local_val, "wb") as fh:
        fh.write(uploaded[val_key])
    x_val, y_val = load_preset_tensors("tabular_classifier", local_val, preproc)
    assert x_val.shape[1] == preproc["input_dim"]
    assert y_val.dtype == torch.long
    model = build_preset_model("tabular_classifier", preproc)
    assert model(x_val[:1]).shape == (1, 3)
    eval_metrics = evaluate_preset_model(model, "tabular_classifier", local_val, preproc)
    assert eval_metrics["val_samples"] == int(x_val.shape[0])
    assert eval_metrics["val_accuracy"] is not None


def test_csv_tabular_regressor_stats(training_splitter_env):
    torch = pytest.importorskip("torch")
    test_dir, uploaded, _ = training_splitter_env
    csv_path = os.path.join(test_dir, "housing.csv")

    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["area", "rooms", "price"])
        for i in range(20):
            writer.writerow([500 + i * 50, 2 + (i % 4), 100.0 + i * 12.5])

    result = TrainingSplitter.partition_training_data(
        job_id="job-csv-reg",
        file_path=csv_path,
        split_count=2,
        rules={"training_mode": "preset", "preset": "tabular_regressor", "rounds": 2},
    )

    preproc = json.loads(uploaded["job-csv-reg/dataset/preprocessor.json"].decode("utf-8"))
    assert "target_mean" in preproc
    assert "target_std" in preproc
    assert preproc["target_std"] > 0.0
    assert preproc["output_dim"] == 1
    assert result["total_chunks"] == 4

    local_val = os.path.join(test_dir, "val_reg.csv")
    with open(local_val, "wb") as fh:
        fh.write(uploaded["job-csv-reg/dataset/val_split.csv"])
    model = build_preset_model("tabular_regressor", preproc)
    metrics = evaluate_preset_model(model, "tabular_regressor", local_val, preproc)
    assert metrics["val_rmse"] is not None
    assert metrics["val_accuracy"] is None
    assert model(torch.randn(1, preproc["input_dim"])).shape == (1, 1)


def test_jsonl_text_classifier_vocab_and_splits(training_splitter_env):
    test_dir, uploaded, _ = training_splitter_env
    jsonl_path = os.path.join(test_dir, "sentiment.jsonl")

    labels = ["positive", "negative", "neutral"]
    with open(jsonl_path, "w", encoding="utf-8") as fh:
        for i in range(24):
            lbl = labels[i % 3]
            rec = {
                "text": f"Sample review number {i} with {lbl} sentiment tokens alpha beta",
                "label": lbl,
            }
            fh.write(json.dumps(rec) + "\n")

    result = TrainingSplitter.partition_training_data(
        job_id="job-text-cls",
        file_path=jsonl_path,
        split_count=3,
        rules={"training_mode": "preset", "preset": "text_classifier", "rounds": 3},
    )

    preproc = json.loads(uploaded["job-text-cls/dataset/preprocessor.json"].decode("utf-8"))
    assert preproc["vocab"]["<PAD>"] == 0
    assert preproc["vocab"]["<UNK>"] == 1
    assert preproc["num_classes"] == 3
    assert preproc["max_seq_len"] == 128

    assert len(result["tasks"]) == 3
    assert result["total_chunks"] == 9
    shard_counts = [
        len(uploaded[f"job-text-cls/shards/chunk_{i}.jsonl"].decode("utf-8").strip().splitlines())
        for i in range(3)
    ]
    assert sum(shard_counts) >= 18
    assert max(shard_counts) - min(shard_counts) <= 1


def _make_png_bytes(color):
    buf = io.BytesIO()
    img = Image.new("RGB", (16, 16), color=color)
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_image_zip_strips_wrapper_dir_and_rejects_zip_slip(training_splitter_env):
    torch = pytest.importorskip("torch")
    test_dir, uploaded, _ = training_splitter_env

    valid_zip = os.path.join(test_dir, "images.zip")
    cat_bytes = _make_png_bytes((220, 40, 40))
    dog_bytes = _make_png_bytes((40, 40, 220))

    with zipfile.ZipFile(valid_zip, "w") as zf:
        for i in range(6):
            zf.writestr(f"dataset/cats/{i}.png", cat_bytes)
            zf.writestr(f"dataset/dogs/{i}.png", dog_bytes)

    result = TrainingSplitter.partition_training_data(
        job_id="job-img-cls",
        file_path=valid_zip,
        split_count=2,
        rules={"training_mode": "preset", "preset": "image_classifier", "rounds": 2},
    )

    preproc = json.loads(uploaded["job-img-cls/dataset/preprocessor.json"].decode("utf-8"))
    assert preproc["class_to_idx"] == {"cats": 0, "dogs": 1}
    assert preproc["num_classes"] == 2
    assert result["total_chunks"] == 4

    with zipfile.ZipFile(io.BytesIO(uploaded["job-img-cls/dataset/val_split.zip"]), "r") as vzf:
        val_names = vzf.namelist()
        assert len(val_names) >= 2
        assert all(not name.startswith("dataset/") for name in val_names)

    local_shard0 = os.path.join(test_dir, "chunk_0.zip")
    with open(local_shard0, "wb") as fh:
        fh.write(uploaded["job-img-cls/shards/chunk_0.zip"])
    x_img, y_img = load_preset_tensors("image_classifier", local_shard0, preproc)
    assert x_img.shape[1:] == (3, 64, 64)
    assert y_img.dtype == torch.long
    model = build_preset_model("image_classifier", preproc)
    assert model(x_img[:1]).shape == (1, 2)

    malicious_zip = os.path.join(test_dir, "evil.zip")
    with zipfile.ZipFile(malicious_zip, "w") as zf:
        zf.writestr("../../evil.png", cat_bytes)

    with pytest.raises(ValueError, match="Unsafe ZIP path"):
        TrainingSplitter.partition_training_data(
            job_id="job-img-evil",
            file_path=malicious_zip,
            split_count=2,
        )
