from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


_EPHEMERAL_MANIFEST_KEYS = (
    "raw_data_get_url",
    "preprocessor_get_url",
    "custom_model_get_url",
    "global_weights_get_url",
    "result_put_urls",
)


def compute_wall_time_seconds(started_at: Optional[str], completed_at: str) -> Optional[float]:
    """Return elapsed wall-clock seconds between ISO timestamps, or None if unavailable."""
    if not started_at:
        return None
    try:
        t0 = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
        if t0.tzinfo is None:
            t0 = t0.replace(tzinfo=timezone.utc)
        if t1.tzinfo is None:
            t1 = t1.replace(tzinfo=timezone.utc)
        return round(max(0.0, (t1 - t0).total_seconds()), 3)
    except Exception:
        return None


def sanitize_manifest_for_db(task: Dict[str, Any]) -> Dict[str, Any]:
    """Strip short-lived presigned URLs from a task manifest before persisting to MongoDB."""
    return {k: v for k, v in task.items() if k not in _EPHEMERAL_MANIFEST_KEYS}


def build_chunk_manifests(tasks: List[Dict[str, Any]], default_round: int = 1) -> Dict[str, Dict[str, Any]]:
    """Index sanitized chunk manifests by '<round>:<chunk_index>' for dead-worker orphan recovery."""
    manifests: Dict[str, Dict[str, Any]] = {}
    for task in tasks:
        chunk_idx = task.get("chunk_index", 0)
        round_num = int(task.get("round") or default_round)
        manifests[f"{round_num}:{chunk_idx}"] = sanitize_manifest_for_db(task)
    return manifests


def publish_tasks_sync(rmq_client: Any, pool_id: str, tasks: List[Dict[str, Any]]) -> None:
    """Publish a list of task manifests using batch publish_tasks when available or publish_task fallback."""
    if not tasks:
        return
    if hasattr(rmq_client, "publish_tasks"):
        rmq_client.publish_tasks(pool_id, tasks)
    else:
        for task in tasks:
            rmq_client.publish_task(pool_id, task)


async def emit_job_event(
    db_obj: Any,
    job_id: str,
    source: str,
    level: str,
    message: str,
    worker_id: Optional[str] = None,
) -> None:
    """Persist a timestamped execution event in the job_events collection."""
    now = datetime.now(timezone.utc)
    event: Dict[str, Any] = {
        "job_id": job_id,
        "timestamp": now.isoformat(),
        "created_at_dt": now,
        "source": source,
        "level": level,
        "message": message,
    }
    if worker_id:
        event["worker_id"] = worker_id
    await db_obj.db.job_events.insert_one(event)
