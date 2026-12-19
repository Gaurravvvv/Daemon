import logging
import time
from typing import Dict, List

from core.config import get_settings

logger = logging.getLogger(__name__)


class RedisManager:
    """
    Manages sliding-window ephemeral worker heartbeat leases and coordinator leader locks.
    Uses Redis TTL (15s lease with 5s worker heartbeat).
    Falls back gracefully to memory/Mongo if Redis is temporarily unreachable.
    """

    def __init__(self):
        self.redis_url = get_settings().effective_redis_url
        self.client = None
        self._memory_leases: Dict[str, float] = {}
        self.lease_ttl = 15  # seconds

    def connect(self):
        try:
            import redis

            self.redis_url = get_settings().effective_redis_url
            self.client = redis.Redis.from_url(
                self.redis_url,
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
            )
            self.client.ping()
            logger.info("Successfully connected to Redis for heartbeat leasing.")
        except Exception as e:
            logger.warning(f"Could not connect to Redis ({e}). Operating in in-memory fallback lease mode.")
            self.client = None

    def ping(self) -> bool:
        """Check Redis liveness with bounded socket timeouts."""
        if self.client is None:
            self.connect()
        if self.client is None:
            return False
        try:
            return bool(self.client.ping())
        except Exception:
            self.client = None
            return False

    def close(self) -> None:
        """Close the active Redis client if open."""
        if self.client is not None:
            try:
                self.client.close()
            except Exception:
                pass
            finally:
                self.client = None

    def acquire_leader_lock(self, lock_name: str, owner_id: str, ttl: int = 12) -> bool:
        """Acquire or renew an exclusive Redis leader lock, falling back to True when disconnected."""
        key = f"lock:{lock_name}"
        if self.client is not None:
            try:
                if self.client.set(key, owner_id, nx=True, ex=ttl):
                    return True
                current = self.client.get(key)
                if current == owner_id:
                    self.client.expire(key, ttl)
                    return True
                return False
            except Exception as e:
                logger.warning(f"Redis acquire_leader_lock failed ({e}), falling back to single-node mode.")
                self.client = None
        return True

    def renew_lease(self, worker_id: str, pool_id: str = "public_pool") -> bool:
        """Set / renew worker lease with 15s expiration."""
        key = f"worker:{worker_id}:lease"
        val = f"{pool_id}:{int(time.time())}"
        if self.client:
            try:
                self.client.set(key, val, ex=self.lease_ttl)
                self.client.sadd("active_workers_set", worker_id)
                return True
            except Exception as e:
                logger.warning(f"Redis renew_lease failed ({e}), falling back to memory.")
                self.client = None

        self._memory_leases[worker_id] = time.time() + self.lease_ttl
        return True

    def is_worker_alive(self, worker_id: str) -> bool:
        key = f"worker:{worker_id}:lease"
        if self.client:
            try:
                return bool(self.client.exists(key))
            except Exception:
                self.client = None

        exp = self._memory_leases.get(worker_id, 0)
        return time.time() < exp

    def get_active_workers(self) -> List[str]:
        """Return list of worker_ids that currently hold a valid lease."""
        active = []
        if self.client:
            try:
                workers = self.client.smembers("active_workers_set")
                for w in workers:
                    if self.client.exists(f"worker:{w}:lease"):
                        active.append(w)
                    else:
                        self.client.srem("active_workers_set", w)
                return active
            except Exception:
                self.client = None

        now = time.time()
        for w, exp in list(self._memory_leases.items()):
            if now < exp:
                active.append(w)
            else:
                self._memory_leases.pop(w, None)
        return active


redis_manager = RedisManager()

