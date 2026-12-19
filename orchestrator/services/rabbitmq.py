import json
import logging
import threading
import time
from typing import Any, Callable, List

import pika

from core.config import get_settings

logger = logging.getLogger(__name__)


class RabbitMQClient:
    """Thread-safe RabbitMQ blocking client with bounded timeouts and batch publishing."""

    def __init__(self):
        self._lock = threading.Lock()
        self.connection: Any = None
        self.channel: Any = None
        self.url = get_settings().effective_rabbitmq_url

    def _connect_unlocked(self) -> bool:
        try:
            settings = get_settings()
            self.url = settings.effective_rabbitmq_url
            parameters = pika.URLParameters(self.url)
            parameters.heartbeat = settings.rabbitmq_heartbeat
            parameters.blocked_connection_timeout = 300
            parameters.socket_timeout = 5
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
    ) -> None:
        """Consume coordinator tasks on a dedicated connection with reconnect backoff."""
        backoff = 1
        while not stop_event.is_set():
            conn = None
            try:
                settings = get_settings()
                queue_name = settings.coordinator_queue
                params = pika.URLParameters(settings.effective_rabbitmq_url)
                params.heartbeat = settings.rabbitmq_heartbeat
                params.blocked_connection_timeout = 300
                params.socket_timeout = 5
                conn = pika.BlockingConnection(params)
                ch = conn.channel()
                ch.queue_declare(queue=queue_name, durable=True)
                ch.basic_qos(prefetch_count=1)
                backoff = 1
                logger.info("Coordinator consumer connected to RabbitMQ queue '%s'.", queue_name)

                for method, _props, body in ch.consume(queue=queue_name, inactivity_timeout=1.0):
                    if stop_event.is_set():
                        break
                    if method is None:
                        continue
                    try:
                        payload = json.loads(body.decode("utf-8"))
                        handler(payload)
                        ch.basic_ack(delivery_tag=method.delivery_tag)
                    except Exception as task_err:
                        logger.error("Coordinator task failed (%s); requeuing.", task_err)
                        try:
                            ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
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
        """Return True when RabbitMQ connection and channel are healthy."""
        with self._lock:
            try:
                if (
                    self.connection
                    and not getattr(self.connection, "is_closed", True)
                    and self.channel
                    and not getattr(self.channel, "is_closed", True)
                ):
                    return True
                if self._connect_unlocked():
                    return bool(self.connection and not getattr(self.connection, "is_closed", True))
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
