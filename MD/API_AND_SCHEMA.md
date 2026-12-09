# API Endpoints & JSON Schemas

This document defines the communication contract between the Client (Admin Dashboard), the Master Orchestrator, and the Worker Daemons. 

Because we are using MinIO for object storage, notice how the payloads *never* contain raw data—only `URL` references!

---

## 1. REST API Endpoints (FastAPI Orchestrator)

These endpoints are exposed by the Master Orchestrator. They handle Client requests and initial Worker registration.

### `POST /api/v1/jobs/upload_and_submit`
Used by the Admin Dashboard (or API clients) to upload a raw dataset/corpus and configure rules.
- **Multipart Form Fields:**
  - `job_name`, `job_type` (`csv_cleaning`, `text_cleaning`, `math`, `image`, `crypto`), `pool_id` (default `public_pool`), `compute_mode` (`any`, `gpu_only`, `cpu_only`), `split_count`, optional `password`, `rules_json` (JSON object), and `file` (`.csv`, `.jsonl`, `.ndjson`, `.txt`, or `.zip`).
- **Response:** `202 Accepted` -> `{ "job_id": "job-4821", "status": "partitioning" }`

### `GET /api/v1/jobs/{job_id}/preview`
Returns bounded side-by-side **Dirty vs Clean** sample diffs (`preview_samples`, max 10 items) and `drop_reasons` histogram counts for completed `text_cleaning` jobs.

### `POST /api/v1/workers/register`
When `worker/main.py` (local or Docker) starts, it registers its hardware specs and supported strategies (`["math", "crypto", "csv_cleaning", "text_cleaning"]`).
- **Request Payload:**
```json
{
  "worker_id": "NODE-A1B2C3",
  "pool_id": "public_pool",
  "hardware_specs": {
    "cpu_cores": 8,
    "memory_gb": 16,
    "has_gpu": true,
    "capabilities": ["math", "crypto", "csv_cleaning", "text_cleaning"]
  }
}
```
- **Response:** `200 OK` -> `{ "assigned_routing_key": "public_pool", "status": "registered" }`

### `POST /api/v1/workers/{worker_id}/heartbeat?pool_id=public_pool`
Workers refresh a **15-second Redis TTL lease** every **5 seconds**. If no heartbeat arrives within 15s, orphaned `in_progress` slices are requeued cleanly.

---

## 2. Message Broker & Worker Audit Schemas

### A. Task Manifest (`Orchestrator -> RabbitMQ -> Worker`)
```json
{
  "task_id": "job-4821-chunk-0",
  "job_id": "job-4821",
  "job_type": "text_cleaning",
  "raw_data_url": "minio://daemon-jobs/job-4821/chunks/chunk_0.jsonl",
  "chunk_index": 0,
  "total_chunks": 10,
  "doc_count": 100,
  "compute_mode": "any",
  "retry_count": 0,
  "rules": {
    "strip_html": true,
    "remove_boilerplate": true,
    "normalize_unicode": true,
    "quality_filter": true,
    "scrub_pii": true,
    "deduplicate": true,
    "min_words": 30,
    "text_field": null
  }
}
```

### B. Worker Chunk Output & Completion (`Worker -> MinIO + FastAPI`)
- Worker writes `minio://daemon-jobs/{job_id}/results/cleaned_chunk_{chunk_index}.{csv|jsonl}` and `audit_chunk_{chunk_index}.json`.
- Worker posts completion to `POST /api/v1/jobs/{job_id}/task_complete`:
```json
{
  "worker_id": "NODE-A1B2C3",
  "task_id": "job-4821-chunk-0",
  "chunk_index": 0,
  "total_chunks": 10,
  "status": "success"
}
```
