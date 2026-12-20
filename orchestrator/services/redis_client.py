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
        self._connect_lock = threading.Lock()
        self._last_reconnect_attempt: float = 0.0
        self._reconnect_cooldown_s: float = 10.0
        self._auto_reconnect: bool = False
        self.lease_ttl = 15  # seconds

    def _mark_disconnected(self) -> None:
        """Drop the broken Redis client without clearing redis_url so auto-reconnect can heal."""
        self._auto_reconnect = True
        client = self.client
        self.client = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _prune_memory_ephemeral(self, now: Optional[float] = None) -> None:
        """Evict expired entries from the in-memory ephemeral fallback cache."""
        ts = time.time() if now is None else now
        expired = [k for k, (_, exp) in list(self._memory_ephemeral.items()) if ts >= exp]
        for k in expired:
            self._memory_ephemeral.pop(k, None)

    def _prune_memory_rate_limits_unlocked(self, now: Optional[float] = None) -> None:
        """Evict expired entries from the in-memory rate-limit table (caller holds _rate_limit_lock)."""
        ts = time.time() if now is None else now
        expired = [k for k, (_, exp) in list(self._memory_rate_limits.items()) if ts >= exp]
        for k in expired:
            self._memory_rate_limits.pop(k, None)

    def connect(self):
        self._auto_reconnect = True
        self._last_reconnect_attempt = time.monotonic()
        try:
            import redis

            self.redis_url = get_settings().effective_redis_url
            if not self.redis_url:
                self.client = None
                return
            self.client = redis.Redis.from_url(
                self.redis_url,
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
                health_check_interval=30,
                socket_keepalive=True,
                retry_on_timeout=True,
            )
            self.client.ping()
            logger.info("Successfully connected to Redis for heartbeat leasing.")
        except Exception as e:
            logger.warning(f"Could not connect to Redis ({e}). Operating in in-memory fallback lease mode.")
            self.client = None

    def _get_client(self):
        """Return active Redis client, auto-reconnecting after cooldown if redis_url is configured."""
        if self.client is not None:
            return self.client
        if not self.redis_url or not self._auto_reconnect:
            return None
        now = time.monotonic()
        with self._connect_lock:
            if self.client is not None:
                return self.client
            if (now - self._last_reconnect_attempt) < self._reconnect_cooldown_s:
                return None
            self.connect()
            return self.client

    def ping(self) -> bool:
        """Check Redis liveness with bounded socket timeouts."""
        if self.client is None:
            self.connect()
        if self.client is None:
            return False
        try:
            return bool(self.client.ping())
        except Exception:
            self._mark_disconnected()
            return False

    def close(self) -> None:
        """Close the active Redis client if open."""
        self._auto_reconnect = False
        client = self.client
        self.client = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def acquire_leader_lock(self, lock_name: str, owner_id: str, ttl: int = 12) -> bool:
        """Acquire or renew an exclusive Redis leader lock, falling back to True when disconnected."""
        key = f"lock:{lock_name}"
        client = self._get_client()
        if client is not None:
            try:
                if client.set(key, owner_id, nx=True, ex=ttl):
                    return True
                current = client.get(key)
                if current == owner_id:
                    client.expire(key, ttl)
                    return True
                return False
            except Exception as e:
                logger.warning(f"Redis acquire_leader_lock failed ({e}), falling back to single-node mode.")
                self._mark_disconnected()
        return True

    def renew_lease(self, worker_id: str, pool_id: str = "public_pool") -> bool:
        """Set / renew worker lease with 15s expiration."""
        key = f"worker:{worker_id}:lease"
        val = f"{pool_id}:{int(time.time())}"
        client = self._get_client()
        if client is not None:
            try:
                client.set(key, val, ex=self.lease_ttl)
                client.sadd("active_workers_set", worker_id)
                return True
            except Exception as e:
                logger.warning(f"Redis renew_lease failed ({e}), falling back to memory.")
                self._mark_disconnected()

        self._memory_leases[worker_id] = time.time() + self.lease_ttl
        return True

    def is_worker_alive(self, worker_id: str) -> bool:
        key = f"worker:{worker_id}:lease"
        client = self._get_client()
        if client is not None:
            try:
                return bool(client.exists(key))
            except Exception:
                self._mark_disconnected()

        exp = self._memory_leases.get(worker_id, 0)
        return time.time() < exp

    def get_active_workers(self) -> List[str]:
        """Return list of worker_ids that currently hold a valid lease using batched MGET."""
        active = []
        client = self._get_client()
        if client is not None:
            try:
                workers = list(client.smembers("active_workers_set") or [])
                if not workers:
                    return []
                lease_keys = [f"worker:{w}:lease" for w in workers]
                values = client.mget(lease_keys)
                stale = []
                for w, val in zip(workers, values):
                    if val is not None:
                        active.append(w)
                    else:
                        stale.append(w)
                if stale:
                    client.srem("active_workers_set", *stale)
                return active
            except Exception:
                self._mark_disconnected()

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
        ttl = max(1, ttl_seconds)
        client = self._get_client()
        if client is not None:
            try:
                client.set(key, encoded, ex=ttl)
                return
            except Exception as e:
                logger.warning(f"Redis set_json_ephemeral failed ({e}), using memory fallback.")
                self._mark_disconnected()
        now = time.time()
        self._prune_memory_ephemeral(now)
        self._memory_ephemeral[key] = (encoded, now + ttl)

    def get_json_ephemeral(self, key: str) -> Optional[Dict[str, Any]]:
        """Read short-lived JSON payload from Redis or memory fallback."""
        client = self._get_client()
        if client is not None:
            try:
                raw = client.get(key)
                if raw:
                    return json.loads(raw)
                return None
            except Exception as e:
                logger.warning(f"Redis get_json_ephemeral failed ({e}), checking memory fallback.")
                self._mark_disconnected()
        now = time.time()
        entry = self._memory_ephemeral.get(key)
        if not entry:
            return None
        encoded, exp = entry
        if now >= exp:
            self._memory_ephemeral.pop(key, None)
            self._prune_memory_ephemeral(now)
            return None
        return json.loads(encoded)

    def delete_ephemeral(self, key: str) -> None:
        """Remove an ephemeral key from Redis and memory fallback."""
        self._memory_ephemeral.pop(key, None)
        client = self._get_client()
        if client is not None:
            try:
                client.delete(key)
            except Exception:
                self._mark_disconnected()

    def consume_json_ephemeral(self, key: str) -> Optional[Dict[str, Any]]:
        """Atomically fetch and delete an ephemeral key (for single-use exchange codes/states)."""
        client = self._get_client()
        if client is not None:
            try:
                raw = None
                if hasattr(client, "getdel"):
                    raw = client.getdel(key)
                else:
                    raw = client.get(key)
                    if raw:
                        client.delete(key)
                if raw:
                    return json.loads(raw)
                return None
            except Exception as e:
                logger.warning(f"Redis consume_json_ephemeral failed ({e}), falling back to memory.")
                self._mark_disconnected()
        entry = self._memory_ephemeral.pop(key, None)
        if not entry:
            return None
        encoded, exp = entry
        if time.time() >= exp:
            return None
        return json.loads(encoded)

    def increment_rate_limit(self, key: str, window_seconds: int = 60) -> Tuple[int, int]:
        """Increment fixed-window counter in Redis (or locked memory) returning (count, retry_after_s)."""
        window = max(1, window_seconds)
        client = self._get_client()
        if client is not None:
            try:
                raw_count = client.incr(key)
                if not isinstance(raw_count, int):
                    raise TypeError("Redis client mock returned non-int count")
                count = raw_count
                if count == 1:
                    client.expire(key, window)
                    ttl = window
                else:
                    ttl = int(client.ttl(key))
                    if ttl <= 0:
                        client.expire(key, window)
                        ttl = window
                return count, max(1, ttl)
            except (TypeError, AttributeError):
                pass
            except Exception as e:
                logger.warning(f"Redis increment_rate_limit failed ({e}), falling back to memory.")
                self._mark_disconnected()

        now = time.time()
        with self._rate_limit_lock:
            self._prune_memory_rate_limits_unlocked(now)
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
        client = self._get_client()
        if client is not None:
            try:
                for k in client.scan_iter(match=f"{prefix}*"):
                    client.delete(k)
            except Exception:
                self._mark_disconnected()


redis_manager = RedisManager()

