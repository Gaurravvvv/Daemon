import json
import logging
import os
import threading
import time
import traceback
from typing import Dict, Optional
import uuid

import pika
import requests

from strategies.image_processing import ImageProcessingStrategy
from strategies.csv_cleaning import CSVCleaningStrategy
from strategies.text_cleaning import TextCleaningStrategy

try:
    from strategies.model_training import ModelTrainingStrategy
except ImportError:
    ModelTrainingStrategy = None

TRAINING_STRATEGY_ALIASES = (
    "model_training",
    "training",
    "train",
    "ml_training",
    "nn_training",
    "fedavg",
    "pytorch",
)

logger = logging.getLogger(__name__)


class UnsupportedStrategyError(ValueError):
    """Raised when a task payload requests a removed or unknown job strategy."""


class TaskConsumer:
    def __init__(self, pool_id: str, orchestrator_url: str, gpu_info: dict = None):
        self.pool_id = pool_id
        self.orchestrator_url = orchestrator_url
        self.worker_id = f"NODE-{uuid.uuid4().hex[:6].upper()}"
        self.gpu_info = gpu_info or {"has_gpu": False}
        self.announced_jobs = set()
        self.connection = None
        self.channel = None

    def _worker_headers(self) -> Optional[Dict[str, str]]:
        token = (os.environ.get("WORKER_AUTH_TOKEN") or "").strip()
        return {"X-Worker-Token": token} if token else None

    def _emit(self, job_id: str, level: str, message: str):
        """Fire-and-forget event push to the Orchestrator."""
        try:
            headers = self._worker_headers()
            post_kwargs = {
                "json": {
                    "source": "WORKER",
                    "level": level,
                    "message": message,
                    "worker_id": self.worker_id,
                },
                "timeout": 3,
            }
            if headers:
                post_kwargs["headers"] = headers
            requests.post(
                f"{self.orchestrator_url}/api/v1/jobs/{job_id}/events",
                **post_kwargs,
            )
        except Exception:
            pass  # never let event logging kill the worker

    def connect(self, rabbitmq_url: str):
        try:
            parameters = pika.URLParameters(rabbitmq_url)
            parameters.heartbeat = int(os.environ.get("RABBITMQ_HEARTBEAT", "60"))
            parameters.blocked_connection_timeout = 300
            parameters.socket_timeout = 10
            self.connection = pika.BlockingConnection(parameters)
            self.channel = self.connection.channel()

            # Ensure the queue exists
            self.channel.queue_declare(queue=self.pool_id, durable=True)
            logger.info(f"Created channel={self.channel.channel_number}")
            logger.info(f"Worker connected to RabbitMQ. Listening on pool: {self.pool_id}")

            # Set QOS so worker only gets 1 task at a time
            self.channel.basic_qos(prefetch_count=1)
            self.channel.basic_consume(
                queue=self.pool_id,
                on_message_callback=self.process_message,
            )
        except Exception as e:
            logger.error(f"Failed to connect to RabbitMQ: {e}")
            self.connection = None
            self.channel = None
            raise

    def _check_compute_eligibility(self, task_payload: dict) -> bool:
        """Check if this worker meets the job's compute_mode requirement."""
        compute_mode = task_payload.get("compute_mode", "any")

        if compute_mode == "gpu_only" and not self.gpu_info.get("has_gpu"):
            return False

        # cpu_only and any are always eligible
        return True

    def _execute_strategy(self, clean_type: str, task_payload: dict) -> dict:
        """Execute the strategy matching the normalized job type."""
        if clean_type in ("csv", "csv_cleaning", "tabular", "data_cleaning", "structured"):
            return CSVCleaningStrategy.execute(task_payload)
        if clean_type in ("text", "text_cleaning", "jsonl", "ndjson", "unstructured", "corpus", "llm_prep"):
            return TextCleaningStrategy.execute(task_payload)
        if clean_type in TRAINING_STRATEGY_ALIASES:
            return ModelTrainingStrategy.execute(task_payload)
        if clean_type in ("image", "image_processing"):
            return ImageProcessingStrategy.execute(task_payload)
        raise UnsupportedStrategyError(f"Unsupported job strategy: {clean_type!r}")

    def process_message(self, ch, method, properties, body):
        task_payload = None
        task_id = "unknown"
        try:
            task_payload = json.loads(body)
            task_id = task_payload.get("task_id", "unknown")
            job_id = task_payload.get("job_id", "unknown")
            chunk_index = task_payload.get("chunk_index", "?")
            chunk_label = (chunk_index + 1) if isinstance(chunk_index, int) else chunk_index
            total_chunks = task_payload.get("total_chunks", 10)
            job_type = task_payload.get("job_type", "")
            compute_mode = task_payload.get("compute_mode", "any")

            logger.info(f"Received task: {task_id} (job: {job_id}, compute: {compute_mode})")

            # Announce worker connection to this job's live feed if not yet announced
            if job_id != "unknown" and job_id not in self.announced_jobs:
                self.announced_jobs.add(job_id)
                if self.gpu_info.get("has_gpu"):
                    hw_tag = f"[GPU: {self.gpu_info.get('device_name', 'CUDA')} ({self.gpu_info.get('vram_gb', '?')}GB)]"
                else:
                    hw_tag = "[CPU MODE]"
                self._emit(job_id, "SYSTEM", f"{self.worker_id} connected to pool '{self.pool_id}' {hw_tag}")

            # ── Compute Mode Gate ──
            if not self._check_compute_eligibility(task_payload):
                logger.info(f"Task {task_id} requires GPU but this worker has no GPU. Requeuing...")
                self._emit(job_id, "WARNING", f"{self.worker_id} skipped chunk {chunk_label} — requires GPU, this node is CPU-only. Requeued.")
                time.sleep(2)  # Backoff delay to prevent tight CPU thrashing
                # NACK + requeue so a GPU worker can pick it up
                ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
                return

            self._emit(job_id, "INFO", f"{self.worker_id} picked up chunk {chunk_label}/{total_chunks}")

            headers = self._worker_headers()

            # Check if job is halted or completed before doing work
            try:
                get_kwargs = {"timeout": 5}
                if headers:
                    get_kwargs["headers"] = headers
                job_res = requests.get(
                    f"{self.orchestrator_url}/api/v1/jobs/{job_id}",
                    **get_kwargs,
                )
                if job_res.ok:
                    job_data = job_res.json()
                    if job_data.get("status") in ["halted", "completed"]:
                        logger.info(f"Job {job_id} is {job_data.get('status')}. Discarding task {task_id}.")
                        self._emit(job_id, "WARNING", f"{self.worker_id} discarded chunk {chunk_label} — job is {job_data.get('status').upper()}")
                        ch.basic_ack(delivery_tag=method.delivery_tag)
                        return
            except requests.exceptions.RequestException as e:
                logger.warning(f"Could not reach orchestrator for status check, proceeding anyway: {e}")

            # Determine actual execution device for this strategy & compute_mode
            clean_type = str(job_type).lower().strip()
            gpu_capable_strategy = clean_type in (
                "image", "image_processing",
                *TRAINING_STRATEGY_ALIASES,
            )
            device_tag = (
                "GPU"
                if (gpu_capable_strategy and self.gpu_info.get("has_gpu") and compute_mode != "cpu_only")
                else "CPU"
            )

            # Base daemon-worker containers without PyTorch must requeue training tasks for daemon-worker-train
            if clean_type in TRAINING_STRATEGY_ALIASES and ModelTrainingStrategy is None:
                logger.warning(f"Task {task_id} requires PyTorch runtime (daemon-worker-train). Requeuing...")
                self._emit(
                    job_id,
                    "WARNING",
                    f"{self.worker_id} lacks PyTorch runtime for training task - requeued for daemon-worker-train",
                )
                time.sleep(2)
                ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
                return

            # Best-effort in-flight claim for dead-worker orphan chunk recovery
            if isinstance(chunk_index, int) and not isinstance(chunk_index, bool) and job_id != "unknown":
                try:
                    claim_kwargs = {
                        "json": {
                            "task_id": str(task_id),
                            "chunk_index": chunk_index,
                            "worker_id": self.worker_id,
                            "round": int(task_payload.get("round") or 1),
                        },
                        "timeout": 3,
                    }
                    if headers:
                        claim_kwargs["headers"] = headers
                    requests.post(
                        f"{self.orchestrator_url}/api/v1/jobs/{job_id}/task_claim",
                        **claim_kwargs,
                    )
                except requests.exceptions.RequestException:
                    pass

            # Execute the correct strategy (pumping AMQP heartbeats on connection thread when active)
            logger.info(f"Executing strategy '{job_type}' for task {task_id} on [{device_tag}]...")
            self._emit(job_id, "INFO", f"{self.worker_id} processing chunk {chunk_label} [{device_tag}] (strategy: {job_type})")

            start_time = time.time()

            if self.connection is not None and hasattr(self.connection, "process_data_events"):
                res_box = []
                exc_box = []

                def _run_target():
                    try:
                        res_box.append(self._execute_strategy(clean_type, task_payload))
                    except Exception as inner_exc:
                        exc_box.append(inner_exc)

                worker_thread = threading.Thread(target=_run_target, daemon=True)
                worker_thread.start()
                while worker_thread.is_alive():
                    try:
                        self.connection.process_data_events(time_limit=1)
                    except Exception:
                        pass
                    worker_thread.join(timeout=0.05)
                if exc_box:
                    raise exc_box[0]
                result = res_box[0]
            else:
                result = self._execute_strategy(clean_type, task_payload)

            elapsed = round(time.time() - start_time, 2)
            actual_device = result.get("device") or device_tag

            # If strategy fell back to CPU, dynamically demote worker to avoid claiming further gpu_only jobs
            if "fallback" in str(actual_device).lower() and self.gpu_info.get("has_gpu"):
                logger.warning(f"GPU processing failed for {task_id}. Demoting worker {self.worker_id} to CPU mode.")
                self.gpu_info["has_gpu"] = False

            logger.info(f"Strategy completed for task {task_id}. Result: {result.get('status', 'unknown')}")

            # Acknowledge the message (removes it from queue)
            ch.basic_ack(delivery_tag=method.delivery_tag)

            # Ping Orchestrator to update progress
            try:
                complete_payload = {
                    "total_chunks": total_chunks,
                    "status": "success",
                    "chunk_index": chunk_index,
                    "worker_id": self.worker_id,
                    "execution_time_s": elapsed,
                    "device": str(actual_device),
                    "round": task_payload.get("round"),
                }
                if clean_type in TRAINING_STRATEGY_ALIASES:
                    complete_payload["num_samples"] = result.get("sample_count")
                    complete_payload["train_loss"] = result.get("loss")
                    complete_payload["train_acc"] = result.get("accuracy")

                post_kwargs = {"json": complete_payload, "timeout": 5}
                if headers:
                    post_kwargs["headers"] = headers
                resp = requests.post(
                    f"{self.orchestrator_url}/api/v1/jobs/{job_id}/task_complete",
                    **post_kwargs,
                )
                if resp.ok:
                    progress_data = resp.json()
                    new_progress = progress_data.get("progress", "?")
                    logger.info(f"Progress updated for job {job_id}: {new_progress}%")

                    if clean_type in ("csv", "csv_cleaning", "tabular", "data_cleaning", "structured"):
                        retained = result.get("retained_rows", "?")
                        dups = result.get("duplicates_removed", 0)
                        pii = result.get("pii_masked", 0)
                        thr = result.get("throughput", 0)
                        self._emit(job_id, "SUCCESS", f"{self.worker_id} cleaned chunk {chunk_label}/{total_chunks} [{actual_device}]: {retained} rows retained ({dups} dups dropped, {pii} PII scrubbed) at {thr} rows/s in {elapsed}s — progress: {new_progress}%")
                    elif clean_type in ("text", "text_cleaning", "jsonl", "ndjson", "unstructured", "corpus", "llm_prep"):
                        retained = result.get("retained_documents", "?")
                        dups = result.get("duplicates_removed", 0)
                        dropped = result.get("low_quality_dropped", 0)
                        pii = result.get("pii_masked", 0)
                        tokens = result.get("estimated_tokens", 0)
                        thr = result.get("throughput", 0)
                        self._emit(job_id, "SUCCESS", f"{self.worker_id} cleaned chunk {chunk_label}/{total_chunks} [{actual_device}]: {retained} docs retained ({dropped} low-quality, {dups} dups, {pii} PII scrubbed, ~{tokens} tokens) at {thr} docs/s in {elapsed}s — progress: {new_progress}%")
                    elif clean_type in TRAINING_STRATEGY_ALIASES:
                        round_num = result.get("round", task_payload.get("round", 1))
                        samples = result.get("sample_count", "?")
                        loss_val = result.get("loss", "?")
                        acc_val = result.get("accuracy")
                        acc_str = f", acc={acc_val:.4f}" if isinstance(acc_val, (int, float)) else ""
                        self._emit(job_id, "SUCCESS", f"{self.worker_id} trained round {round_num} chunk {chunk_label}/{total_chunks} [{actual_device}]: {samples} samples, loss={loss_val}{acc_str} in {elapsed}s - progress: {new_progress}%")
                    else:
                        self._emit(job_id, "SUCCESS", f"{self.worker_id} completed chunk {chunk_label}/{total_chunks} [{actual_device}] in {elapsed}s — progress: {new_progress}%")
                else:
                    logger.warning(f"Orchestrator returned {resp.status_code} for progress update")
                    self._emit(job_id, "SUCCESS", f"{self.worker_id} completed chunk {chunk_label}/{total_chunks} in {elapsed}s")
            except requests.exceptions.RequestException as ping_err:
                logger.error(f"Failed to ping orchestrator for progress: {ping_err}")
                self._emit(job_id, "SUCCESS", f"{self.worker_id} completed chunk {chunk_label}/{total_chunks} in {elapsed}s")

            logger.info(f"Task {task_id} fully complete.")

        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse task message body: {e}")
            ch.basic_ack(delivery_tag=method.delivery_tag)

        except UnsupportedStrategyError as e:
            logger.error(f"Unsupported strategy for task {task_id}: {e}")
            ch.basic_ack(delivery_tag=method.delivery_tag)
            job_id = task_payload.get("job_id", "unknown") if task_payload else "unknown"
            chunk_index = task_payload.get("chunk_index", 0) if task_payload else 0
            total_chunks = task_payload.get("total_chunks", 10) if task_payload else 10
            raw_job_type = task_payload.get("job_type", "") if task_payload else ""
            self._emit(
                job_id,
                "ERROR",
                f"{self.worker_id} rejected unsupported strategy '{raw_job_type}': {str(e)[:100]}",
            )
            try:
                headers = self._worker_headers()
                fail_kwargs = {
                    "json": {
                        "total_chunks": total_chunks,
                        "status": "failed",
                        "error_message": str(e),
                        "chunk_index": chunk_index,
                        "worker_id": self.worker_id,
                        "round": task_payload.get("round") if task_payload else None,
                    },
                    "timeout": 5,
                }
                if headers:
                    fail_kwargs["headers"] = headers
                requests.post(
                    f"{self.orchestrator_url}/api/v1/jobs/{job_id}/task_complete",
                    **fail_kwargs,
                )
            except Exception:
                pass

        except Exception as e:
            logger.error(f"Error processing task: {e}")
            logger.error(traceback.format_exc())

            retry_count = int(task_payload.get("retry_count", 0)) if task_payload else 0
            max_retries = int(os.environ.get("MAX_CHUNK_RETRIES", "2"))
            job_id = task_payload.get("job_id", "unknown") if task_payload else "unknown"
            chunk_index = task_payload.get("chunk_index", 0) if task_payload else 0
            chunk_label = (chunk_index + 1) if isinstance(chunk_index, int) else chunk_index
            total_chunks = task_payload.get("total_chunks", 10) if task_payload else 10

            if retry_count < max_retries:
                # Transient error: republish updated JSON with incremented retry_count and ack original
                logger.warning(f"Task {task_id} failed transiently (attempt {retry_count + 1}). Republishing...")
                self._emit(job_id, "WARNING", f"{self.worker_id} chunk {chunk_label} transient error: {str(e)[:70]}. Requeuing...")
                time.sleep(1.5)
                if task_payload is not None:
                    task_payload["retry_count"] = retry_count + 1
                    try:
                        ch.basic_publish(
                            exchange="",
                            routing_key=self.pool_id,
                            body=json.dumps(task_payload),
                            properties=pika.BasicProperties(delivery_mode=2),
                        )
                        ch.basic_ack(delivery_tag=method.delivery_tag)
                    except Exception as pub_err:
                        logger.error(f"Republish failed for task {task_id}: {pub_err}. Falling back to basic_nack.")
                        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
                else:
                    ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
            else:
                # Max retries exceeded: acknowledge to drop poisoned task and record failure in DB
                logger.error(f"Task {task_id} exceeded max retries. Dropping poisoned message.")
                ch.basic_ack(delivery_tag=method.delivery_tag)
                self._emit(job_id, "ERROR", f"{self.worker_id} FAILED chunk {chunk_label} after {retry_count + 1} attempts: {str(e)[:100]}")
                try:
                    headers = self._worker_headers()
                    fail_kwargs = {
                        "json": {
                            "total_chunks": total_chunks,
                            "status": "failed",
                            "error_message": str(e),
                            "chunk_index": chunk_index,
                            "worker_id": self.worker_id,
                            "round": task_payload.get("round") if task_payload else None,
                        },
                        "timeout": 5,
                    }
                    if headers:
                        fail_kwargs["headers"] = headers
                    requests.post(
                        f"{self.orchestrator_url}/api/v1/jobs/{job_id}/task_complete",
                        **fail_kwargs,
                    )
                except Exception:
                    pass

    def start_listening(self):
        if self.channel:
            logger.info("Starting to consume tasks...")
            self.channel.start_consuming()
        else:
            logger.error("Cannot start listening - channel is not initialized. Check RabbitMQ connection.")
