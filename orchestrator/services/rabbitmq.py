import json
import logging
import threading
from typing import List

import pika

from core.config import get_settings

logger = logging.getLogger(__name__)


class RabbitMQClient:
    """Thread-safe RabbitMQ blocking client with bounded timeouts and batch publishing."""

    def __init__(self):
        self._lock = threading.Lock()
        self.connection = None
        self.channel = None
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

    def publish_tasks(self, pool_id: str, tasks: List[dict]) -> None:
        """Declare queue once and publish a batch of persistent tasks under one lock."""
        if not tasks:
            return
        with self._lock:
            self._ensure_channel_unlocked()
            try:
                self.channel.queue_declare(queue=pool_id, durable=True)
            except Exception as e:
                logger.warning(f"Queue declare failed ({e}), reconnecting...")
                self._connect_unlocked()
                if not self.channel:
                    raise ConnectionError("Reconnection to RabbitMQ failed.")
                self.channel.queue_declare(queue=pool_id, durable=True)

            props = pika.BasicProperties(delivery_mode=2)
            for task_payload in tasks:
                body = json.dumps(task_payload)
                try:
                    self.channel.basic_publish(
                        exchange="",
                        routing_key=pool_id,
                        body=body,
                        properties=props,
                    )
                    logger.info(f"Published task to queue '{pool_id}'")
                except Exception as e:
                    logger.warning(f"Publish failed ({e}), reconnecting and retrying...")
                    self._connect_unlocked()
                    if not self.channel:
                        raise ConnectionError("Reconnection to RabbitMQ failed.")
                    self.channel.queue_declare(queue=pool_id, durable=True)
                    self.channel.basic_publish(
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
