import json
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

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
        self._memory_ephemeral: Dict[str, tuple] = {}
        self._memory_rate_limits: Dict[str, Tuple[int, float]] = {}
        self._rate_limit_lock = threading.Lock()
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

    def set_json_ephemeral(self, key: str, data: Dict[str, Any], ttl_seconds: int) -> None:
        """Store short-lived JSON payload in Redis with TTL and memory fallback."""
        encoded = json.dumps(data)
        ttl = max(1, int(ttl_seconds))
        if self.client is not None:
            try:
                self.client.set(key, encoded, ex=ttl)
                return
            except Exception as e:
                logger.warning(f"Redis set_json_ephemeral failed ({e}), using memory fallback.")
                self.client = None
        self._memory_ephemeral[key] = (encoded, time.time() + ttl)

    def get_json_ephemeral(self, key: str) -> Optional[Dict[str, Any]]:
        """Read short-lived JSON payload from Redis or memory fallback."""
        if self.client is not None:
            try:
                raw = self.client.get(key)
                if raw:
                    return json.loads(raw)
                return None
            except Exception as e:
                logger.warning(f"Redis get_json_ephemeral failed ({e}), checking memory fallback.")
                self.client = None
        entry = self._memory_ephemeral.get(key)
        if not entry:
            return None
        encoded, exp = entry
        if time.time() >= exp:
            self._memory_ephemeral.pop(key, None)
            return None
        return json.loads(encoded)

    def delete_ephemeral(self, key: str) -> None:
        """Remove an ephemeral key from Redis and memory fallback."""
        self._memory_ephemeral.pop(key, None)
        if self.client is not None:
            try:
                self.client.delete(key)
            except Exception:
                pass

    def consume_json_ephemeral(self, key: str) -> Optional[Dict[str, Any]]:
        """Atomically fetch and delete an ephemeral key (for single-use exchange codes/states)."""
        if self.client is not None:
            try:
                raw = None
                if hasattr(self.client, "getdel"):
                    raw = self.client.getdel(key)
                else:
                    raw = self.client.get(key)
                    if raw:
                        self.client.delete(key)
                if raw:
                    return json.loads(raw)
                return None
            except Exception as e:
                logger.warning(f"Redis consume_json_ephemeral failed ({e}), falling back to memory.")
                self.client = None
        entry = self._memory_ephemeral.pop(key, None)
        if not entry:
            return None
        encoded, exp = entry
        if time.time() >= exp:
            return None
        return json.loads(encoded)

    def increment_rate_limit(self, key: str, window_seconds: int = 60) -> Tuple[int, int]:
        """Increment fixed-window counter in Redis (or locked memory) returning (count, retry_after_s)."""
        window = max(1, int(window_seconds))
        if self.client is not None:
            try:
                raw_count = self.client.incr(key)
                if not isinstance(raw_count, int):
                    raise TypeError("Redis client mock returned non-int count")
                count = int(raw_count)
                if count == 1:
                    self.client.expire(key, window)
                    ttl = window
                else:
                    ttl = int(self.client.ttl(key))
                    if ttl <= 0:
                        self.client.expire(key, window)
                        ttl = window
                return count, max(1, ttl)
            except (TypeError, AttributeError):
                pass
            except Exception as e:
                logger.warning(f"Redis increment_rate_limit failed ({e}), falling back to memory.")
                self.client = None

        now = time.time()
        with self._rate_limit_lock:
            entry = self._memory_rate_limits.get(key)
            if not entry or now >= entry[1]:
                expires_at = now + window
                self._memory_rate_limits[key] = (1, expires_at)
                return 1, window
            count = entry[0] + 1
            expires_at = entry[1]
            self._memory_rate_limits[key] = (count, expires_at)
            retry_after = max(1, int(expires_at - now) + 1)
            return count, retry_after

    def reset_rate_limits(self, prefix: str = "daemon:rl:") -> None:
        """Clear in-memory (and matching Redis) rate-limit keys (useful for tests)."""
        with self._rate_limit_lock:
            for k in [key for key in self._memory_rate_limits if key.startswith(prefix)]:
                self._memory_rate_limits.pop(k, None)
        if self.client is not None:
            try:
                for k in self.client.scan_iter(match=f"{prefix}*"):
                    self.client.delete(k)
            except Exception:
                pass


redis_manager = RedisManager()

