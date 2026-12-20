import importlib.util
import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import pika
import pika.exceptions
import pytest
import requests

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
WORKER_DIR = os.path.join(BASE_DIR, "worker")
ORCH_DIR = os.path.join(BASE_DIR, "orchestrator")
if WORKER_DIR not in sys.path:
    sys.path.insert(0, WORKER_DIR)
if ORCH_DIR not in sys.path:
    sys.path.insert(0, ORCH_DIR)

import consumer as worker_consumer_mod
import storage as worker_storage_mod
from strategies.ast_sandbox import ASTSecurityError, validate_custom_model_ast
from strategies.csv_cleaning import CSVCleaningStrategy
from strategies.image_processing import ImageProcessingStrategy
from strategies.text_cleaning import TextCleaningStrategy

_worker_main_spec = importlib.util.spec_from_file_location(
    "worker_main_under_test", os.path.join(WORKER_DIR, "main.py")
)
assert _worker_main_spec is not None and _worker_main_spec.loader is not None
worker_main_mod = importlib.util.module_from_spec(_worker_main_spec)
_worker_main_spec.loader.exec_module(worker_main_mod)


def test_cleanup_stale_workdirs_preserves_alive_file(monkeypatch, tmp_path):
    monkeypatch.setattr(worker_main_mod.tempfile, "gettempdir", lambda: str(tmp_path))
    alive_file = tmp_path / "daemon_worker_alive"
    alive_file.write_text("ok", encoding="utf-8")

    stale_root = tmp_path / "daemon_worker"
    stale_sub = stale_root / "task-old_extract"
    stale_sub.mkdir(parents=True)
    (stale_sub / "chunk.csv").write_text("a,b\n", encoding="utf-8")
    (stale_root / "orphan.zip").write_bytes(b"zip")

    worker_main_mod._cleanup_stale_workdirs()

    assert alive_file.exists()
    assert stale_root.exists()
    assert list(stale_root.iterdir()) == []


def test_heartbeat_thread_retries_registration_and_gates_alive_file(monkeypatch, tmp_path):
    monkeypatch.setattr(worker_main_mod.tempfile, "gettempdir", lambda: str(tmp_path))
    alive_file = tmp_path / "daemon_worker_alive"
    registered = threading.Event()

    reg_calls = []
    hb_calls = []
    amqp_state = {"healthy": False}
    reg_should_succeed = {"ok": False}

    def fake_post(url, json=None, headers=None, timeout=5):
        resp = MagicMock()
        if url.endswith("/api/v1/workers/register"):
            reg_calls.append(json)
            if reg_should_succeed["ok"]:
                resp.ok = True
                resp.status_code = 200
                resp.json.return_value = {"heartbeat_interval": 1}
            else:
                resp.ok = False
                resp.status_code = 503
            return resp
        if "/heartbeat" in url:
            hb_calls.append(url)
            if reg_should_succeed["ok"]:
                resp.ok = True
                resp.status_code = 200
            else:
                resp.ok = False
                resp.status_code = 503
            return resp
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(worker_main_mod.requests, "post", fake_post)

    # Stop loop cleanly after 2 ticks via stop_event
    stop_event = threading.Event()
    tick = {"count": 0}

    def fake_sleep(_sec):
        tick["count"] += 1
        if tick["count"] == 1:
            # First tick failed both reg & hb with AMQP down -> alive file must NOT exist
            assert not alive_file.exists()
            reg_should_succeed["ok"] = True
        elif tick["count"] == 2:
            # Second tick succeeded reg & hb -> alive file updated and registered set
            assert registered.is_set()
            assert alive_file.exists()
            stop_event.set()

    monkeypatch.setattr(worker_main_mod.time, "sleep", fake_sleep)

    thread = worker_main_mod.start_heartbeat_thread(
        "http://orch.test",
        "NODE-TEST1",
        "public_pool",
        interval=1,
        reg_payload={"worker_id": "NODE-TEST1"},
        registered_event=registered,
        amqp_healthy_fn=lambda: amqp_state["healthy"],
        stop_event=stop_event,
    )
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert len(reg_calls) == 2
    assert len(hb_calls) == 2


def test_heartbeat_thread_withholds_alive_file_on_401_auth_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(worker_main_mod.tempfile, "gettempdir", lambda: str(tmp_path))
    alive_file = tmp_path / "daemon_worker_alive"
    registered = threading.Event()
    registered.set()
    stop_event = threading.Event()

    def fake_post(url, json=None, headers=None, timeout=5):
        resp = MagicMock()
        resp.ok = False
        resp.status_code = 401
        return resp

    monkeypatch.setattr(worker_main_mod.requests, "post", fake_post)
    monkeypatch.setattr(worker_main_mod.time, "sleep", lambda _s: stop_event.set())

    thread = worker_main_mod.start_heartbeat_thread(
        "http://orch.test",
        "NODE-401",
        "public_pool",
        interval=1,
        reg_payload={"worker_id": "NODE-401"},
        registered_event=registered,
        amqp_healthy_fn=lambda: True,
        stop_event=stop_event,
    )
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert not alive_file.exists()


def test_worker_main_reconnects_on_amqp_channel_error(monkeypatch):
    monkeypatch.setattr(worker_main_mod, "probe_gpu", lambda: {"has_gpu": False})
    monkeypatch.setattr(worker_main_mod, "start_heartbeat_thread", lambda *a, **kw: None)
    monkeypatch.setattr(worker_main_mod, "_attempt_register", lambda *a, **kw: (True, 200, 5))
    monkeypatch.setattr(worker_main_mod, "_cleanup_stale_workdirs", lambda: None)

    attempts = {"count": 0}
    sleeps = []

    class FakeConsumer:
        def __init__(self, pool_id, orchestrator_url, gpu_info=None):
            self.worker_id = "NODE-RECONN"
            self.connection = None
            self.channel = None

        def connect(self, rabbitmq_url):
            self.connection = MagicMock(is_open=True)
            self.channel = MagicMock(is_open=True)

        def start_listening(self):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise pika.exceptions.AMQPChannelError(406, "PRECONDITION_FAILED")
            if attempts["count"] == 2:
                raise pika.exceptions.ConsumerCancelled("cancelled")
            raise KeyboardInterrupt()

    monkeypatch.setattr(worker_main_mod, "TaskConsumer", FakeConsumer)
    monkeypatch.setattr(worker_main_mod.time, "sleep", lambda sec: sleeps.append(sec))

    with pytest.raises(SystemExit) as exc_info:
        worker_main_mod.main()

    assert exc_info.value.code == 0
    assert attempts["count"] == 3
    assert sleeps == [1, 2]


def test_consumer_respects_url_heartbeat_and_uses_default_when_missing(monkeypatch):
    captured_params = []

    def fake_blocking_conn(params):
        captured_params.append(params)
        conn = MagicMock()
        conn.channel.return_value = MagicMock(channel_number=1)
        return conn

    monkeypatch.setattr(worker_consumer_mod.pika, "BlockingConnection", fake_blocking_conn)
    monkeypatch.setenv("RABBITMQ_HEARTBEAT", "75")

    cons = worker_consumer_mod.TaskConsumer("public_pool", "http://orch.test")
    cons.connect("amqps://user:pass@rmq.example.com/vhost?heartbeat=25")
    assert captured_params[-1].heartbeat == 25

    cons.connect("amqps://user:pass@rmq.example.com/vhost")
    assert captured_params[-1].heartbeat == 75


def test_consumer_acks_only_after_task_complete_with_retries(monkeypatch):
    cons = worker_consumer_mod.TaskConsumer("public_pool", "http://orch.test")
    monkeypatch.delenv("WORKER_AUTH_TOKEN", raising=False)
    sleeps = []
    monkeypatch.setattr(worker_consumer_mod.time, "sleep", lambda s: sleeps.append(s))

    call_order = []
    complete_attempts = {"count": 0}

    def mock_get(url, timeout=5):
        resp = MagicMock()
        resp.ok = True
        resp.json.return_value = {"status": "processing"}
        return resp

    def mock_post(url, json=None, timeout=5):
        resp = MagicMock()
        if url.endswith("/task_complete"):
            complete_attempts["count"] += 1
            call_order.append(f"complete_{complete_attempts['count']}")
            if complete_attempts["count"] < 3:
                resp.ok = False
                resp.status_code = 503
                return resp
            resp.ok = True
            resp.status_code = 200
            resp.json.return_value = {"progress": 100}
            return resp
        resp.ok = True
        resp.status_code = 200
        return resp

    monkeypatch.setattr(worker_consumer_mod.requests, "get", mock_get)
    monkeypatch.setattr(worker_consumer_mod.requests, "post", mock_post)
    monkeypatch.setattr(
        worker_consumer_mod.ImageProcessingStrategy,
        "execute",
        staticmethod(lambda _p: {"status": "success", "device": "CPU"}),
    )

    ch = MagicMock()
    ch.basic_ack.side_effect = lambda delivery_tag: call_order.append("ack")
    payload = {
        "task_id": "task-ack-order",
        "job_id": "job-ack-order",
        "chunk_index": 0,
        "total_chunks": 1,
        "job_type": "image",
        "compute_mode": "any",
    }

    cons.process_message(ch, SimpleNamespace(delivery_tag=77), None, json.dumps(payload).encode("utf-8"))

    assert complete_attempts["count"] == 3
    assert call_order == ["complete_1", "complete_2", "complete_3", "ack"]
    assert sleeps == [0.5, 1.5]
    ch.basic_ack.assert_called_once_with(delivery_tag=77)


def test_consumer_requeues_when_task_complete_fails_transiently_and_acks_terminal_4xx(monkeypatch):
    cons = worker_consumer_mod.TaskConsumer("public_pool", "http://orch.test")
    monkeypatch.delenv("WORKER_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(worker_consumer_mod.time, "sleep", lambda _s: None)
    monkeypatch.setenv("MAX_CHUNK_RETRIES", "2")

    def mock_get(url, timeout=5):
        resp = MagicMock()
        resp.ok = True
        resp.json.return_value = {"status": "processing"}
        return resp

    monkeypatch.setattr(worker_consumer_mod.requests, "get", mock_get)
    monkeypatch.setattr(
        worker_consumer_mod.ImageProcessingStrategy,
        "execute",
        staticmethod(lambda _p: {"status": "success", "device": "CPU"}),
    )

    # Case 1: Persistent 503 on task_complete -> republish transient retry (not dropped!)
    def mock_post_503(url, json=None, timeout=5):
        resp = MagicMock()
        if url.endswith("/task_complete"):
            resp.ok = False
            resp.status_code = 503
            return resp
        resp.ok = True
        resp.status_code = 200
        return resp

    monkeypatch.setattr(worker_consumer_mod.requests, "post", mock_post_503)
    ch_retry = MagicMock()
    payload = {
        "task_id": "task-503",
        "job_id": "job-503",
        "chunk_index": 0,
        "total_chunks": 1,
        "job_type": "image",
        "compute_mode": "any",
        "retry_count": 0,
    }
    cons.process_message(ch_retry, SimpleNamespace(delivery_tag=11), None, json.dumps(payload).encode("utf-8"))
    ch_retry.basic_publish.assert_called_once()
    republished = json.loads(ch_retry.basic_publish.call_args.kwargs["body"])
    assert republished["retry_count"] == 1
    ch_retry.basic_ack.assert_called_once_with(delivery_tag=11)

    # Case 2: Terminal 404 on task_complete -> ACK cleanly without republishing
    post_calls_404 = {"count": 0}

    def mock_post_404(url, json=None, timeout=5):
        resp = MagicMock()
        if url.endswith("/task_complete"):
            post_calls_404["count"] += 1
            resp.ok = False
            resp.status_code = 404
            return resp
        resp.ok = True
        resp.status_code = 200
        return resp

    monkeypatch.setattr(worker_consumer_mod.requests, "post", mock_post_404)
    ch_404 = MagicMock()
    cons.process_message(ch_404, SimpleNamespace(delivery_tag=12), None, json.dumps(payload).encode("utf-8"))
    assert post_calls_404["count"] == 1
    ch_404.basic_publish.assert_not_called()
    ch_404.basic_ack.assert_called_once_with(delivery_tag=12)


def test_consumer_ineligible_backoff_and_non_bricking_gpu_fallback(monkeypatch):
    cons = worker_consumer_mod.TaskConsumer(
        "public_pool",
        "http://orch.test",
        gpu_info={"has_gpu": False},
    )
    sleeps = []
    monkeypatch.setattr(worker_consumer_mod.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(worker_consumer_mod.requests, "post", lambda *a, **kw: MagicMock(ok=True))

    ch = MagicMock()
    gpu_payload = {
        "task_id": "task-gpu-only",
        "job_id": "job-gpu",
        "chunk_index": 0,
        "total_chunks": 1,
        "job_type": "image",
        "compute_mode": "gpu_only",
    }
    for tag in (1, 2, 3, 4):
        cons.process_message(ch, SimpleNamespace(delivery_tag=tag), None, json.dumps(gpu_payload).encode("utf-8"))
    assert sleeps == [2, 4, 8, 15]
    assert ch.basic_nack.call_count == 4

    # Single fallback on GPU worker does not permanently brick has_gpu
    gpu_cons = worker_consumer_mod.TaskConsumer(
        "public_pool",
        "http://orch.test",
        gpu_info={"has_gpu": True, "device_name": "RTX", "vram_gb": 8},
    )
    monkeypatch.setattr(
        worker_consumer_mod.requests,
        "get",
        lambda *a, **kw: MagicMock(ok=True, json=lambda: {"status": "processing"}),
    )
    monkeypatch.setattr(
        worker_consumer_mod.requests,
        "post",
        lambda *a, **kw: MagicMock(ok=True, status_code=200, json=lambda: {"progress": 50}),
    )
    monkeypatch.setattr(
        worker_consumer_mod.ImageProcessingStrategy,
        "execute",
        staticmethod(lambda _p: {"status": "success", "device": "CPU (fallback)"}),
    )
    any_payload = {
        "task_id": "task-fallback-1",
        "job_id": "job-fb",
        "chunk_index": 0,
        "total_chunks": 2,
        "job_type": "image",
        "compute_mode": "any",
    }
    gpu_cons.process_message(MagicMock(), SimpleNamespace(delivery_tag=21), None, json.dumps(any_payload).encode("utf-8"))
    assert gpu_cons.gpu_info["has_gpu"] is True


def test_storage_presigned_retries_content_length_and_s3_config(monkeypatch, tmp_path):
    ws = worker_storage_mod.MinioStorage()
    sleeps = []
    monkeypatch.setattr(worker_storage_mod.time, "sleep", lambda s: sleeps.append(s))

    # 1. download_from_url retries 503 then verifies Content-Length
    get_attempts = {"count": 0}

    def fake_get(url, stream=True, timeout=120):
        get_attempts["count"] += 1
        cm = MagicMock()
        resp = MagicMock()
        if get_attempts["count"] == 1:
            resp.status_code = 503
            resp.raise_for_status.side_effect = requests.exceptions.HTTPError("503", response=resp)
        else:
            resp.status_code = 200
            resp.headers = {"Content-Length": "11"}
            resp.iter_content.return_value = [b"hello ", b"world"]
            resp.raise_for_status.return_value = None
        cm.__enter__.return_value = resp
        cm.__exit__.return_value = False
        return cm

    monkeypatch.setattr(worker_storage_mod.requests, "get", fake_get)
    dest = str(tmp_path / "ok.bin")
    assert ws.download_from_url("https://r2.example/get", dest) == dest
    assert open(dest, "rb").read() == b"hello world"
    assert get_attempts["count"] == 2
    assert sleeps == [1.0]

    # 2. Truncated download removes partial file and raises IOError after retries
    sleeps.clear()

    def fake_get_truncated(url, stream=True, timeout=120):
        cm = MagicMock()
        resp = MagicMock()
        resp.status_code = 200
        resp.headers = {"Content-Length": "100"}
        resp.iter_content.return_value = [b"short"]
        resp.raise_for_status.return_value = None
        cm.__enter__.return_value = resp
        cm.__exit__.return_value = False
        return cm

    monkeypatch.setattr(worker_storage_mod.requests, "get", fake_get_truncated)
    trunc_dest = str(tmp_path / "trunc.bin")
    with pytest.raises(IOError, match="Truncated"):
        ws.download_from_url("https://r2.example/trunc", trunc_dest)
    assert not os.path.exists(trunc_dest)
    assert sleeps == [1.0, 2.0]

    # 3. upload_to_url retries ConnectionError and sends Content-Length + allow_redirects=False
    sleeps.clear()
    put_calls = []

    def fake_put(url, data=None, headers=None, allow_redirects=None, timeout=120):
        put_calls.append({"headers": headers, "allow_redirects": allow_redirects})
        if len(put_calls) == 1:
            raise requests.exceptions.ConnectionError("reset")
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status.return_value = None
        return resp

    monkeypatch.setattr(worker_storage_mod.requests, "put", fake_put)
    assert ws.upload_to_url("https://r2.example/put", dest) is True
    assert len(put_calls) == 2
    assert put_calls[1]["headers"] == {"Content-Length": "11"}
    assert put_calls[1]["allow_redirects"] is False

    # 4. _get_s3 honors MINIO_REGION, S3_ADDRESSING_STYLE, and request_checksum_calculation
    captured_boto = {}

    def fake_boto_client(service, **kwargs):
        captured_boto["service"] = service
        captured_boto["kwargs"] = kwargs
        return MagicMock()

    monkeypatch.setenv("MINIO_URL", "https://r2.example.com")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "prod_access_key")
    monkeypatch.setenv("MINIO_SECRET_KEY", "prod_secret_key")
    monkeypatch.setenv("MINIO_REGION", "auto")
    monkeypatch.setenv("S3_ADDRESSING_STYLE", "path")
    monkeypatch.setattr(worker_storage_mod.boto3, "client", fake_boto_client)

    ws._s3 = None
    ws._get_s3()
    assert captured_boto["kwargs"]["region_name"] == "auto"
    cfg = captured_boto["kwargs"]["config"]
    assert cfg.s3 == {"addressing_style": "path"}
    assert cfg.request_checksum_calculation == "when_required"


def test_worker_ast_sandbox_byte_identical_and_blocks_escapes():
    orch_bytes = pathlib.Path(ORCH_DIR, "core", "ast_sandbox.py").read_bytes()
    worker_bytes = pathlib.Path(WORKER_DIR, "strategies", "ast_sandbox.py").read_bytes()
    assert orch_bytes == worker_bytes

    for bad_code in (
        "def build_model(c): return None\ndef train_shard(m, s, c, d): return '{0.__class__}'.format(1)\n",
        "import torch\ndef build_model(c): return torch.hub.load('repo', 'm')\ndef train_shard(m, s, c, d): return {}\n",
        "from PIL import Image\ndef build_model(c): return None\ndef train_shard(m, s, c, d): return Image.open('/etc/passwd')\n",
    ):
        with pytest.raises(ASTSecurityError):
            validate_custom_model_ast(bad_code)


def test_strategies_reject_malformed_minio_urls_cleanly():
    for strat in (CSVCleaningStrategy, TextCleaningStrategy, ImageProcessingStrategy):
        with pytest.raises(ValueError, match="Malformed MinIO URL"):
            strat.execute(
                {
                    "task_id": "t-bad-url",
                    "job_id": "j-bad-url",
                    "raw_data_url": "minio://only-bucket",
                    "chunk_index": 0,
                }
            )


def test_image_strategy_closes_file_handle_and_preserves_use_gpu_on_oom(monkeypatch, tmp_path):
    from PIL import Image
    import strategies.image_processing as img_mod

    monkeypatch.setattr(img_mod.tempfile, "gettempdir", lambda: str(tmp_path))
    zip_bytes = io.BytesIO()
    with zipfile.ZipFile(zip_bytes, "w") as zf:
        img_buf = io.BytesIO()
        Image.new("RGB", (8, 8), color=(10, 20, 30)).save(img_buf, format="PNG")
        zf.writestr("sample.png", img_buf.getvalue())

    def fake_download(_url, local_path, timeout=120):
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        pathlib.Path(local_path).write_bytes(zip_bytes.getvalue())
        return local_path

    monkeypatch.setattr(img_mod.storage, "download_from_url", fake_download)
    monkeypatch.setattr(img_mod.storage, "upload_to_url", lambda *a, **kw: True)
    monkeypatch.setattr(img_mod, "USE_GPU", True)
    monkeypatch.setattr(
        img_mod,
        "_sobel_edge_detect",
        lambda arr, use_gpu=True: (_ for _ in ()).throw(RuntimeError("CUDA out of memory"))
        if use_gpu
        else arr[:, :, 0],
    )
    monkeypatch.setattr(img_mod, "_contrast_enhance", lambda arr, factor=1.5, use_gpu=True: arr)

    res = ImageProcessingStrategy.execute(
        {
            "task_id": "img-oom-1",
            "job_id": "job-img-oom",
            "raw_data_url": "minio://daemon-jobs/raw/imgs.zip",
            "raw_data_get_url": "https://r2.example/get",
            "result_put_urls": {
                "edges": "https://r2.example/edges",
                "enhanced": "https://r2.example/enhanced",
            },
            "chunk_index": 0,
            "compute_mode": "any",
        }
    )
    assert res["device"] == "CPU (fallback)"
    assert img_mod.USE_GPU is True
    assert not (tmp_path / "daemon_worker" / "img-oom-1_extract").exists()
    assert not (tmp_path / "daemon_worker" / "img-oom-1_payload.zip").exists()


def test_packaging_and_infra_configs_hardened():
    req_api = pathlib.Path(ORCH_DIR, "requirements-api.txt").read_text(encoding="utf-8")
    assert "numpy" not in req_api
    assert "Pillow" not in req_api
    assert "torch" not in req_api

    req_coord = pathlib.Path(ORCH_DIR, "requirements-coordinator.txt").read_text(encoding="utf-8")
    assert "numpy" in req_coord
    assert "Pillow" in req_coord
    assert "torch" in req_coord

    df_coord = pathlib.Path(ORCH_DIR, "Dockerfile.coordinator").read_text(encoding="utf-8")
    assert "requirements-coordinator.txt" in df_coord

    nginx_conf = pathlib.Path(BASE_DIR, "deploy", "nginx.conf").read_text(encoding="utf-8")
    assert "map $http_x_forwarded_proto $forwarded_proto" in nginx_conf
    assert "map $http_upgrade $connection_upgrade" in nginx_conf
    assert "client_body_timeout 600s;" in nginx_conf
    assert "send_timeout 600s;" in nginx_conf
    assert "proxy_connect_timeout 60s;" in nginx_conf

    compose_prod = pathlib.Path(BASE_DIR, "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert '"127.0.0.1:5672:5672"' in compose_prod
    for key in (
        "RABBITMQ_HEARTBEAT",
        "COORDINATOR_IDLE_POLL_SECONDS",
        "PRESIGNED_URL_TTL_SECONDS",
        "EVENT_TTL_SECONDS",
        "MAX_CHUNK_RETRIES",
        "WORKER_PUBLIC_RABBITMQ_URL",
        "EXPOSE_WORKER_COMMAND_TOKEN",
    ):
        assert key in compose_prod
