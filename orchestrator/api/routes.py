from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
import asyncio
import os
import io
import ipaddress
import json
import shutil
import socket
import subprocess
import tempfile
import zipfile
from typing import List, Optional, Dict, Any
import uuid
import logging
from datetime import datetime, timezone
from pydantic import BaseModel
from models.schemas import (
    JobSubmitRequest, 
    JobSubmitResponse, 
    WorkerRegisterRequest, 
    WorkerRegisterResponse, 
    WorkerHeartbeatResponse,
    TaskClaimRequest,
    TaskCompleteRequest,
    VerifyPasswordRequest
)
from services.rabbitmq import rabbitmq_client
from services.storage import (
    attach_presigned_urls,
    should_use_download_stream,
    storage,
    upload_from_path_or_bytes,
)
from services.redis_client import redis_manager
from core.config import get_settings
from core.splitter import TaskSplitter
from core.csv_splitter import CSVSplitter
from core.text_splitter import TextSplitter
from core.training_splitter import TrainingSplitter, STARTER_MODEL_PY
from core.ast_sandbox import validate_custom_model_ast, ASTSecurityError
from core.fedavg import FedAvgCoordinator
from core.aggregator import StateAggregator
from core.security import (
    create_job_access_token,
    hash_password,
    require_api_auth,
    require_job_access,
    require_worker_auth,
    verify_password_hash,
)
from services.database import db

router = APIRouter(prefix="/api/v1")
logger = logging.getLogger(__name__)

def _compute_wall_time_seconds(started_at: Optional[str], completed_at: str) -> Optional[float]:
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


def _worker_completion_update(
    worker_id: Optional[str],
    inc_field: str,
    req: Optional[TaskCompleteRequest] = None,
    extra_inc_fields: Optional[List[str]] = None,
    chunk_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Build atomic MongoDB update operator recording chunk count, timing, and participating system ID."""
    update_ops: Dict[str, Any] = {"$inc": {inc_field: 1}}
    for extra_field in (extra_inc_fields or []):
        update_ops["$inc"][extra_field] = 1
    cleaned_wid = (worker_id or "").strip()
    if cleaned_wid:
        safe_wid = cleaned_wid.replace(".", "_").replace("$", "_")
        update_ops["$inc"][f"worker_chunks.{safe_wid}"] = 1
        update_ops["$addToSet"] = {"workers_participated": cleaned_wid}
        if req is not None and req.execution_time_s is not None:
            update_ops["$inc"][f"worker_times.{safe_wid}"] = round(max(0.0, float(req.execution_time_s)), 3)
    if chunk_key is not None:
        update_ops.setdefault("$addToSet", {})["completed_chunk_keys"] = chunk_key
        update_ops["$unset"] = {f"in_flight_chunks.{chunk_key}": ""}
    if req is not None:
        detail: Dict[str, Any] = {
            "chunk_index": req.chunk_index,
            "worker_id": cleaned_wid or None,
            "status": req.status,
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }
        if req.execution_time_s is not None:
            detail["execution_time_s"] = round(max(0.0, float(req.execution_time_s)), 3)
        if req.device:
            detail["device"] = req.device
        if req.round is not None:
            detail["round"] = req.round
        if req.num_samples is not None:
            detail["num_samples"] = req.num_samples
        if req.train_loss is not None:
            detail["train_loss"] = round(float(req.train_loss), 6)
        if req.train_acc is not None:
            detail["train_acc"] = round(float(req.train_acc), 6)
        update_ops["$push"] = {"chunk_details": detail}
    return update_ops


_EPHEMERAL_MANIFEST_KEYS = (
    "raw_data_get_url",
    "preprocessor_get_url",
    "custom_model_get_url",
    "global_weights_get_url",
    "result_put_urls",
)


def _sanitize_manifest_for_db(task: Dict[str, Any]) -> Dict[str, Any]:
    """Strip short-lived presigned URLs from a task manifest before persisting to MongoDB."""
    return {k: v for k, v in task.items() if k not in _EPHEMERAL_MANIFEST_KEYS}


def _build_chunk_manifests(tasks: List[Dict[str, Any]], default_round: int = 1) -> Dict[str, Dict[str, Any]]:
    """Index sanitized chunk manifests by '<round>:<chunk_index>' for dead-worker orphan recovery."""
    manifests: Dict[str, Dict[str, Any]] = {}
    for task in tasks:
        chunk_idx = task.get("chunk_index", 0)
        round_num = int(task.get("round") or default_round)
        manifests[f"{round_num}:{chunk_idx}"] = _sanitize_manifest_for_db(task)
    return manifests


def _publish_tasks_sync(rmq_client: Any, pool_id: str, tasks: List[Dict[str, Any]]) -> None:
    """Publish a list of task manifests using batch publish_tasks when available or publish_task fallback."""
    if not tasks:
        return
    if hasattr(rmq_client, "publish_tasks"):
        rmq_client.publish_tasks(pool_id, tasks)
    else:
        for task in tasks:
            rmq_client.publish_task(pool_id, task)


async def evaluate_readiness(
    db_obj: Any = None,
    redis_obj: Any = None,
    rmq_obj: Any = None,
    storage_obj: Any = None,
) -> JSONResponse:
    """Check MongoDB, Redis, RabbitMQ, and MinIO connectivity with bounded 2s timeouts."""
    target_db = db if db_obj is None else db_obj
    target_redis = redis_manager if redis_obj is None else redis_obj
    target_rmq = rabbitmq_client if rmq_obj is None else rmq_obj
    target_storage = storage if storage_obj is None else storage_obj

    async def _check_mongo() -> str:
        try:
            client = getattr(target_db, "client", None)
            if client is None:
                return "unavailable"
            await asyncio.wait_for(client.admin.command("ping"), timeout=2.0)
            return "ok"
        except Exception:
            return "unavailable"

    async def _check_redis() -> str:
        try:
            ok = await asyncio.wait_for(asyncio.to_thread(target_redis.ping), timeout=2.0)
            return "ok" if ok else "unavailable"
        except Exception:
            return "unavailable"

    async def _check_rabbitmq() -> str:
        try:
            ok = await asyncio.wait_for(asyncio.to_thread(target_rmq.check_health), timeout=2.0)
            return "ok" if ok else "unavailable"
        except Exception:
            return "unavailable"

    async def _check_minio() -> str:
        try:
            ok = await asyncio.wait_for(asyncio.to_thread(target_storage.check_health), timeout=2.0)
            return "ok" if ok else "unavailable"
        except Exception:
            return "unavailable"

    mongo_st, redis_st, rmq_st, minio_st = await asyncio.gather(
        _check_mongo(),
        _check_redis(),
        _check_rabbitmq(),
        _check_minio(),
    )
    checks = {
        "mongo": mongo_st,
        "redis": redis_st,
        "rabbitmq": rmq_st,
        "minio": minio_st,
    }
    if all(status == "ok" for status in checks.values()):
        return JSONResponse(status_code=200, content={"status": "ready", "checks": checks})
    return JSONResponse(status_code=503, content={"status": "not_ready", "checks": checks})


@router.get("/healthz")
async def api_healthz():
    return {"status": "ok", "env": get_settings().daemon_env}


@router.get("/readyz")
async def api_readyz():
    return await evaluate_readiness(
        db_obj=db,
        redis_obj=redis_manager,
        rmq_obj=rabbitmq_client,
        storage_obj=storage,
    )


def _build_execution_report_payload(job: Dict[str, Any]) -> Dict[str, Any]:
    """Build a structured JSON evaluation report with per-worker chunks, timings, and total wall time."""
    workers_participated = list(job.get("workers_participated") or [])
    raw_chunks = dict(job.get("worker_chunks") or {})
    raw_times = dict(job.get("worker_times") or {})
    chunk_details = sorted(
        list(job.get("chunk_details") or []),
        key=lambda item: (item.get("chunk_index") is None, item.get("chunk_index") or 0),
    )

    seen_safe = set()
    worker_ids = []
    for wid in workers_participated + list(raw_chunks.keys()):
        safe = wid.replace(".", "_").replace("$", "_")
        if safe not in seen_safe:
            seen_safe.add(safe)
            worker_ids.append(wid)
    workers_breakdown = []
    for wid in worker_ids:
        safe_wid = wid.replace(".", "_").replace("$", "_")
        chunks = int(raw_chunks.get(safe_wid, raw_chunks.get(wid, 0)))
        raw_t = raw_times.get(safe_wid, raw_times.get(wid))
        if raw_t is None and chunk_details:
            matched_times = [
                float(c["execution_time_s"])
                for c in chunk_details
                if c.get("worker_id") == wid and c.get("execution_time_s") is not None
            ]
            raw_t = sum(matched_times) if matched_times else None
        total_t = round(float(raw_t), 3) if raw_t is not None else None
        workers_breakdown.append({
            "worker_id": wid,
            "chunks_completed": chunks,
            "total_time_seconds": total_t,
            "avg_chunk_time_seconds": round(total_t / chunks, 3) if (total_t is not None and chunks > 0) else None,
        })

    audit_summary = job.get("audit_summary") or {}
    wall_time_s = job.get("wall_time_seconds")
    if wall_time_s is None and job.get("created_at") and job.get("completed_at"):
        wall_time_s = _compute_wall_time_seconds(job.get("created_at"), job.get("completed_at"))

    summed_worker_time = round(sum(w["total_time_seconds"] for w in workers_breakdown if w["total_time_seconds"] is not None), 3)
    compute_time_s = (
        summed_worker_time
        if summed_worker_time > 0
        else (
            audit_summary.get("total_cleaning_time_seconds")
            or audit_summary.get("total_compute_time_seconds")
        )
    )
    effective_speedup = (
        round(float(compute_time_s) / float(wall_time_s), 2)
        if (wall_time_s and float(wall_time_s) > 0 and compute_time_s and float(compute_time_s) > 0)
        else audit_summary.get("effective_speedup")
    )
    total_workers = int(job.get("total_systems_used") or len(workers_participated) or len(raw_chunks))

    payload: Dict[str, Any] = {
        "job_id": job.get("job_id"),
        "job_name": job.get("job_name"),
        "job_type": job.get("job_type"),
        "pool_id": job.get("pool_id"),
        "compute_mode": job.get("compute_mode"),
        "status": job.get("status"),
        "created_at": job.get("created_at"),
        "completed_at": job.get("completed_at"),
        "total_chunks": job.get("total_chunks"),
        "completed_chunks": job.get("completed_chunks"),
        "failed_chunks": job.get("failed_chunks", 0),
        "total_workers": total_workers,
        "total_systems_used": total_workers,
        "total_wall_time_seconds": wall_time_s,
        "total_compute_time_seconds": compute_time_s,
        "effective_speedup": effective_speedup,
        "workers": workers_breakdown,
        "worker_chunks": raw_chunks,
        "worker_times_seconds": {
            k: round(float(v), 3) for k, v in raw_times.items() if v is not None
        },
        "chunk_details": chunk_details,
        "audit_summary": audit_summary,
    }
    if job.get("job_type") == "model_training":
        gpus_used: List[str] = []
        for item in chunk_details:
            dev = item.get("device")
            if dev and "cpu" not in str(dev).lower() and dev not in gpus_used:
                gpus_used.append(str(dev))
        payload["training_mode"] = job.get("training_mode")
        payload["preset"] = job.get("preset")
        payload["total_rounds"] = job.get("total_rounds")
        payload["current_round"] = job.get("current_round")
        payload["round_history"] = list(job.get("round_history") or [])
        payload["gpus_used"] = gpus_used
    return payload


def _normalize_job_type(raw_type: str) -> str:
    """Normalize polymorphic job type strings across dashboard, schemas, and workers."""
    cleaned = str(raw_type).lower().strip()
    if cleaned in ("model_training", "training", "train", "ml_training", "nn_training", "fedavg", "pytorch"):
        return "model_training"
    if cleaned in ("csv", "csv_cleaning", "tabular", "data_cleaning", "structured"):
        return "csv_cleaning"
    if cleaned in ("text", "text_cleaning", "jsonl", "ndjson", "unstructured", "corpus", "llm_prep"):
        return "text_cleaning"
    if cleaned in ("image", "image_processing"):
        return "image"
    raise HTTPException(
        status_code=400,
        detail=f"Unsupported job_type '{raw_type}'. Supported types: csv_cleaning, text_cleaning, model_training, image.",
    )


def _resolve_compute_mode(normalized_type: str) -> str:
    """Enforce strict compute mode per workload: CPU-only for cleaning, GPU-only for training and image."""
    if normalized_type in ("model_training", "image"):
        return "gpu_only"
    return "cpu_only"

# ── Helper to push events into MongoDB ──
async def _emit_event(job_id: str, source: str, level: str, message: str, worker_id: str = None):
    """Store a real-time event in the job_events collection."""
    now = datetime.now(timezone.utc)
    event = {
        "job_id": job_id,
        "timestamp": now.isoformat(),
        "created_at_dt": now,
        "source": source,
        "level": level,
        "message": message,
    }
    if worker_id:
        event["worker_id"] = worker_id
    await db.db.job_events.insert_one(event)

@router.get("/jobs")
async def list_jobs():
    jobs = []
    cursor = db.db.jobs.find({}, {"preview_samples": 0, "audit_summary.preview_samples": 0}).sort("_id", -1)
    async for document in cursor:
        document["_id"] = str(document["_id"])
        if "progress" not in document:
            document["progress"] = 0
            
        # Secure the password
        has_pass = bool(document.get("password"))
        if "password" in document:
            del document["password"]
        document["requires_password"] = has_pass
            
        jobs.append(document)
    return {"jobs": jobs}

@router.post("/jobs/{job_id}/verify_password")
async def verify_password(job_id: str, req: VerifyPasswordRequest):
    job = await db.db.jobs.find_one({"job_id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    if not job.get("password"):
        return {"success": True}

    if not verify_password_hash(req.password, job.get("password")):
        raise HTTPException(status_code=401, detail="Incorrect password")

    token, ttl = create_job_access_token(job_id)
    return {"success": True, "access_token": token, "expires_in": ttl}

@router.get("/jobs/{job_id}")
async def get_job(job_id: str):
    job = await db.db.jobs.find_one({"job_id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    job["_id"] = str(job["_id"])
    if "progress" not in job:
        job["progress"] = 0
    if "password" in job:
        job["requires_password"] = True
        del job["password"]
    else:
        job["requires_password"] = False
    return job


@router.get("/jobs/{job_id}/preview")
async def get_job_preview(job_id: str, request: Request):
    """Return bounded dirty-vs-clean preview samples and drop reasons for a job."""
    job = await db.db.jobs.find_one({"job_id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    require_job_access(job, request)
    audit_summary = job.get("audit_summary") or {}
    preview_samples = job.get("preview_samples") or audit_summary.get("preview_samples", [])
    return {
        "job_id": job_id,
        "job_type": job.get("job_type"),
        "preview_samples": preview_samples,
        "drop_reasons": audit_summary.get("drop_reasons", {}),
    }

@router.post("/jobs/submit", response_model=JobSubmitResponse, status_code=202)
async def submit_job(job_request: JobSubmitRequest):
    normalized_type = _normalize_job_type(job_request.job_type)
    resolved_compute_mode = _resolve_compute_mode(normalized_type)
    job_id = f"job-{uuid.uuid4().hex[:10]}"
    split_count = job_request.split_count or 10
    persisted_rules = job_request.rules if job_request.rules is not None else (job_request.parameters or {})
    cleaned_password = (job_request.password or "").strip()

    job_doc = {
        "job_id": job_id,
        "job_name": job_request.job_name,
        "job_type": normalized_type,
        "status": "partitioning",
        "pool_id": job_request.pool_id,
        "raw_data_url": job_request.raw_data_url,
        "compute_mode": resolved_compute_mode,
        "progress": 0,
        "total_chunks": split_count,
        "completed_chunks": 0,
        "failed_chunks": 0,
        "workers_participated": [],
        "worker_chunks": {},
        "worker_times": {},
        "chunk_details": [],
        "chunk_manifests": {},
        "in_flight_chunks": {},
        "completed_chunk_keys": [],
        "rules": persisted_rules,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if cleaned_password:
        job_doc["password"] = hash_password(cleaned_password)
    await db.db.jobs.insert_one(job_doc)
    
    tasks = await asyncio.to_thread(
        TaskSplitter.partition_job,
        job_id=job_id,
        raw_data_url=job_request.raw_data_url,
        job_type=normalized_type,
        parameters=job_request.parameters,
        split_count=split_count,
        compute_mode=resolved_compute_mode,
    )
    chunk_manifests = _build_chunk_manifests(tasks, default_round=1)

    await asyncio.to_thread(_publish_tasks_sync, rabbitmq_client, job_request.pool_id, tasks)
    
    await db.db.jobs.update_one(
        {"job_id": job_id},
        {
            "$set": {
                "status": "processing",
                "total_chunks": len(tasks),
                "completed_chunks": 0,
                "chunk_manifests": chunk_manifests,
            }
        },
    )
    resp: Dict[str, Any] = {"job_id": job_id, "status": "processing"}
    if cleaned_password:
        token, ttl = create_job_access_token(job_id)
        resp["access_token"] = token
        resp["expires_in"] = ttl
    return resp

@router.get("/training/starter_model.py")
async def download_starter_model():
    """Serve the 2-function custom PyTorch starter template (build_model, train_shard)."""
    return StreamingResponse(
        io.BytesIO(STARTER_MODEL_PY.encode("utf-8")),
        media_type="text/x-python",
        headers={"Content-Disposition": "attachment; filename=model.py"},
    )


@router.post("/jobs/upload_and_submit", status_code=202)
async def upload_and_submit(
    job_name: str = Form(...),
    job_type: str = Form(...),
    pool_id: str = Form(...),
    max_workers: Optional[int] = Form(None),
    split_count: Optional[int] = Form(None),
    compute_mode: str = Form("cpu_only"),
    password: Optional[str] = Form(None),
    rules_json: Optional[str] = Form(None),
    file: UploadFile = File(...),
    model_file: Optional[UploadFile] = File(None),
):
    # 1. Resolve partition count (accepts either split_count from UI or max_workers)
    partitions = split_count if split_count is not None else (max_workers if max_workers is not None else 10)
    normalized_type = _normalize_job_type(job_type)
    fname_lower = (file.filename or "").lower()
    safe_filename = os.path.basename(file.filename or "upload.dat") or "upload.dat"
    if normalized_type != "model_training":
        if fname_lower.endswith(".csv"):
            normalized_type = "csv_cleaning"
        elif fname_lower.endswith((".jsonl", ".ndjson", ".txt")):
            normalized_type = "text_cleaning"
    compute_mode = _resolve_compute_mode(normalized_type)

    # Validate rules_json upfront before staging artifacts
    cleaning_rules: Dict[str, Any] = {}
    if rules_json is not None and rules_json.strip() != "":
        try:
            parsed_rules = json.loads(rules_json)
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail="rules_json must decode to a JSON object",
            ) from exc
        if not isinstance(parsed_rules, dict):
            raise HTTPException(
                status_code=400,
                detail="rules_json must decode to a JSON object",
            )
        cleaning_rules = parsed_rules

    cleaned_password = (password or "").strip()
    custom_model_bytes: Optional[bytes] = None
    training_mode: Optional[str] = None
    if normalized_type == "model_training":
        has_model_file = bool(model_file and model_file.filename)
        training_mode = str(
            cleaning_rules.get("training_mode") or ("custom" if has_model_file else "preset")
        ).strip().lower()
        if training_mode == "custom" or has_model_file:
            if pool_id.strip().lower() == "public_pool" and not cleaned_password:
                raise HTTPException(
                    status_code=403,
                    detail="Custom model.py jobs require a private pool or access password and cannot run on anonymous public_pool.",
                )
        if training_mode == "custom":
            if not has_model_file:
                raise HTTPException(
                    status_code=400,
                    detail="Custom training mode requires uploading a model.py file.",
                )
            custom_model_bytes = await model_file.read()
            if not custom_model_bytes:
                raise HTTPException(
                    status_code=400,
                    detail="Uploaded model.py file is empty.",
                )
            try:
                source_code = custom_model_bytes.decode("utf-8")
                validate_custom_model_ast(source_code)
            except (UnicodeDecodeError, ASTSecurityError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 2. Generate unique Job ID
    job_id = f"job-{uuid.uuid4().hex[:10]}"

    # 3. Stream raw upload to per-request temp directory (1 MB chunks, enforcing MAX_UPLOAD_SIZE_BYTES)
    temp_dir = tempfile.mkdtemp(prefix=f"daemon_upload_{job_id}_")
    temp_input_path = os.path.join(temp_dir, f"{job_id}_{safe_filename}")
    object_name = f"{job_id}/{safe_filename}"

    try:
        max_upload_bytes = get_settings().max_upload_size_bytes
        total_bytes = 0
        chunk_size = 1024 * 1024
        with open(temp_input_path, "wb") as tf:
            while True:
                chunk = await file.read(chunk_size)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_upload_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail="Uploaded file exceeds maximum allowed size",
                    )
                tf.write(chunk)

        raw_data_url = await asyncio.to_thread(
            upload_from_path_or_bytes,
            storage,
            temp_input_path,
            object_name,
            file.content_type or "application/octet-stream",
        )
        custom_model_url: Optional[str] = None
        if custom_model_bytes is not None:
            custom_model_url = await asyncio.to_thread(
                storage.upload_bytes,
                custom_model_bytes,
                f"{job_id}/code/model.py",
                content_type="text/x-python",
            )

        # 4. Save Initial Job State to MongoDB
        job_doc: Dict[str, Any] = {
            "job_id": job_id,
            "job_name": job_name,
            "job_type": normalized_type,
            "status": "partitioning",
            "pool_id": pool_id,
            "raw_data_url": raw_data_url,
            "compute_mode": compute_mode,
            "progress": 0,
            "total_chunks": partitions,
            "completed_chunks": 0,
            "failed_chunks": 0,
            "workers_participated": [],
            "worker_chunks": {},
            "worker_times": {},
            "chunk_details": [],
            "chunk_manifests": {},
            "in_flight_chunks": {},
            "completed_chunk_keys": [],
            "rules": cleaning_rules,
            "created_at": datetime.now(timezone.utc).isoformat()
        }
        if cleaned_password:
            job_doc["password"] = hash_password(cleaned_password)

        await db.db.jobs.insert_one(job_doc)

        compute_label = {"gpu_only": "GPU Only", "cpu_only": "CPU Only"}.get(compute_mode, "CPU Only")
        await _emit_event(job_id, "ORCHESTRATOR", "SYSTEM", f"Job '{job_name}' created [{compute_label}]. Slicing dataset into {partitions} partitions...")

        # 5. Partition the Job into Micro-Tasks
        total_chunks_for_job = partitions
        if normalized_type == "csv_cleaning":
            tasks = await asyncio.to_thread(
                CSVSplitter.partition_csv,
                job_id=job_id,
                csv_file_path=temp_input_path,
                split_count=partitions,
                rules=cleaning_rules or None,
            )
            total_chunks_for_job = len(tasks)
        elif normalized_type == "text_cleaning":
            tasks = await asyncio.to_thread(
                TextSplitter.partition_text,
                job_id=job_id,
                file_path=temp_input_path,
                split_count=partitions,
                rules=cleaning_rules or None,
                compute_mode=compute_mode,
            )
            total_chunks_for_job = len(tasks)
        elif normalized_type == "model_training":
            try:
                split_result = await asyncio.to_thread(
                    TrainingSplitter.partition_training_data,
                    job_id=job_id,
                    file_path=temp_input_path,
                    split_count=partitions,
                    rules=cleaning_rules or None,
                    compute_mode=compute_mode,
                    custom_model_url=custom_model_url,
                )
            except ValueError as exc:
                await db.db.jobs.update_one(
                    {"job_id": job_id},
                    {"$set": {"status": "failed"}},
                )
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            tasks = split_result["tasks"]
            total_chunks_for_job = int(split_result["total_chunks"])
            chunk_manifests = _build_chunk_manifests(tasks, default_round=1)
            await db.db.jobs.update_one(
                {"job_id": job_id},
                {
                    "$set": {
                        "status": "processing",
                        "total_chunks": total_chunks_for_job,
                        "completed_chunks": 0,
                        "total_rounds": int(split_result["total_rounds"]),
                        "current_round": 1,
                        "shards_per_round": int(split_result["shards_per_round"]),
                        "round_completed_chunks": 0,
                        "round_failed_chunks": 0,
                        "round_aggregating": None,
                        "training_mode": split_result["training_mode"],
                        "preset": split_result["preset"],
                        "preprocessor_url": split_result["preprocessor_url"],
                        "val_split_url": split_result["val_split_url"],
                        "custom_model_url": custom_model_url,
                        "latest_global_weights_url": None,
                        "shard_manifest_template": split_result["shard_manifest_template"],
                        "chunk_manifests": chunk_manifests,
                        "round_history": [],
                        "stitched": False,
                        "rules": cleaning_rules,
                    }
                },
            )
        else:
            tasks = await asyncio.to_thread(
                TaskSplitter.partition_job,
                job_id=job_id,
                raw_data_url=raw_data_url,
                job_type=normalized_type,
                parameters={"max_workers": partitions},
                split_count=partitions,
                compute_mode=compute_mode,
            )
            total_chunks_for_job = len(tasks)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    
    await _emit_event(job_id, "ORCHESTRATOR", "INFO", f"Partitioned into {len(tasks)} chunks. Publishing manifests to queue '{pool_id}'...")
    
    # 6. Push Tasks to RabbitMQ
    await asyncio.to_thread(_publish_tasks_sync, rabbitmq_client, pool_id, tasks)
    
    # 7. Update Status in DB
    if normalized_type != "model_training":
        chunk_manifests = _build_chunk_manifests(tasks, default_round=1)
        await db.db.jobs.update_one(
            {"job_id": job_id},
            {
                "$set": {
                    "status": "processing",
                    "total_chunks": total_chunks_for_job,
                    "completed_chunks": 0,
                    "chunk_manifests": chunk_manifests,
                    "rules": cleaning_rules,
                }
            },
        )
    
    await _emit_event(job_id, "ORCHESTRATOR", "SUCCESS", f"All {len(tasks)} chunks queued. Distributed execution is now PROCESSING.")
    
    resp: Dict[str, Any] = {
        "job_id": job_id,
        "status": "processing",
        "raw_data_url": raw_data_url,
        "partitions": len(tasks),
    }
    if cleaned_password:
        token, ttl = create_job_access_token(job_id)
        resp["access_token"] = token
        resp["expires_in"] = ttl
    return resp

@router.put("/jobs/{job_id}/halt", dependencies=[Depends(require_api_auth)])
async def halt_job(job_id: str):
    job = await db.db.jobs.find_one({"job_id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
        
    await db.db.jobs.update_one({"job_id": job_id}, {"$set": {"status": "halted"}})
    await _emit_event(job_id, "ORCHESTRATOR", "WARNING", "Job HALTED by orchestrator. Workers will discard remaining chunks.")
    return {"status": "halted"}

@router.delete("/jobs/{job_id}", dependencies=[Depends(require_api_auth)])
async def delete_job(job_id: str):
    job = await db.db.jobs.find_one({"job_id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
        
    await db.db.jobs.delete_one({"job_id": job_id})
    await db.db.job_events.delete_many({"job_id": job_id})
    return {"status": "deleted"}

async def _handle_training_task_complete(
    job_id: str,
    job: Dict[str, Any],
    req: TaskCompleteRequest,
) -> Dict[str, Any]:
    """Coordinate multi-round FedAvg shard completions, atomic round transitions, and final stitch."""
    current_round = int(job.get("current_round") or 1)
    total_rounds = int(job.get("total_rounds") or 1)
    shards_per_round = int(job.get("shards_per_round") or job.get("total_chunks") or req.total_chunks or 1)
    total = int(job.get("total_chunks") or (total_rounds * shards_per_round) or 1)

    if req.round is not None and int(req.round) != current_round:
        logger.warning(
            "Ignoring stale task_complete for job %s (req.round=%s, current_round=%s)",
            job_id,
            req.round,
            current_round,
        )
        return {"status": "ignored_stale_round", "current_round": current_round}

    chunk_key: Optional[str] = (
        f"{int(req.round or current_round)}:{req.chunk_index}"
        if req.chunk_index is not None
        else None
    )
    if chunk_key is not None and chunk_key in (job.get("completed_chunk_keys") or []):
        return {
            "status": "ignored_duplicate",
            "chunk_key": chunk_key,
            "current_round": current_round,
        }

    claim_filter: Dict[str, Any] = {"job_id": job_id, "current_round": current_round}
    if chunk_key is not None:
        claim_filter["completed_chunk_keys"] = {"$ne": chunk_key}

    if req.status == "failed":
        result = await db.db.jobs.find_one_and_update(
            claim_filter,
            _worker_completion_update(
                req.worker_id,
                "failed_chunks",
                req,
                extra_inc_fields=["round_failed_chunks"],
                chunk_key=chunk_key,
            ),
            return_document=True,
        )
        if not result:
            latest = await db.db.jobs.find_one({"job_id": job_id})
            if chunk_key and latest and chunk_key in (latest.get("completed_chunk_keys") or []):
                return {
                    "status": "ignored_duplicate",
                    "chunk_key": chunk_key,
                    "current_round": int(latest.get("current_round") or current_round),
                }
            return {
                "status": "ignored_stale_round",
                "current_round": int((latest or {}).get("current_round") or current_round),
            }
        await _emit_event(
            job_id,
            "WORKER",
            "ERROR",
            f"Round {current_round} chunk {req.chunk_index} FAILED: {req.error_message or 'Unknown error'}",
            req.worker_id,
        )
    else:
        result = await db.db.jobs.find_one_and_update(
            claim_filter,
            _worker_completion_update(
                req.worker_id,
                "completed_chunks",
                req,
                extra_inc_fields=["round_completed_chunks"],
                chunk_key=chunk_key,
            ),
            return_document=True,
        )
        if not result:
            latest = await db.db.jobs.find_one({"job_id": job_id})
            if chunk_key and latest and chunk_key in (latest.get("completed_chunk_keys") or []):
                return {
                    "status": "ignored_duplicate",
                    "chunk_key": chunk_key,
                    "current_round": int(latest.get("current_round") or current_round),
                }
            return {
                "status": "ignored_stale_round",
                "current_round": int((latest or {}).get("current_round") or current_round),
            }

    completed = int(result.get("completed_chunks", 0))
    round_completed = int(result.get("round_completed_chunks", 0))
    round_failed = int(result.get("round_failed_chunks", 0))
    raw_progress = int(round((completed / max(1, total)) * 100))
    new_progress = min(99, raw_progress) if current_round < total_rounds else min(100, raw_progress)

    await db.db.jobs.update_one(
        {"job_id": job_id, "current_round": current_round, "status": "processing"},
        {"$set": {"progress": new_progress}},
    )

    if round_completed + round_failed >= shards_per_round:
        claimed = await db.db.jobs.find_one_and_update(
            {
                "job_id": job_id,
                "current_round": current_round,
                "round_aggregating": {"$ne": current_round},
                "status": "processing",
            },
            {"$set": {"round_aggregating": current_round}},
            return_document=True,
        )
        if claimed is not None:
            claimed_completed = int(claimed.get("round_completed_chunks", round_completed))
            if claimed_completed == 0:
                completed_at_iso = datetime.now(timezone.utc).isoformat()
                wall_time_s = _compute_wall_time_seconds(
                    claimed.get("created_at") or job.get("created_at"),
                    completed_at_iso,
                )
                fail_set: Dict[str, Any] = {
                    "status": "failed",
                    "round_aggregating": None,
                    "completed_at": completed_at_iso,
                    "total_systems_used": len(claimed.get("workers_participated") or []),
                }
                if wall_time_s is not None:
                    fail_set["wall_time_seconds"] = wall_time_s
                await db.db.jobs.update_one({"job_id": job_id}, {"$set": fail_set})
                await _emit_event(
                    job_id,
                    "ORCHESTRATOR",
                    "ERROR",
                    f"Round {current_round} failed: all {shards_per_round} shards failed.",
                )
            else:
                try:
                    agg_out = await asyncio.to_thread(FedAvgCoordinator.aggregate_round, claimed, current_round)
                except Exception as exc:
                    await db.db.jobs.update_one(
                        {"job_id": job_id},
                        {"$set": {"round_aggregating": None}},
                    )
                    raise HTTPException(
                        status_code=500,
                        detail=f"FedAvg aggregation failed for round {current_round}: {exc}",
                    ) from exc

                round_entry = agg_out["round_entry"]
                global_weights_url = agg_out["global_weights_url"]

                if current_round < total_rounds:
                    next_round = current_round + 1
                    template = list(claimed.get("shard_manifest_template") or [])
                    target_pool = claimed.get("pool_id") or job.get("pool_id") or "public_pool"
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
                                "compute_mode": claimed.get("compute_mode") or "gpu_only",
                                "retry_count": 0,
                                "rules": claimed.get("rules") or {},
                                "training_mode": claimed.get("training_mode") or "preset",
                                "preset": claimed.get("preset"),
                                "preprocessor_url": claimed.get("preprocessor_url"),
                                "custom_model_url": claimed.get("custom_model_url"),
                                "global_weights_url": global_weights_url,
                                "sample_count": item.get("sample_count"),
                            },
                            storage,
                        )
                        next_tasks.append(next_task)

                    merged_manifests = dict(claimed.get("chunk_manifests") or {})
                    merged_manifests.update(_build_chunk_manifests(next_tasks, default_round=next_round))

                    await db.db.jobs.update_one(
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
                    await _emit_event(
                        job_id,
                        "ORCHESTRATOR",
                        "INFO",
                        f"Round {current_round}/{total_rounds} FedAvg complete (loss={loss_val}, acc={acc_val}). Dispatching Round {next_round}...",
                    )
                    await asyncio.to_thread(_publish_tasks_sync, rabbitmq_client, target_pool, next_tasks)
                else:
                    completed_at_iso = datetime.now(timezone.utc).isoformat()
                    wall_time_s = _compute_wall_time_seconds(
                        claimed.get("created_at") or job.get("created_at"),
                        completed_at_iso,
                    )
                    workers_used = claimed.get("workers_participated") or []
                    final_set: Dict[str, Any] = {
                        "latest_global_weights_url": global_weights_url,
                        "progress": 100,
                        "status": "completed",
                        "completed_at": completed_at_iso,
                        "total_systems_used": len(workers_used),
                        "round_aggregating": None,
                    }
                    if wall_time_s is not None:
                        final_set["wall_time_seconds"] = wall_time_s
                    await db.db.jobs.update_one(
                        {"job_id": job_id},
                        {
                            "$push": {"round_history": round_entry},
                            "$set": final_set,
                        },
                    )
                    new_progress = 100
                    await StateAggregator.stitch_results(job_id)

    if req.status == "failed":
        return {
            "status": "recorded_failure",
            "failed_chunks": int(result.get("failed_chunks", 1)),
            "round": current_round,
        }
    return {
        "status": "success",
        "progress": new_progress,
        "round": current_round,
        "total_systems_used": len(result.get("workers_participated") or []),
    }


@router.post("/jobs/{job_id}/task_claim", dependencies=[Depends(require_worker_auth)])
async def task_claim(job_id: str, req: TaskClaimRequest):
    """Atomically record an in-flight chunk lease on a processing job for orphan recovery."""
    chunk_key = f"{int(req.round or 1)}:{req.chunk_index}"
    claim_entry = {
        "worker_id": req.worker_id,
        "task_id": req.task_id,
        "chunk_index": req.chunk_index,
        "round": int(req.round or 1),
        "claimed_at": datetime.now(timezone.utc).isoformat(),
    }
    updated = await db.db.jobs.find_one_and_update(
        {
            "job_id": job_id,
            "status": "processing",
            "completed_chunk_keys": {"$ne": chunk_key},
        },
        {"$set": {f"in_flight_chunks.{chunk_key}": claim_entry}},
        return_document=True,
    )
    if not updated:
        return {"status": "ignored", "chunk_key": chunk_key}
    return {"status": "claimed", "chunk_key": chunk_key}


@router.post("/jobs/{job_id}/task_complete", dependencies=[Depends(require_worker_auth)])
async def task_complete(job_id: str, req: TaskCompleteRequest):
    """
    Called by workers upon finishing (or failing) a task.
    Correctly distinguishes success vs failure without falsely inflating progress.
    """
    job = await db.db.jobs.find_one({"job_id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    if job.get("job_type") == "model_training":
        return await _handle_training_task_complete(job_id, job, req)

    total = job.get("total_chunks") or req.total_chunks or 1
    chunk_key: Optional[str] = (
        f"{int(req.round or 1)}:{req.chunk_index}"
        if req.chunk_index is not None
        else None
    )
    if chunk_key is not None and chunk_key in (job.get("completed_chunk_keys") or []):
        return {"status": "ignored_duplicate", "chunk_key": chunk_key}

    claim_filter: Dict[str, Any] = {"job_id": job_id}
    if chunk_key is not None:
        claim_filter["completed_chunk_keys"] = {"$ne": chunk_key}

    # Case A: Task Failed
    if req.status == "failed":
        result = await db.db.jobs.find_one_and_update(
            claim_filter,
            _worker_completion_update(req.worker_id, "failed_chunks", req, chunk_key=chunk_key),
            return_document=True
        )
        if not result:
            latest = await db.db.jobs.find_one({"job_id": job_id})
            if chunk_key and latest and chunk_key in (latest.get("completed_chunk_keys") or []):
                return {"status": "ignored_duplicate", "chunk_key": chunk_key}
            raise HTTPException(status_code=404, detail="Job not found")
        failed_count = result.get("failed_chunks", 1)
        completed_count = result.get("completed_chunks", 0)
        
        await _emit_event(
            job_id, 
            "WORKER", 
            "ERROR", 
            f"Chunk {req.chunk_index} FAILED: {req.error_message or 'Unknown error'}",
            req.worker_id
        )

        if completed_count + failed_count >= total:
            status = "completed" if completed_count > 0 else "failed"
            completed_at_iso = datetime.now(timezone.utc).isoformat()
            wall_time_s = _compute_wall_time_seconds(result.get("created_at") or job.get("created_at"), completed_at_iso)
            workers_used = result.get("workers_participated") or []
            finish_set: Dict[str, Any] = {
                "status": status,
                "completed_at": completed_at_iso,
                "total_systems_used": len(workers_used),
            }
            if wall_time_s is not None:
                finish_set["wall_time_seconds"] = wall_time_s
            await db.db.jobs.update_one({"job_id": job_id}, {"$set": finish_set})
            if completed_count > 0:
                await StateAggregator.stitch_results(job_id)

        return {"status": "recorded_failure", "failed_chunks": failed_count}

    # Case B: Task Succeeded
    result = await db.db.jobs.find_one_and_update(
        claim_filter,
        _worker_completion_update(req.worker_id, "completed_chunks", req, chunk_key=chunk_key),
        return_document=True
    )
    if not result:
        latest = await db.db.jobs.find_one({"job_id": job_id})
        if chunk_key and latest and chunk_key in (latest.get("completed_chunk_keys") or []):
            return {"status": "ignored_duplicate", "chunk_key": chunk_key}
        raise HTTPException(status_code=404, detail="Job not found")
    
    completed = result.get("completed_chunks", 1)
    failed = result.get("failed_chunks", 0)
    new_progress = min(100, int(round((completed / total) * 100)))
    
    update_data: Dict[str, Any] = {"progress": new_progress}
    if completed + failed >= total or new_progress >= 100:
        new_progress = 100
        completed_at_iso = datetime.now(timezone.utc).isoformat()
        wall_time_s = _compute_wall_time_seconds(result.get("created_at") or job.get("created_at"), completed_at_iso)
        workers_used = result.get("workers_participated") or []
        update_data["progress"] = 100
        update_data["status"] = "completed"
        update_data["completed_at"] = completed_at_iso
        update_data["total_systems_used"] = len(workers_used)
        if wall_time_s is not None:
            update_data["wall_time_seconds"] = wall_time_s
        await db.db.jobs.update_one({"job_id": job_id}, {"$set": update_data})
        # Trigger background state stitcher
        await StateAggregator.stitch_results(job_id)
    else:
        await db.db.jobs.update_one({"job_id": job_id}, {"$set": update_data})

    return {
        "status": "success",
        "progress": new_progress,
        "total_systems_used": len(result.get("workers_participated") or []),
    }

# ── Event Log Endpoints ──

class EventLogRequest(BaseModel):
    source: str
    level: str
    message: str
    worker_id: Optional[str] = None

@router.post("/jobs/{job_id}/events", dependencies=[Depends(require_worker_auth)])
async def post_event(job_id: str, req: EventLogRequest):
    """Workers push real-time events here."""
    await _emit_event(job_id, req.source, req.level, req.message, req.worker_id)
    return {"status": "logged"}

@router.get("/jobs/{job_id}/events")
async def get_events(job_id: str, after: Optional[str] = Query(None)):
    """Dashboard polls this to get new events."""
    query = {"job_id": job_id}
    if after:
        query["timestamp"] = {"$gt": after}
    
    events = []
    cursor = db.db.job_events.find(query).sort("timestamp", 1).limit(200)
    async for doc in cursor:
        doc["_id"] = str(doc["_id"])
        events.append(doc)
    return {"events": events}

# ── Results / Download Endpoints ──

@router.get("/jobs/{job_id}/results")
async def list_results(job_id: str, request: Request):
    """List all processed result files for a completed job."""
    job = await db.db.jobs.find_one({"job_id": job_id})
    if job is not None:
        require_job_access(job, request)
    files = storage.list_results(job_id)
    return {"files": files}

@router.get("/jobs/{job_id}/download")
async def download_results(job_id: str, request: Request):
    """
    Delivers the master stitched deliverable ZIP if generated,
    or dynamically packages all result chunks via streaming temp storage.
    """
    job = await db.db.jobs.find_one({"job_id": job_id})
    if job is not None:
        require_job_access(job, request)
    files = await asyncio.to_thread(storage.list_results, job_id)
    if not files:
        raise HTTPException(status_code=404, detail="No results found for this job")

    # If master stitched archive exists, stream it directly from MinIO
    master_key = f"{job_id}/results/{job_id}_master_results.zip"
    if should_use_download_stream(storage):
        try:
            body, content_length = await asyncio.to_thread(storage.open_download_stream, master_key)
        except Exception:
            body, content_length = None, None
        if body is not None:
            def _stream_s3_body():
                try:
                    for chunk in body.iter_chunks(chunk_size=1024 * 1024):
                        if chunk:
                            yield chunk
                finally:
                    close_fn = getattr(body, "close", None)
                    if callable(close_fn):
                        close_fn()

            resp_headers = {"Content-Disposition": f"attachment; filename={job_id}_final_deliverable.zip"}
            if content_length is not None:
                resp_headers["Content-Length"] = str(content_length)
            return StreamingResponse(
                _stream_s3_body(),
                media_type="application/zip",
                headers=resp_headers,
            )
    else:
        try:
            master_bytes = await asyncio.to_thread(storage.download_file, master_key)
            return StreamingResponse(
                io.BytesIO(master_bytes),
                media_type="application/zip",
                headers={"Content-Disposition": f"attachment; filename={job_id}_final_deliverable.zip"},
            )
        except Exception:
            pass

    # Fallback: Build dynamic ZIP in a SpooledTemporaryFile (spills to disk past 10 MB)
    def _build_spooled_zip():
        spooled = tempfile.SpooledTemporaryFile(max_size=10 * 1024 * 1024, mode="w+b")
        with zipfile.ZipFile(spooled, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            for f in files:
                if should_use_download_stream(storage):
                    body, _ = storage.open_download_stream(f["key"])
                    try:
                        with zf.open(f["filename"], "w") as dest_entry:
                            for chunk in body.iter_chunks(chunk_size=1024 * 1024):
                                if chunk:
                                    dest_entry.write(chunk)
                    finally:
                        close_fn = getattr(body, "close", None)
                        if callable(close_fn):
                            close_fn()
                else:
                    file_bytes = storage.download_file(f["key"])
                    zf.writestr(f["filename"], file_bytes)
        spooled.seek(0)
        return spooled

    spooled_zip = await asyncio.to_thread(_build_spooled_zip)

    def _stream_spooled():
        try:
            while True:
                chunk = spooled_zip.read(1024 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            spooled_zip.close()

    return StreamingResponse(
        _stream_spooled(),
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename={job_id}_results.zip"},
    )


@router.get("/jobs/{job_id}/report.json")
async def download_job_report_json(job_id: str, request: Request):
    """Download structured JSON evaluation telemetry (worker count, per-worker chunks & times, total wall time)."""
    job = await db.db.jobs.find_one({"job_id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    require_job_access(job, request)
    payload = _build_execution_report_payload(job)
    report_bytes = json.dumps(payload, indent=2).encode("utf-8")
    return StreamingResponse(
        io.BytesIO(report_bytes),
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename={job_id}_execution_report.json"},
    )

# ── Worker Heartbeat & Registry Endpoints ──

@router.post("/workers/register", response_model=WorkerRegisterResponse, dependencies=[Depends(require_worker_auth)])
async def register_worker(worker: WorkerRegisterRequest):
    worker_doc = worker.model_dump()
    worker_doc["status"] = "online"
    worker_doc["last_heartbeat"] = datetime.now(timezone.utc).isoformat()
    
    # Register lease in Redis
    redis_manager.renew_lease(worker.worker_id, worker.pool_id)
    
    await db.db.workers.update_one(
        {"worker_id": worker.worker_id}, 
        {"$set": worker_doc}, 
        upsert=True
    )
    logger.info(f"Worker {worker.worker_id} registered with lease TTL {redis_manager.lease_ttl}s")
    return {"status": "registered", "heartbeat_interval": 5}

@router.post("/workers/{worker_id}/heartbeat", response_model=WorkerHeartbeatResponse, dependencies=[Depends(require_worker_auth)])
async def worker_heartbeat(worker_id: str, pool_id: str = Query("public_pool")):
    """Ephemeral sliding-window heartbeat renewal (called every 5s by workers)."""
    redis_manager.renew_lease(worker_id, pool_id)
    await db.db.workers.update_one(
        {"worker_id": worker_id},
        {"$set": {"status": "online", "last_heartbeat": datetime.now(timezone.utc).isoformat()}}
    )
    return {"status": "acknowledged", "acknowledged": True}

@router.get("/workers")
async def list_workers():
    """Lists all cluster workers and checks their real-time Redis lease status."""
    active_worker_ids = set(redis_manager.get_active_workers())
    workers = []
    cursor = db.db.workers.find().sort("worker_id", 1)
    async for w in cursor:
        w["_id"] = str(w["_id"])
        # Node is strictly online if it holds an active Redis lease
        is_live = w["worker_id"] in active_worker_ids
        w["is_live"] = is_live
        w["status"] = "online" if is_live else "offline"
        workers.append(w)
    return {"workers": workers, "active_count": len(active_worker_ids)}


def _detect_master_network() -> Dict[str, Optional[str]]:
    """Detect the Master PC's reachable Tailscale and LAN IPv4 addresses."""
    override = (os.environ.get("MASTER_PUBLIC_IP") or os.environ.get("DAEMON_MASTER_IP") or "").strip() or None
    tailscale_ip: Optional[str] = None
    lan_ip: Optional[str] = None

    if shutil.which("tailscale"):
        try:
            out = subprocess.check_output(["tailscale", "ip", "-4"], text=True, timeout=2).strip().splitlines()
            if out:
                tailscale_ip = out[0].strip()
        except Exception:
            pass

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        candidate = sock.getsockname()[0]
        sock.close()
        if candidate and not candidate.startswith("127."):
            addr = ipaddress.IPv4Address(candidate)
            if addr in ipaddress.IPv4Network("100.64.0.0/10"):
                tailscale_ip = tailscale_ip or candidate
            else:
                lan_ip = candidate
    except Exception:
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip.startswith("127."):
                continue
            addr = ipaddress.IPv4Address(ip)
            if not tailscale_ip and addr in ipaddress.IPv4Network("100.64.0.0/10"):
                tailscale_ip = ip
            elif not lan_ip and addr.is_private:
                lan_ip = ip
    except Exception:
        pass

    recommended = override or tailscale_ip or lan_ip or "host.docker.internal"
    return {
        "master_ip": recommended,
        "tailscale_ip": tailscale_ip,
        "lan_ip": lan_ip,
        "env": get_settings().daemon_env,
    }


@router.get("/network-info", dependencies=[Depends(require_api_auth)])
async def get_network_info():
    """Return Master IP info so the dashboard generates copy-ready remote worker commands."""
    return _detect_master_network()
