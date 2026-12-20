import asyncio
from datetime import datetime, timezone
import logging
from typing import Any, Dict, List, Optional
import uuid

from services.database import db
from services.job_helpers import (
    build_chunk_manifests,
    compute_wall_time_seconds,
    emit_job_event,
    publish_tasks_sync,
)
from services.rabbitmq import rabbitmq_client
from services.storage import attach_presigned_urls, storage

logger = logging.getLogger(__name__)


async def execute_stitch_job(
    job_id: str,
    aggregator_cls: Any = None,
) -> Dict[str, Any]:
    """Run StateAggregator master deduplication and ZIP packaging (lazy-importing aggregator)."""
    target_agg = aggregator_cls
    if target_agg is None:
        from core.aggregator import StateAggregator

        target_agg = StateAggregator
    await target_agg.stitch_results(job_id)
    return {"status": "stitched", "job_id": job_id}


async def execute_aggregate_round(
    job_id: str,
    round_num: int,
    *,
    fedavg_cls: Any = None,
    aggregator_cls: Any = None,
    db_obj: Any = None,
    rmq_obj: Any = None,
    storage_obj: Any = None,
) -> Dict[str, Any]:
    """Aggregate one FedAvg round, dispatch next round shards or trigger final master stitch."""
    target_db = db if db_obj is None else db_obj
    target_rmq = rabbitmq_client if rmq_obj is None else rmq_obj
    target_storage = storage if storage_obj is None else storage_obj

    target_fedavg = fedavg_cls
    if target_fedavg is None:
        from core.fedavg import FedAvgCoordinator

        target_fedavg = FedAvgCoordinator

    job = await target_db.db.jobs.find_one({"job_id": job_id})
    if not job:
        return {"status": "not_found", "job_id": job_id}

    current_round = int(job.get("current_round") or 1)
    if job.get("status") != "processing" or current_round != round_num:
        return {
            "status": "ignored_stale_round",
            "job_id": job_id,
            "requested_round": round_num,
            "current_round": current_round,
        }

    total_rounds = int(job.get("total_rounds") or 1)
    shards_per_round = int(job.get("shards_per_round") or job.get("total_chunks") or 1)
    total = int(job.get("total_chunks") or (total_rounds * shards_per_round) or 1)

    try:
        agg_out = await asyncio.to_thread(target_fedavg.aggregate_round, job, current_round)
    except Exception:
        await target_db.db.jobs.update_one(
            {"job_id": job_id},
            {"$set": {"round_aggregating": None}},
        )
        raise

    round_entry = agg_out["round_entry"]
    global_weights_url = agg_out["global_weights_url"]

    if current_round < total_rounds:
        next_round = current_round + 1
        template = list(job.get("shard_manifest_template") or [])
        target_pool = job.get("pool_id") or "public_pool"
        next_tasks: List[Dict[str, Any]] = []
        for item in template:
            next_task = attach_presigned_urls(
                {
                    "job_id": job_id,
                    "task_id": f"{job_id}-r{next_round}-task-{uuid.uuid4().hex[:6]}",
                    "job_type": "model_training",
                    "raw_data_url": item["raw_data_url"],
                    "chunk_index": item["chunk_index"],
                    "total_chunks": total,
                    "shards_per_round": shards_per_round,
                    "round": next_round,
                    "total_rounds": total_rounds,
                    "compute_mode": job.get("compute_mode") or "gpu_only",
                    "retry_count": 0,
                    "rules": job.get("rules") or {},
                    "training_mode": job.get("training_mode") or "preset",
                    "preset": job.get("preset"),
                    "preprocessor_url": job.get("preprocessor_url"),
                    "custom_model_url": job.get("custom_model_url"),
                    "global_weights_url": global_weights_url,
                    "sample_count": item.get("sample_count"),
                },
                target_storage,
            )
            next_tasks.append(next_task)

        merged_manifests = dict(job.get("chunk_manifests") or {})
        merged_manifests.update(build_chunk_manifests(next_tasks, default_round=next_round))

        await target_db.db.jobs.update_one(
            {"job_id": job_id, "current_round": current_round},
            {
                "$push": {"round_history": round_entry},
                "$set": {
                    "latest_global_weights_url": global_weights_url,
                    "current_round": next_round,
                    "round_completed_chunks": 0,
                    "round_failed_chunks": 0,
                    "round_aggregating": None,
                    "chunk_manifests": merged_manifests,
                },
            },
        )
        loss_val = (
            round_entry["val_loss"]
            if round_entry.get("val_loss") is not None
            else round_entry.get("train_loss")
        )
        acc_val = (
            round_entry["val_accuracy"]
            if round_entry.get("val_accuracy") is not None
            else round_entry.get("train_accuracy")
        )
        await emit_job_event(
            target_db,
            job_id,
            "ORCHESTRATOR",
            "INFO",
            f"Round {current_round}/{total_rounds} FedAvg complete (loss={loss_val}, acc={acc_val}). Dispatching Round {next_round}...",
        )
        await asyncio.to_thread(publish_tasks_sync, target_rmq, target_pool, next_tasks)
        return {"status": "dispatched_next_round", "job_id": job_id, "next_round": next_round}

    completed_at_iso = datetime.now(timezone.utc).isoformat()
    wall_time_s = compute_wall_time_seconds(job.get("created_at"), completed_at_iso)
    workers_used = job.get("workers_participated") or []
    final_set: Dict[str, Any] = {
        "latest_global_weights_url": global_weights_url,
        "progress": 100,
        "status": "stitching",
        "stitched": False,
        "completed_at": completed_at_iso,
        "total_systems_used": len(workers_used),
        "round_aggregating": None,
    }
    if wall_time_s is not None:
        final_set["wall_time_seconds"] = wall_time_s
    await target_db.db.jobs.update_one(
        {"job_id": job_id},
        {
            "$push": {"round_history": round_entry},
            "$set": final_set,
        },
    )
    await execute_stitch_job(job_id, aggregator_cls=aggregator_cls)
    return {"status": "completed", "job_id": job_id, "round": current_round}


async def handle_coordinator_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Handle one deserialized coordinator_tasks message."""
    action = str(payload.get("action") or "").strip().lower()
    job_id = str(payload.get("job_id") or "").strip()
    if not job_id:
        raise ValueError("Coordinator task missing job_id")

    if action == "stitch_job":
        return await execute_stitch_job(job_id)
    if action == "aggregate_round":
        round_num = int(payload.get("round") or 1)
        return await execute_aggregate_round(job_id, round_num)

    logger.warning("Ignoring unknown coordinator action '%s' for job %s", action, job_id)
    return {"status": "ignored_unknown_action", "action": action}
