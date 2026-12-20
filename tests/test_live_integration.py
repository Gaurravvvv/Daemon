import io
import json
import os
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
import pika
import pytest
from pymongo import MongoClient

ROOT_DIR = Path(__file__).resolve().parent.parent
ORCH_DIR = ROOT_DIR / "orchestrator"
WORKER_DIR = ROOT_DIR / "worker"

for _path in (ORCH_DIR, WORKER_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from core.config import get_settings  # noqa: E402
from core.security import hash_password  # noqa: E402
from consumer import TaskConsumer  # noqa: E402

RUN_LIVE_INTEGRATION = os.environ.get("RUN_LIVE_INTEGRATION", "").strip() == "1"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not RUN_LIVE_INTEGRATION,
        reason="Set RUN_LIVE_INTEGRATION=1 to run against live Docker/orchestrator stack.",
    ),
]


def _get_live_urls() -> tuple[str, str]:
    api_base = os.environ.get("DAEMON_API_URL", "http://127.0.0.1:8000").rstrip("/")
    coord_base = os.environ.get("DAEMON_COORDINATOR_URL", "http://127.0.0.1:8001").rstrip("/")
    return api_base, coord_base


def _delete_rabbitmq_queue(rabbitmq_url: str, queue_name: str) -> None:
    try:
        conn = pika.BlockingConnection(pika.URLParameters(rabbitmq_url))
        try:
            ch = conn.channel()
            ch.queue_delete(queue=queue_name)
        finally:
            conn.close()
    except Exception:
        pass


def _is_ready(base_url: str) -> bool:
    try:
        resp = httpx.get(f"{base_url}/readyz", timeout=2.0)
        return resp.status_code == 200
    except Exception:
        return False


def _ensure_service_running(script_name: str, base_url: str) -> Optional[subprocess.Popen[bytes]]:
    """Start local orchestrator process if not already listening on base_url."""
    if _is_ready(base_url):
        return None
    proc = subprocess.Popen(
        [sys.executable, script_name],
        cwd=str(ORCH_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 30.0
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"{script_name} exited early with code {proc.returncode}")
        if _is_ready(base_url):
            return proc
        time.sleep(0.4)
    proc.terminate()
    raise TimeoutError(f"Timed out waiting for {script_name} at {base_url}/readyz")


def _stop_managed_process(proc: Optional[subprocess.Popen[bytes]]) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def test_live_full_stack_csv_end_to_end():
    """
    End-to-end live integration test across:
    HTTP API (8000) -> Auth JWT -> Multipart Upload -> MinIO Presigned URLs ->
    RabbitMQ Worker Pool -> TaskConsumer CSV Strategy -> Coordinator (8001) ->
    Master ZIP Stitch -> HTTP ZIP Download & Teardown.
    """
    settings = get_settings()
    api_base, coord_base = _get_live_urls()

    if settings.worker_auth_token and not os.environ.get("WORKER_AUTH_TOKEN"):
        os.environ["WORKER_AUTH_TOKEN"] = settings.worker_auth_token

    run_id = uuid.uuid4().hex[:10]
    pool_id = f"live_int_{run_id}"
    test_email = f"live-int-{run_id}@example.com"
    test_password = f"LiveTest!{run_id}"
    user_id = f"usr-live-{run_id}"

    mongo_client = MongoClient(settings.effective_mongo_uri, serverSelectionTimeoutMS=5000)
    mongo_db = mongo_client[settings.mongo_db_name]

    api_proc: Optional[subprocess.Popen[bytes]] = None
    coord_proc: Optional[subprocess.Popen[bytes]] = None
    consumer: Optional[TaskConsumer] = None
    consumer_thread: Optional[threading.Thread] = None
    consumer_errors: list[BaseException] = []
    job_id: Optional[str] = None
    jwt_token: Optional[str] = None

    try:
        api_proc = _ensure_service_running("api_main.py", api_base)
        coord_proc = _ensure_service_running("coordinator_main.py", coord_base)
        with httpx.Client(timeout=15.0) as client:
            # 1. Verify live readiness for both orchestrator microservices and all 4 backing stores
            api_ready = client.get(f"{api_base}/readyz")
            assert api_ready.status_code == 200, api_ready.text
            api_body = api_ready.json()
            assert api_body.get("status") == "ready", api_body
            assert api_body.get("checks") == {
                "mongo": "ok",
                "redis": "ok",
                "rabbitmq": "ok",
                "minio": "ok",
            }, api_body

            coord_ready = client.get(f"{coord_base}/readyz")
            assert coord_ready.status_code == 200, coord_ready.text
            coord_body = coord_ready.json()
            assert coord_body.get("status") == "ready", coord_body

            # 2. Seed a temporary verified user in MongoDB and verify real /login + /me flow
            now_iso = datetime.now(timezone.utc).isoformat()
            mongo_db.users.insert_one(
                {
                    "user_id": user_id,
                    "first_name": "Live",
                    "last_name": "Integration",
                    "email": test_email,
                    "password_hash": hash_password(test_password),
                    "email_verified": True,
                    "auth_providers": ["local"],
                    "google_id": None,
                    "avatar_url": None,
                    "default_role": "orchestrator",
                    "default_pool_id": pool_id,
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
            )

            login_resp = client.post(
                f"{api_base}/api/v1/auth/login",
                json={"email": test_email, "password": test_password},
            )
            assert login_resp.status_code == 200, login_resp.text
            jwt_token = login_resp.json()["access_token"]
            auth_headers = {"Authorization": f"Bearer {jwt_token}"}

            me_resp = client.get(f"{api_base}/api/v1/auth/me", headers=auth_headers)
            assert me_resp.status_code == 200, me_resp.text
            assert me_resp.json()["user"]["email"] == test_email

            # 3. Upload a dirty CSV dataset to an isolated RabbitMQ pool queue
            dirty_csv = (
                "name,role,score\n"
                "  Alice  , engineer , 95 \n"
                "  Alice  , engineer , 95 \n"
                "   , , \n"
                " Bob , analyst , 88 \n"
                " Charlie , scientist , 91 \n"
            ).encode("utf-8")

            submit_resp = client.post(
                f"{api_base}/api/v1/jobs/upload_and_submit",
                headers=auth_headers,
                data={
                    "job_name": f"Live Integration {run_id}",
                    "job_type": "csv_cleaning",
                    "pool_id": pool_id,
                    "split_count": "2",
                    "compute_mode": "cpu_only",
                    "rules_json": json.dumps(
                        {
                            "remove_duplicates": True,
                            "trim_whitespace": True,
                            "drop_empty_rows": True,
                        }
                    ),
                },
                files={"file": ("dirty_sample.csv", io.BytesIO(dirty_csv), "text/csv")},
            )
            assert submit_resp.status_code == 202, submit_resp.text
            submit_data = submit_resp.json()
            job_id = submit_data["job_id"]
            assert job_id

            # 4. Run a real TaskConsumer connected to real RabbitMQ + MinIO + API
            consumer_ready = threading.Event()

            def _run_worker():
                try:
                    assert consumer is not None
                    consumer.connect(settings.effective_rabbitmq_url)
                    consumer_ready.set()
                    consumer.start_listening()
                except BaseException as exc:  # pragma: no cover - diagnostic capture
                    consumer_ready.set()
                    consumer_errors.append(exc)

            consumer = TaskConsumer(
                pool_id=pool_id,
                orchestrator_url=api_base,
                gpu_info={"has_gpu": False},
            )
            consumer_thread = threading.Thread(target=_run_worker, name="live-int-worker", daemon=True)
            consumer_thread.start()
            assert consumer_ready.wait(timeout=10), "Worker failed to connect to RabbitMQ"
            assert not consumer_errors, f"Worker error during connect: {consumer_errors}"

            # 5. Poll live API until Coordinator finishes stitching master ZIP
            deadline = time.time() + 45.0
            final_job: Optional[Dict[str, Any]] = None
            while time.time() < deadline:
                assert not consumer_errors, f"Worker failed during run: {consumer_errors}"
                job_resp = client.get(f"{api_base}/api/v1/jobs/{job_id}", headers=auth_headers)
                assert job_resp.status_code == 200, job_resp.text
                final_job = job_resp.json()
                if final_job.get("status") == "completed" and final_job.get("stitched"):
                    break
                assert final_job.get("status") != "failed", f"Job failed unexpectedly: {final_job}"
                time.sleep(0.5)

            assert final_job is not None
            assert final_job.get("status") == "completed", f"Timed out waiting for completion: {final_job}"
            assert final_job.get("stitched") is True

            # 6. Download real stitched ZIP from API/MinIO (following presigned 307 if remote) and verify CSV
            dl_resp = client.get(
                f"{api_base}/api/v1/jobs/{job_id}/download",
                headers=auth_headers,
                follow_redirects=True,
            )
            assert dl_resp.status_code == 200, dl_resp.text
            assert len(dl_resp.content) > 0

            with zipfile.ZipFile(io.BytesIO(dl_resp.content)) as zf:
                names = zf.namelist()
                assert len(names) >= 1, "Master ZIP contains no files"
                master_csv_name = f"cleaned_master_{job_id}.csv"
                assert master_csv_name in names, f"Expected master CSV {master_csv_name} in ZIP, got: {names}"
                master_text = zf.read(master_csv_name).decode("utf-8", errors="replace")
                assert "Alice,engineer,95" in master_text
                assert "Bob,analyst,88" in master_text
                assert "Charlie,scientist,91" in master_text
                assert master_text.count("Alice") == 1, f"Duplicate row was not deduplicated:\n{master_text}"
    finally:
        # Stop live RabbitMQ consumer thread cleanly on its connection thread
        if consumer is not None and consumer.connection is not None and consumer.channel is not None:
            try:
                consumer.connection.add_callback_threadsafe(consumer.channel.stop_consuming)
            except Exception:
                pass
        if consumer_thread is not None and consumer_thread.is_alive():
            consumer_thread.join(timeout=5)
        if consumer is not None and consumer.connection is not None:
            try:
                if consumer.connection.is_open:
                    consumer.connection.close()
            except Exception:
                pass

        # Clean up test job via API (also deletes MinIO artifacts and Mongo records)
        if job_id and jwt_token:
            try:
                with httpx.Client(timeout=10.0) as cleanup_client:
                    cleanup_client.delete(
                        f"{api_base}/api/v1/jobs/{job_id}",
                        headers={"Authorization": f"Bearer {jwt_token}"},
                    )
            except Exception:
                pass

        if job_id:
            try:
                mongo_db.jobs.delete_many({"job_id": job_id})
                mongo_db.job_events.delete_many({"job_id": job_id})
                mongo_db.task_claims.delete_many({"job_id": job_id})
            except Exception:
                pass

        try:
            mongo_db.users.delete_many({"user_id": user_id})
        except Exception:
            pass
        mongo_client.close()
        _delete_rabbitmq_queue(settings.effective_rabbitmq_url, pool_id)
        _stop_managed_process(coord_proc)
        _stop_managed_process(api_proc)
