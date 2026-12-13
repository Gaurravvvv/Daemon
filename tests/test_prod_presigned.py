import csv
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))
sys.path.insert(0, os.path.join(BASE_DIR, "worker"))

from core.config import reset_settings_cache  # noqa: E402
from core.csv_splitter import CSVSplitter  # noqa: E402
import core.csv_splitter as csv_splitter_mod  # noqa: E402
from core.splitter import TaskSplitter  # noqa: E402
import core.splitter as splitter_mod  # noqa: E402
from core.text_splitter import TextSplitter  # noqa: E402
import core.text_splitter as text_splitter_mod  # noqa: E402
from core.training_splitter import TrainingSplitter  # noqa: E402
import core.training_splitter as training_splitter_mod  # noqa: E402
from services.storage import MinioStorage, attach_presigned_urls  # noqa: E402
import storage as worker_storage_mod  # noqa: E402
import strategies.csv_cleaning as csv_strat_mod  # noqa: E402
import strategies.text_cleaning as text_strat_mod  # noqa: E402
import strategies.image_processing as img_strat_mod  # noqa: E402
import strategies.matrix_strategy as matrix_strat_mod  # noqa: E402
import strategies.crypto_strategy as crypto_strat_mod  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_env(monkeypatch):
    for key in (
        "DAEMON_ENV",
        "MINIO_URL",
        "MINIO_PUBLIC_URL",
        "MINIO_ACCESS_KEY",
        "MINIO_SECRET_KEY",
        "ALLOW_MINIO_DEV_FALLBACK",
        "PRESIGNED_URL_TTL_SECONDS",
    ):
        monkeypatch.delenv(key, raising=False)
    reset_settings_cache()
    yield
    reset_settings_cache()


def test_dual_endpoint_presigner_uses_public_url(monkeypatch):
    monkeypatch.setenv("MINIO_URL", "http://minio:9000")
    monkeypatch.setenv("MINIO_PUBLIC_URL", "https://minio.example.com:9000")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "prod-access-key")
    monkeypatch.setenv("MINIO_SECRET_KEY", "prod-secret-key-123")
    reset_settings_cache()

    ms = MinioStorage()
    assert ms.s3 is not None
    assert ms.presigner_s3 is not None
    assert ms.s3 is not ms.presigner_s3
    assert ms.s3._endpoint.host == "http://minio:9000"
    assert ms.presigner_s3._endpoint.host == "https://minio.example.com:9000"

    get_url = ms.generate_presigned_get("minio://daemon-jobs/job-123/chunks/chunk_0.csv")
    put_url = ms.generate_presigned_put("job-123/results/cleaned_chunk_0.csv")
    assert get_url is not None and get_url.startswith("https://minio.example.com:9000/")
    assert put_url is not None and put_url.startswith("https://minio.example.com:9000/")
    assert "X-Amz-Signature=" in get_url
    assert "X-Amz-Signature=" in put_url


def test_attach_presigned_urls_mock_safe_and_preserves_minio_uri():
    class _BareFakeStorage:
        pass

    base_task = {
        "job_id": "job-bare",
        "task_id": "job-bare-task-1",
        "job_type": "model_training",
        "chunk_index": 0,
        "round": 2,
        "raw_data_url": "minio://daemon-jobs/job-bare/shards/chunk_0.csv",
        "preprocessor_url": "minio://daemon-jobs/job-bare/dataset/preprocessor.json",
        "global_weights_url": "minio://daemon-jobs/job-bare/rounds/round_1/global_model.pt",
    }
    res = attach_presigned_urls(dict(base_task), _BareFakeStorage())
    assert res["raw_data_url"] == base_task["raw_data_url"]
    assert res["global_weights_url"] == base_task["global_weights_url"]
    assert "raw_data_get_url" not in res
    assert "result_put_urls" not in res


def test_splitters_attach_presigned_urls_and_preserve_canonical_minio(monkeypatch):
    monkeypatch.setenv("MINIO_URL", "http://minio:9000")
    monkeypatch.setenv("MINIO_PUBLIC_URL", "https://minio.example.com:9000")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "prod-access-key")
    monkeypatch.setenv("MINIO_SECRET_KEY", "prod-secret-key-123")
    reset_settings_cache()

    presigning_storage = MinioStorage()
    uploaded_paths = {}

    def _mock_upload_file_path(local_path: str, object_name: str, content_type: str = "application/octet-stream") -> str:
        with open(local_path, "rb") as fh:
            uploaded_paths[object_name] = fh.read()
        return f"minio://daemon-jobs/{object_name}"

    def _mock_upload_bytes(data: bytes, object_name: str, content_type: str = "application/octet-stream") -> str:
        uploaded_paths[object_name] = data
        return f"minio://daemon-jobs/{object_name}"

    presigning_storage.upload_file_path = _mock_upload_file_path
    presigning_storage.upload_bytes = _mock_upload_bytes

    test_dir = tempfile.mkdtemp(prefix="daemon_test_presign_split_")
    orig_csv_storage = csv_splitter_mod.storage
    orig_text_storage = text_splitter_mod.storage
    orig_train_storage = training_splitter_mod.storage
    orig_task_storage = splitter_mod.storage

    try:
        csv_splitter_mod.storage = presigning_storage
        text_splitter_mod.storage = presigning_storage
        training_splitter_mod.storage = presigning_storage
        splitter_mod.storage = presigning_storage

        # 1. CSVSplitter
        csv_path = os.path.join(test_dir, "data.csv")
        with open(csv_path, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["f1", "f2", "label"])
            for i in range(12):
                w.writerow([i, i * 2, "a" if i % 2 == 0 else "b"])

        csv_tasks = CSVSplitter.partition_csv("job-csv-p", csv_path, split_count=2)
        assert len(csv_tasks) == 2
        assert csv_tasks[0]["raw_data_url"].startswith("minio://daemon-jobs/")
        assert csv_tasks[0]["raw_data_get_url"].startswith("https://minio.example.com:9000/")
        assert set(csv_tasks[0]["result_put_urls"].keys()) == {"clean", "audit"}
        assert csv_tasks[0]["result_put_urls"]["clean"].startswith("https://minio.example.com:9000/")

        # 2. TextSplitter
        jsonl_path = os.path.join(test_dir, "docs.jsonl")
        with open(jsonl_path, "w", encoding="utf-8") as fh:
            for i in range(4):
                fh.write(json.dumps({"doc_id": f"d-{i}", "text": f"Sample prose document {i}."}) + "\n")

        text_tasks = TextSplitter.partition_text("job-text-p", jsonl_path, split_count=2)
        assert len(text_tasks) == 2
        assert text_tasks[0]["raw_data_url"].endswith(".jsonl")
        assert text_tasks[0]["raw_data_get_url"].startswith("https://minio.example.com:9000/")
        assert set(text_tasks[0]["result_put_urls"].keys()) == {"clean", "audit"}

        # 3. TrainingSplitter
        train_out = TrainingSplitter.partition_training_data(
            "job-train-p",
            csv_path,
            split_count=2,
            rules={"training_mode": "preset", "preset": "tabular_classifier", "target_column": "label", "rounds": 2},
        )
        train_task = train_out["tasks"][0]
        assert train_task["raw_data_url"].startswith("minio://daemon-jobs/")
        assert train_task["raw_data_get_url"].startswith("https://minio.example.com:9000/")
        assert train_task["preprocessor_get_url"].startswith("https://minio.example.com:9000/")
        assert set(train_task["result_put_urls"].keys()) == {"weights", "metrics"}

        # 4. TaskSplitter
        img_tasks = TaskSplitter.partition_job(
            "job-img-p",
            "minio://daemon-jobs/job-img-p/payload.zip",
            "image",
            {},
            split_count=1,
        )
        assert img_tasks[0]["raw_data_url"] == "minio://daemon-jobs/job-img-p/payload.zip"
        assert img_tasks[0]["raw_data_get_url"].startswith("https://minio.example.com:9000/")
        assert set(img_tasks[0]["result_put_urls"].keys()) == {"edges", "enhanced"}
    finally:
        csv_splitter_mod.storage = orig_csv_storage
        text_splitter_mod.storage = orig_text_storage
        training_splitter_mod.storage = orig_train_storage
        splitter_mod.storage = orig_task_storage
        shutil.rmtree(test_dir, ignore_errors=True)


def test_worker_storage_production_no_root_creds_uses_presigned_http(monkeypatch):
    monkeypatch.setenv("DAEMON_ENV", "production")
    monkeypatch.delenv("MINIO_ACCESS_KEY", raising=False)
    monkeypatch.delenv("MINIO_SECRET_KEY", raising=False)

    ws = worker_storage_mod.MinioStorage()
    assert ws._s3 is None
    with pytest.raises(RuntimeError, match="presigned URLs are required"):
        ws._get_s3()

    test_dir = tempfile.mkdtemp(prefix="daemon_test_worker_http_")
    try:
        mock_get_resp = MagicMock()
        mock_get_resp.iter_content.return_value = [b"hello ", b"presigned"]
        mock_get_resp.raise_for_status.return_value = None
        mock_get_cm = MagicMock()
        mock_get_cm.__enter__.return_value = mock_get_resp
        mock_get_cm.__exit__.return_value = False

        mock_put_resp = MagicMock()
        mock_put_resp.raise_for_status.return_value = None

        monkeypatch.setattr(worker_storage_mod.requests, "get", lambda *a, **kw: mock_get_cm)
        captured_put = {}

        def _mock_put(url, data=None, timeout=None):
            captured_put["url"] = url
            captured_put["body"] = data.read()
            captured_put["timeout"] = timeout
            return mock_put_resp

        monkeypatch.setattr(worker_storage_mod.requests, "put", _mock_put)

        dest = os.path.join(test_dir, "nested", "chunk.csv")
        out_path = ws.download_from_url("https://minio.example.com:9000/get", dest)
        assert out_path == dest
        with open(dest, "rb") as fh:
            assert fh.read() == b"hello presigned"

        ok = ws.upload_to_url("https://minio.example.com:9000/put", dest)
        assert ok is True
        assert captured_put["url"] == "https://minio.example.com:9000/put"
        assert captured_put["body"] == b"hello presigned"
        assert captured_put["timeout"] == 120
    finally:
        shutil.rmtree(test_dir, ignore_errors=True)


def test_worker_csv_and_text_strategies_execute_purely_via_presigned_urls(monkeypatch):
    monkeypatch.setenv("DAEMON_ENV", "production")
    ws = worker_storage_mod.MinioStorage()
    uploaded_by_url = {}

    csv_payload = b"Name,Email,Signup\nAlice,alice@example.com,2024-01-05\n"
    text_payload = (
        json.dumps({
            "doc_id": "doc-1",
            "text": "<p>Clean distributed corpus paragraph with enough words to pass the quality filter cleanly across worker nodes in production without MinIO credentials.</p>",
        }) + "\n"
    ).encode("utf-8")

    def _mock_download(url: str, file_path: str, timeout: int = 120) -> str:
        os.makedirs(os.path.dirname(os.path.abspath(file_path)), exist_ok=True)
        with open(file_path, "wb") as fh:
            fh.write(csv_payload if "csv" in url else text_payload)
        return file_path

    def _mock_upload(url: str, file_path: str, timeout: int = 120) -> bool:
        with open(file_path, "rb") as fh:
            uploaded_by_url[url] = fh.read()
        return True

    ws.download_from_url = _mock_download
    ws.upload_to_url = _mock_upload

    orig_csv_storage = csv_strat_mod.storage
    orig_text_storage = text_strat_mod.storage
    try:
        csv_strat_mod.storage = ws
        text_strat_mod.storage = ws

        csv_res = csv_strat_mod.CSVCleaningStrategy.execute({
            "task_id": "presign-csv-t1",
            "job_id": "job-presign-1",
            "chunk_index": 0,
            "raw_data_url": "minio://daemon-jobs/job-presign-1/chunks/chunk_0.csv",
            "raw_data_get_url": "https://minio.example.com:9000/get/chunk_0.csv",
            "result_put_urls": {
                "clean": "https://minio.example.com:9000/put/clean.csv",
                "audit": "https://minio.example.com:9000/put/audit.csv.json",
            },
            "rules": {"redact_pii": True},
        })
        assert csv_res["status"] == "success"
        assert "https://minio.example.com:9000/put/clean.csv" in uploaded_by_url
        assert b"[REDACTED_EMAIL]" in uploaded_by_url["https://minio.example.com:9000/put/clean.csv"]
        assert "https://minio.example.com:9000/put/audit.csv.json" in uploaded_by_url

        text_res = text_strat_mod.TextCleaningStrategy.execute({
            "task_id": "presign-text-t1",
            "job_id": "job-presign-2",
            "chunk_index": 0,
            "raw_data_url": "minio://daemon-jobs/job-presign-2/chunks/chunk_0.jsonl",
            "raw_data_get_url": "https://minio.example.com:9000/get/chunk_0.jsonl",
            "result_put_urls": {
                "clean": "https://minio.example.com:9000/put/clean.jsonl",
                "audit": "https://minio.example.com:9000/put/audit.text.json",
            },
            "rules": {"min_words": 5},
        })
        assert text_res["status"] == "success"
        assert "https://minio.example.com:9000/put/clean.jsonl" in uploaded_by_url
        assert "https://minio.example.com:9000/put/audit.text.json" in uploaded_by_url
    finally:
        csv_strat_mod.storage = orig_csv_storage
        text_strat_mod.storage = orig_text_storage


@pytest.mark.parametrize(
    "strategy_mod,strategy_cls,task_id,evil_entry",
    [
        (img_strat_mod, img_strat_mod.ImageProcessingStrategy, "zipslip-img-1", "../escape.png"),
        (matrix_strat_mod, matrix_strat_mod.MatrixMultiplicationStrategy, "zipslip-mat-1", "/etc/passwd"),
        (crypto_strat_mod, crypto_strat_mod.CryptoSearchStrategy, "zipslip-cry-1", "../../evil.json"),
    ],
)
def test_legacy_zip_strategies_reject_zip_slip_and_cleanup_temp_zip(
    strategy_mod,
    strategy_cls,
    task_id,
    evil_entry,
):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(evil_entry, b"malicious")
    zip_bytes = buf.getvalue()

    fake_ws = SimpleNamespace(
        download_from_url=lambda url, path, timeout=120: (
            open(path, "wb").write(zip_bytes),
            path,
        )[1],
        upload_to_url=lambda url, path, timeout=120: True,
    )

    orig_storage = strategy_mod.storage
    temp_dir = os.path.join(tempfile.gettempdir(), "daemon_worker")
    expected_zip = os.path.join(temp_dir, f"{task_id}_payload.zip")
    expected_extract = os.path.join(temp_dir, f"{task_id}_extract")
    try:
        strategy_mod.storage = fake_ws
        with pytest.raises(ValueError, match="Unsafe ZIP path"):
            strategy_cls.execute({
                "task_id": task_id,
                "job_id": "job-zipslip",
                "chunk_index": 0,
                "compute_mode": "cpu_only",
                "raw_data_url": "minio://daemon-jobs/job-zipslip/payload.zip",
                "raw_data_get_url": "https://minio.example.com:9000/get/payload.zip",
            })
        assert not os.path.exists(expected_zip)
        assert not os.path.exists(expected_extract)
    finally:
        strategy_mod.storage = orig_storage
