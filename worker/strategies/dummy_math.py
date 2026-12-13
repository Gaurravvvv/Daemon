import logging
import time
import json
import os
import tempfile
from storage import should_use_presigned_upload, storage

logger = logging.getLogger(__name__)


class DummyMathStrategy:
    """
    A mathematical strategy for processing tasks.
    Runs CPU/Math computation and uploads the result artifact to MinIO.
    """
    @staticmethod
    def execute(task_payload: dict) -> dict:
        task_id = task_payload.get("task_id", "unknown")
        job_id = task_payload.get("job_id", "unknown")
        chunk_index = task_payload.get("chunk_index", 0)
        raw_data_url = task_payload.get("raw_data_url", "")
        put_urls = task_payload.get("result_put_urls") or {}

        logger.info(f"Starting computation for task {task_id}")

        start_time = time.time()
        # Simulate compute work
        time.sleep(1.5)
        elapsed_ms = int((time.time() - start_time) * 1000)

        result = {
            "task_id": task_id,
            "job_id": job_id,
            "chunk_index": chunk_index,
            "status": "completed",
            "compute_time_ms": elapsed_ms,
            "output": f"Batch compute partition {chunk_index} verified and resolved successfully."
        }

        temp_dir = os.path.join(tempfile.gettempdir(), "daemon_worker")
        os.makedirs(temp_dir, exist_ok=True)
        result_path = os.path.join(temp_dir, f"{task_id}_result.json")

        # Upload result JSON to MinIO (or presigned PUT URL)
        try:
            bucket = os.environ.get("MINIO_BUCKET", "daemon-jobs")
            if raw_data_url.startswith("minio://"):
                parts = raw_data_url.replace("minio://", "").split("/", 1)
                if parts and parts[0]:
                    bucket = parts[0]

            with open(result_path, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2)

            object_key = f"{job_id}/results/{task_id}_math_result.json"
            if should_use_presigned_upload(storage, put_urls.get("result")):
                storage.upload_to_url(put_urls["result"], result_path)
            else:
                storage.upload_result(bucket, result_path, object_key)
            logger.info(f"Uploaded math result to MinIO: {object_key}")
        except Exception as e:
            logger.warning(f"Could not upload result artifact to MinIO: {e}")
        finally:
            if os.path.exists(result_path):
                try:
                    os.remove(result_path)
                except Exception:
                    pass

        logger.info(f"Completed computation for task {task_id}")
        return result
