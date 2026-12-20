import concurrent.futures
import json
import logging
import threading
import time
from typing import Any, Callable, List, Optional

import pika

from core.config import get_settings

logger = logging.getLogger(__name__)

_MAX_COORDINATOR_RETRIES = 3


class RabbitMQClient:
    """Thread-safe RabbitMQ blocking client with bounded timeouts and batch publishing."""

    def __init__(self):
        self._lock = threading.Lock()
        self.connection: Any = None
        self.channel: Any = None
        self.url = get_settings().effective_rabbitmq_url

    @staticmethod
    def _build_parameters(url: str, default_heartbeat: int) -> pika.URLParameters:
        parameters = pika.URLParameters(url)
        if parameters.heartbeat is None:
            parameters.heartbeat = default_heartbeat
        parameters.blocked_connection_timeout = 300
        parameters.socket_timeout = 5
        return parameters

    def _connect_unlocked(self) -> bool:
        try:
            settings = get_settings()
            self.url = settings.effective_rabbitmq_url
            parameters = self._build_parameters(self.url, settings.rabbitmq_heartbeat)
            self.connection = pika.BlockingConnection(parameters)
            self.channel = self.connection.channel()
            logger.info("Successfully connected to RabbitMQ.")
            return True
        except Exception as e:
            logger.error(f"Failed to connect to RabbitMQ: {e}")
            self.connection = None
            self.channel = None
            return False

    def _ensure_channel_unlocked(self) -> None:
        if (
            not self.connection
            or getattr(self.connection, "is_closed", True)
            or not self.channel
            or getattr(self.channel, "is_closed", True)
        ):
            self._connect_unlocked()

        if not self.channel:
            raise ConnectionError("Cannot publish task: RabbitMQ channel is not available.")

    def connect(self):
        with self._lock:
            self._connect_unlocked()

    def publish_task(self, pool_id: str, task_payload: dict):
        self.publish_tasks(pool_id, [task_payload])

    def publish_coordinator_task(self, task_payload: dict) -> None:
        """Publish an asynchronous coordination event (stitch_job / aggregate_round) to the coordinator queue."""
        queue_name = get_settings().coordinator_queue
        self.publish_tasks(queue_name, [task_payload])

    def consume_coordinator_tasks(
        self,
        handler: Callable[[dict], None],
        stop_event: threading.Event,
        on_exhausted: Optional[Callable[[dict, Exception], None]] = None,
    ) -> None:
        """Consume coordinator tasks with AMQP heartbeat pumping and bounded poison-message retries."""
        backoff = 1
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="coordinator-task-exec",
        ) as executor:
            while not stop_event.is_set():
                conn = None
                try:
                    settings = get_settings()
                    queue_name = settings.coordinator_queue
                    params = self._build_parameters(
                        settings.effective_rabbitmq_url,
                        settings.rabbitmq_heartbeat,
                    )
                    conn = pika.BlockingConnection(params)
                    ch = conn.channel()
                    ch.queue_declare(queue=queue_name, durable=True)
                    ch.basic_qos(prefetch_count=1)
                    backoff = 1
                    logger.info("Coordinator consumer connected to RabbitMQ queue '%s'.", queue_name)

                    for method, props, body in ch.consume(queue=queue_name, inactivity_timeout=1.0):
                        if stop_event.is_set():
                            break
                        if method is None:
                            continue

                        try:
                            payload = json.loads(body.decode("utf-8"))
                        except Exception as decode_err:
                            logger.error("Dropping malformed coordinator message (%s).", decode_err)
                            ch.basic_ack(delivery_tag=method.delivery_tag)
                            continue

                        try:
                            future = executor.submit(handler, payload)
                            while True:
                                if stop_event.is_set():
                                    break
                                try:
                                    future.result(timeout=1.5)
                                    break
                                except concurrent.futures.TimeoutError:
                                    conn.process_data_events(time_limit=0)
                            if stop_event.is_set() and not future.done():
                                break
                            ch.basic_ack(delivery_tag=method.delivery_tag)
                        except Exception as task_err:
                            headers = dict(getattr(props, "headers", None) or {})
                            try:
                                retries = int(headers.get("x-daemon-retries", 0) or 0)
                            except (TypeError, ValueError):
                                retries = 0

                            if retries < _MAX_COORDINATOR_RETRIES:
                                next_retry = retries + 1
                                headers["x-daemon-retries"] = next_retry
                                logger.warning(
                                    "Coordinator task failed (%s); republishing retry %d/%d.",
                                    task_err,
                                    next_retry,
                                    _MAX_COORDINATOR_RETRIES,
                                )
                                try:
                                    repub_props = pika.BasicProperties(delivery_mode=2, headers=headers)
                                    ch.basic_publish(
                                        exchange="",
                                        routing_key=queue_name,
                                        body=body,
                                        properties=repub_props,
                                    )
                                    ch.basic_ack(delivery_tag=method.delivery_tag)
                                except Exception as repub_err:
                                    logger.error("Failed to republish coordinator task (%s); nacking.", repub_err)
                                    try:
                                        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
                                    except Exception:
                                        pass
                            else:
                                logger.error(
                                    "Coordinator task exhausted %d retries (%s); marking job failed and acking.",
                                    _MAX_COORDINATOR_RETRIES,
                                    task_err,
                                )
                                if on_exhausted is not None:
                                    try:
                                        on_exhausted(payload, task_err)
                                    except Exception as cb_err:
                                        logger.warning("Coordinator on_exhausted callback failed: %s", cb_err)
                                try:
                                    ch.basic_ack(delivery_tag=method.delivery_tag)
                                except Exception:
                                    pass
                except Exception as exc:
                    if not stop_event.is_set():
                        logger.warning("Coordinator RabbitMQ consumer disconnected (%s); retrying in %ds...", exc, backoff)
                        stop_event.wait(backoff)
                        backoff = min(30, backoff * 2)
                finally:
                    if conn is not None:
                        try:
                            if not getattr(conn, "is_closed", True):
                                conn.close()
                        except Exception:
                            pass

    def publish_tasks(self, pool_id: str, tasks: List[dict]) -> None:
        """Declare queue once and publish a batch of persistent tasks under one lock."""
        if not tasks:
            return
        with self._lock:
            self._ensure_channel_unlocked()
            ch = self.channel
            if ch is None:
                raise ConnectionError("Cannot publish task: RabbitMQ channel is not available.")
            try:
                ch.queue_declare(queue=pool_id, durable=True)
            except Exception as e:
                logger.warning(f"Queue declare failed ({e}), reconnecting...")
                self._connect_unlocked()
                ch = self.channel
                if ch is None:
                    raise ConnectionError("Reconnection to RabbitMQ failed.")
                ch.queue_declare(queue=pool_id, durable=True)

            props = pika.BasicProperties(delivery_mode=2)
            for task_payload in tasks:
                body = json.dumps(task_payload)
                try:
                    ch.basic_publish(
                        exchange="",
                        routing_key=pool_id,
                        body=body,
                        properties=props,
                    )
                    logger.info(f"Published task to queue '{pool_id}'")
                except Exception as e:
                    logger.warning(f"Publish failed ({e}), reconnecting and retrying...")
                    self._connect_unlocked()
                    ch = self.channel
                    if ch is None:
                        raise ConnectionError("Reconnection to RabbitMQ failed.")
                    ch.queue_declare(queue=pool_id, durable=True)
                    ch.basic_publish(
                        exchange="",
                        routing_key=pool_id,
                        body=body,
                        properties=props,
                    )
                    logger.info(f"Successfully re-published task to queue '{pool_id}'")

    def check_health(self) -> bool:
        """Return True when RabbitMQ connection and channel are actively reachable."""
        with self._lock:
            try:
                if (
                    self.connection
                    and not getattr(self.connection, "is_closed", True)
                    and self.channel
                    and not getattr(self.channel, "is_closed", True)
                ):
                    try:
                        self.connection.process_data_events(time_limit=0)
                        return True
                    except Exception:
                        self.connection = None
                        self.channel = None
                if self._connect_unlocked():
                    return bool(
                        self.connection
                        and not getattr(self.connection, "is_closed", True)
                        and self.channel
                        and not getattr(self.channel, "is_closed", True)
                    )
                return False
            except Exception:
                return False

    def close(self):
        with self._lock:
            try:
                if self.connection and not getattr(self.connection, "is_closed", True):
                    self.connection.close()
                    logger.info("RabbitMQ connection closed.")
            except Exception as e:
                logger.warning(f"Error closing RabbitMQ connection: {e}")
            finally:
                self.connection = None
                self.channel = None


rabbitmq_client = RabbitMQClient()
