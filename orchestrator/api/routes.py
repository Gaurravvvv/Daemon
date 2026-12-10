from fastapi import APIRouter, HTTPException, UploadFile, File, Form, Query
from fastapi.responses import StreamingResponse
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
import random
import logging
from datetime import datetime, timezone
from pydantic import BaseModel
from models.schemas import (
    JobSubmitRequest, 
    JobSubmitResponse, 
    WorkerRegisterRequest, 
    WorkerRegisterResponse, 
    WorkerHeartbeatResponse,
    TaskCompleteRequest,
    VerifyPasswordRequest
)
from services.rabbitmq import rabbitmq_client
from services.storage import storage
from services.redis_client import redis_manager
from core.splitter import TaskSplitter
from core.csv_splitter import CSVSplitter
from core.text_splitter import TextSplitter
from core.aggregator import StateAggregator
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
) -> Dict[str, Any]:
    """Build atomic MongoDB update operator recording chunk count, timing, and participating system ID."""
    update_ops: Dict[str, Any] = {"$inc": {inc_field: 1}}
    cleaned_wid = (worker_id or "").strip()
    if cleaned_wid:
        safe_wid = cleaned_wid.replace(".", "_").replace("$", "_")
        update_ops["$inc"][f"worker_chunks.{safe_wid}"] = 1
        update_ops["$addToSet"] = {"workers_participated": cleaned_wid}
        if req is not None and req.execution_time_s is not None:
            update_ops["$inc"][f"worker_times.{safe_wid}"] = round(max(0.0, float(req.execution_time_s)), 3)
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
        update_ops["$push"] = {"chunk_details": detail}
    return update_ops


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
        else audit_summary.get("total_cleaning_time_seconds")
    )
    effective_speedup = (
        round(float(compute_time_s) / float(wall_time_s), 2)
        if (wall_time_s and float(wall_time_s) > 0 and compute_time_s and float(compute_time_s) > 0)
        else audit_summary.get("effective_speedup")
    )
    total_workers = int(job.get("total_systems_used") or len(workers_participated) or len(raw_chunks))

    return {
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


def _normalize_job_type(raw_type: str) -> str:
    """Normalize polymorphic job type strings across dashboard, schemas, and workers."""
    cleaned = str(raw_type).lower().strip()
    if cleaned in ("csv", "csv_cleaning", "tabular", "data_cleaning", "structured"):
        return "csv_cleaning"
    if cleaned in ("text", "text_cleaning", "jsonl", "ndjson", "unstructured", "corpus", "llm_prep"):
        return "text_cleaning"
    if cleaned in ("image", "image_processing"):
        return "image"
    if cleaned in ("math", "matrix", "matrix_multiplication"):
        return "math"
    if cleaned in ("crypto", "cryptography", "pow"):
        return "crypto"
    return cleaned

# ── Helper to push events into MongoDB ──
async def _emit_event(job_id: str, source: str, level: str, message: str, worker_id: str = None):
    """Store a real-time event in the job_events collection."""
    event = {
        "job_id": job_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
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
        
    if job.get("password") != req.password:
        raise HTTPException(status_code=401, detail="Incorrect password")
        
    return {"success": True}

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
async def get_job_preview(job_id: str):
    """Return bounded dirty-vs-clean preview samples and drop reasons for a job."""
    job = await db.db.jobs.find_one({"job_id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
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
    job_id = f"job-{random.randint(1000, 9999)}"
    normalized_type = _normalize_job_type(job_request.job_type)
    split_count = job_request.split_count or 10
    persisted_rules = job_request.rules if job_request.rules is not None else (job_request.parameters or {})

    job_doc = {
        "job_id": job_id,
        "job_name": job_request.job_name,
        "job_type": normalized_type,
        "status": "partitioning",
        "pool_id": job_request.pool_id,
        "raw_data_url": job_request.raw_data_url,
        "compute_mode": job_request.compute_mode,
        "progress": 0,
        "total_chunks": split_count,
        "completed_chunks": 0,
        "failed_chunks": 0,
        "workers_participated": [],
        "worker_chunks": {},
        "worker_times": {},
        "chunk_details": [],
        "rules": persisted_rules,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await db.db.jobs.insert_one(job_doc)
    
    tasks = TaskSplitter.partition_job(
        job_id=job_id, 
        raw_data_url=job_request.raw_data_url, 
        job_type=normalized_type,
        parameters=job_request.parameters,
        split_count=split_count,
        compute_mode=job_request.compute_mode
    )
    
    for task in tasks:
        rabbitmq_client.publish_task(
            pool_id=job_request.pool_id, 
            task_payload=task
        )
    
    await db.db.jobs.update_one({"job_id": job_id}, {"$set": {"status": "processing", "total_chunks": len(tasks), "completed_chunks": 0}})
    return {"job_id": job_id, "status": "processing"}

@router.post("/jobs/upload_and_submit", status_code=202)
async def upload_and_submit(
    job_name: str = Form(...),
    job_type: str = Form(...),
    pool_id: str = Form(...),
    max_workers: Optional[int] = Form(None),
    split_count: Optional[int] = Form(None),
    compute_mode: str = Form("any"),
    password: Optional[str] = Form(None),
    rules_json: Optional[str] = Form(None),
    file: UploadFile = File(...)
):
    # 1. Resolve partition count (accepts either split_count from UI or max_workers)
    partitions = split_count if split_count is not None else (max_workers if max_workers is not None else 10)
    normalized_type = _normalize_job_type(job_type)
    fname_lower = (file.filename or "").lower()
    safe_filename = os.path.basename(file.filename or "upload.dat") or "upload.dat"
    if fname_lower.endswith(".csv"):
        normalized_type = "csv_cleaning"
    elif fname_lower.endswith((".jsonl", ".ndjson", ".txt")):
        normalized_type = "text_cleaning"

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

    # 2. Generate unique Job ID
    job_id = f"job-{random.randint(1000, 9999)}"
    
    # 3. Stage the raw data in MinIO
    file_bytes = await file.read()
    object_name = f"{job_id}/{safe_filename}"
    raw_data_url = storage.upload_bytes(
        file_bytes,
        object_name,
        content_type=file.content_type or "application/octet-stream",
    )
    
    # 4. Save Initial Job State to MongoDB
    job_doc = {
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
        "rules": cleaning_rules,
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    if password:
        job_doc["password"] = password
        
    await db.db.jobs.insert_one(job_doc)
    
    compute_label = {"gpu_only": "GPU Only", "cpu_only": "CPU Only", "any": "Hybrid"}.get(compute_mode, compute_mode)
    await _emit_event(job_id, "ORCHESTRATOR", "SYSTEM", f"Job '{job_name}' created [{compute_label}]. Slicing dataset into {partitions} partitions...")
    
    # 5. Partition the Job into Micro-Tasks
    if normalized_type in ("csv_cleaning", "text_cleaning"):
        temp_dir = os.path.join(tempfile.gettempdir(), "daemon_uploads")
        os.makedirs(temp_dir, exist_ok=True)
        temp_input_path = os.path.join(temp_dir, f"{job_id}_{safe_filename}")
        
        try:
            with open(temp_input_path, "wb") as tf:
                tf.write(file_bytes)

            if normalized_type == "csv_cleaning":
                tasks = CSVSplitter.partition_csv(
                    job_id=job_id,
                    csv_file_path=temp_input_path,
                    split_count=partitions,
                    rules=cleaning_rules or None,
                )
            else:
                tasks = TextSplitter.partition_text(
                    job_id=job_id,
                    file_path=temp_input_path,
                    split_count=partitions,
                    rules=cleaning_rules or None,
                    compute_mode=compute_mode,
                )
        finally:
            if os.path.exists(temp_input_path):
                try:
                    os.remove(temp_input_path)
                except Exception:
                    pass
    else:
        tasks = TaskSplitter.partition_job(
            job_id=job_id, 
            raw_data_url=raw_data_url, 
            job_type=normalized_type,
            parameters={"max_workers": partitions},
            split_count=partitions,
            compute_mode=compute_mode
        )
    
    await _emit_event(job_id, "ORCHESTRATOR", "INFO", f"Partitioned into {len(tasks)} chunks. Publishing manifests to queue '{pool_id}'...")
    
    # 6. Push Tasks to RabbitMQ
    for task in tasks:
        rabbitmq_client.publish_task(
            pool_id=pool_id, 
            task_payload=task
        )
    
    # 7. Update Status in DB
    await db.db.jobs.update_one(
        {"job_id": job_id},
        {
            "$set": {
                "status": "processing",
                "total_chunks": len(tasks),
                "completed_chunks": 0,
                "rules": cleaning_rules,
            }
        },
    )
    
    await _emit_event(job_id, "ORCHESTRATOR", "SUCCESS", f"All {len(tasks)} chunks queued. Distributed execution is now PROCESSING.")
    
    return {"job_id": job_id, "status": "processing", "raw_data_url": raw_data_url, "partitions": len(tasks)}

@router.put("/jobs/{job_id}/halt")
async def halt_job(job_id: str):
    job = await db.db.jobs.find_one({"job_id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
        
    await db.db.jobs.update_one({"job_id": job_id}, {"$set": {"status": "halted"}})
    await _emit_event(job_id, "ORCHESTRATOR", "WARNING", "Job HALTED by orchestrator. Workers will discard remaining chunks.")
    return {"status": "halted"}

@router.delete("/jobs/{job_id}")
async def delete_job(job_id: str):
    job = await db.db.jobs.find_one({"job_id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
        
    await db.db.jobs.delete_one({"job_id": job_id})
    await db.db.job_events.delete_many({"job_id": job_id})
    return {"status": "deleted"}

@router.post("/jobs/{job_id}/task_complete")
async def task_complete(job_id: str, req: TaskCompleteRequest):
    """
    Called by workers upon finishing (or failing) a task.
    Correctly distinguishes success vs failure without falsely inflating progress.
    """
    job = await db.db.jobs.find_one({"job_id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    total = job.get("total_chunks") or req.total_chunks or 1

    # Case A: Task Failed
    if req.status == "failed":
        result = await db.db.jobs.find_one_and_update(
            {"job_id": job_id},
            _worker_completion_update(req.worker_id, "failed_chunks", req),
            return_document=True
        )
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
        {"job_id": job_id},
        _worker_completion_update(req.worker_id, "completed_chunks", req),
        return_document=True
    )
    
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

@router.post("/jobs/{job_id}/events")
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
async def list_results(job_id: str):
    """List all processed result files for a completed job."""
    files = storage.list_results(job_id)
    return {"files": files}

@router.get("/jobs/{job_id}/download")
async def download_results(job_id: str):
    """
    Delivers the master stitched deliverable ZIP if generated,
    or dynamically packages all result chunks.
    """
    job = await db.db.jobs.find_one({"job_id": job_id})
    files = storage.list_results(job_id)
    if not files:
        raise HTTPException(status_code=404, detail="No results found for this job")

    # If master stitched archive exists, stream it directly
    master_key = f"{job_id}/results/{job_id}_master_results.zip"
    try:
        master_bytes = storage.download_file(master_key)
        return StreamingResponse(
            io.BytesIO(master_bytes),
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename={job_id}_final_deliverable.zip"}
        )
    except Exception:
        pass

    # Fallback: Create zip in memory from all individual chunk files
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            file_bytes = storage.download_file(f["key"])
            zf.writestr(f["filename"], file_bytes)
    
    zip_buffer.seek(0)
    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename={job_id}_results.zip"}
    )


@router.get("/jobs/{job_id}/report.json")
async def download_job_report_json(job_id: str):
    """Download structured JSON evaluation telemetry (worker count, per-worker chunks & times, total wall time)."""
    job = await db.db.jobs.find_one({"job_id": job_id})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    payload = _build_execution_report_payload(job)
    report_bytes = json.dumps(payload, indent=2).encode("utf-8")
    return StreamingResponse(
        io.BytesIO(report_bytes),
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename={job_id}_execution_report.json"},
    )

# ── Worker Heartbeat & Registry Endpoints ──

@router.post("/workers/register", response_model=WorkerRegisterResponse)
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

@router.post("/workers/{worker_id}/heartbeat", response_model=WorkerHeartbeatResponse)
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
    }


@router.get("/network-info")
async def get_network_info():
    """Return Master IP info so the dashboard generates copy-ready remote worker commands."""
    return _detect_master_network()
