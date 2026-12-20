import asyncio
import hashlib
import io
import json
import logging
import os
import shutil
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from core.config import get_settings
from services.database import db
from services.job_helpers import compute_wall_time_seconds
from services.rabbitmq import rabbitmq_client
from services.redis_client import redis_manager
from services.storage import attach_presigned_urls, should_use_download_stream, storage, upload_from_path_or_bytes

logger = logging.getLogger(__name__)

TEXT_FIELD_CANDIDATES = ("text", "content", "body", "document", "raw_text", "passage")


def _extract_doc_text(record: dict, preferred_field: str = None) -> str:
    """Resolve the active text value from a cleaned JSONL document record."""
    if preferred_field and preferred_field in record:
        val = record[preferred_field]
        return val if isinstance(val, str) else (str(val) if val is not None else "")
    for key in TEXT_FIELD_CANDIDATES:
        if key in record:
            val = record[key]
            return val if isinstance(val, str) else (str(val) if val is not None else "")
    return ""

def _compute_execution_stats(job: dict) -> dict:
    """Compute participating worker count, per-worker chunks, and wall-clock execution time."""
    workers_participated = list(job.get("workers_participated") or [])
    worker_chunks = dict(job.get("worker_chunks") or {})
    worker_times = {
        k: round(float(v), 3)
        for k, v in (job.get("worker_times") or {}).items()
        if v is not None
    }
    total_systems = int(job.get("total_systems_used") or max(len(workers_participated), len(worker_chunks)))

    now_iso = datetime.now(timezone.utc).isoformat()
    completed_at = job.get("completed_at") or now_iso
    wall_time_s = job.get("wall_time_seconds")
    if wall_time_s is None and job.get("created_at"):
        try:
            t0 = datetime.fromisoformat(str(job["created_at"]).replace("Z", "+00:00"))
            t1 = datetime.fromisoformat(str(completed_at).replace("Z", "+00:00"))
            if t0.tzinfo is None:
                t0 = t0.replace(tzinfo=timezone.utc)
            if t1.tzinfo is None:
                t1 = t1.replace(tzinfo=timezone.utc)
            wall_time_s = round(max(0.0, (t1 - t0).total_seconds()), 3)
        except Exception:
            wall_time_s = None

    return {
        "total_systems_used": total_systems,
        "workers_participated": workers_participated,
        "worker_chunks": worker_chunks,
        "worker_times_seconds": worker_times,
        "wall_time_seconds": wall_time_s,
        "completed_at": completed_at,
    }


def _attach_execution_stats(target: dict, exec_stats: dict, compute_time_s: float) -> dict:
    """Attach execution system counts, wall-clock seconds, and effective speedup cleanly."""
    wall_s = exec_stats.get("wall_time_seconds")
    effective_speedup = (
        round(compute_time_s / wall_s, 2)
        if (wall_s is not None and wall_s > 0 and compute_time_s > 0)
        else None
    )
    target["total_systems_used"] = exec_stats["total_systems_used"]
    target["workers_participated"] = exec_stats["workers_participated"]
    target["worker_chunks"] = exec_stats["worker_chunks"]
    if exec_stats.get("worker_times_seconds"):
        target["worker_times_seconds"] = exec_stats["worker_times_seconds"]
    target["wall_time_seconds"] = wall_s
    if effective_speedup is not None:
        target["effective_speedup"] = effective_speedup
    return target


def _download_to_temp_file(object_key: str, dest_path: str) -> None:
    """Download a MinIO object to disk using streaming chunks when supported."""
    if should_use_download_stream(storage):
        body, _ = storage.open_download_stream(object_key)
        try:
            with open(dest_path, "wb") as out_f:
                for chunk in body.iter_chunks(chunk_size=1024 * 1024):
                    if chunk:
                        out_f.write(chunk)
        finally:
            close_fn = getattr(body, "close", None)
            if callable(close_fn):
                close_fn()
    else:
        data = storage.download_file(object_key)
        with open(dest_path, "wb") as out_f:
            out_f.write(data)


def _build_master_zip_sync(
    job_id: str,
    job: Dict[str, Any],
    files: List[Dict[str, Any]],
    exec_stats: Dict[str, Any],
    summary_metadata: Dict[str, Any],
) -> Tuple[str, int, str]:
    """Assemble the master deliverable ZIP on temp disk and upload without holding files in RAM."""
    work_dir = tempfile.mkdtemp(prefix=f"daemon_stitch_{job_id}_")
    job_type = str(job.get("job_type", "image")).lower()
    master_zip_path = os.path.join(work_dir, f"{job_id}_master_results.zip")
    master_key = f"{job_id}/results/{job_id}_master_results.zip"

    try:
        with zipfile.ZipFile(master_zip_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            # 0. Structured CSV Cleaning Workloads: Concatenate clean chunks & compile audit summary
            if job_type in ("csv", "csv_cleaning", "tabular", "data_cleaning", "structured"):
                csv_chunks: List[Tuple[int, str]] = []
                audit_payloads: List[Dict[str, Any]] = []

                for idx, f in enumerate(files):
                    fname = f["filename"]
                    if fname == f"{job_id}_master_results.zip":
                        continue
                    slice_path = os.path.join(work_dir, f"csv_slice_{idx}_{os.path.basename(fname)}")
                    _download_to_temp_file(f["key"], slice_path)
                    zf.write(slice_path, arcname=f"slices/{fname}")

                    if fname.startswith("cleaned_chunk_") and fname.endswith(".csv"):
                        idx_str = fname.replace("cleaned_chunk_", "").replace(".csv", "")
                        try:
                            chunk_idx = int(idx_str)
                        except ValueError:
                            chunk_idx = 0
                        csv_chunks.append((chunk_idx, slice_path))
                    elif fname.startswith("audit_chunk_") and fname.endswith(".json"):
                        try:
                            with open(slice_path, "r", encoding="utf-8", errors="replace") as af:
                                audit_payloads.append(json.load(af))
                        except Exception:
                            pass

                csv_chunks.sort(key=lambda x: x[0])
                master_csv_path = os.path.join(work_dir, f"cleaned_master_{job_id}.csv")
                header_written = False
                total_clean_rows = 0
                global_seen_hashes = set()
                cross_chunk_dups = 0

                with open(master_csv_path, "w", encoding="utf-8", newline="") as master_csv_f:
                    for _, slice_path in csv_chunks:
                        with open(slice_path, "r", encoding="utf-8", errors="replace") as sf:
                            chunk_header_consumed = False
                            for raw_line in sf:
                                stripped = raw_line.rstrip("\r\n")
                                if not stripped.strip():
                                    continue
                                if not chunk_header_consumed:
                                    chunk_header_consumed = True
                                    if not header_written:
                                        master_csv_f.write(stripped + "\n")
                                        header_written = True
                                    continue
                                row_hash = hashlib.md5(stripped.strip().encode("utf-8")).hexdigest()
                                if row_hash in global_seen_hashes:
                                    cross_chunk_dups += 1
                                    continue
                                global_seen_hashes.add(row_hash)
                                master_csv_f.write(stripped + "\n")
                                total_clean_rows += 1

                zf.write(master_csv_path, arcname=f"cleaned_master_{job_id}.csv")

                total_input = sum(a.get("input_rows", 0) for a in audit_payloads)
                total_dups = sum(a.get("duplicates_removed", 0) for a in audit_payloads) + cross_chunk_dups
                total_nulls = sum(a.get("null_cells_cleaned", 0) for a in audit_payloads)
                total_pii = sum(a.get("pii_masked", 0) for a in audit_payloads)
                total_corrupt = sum(a.get("corrupt_rows_dropped", 0) for a in audit_payloads)
                total_compute_time = round(sum(a.get("duration_seconds", 0.0) for a in audit_payloads), 3)
                avg_throughput = int(total_input / max(total_compute_time, 0.001)) if total_compute_time > 0 else 0
                retention_rate = round((total_clean_rows / max(total_input, 1)) * 100, 2)
                col_names = audit_payloads[0].get("column_names", []) if audit_payloads else []

                cleaning_summary = _attach_execution_stats({
                    "job_id": job_id,
                    "job_name": job.get("job_name", ""),
                    "dataset_type": "Structured (CSV)",
                    "total_input_rows": total_input,
                    "total_clean_rows": total_clean_rows,
                    "retention_rate_pct": retention_rate,
                    "total_duplicates_removed": total_dups,
                    "total_null_cells_sanitized": total_nulls,
                    "total_pii_entities_masked": total_pii,
                    "total_corrupt_rows_dropped": total_corrupt,
                    "total_cleaning_time_seconds": total_compute_time,
                    "aggregate_cluster_throughput_rows_per_sec": avg_throughput,
                    "total_columns": len(col_names),
                    "columns": col_names,
                }, exec_stats, total_compute_time)
                zf.writestr("cleaning_audit_summary.json", json.dumps(cleaning_summary, indent=2).encode("utf-8"))
                summary_metadata["cleaning_summary"] = cleaning_summary
                summary_metadata["clean_rows"] = total_clean_rows
                summary_metadata["duplicates_removed"] = total_dups

            # 0b. Unstructured Text / JSONL Cleaning Workloads: Reassemble corpus & cross-chunk dedup
            elif job_type in ("text", "text_cleaning", "jsonl", "ndjson", "unstructured", "corpus", "llm_prep"):
                text_chunks: List[Tuple[int, str]] = []
                audit_payloads = []

                for idx, f in enumerate(files):
                    fname = f["filename"]
                    if fname == f"{job_id}_master_results.zip":
                        continue
                    slice_path = os.path.join(work_dir, f"text_slice_{idx}_{os.path.basename(fname)}")
                    _download_to_temp_file(f["key"], slice_path)
                    zf.write(slice_path, arcname=f"slices/{fname}")

                    if fname.startswith("cleaned_chunk_") and fname.endswith(".jsonl"):
                        idx_str = fname.replace("cleaned_chunk_", "").replace(".jsonl", "")
                        try:
                            chunk_idx = int(idx_str)
                        except ValueError:
                            chunk_idx = 0
                        text_chunks.append((chunk_idx, slice_path))
                    elif fname.startswith("audit_chunk_") and fname.endswith(".json"):
                        try:
                            with open(slice_path, "r", encoding="utf-8", errors="replace") as af:
                                audit_payloads.append(json.load(af))
                        except Exception:
                            pass

                text_chunks.sort(key=lambda x: x[0])
                job_rules = job.get("rules") or {}
                dedup_enabled = bool(job_rules.get("deduplicate", True))
                preferred_field = job_rules.get("text_field")

                master_jsonl_path = os.path.join(work_dir, f"cleaned_corpus_{job_id}.jsonl")
                global_seen_hashes = set()
                cross_chunk_dups = 0
                total_retained_docs = 0
                total_retained_chars = 0
                total_estimated_tokens = 0

                with open(master_jsonl_path, "w", encoding="utf-8", newline="\n") as master_jsonl_f:
                    for _, slice_path in text_chunks:
                        with open(slice_path, "r", encoding="utf-8", errors="replace") as sf:
                            for raw_line in sf:
                                stripped = raw_line.strip()
                                if not stripped:
                                    continue
                                try:
                                    record = json.loads(stripped)
                                except Exception:
                                    continue
                                if not isinstance(record, dict):
                                    continue

                                doc_text = _extract_doc_text(record, preferred_field)
                                if dedup_enabled:
                                    norm_for_hash = " ".join(doc_text.lower().split())
                                    doc_hash = hashlib.sha256(norm_for_hash.encode("utf-8")).hexdigest()
                                    if doc_hash in global_seen_hashes:
                                        cross_chunk_dups += 1
                                        continue
                                    global_seen_hashes.add(doc_hash)

                                master_jsonl_f.write(stripped + "\n")
                                doc_chars = len(doc_text)
                                total_retained_docs += 1
                                total_retained_chars += doc_chars
                                total_estimated_tokens += max(1, round(doc_chars / 4))

                zf.write(master_jsonl_path, arcname=f"cleaned_corpus_{job_id}.jsonl")

                audit_payloads.sort(key=lambda a: a.get("chunk_index", 0))
                total_input_docs = sum(a.get("input_documents", 0) for a in audit_payloads)
                worker_dups = sum(a.get("duplicates_removed", 0) for a in audit_payloads)
                total_dups = worker_dups + cross_chunk_dups
                total_low_quality = sum(a.get("low_quality_dropped", 0) for a in audit_payloads)
                total_html_cleaned = sum(a.get("html_tags_stripped", 0) for a in audit_payloads)
                total_boilerplate_removed = sum(a.get("boilerplate_lines_removed", 0) for a in audit_payloads)
                total_pii = sum(a.get("pii_masked", 0) for a in audit_payloads)
                total_input_chars = sum(a.get("input_characters", 0) for a in audit_payloads)
                total_compute_time = round(sum(a.get("duration_seconds", 0.0) for a in audit_payloads), 3)
                avg_throughput = int(total_input_docs / max(total_compute_time, 0.001)) if total_compute_time > 0 else 0
                retention_rate = round((total_retained_docs / max(total_input_docs, 1)) * 100, 2)

                merged_drop_reasons = {
                    "empty_or_invalid_json": 0,
                    "below_min_words": 0,
                    "high_symbol_ratio": 0,
                    "char_repetition_loop": 0,
                    "duplicate": 0,
                }
                for a in audit_payloads:
                    for reason, count in (a.get("drop_reasons") or {}).items():
                        merged_drop_reasons[reason] = merged_drop_reasons.get(reason, 0) + int(count or 0)
                merged_drop_reasons["duplicate"] = merged_drop_reasons.get("duplicate", 0) + cross_chunk_dups

                retained_pool = []
                dropped_pool = []
                for a in audit_payloads:
                    for sample in (a.get("preview_samples") or []):
                        if sample.get("status") == "dropped":
                            dropped_pool.append(sample)
                        else:
                            retained_pool.append(sample)

                merged_preview_samples = []
                r_idx, d_idx = 0, 0
                while len(merged_preview_samples) < 10 and (
                    r_idx < len(retained_pool) or d_idx < len(dropped_pool)
                ):
                    if r_idx < len(retained_pool):
                        merged_preview_samples.append(retained_pool[r_idx])
                        r_idx += 1
                    if len(merged_preview_samples) < 10 and d_idx < len(dropped_pool):
                        merged_preview_samples.append(dropped_pool[d_idx])
                        d_idx += 1

                cleaning_summary = _attach_execution_stats({
                    "job_id": job_id,
                    "job_name": job.get("job_name", ""),
                    "dataset_type": "Unstructured (Text/JSONL)",
                    "total_documents_ingested": total_input_docs,
                    "documents_retained": total_retained_docs,
                    "retention_rate_pct": retention_rate,
                    "low_quality_docs_dropped": total_low_quality,
                    "total_duplicates_removed": total_dups,
                    "drop_reasons": merged_drop_reasons,
                    "html_tags_stripped": total_html_cleaned,
                    "boilerplate_lines_removed": total_boilerplate_removed,
                    "total_pii_entities_masked": total_pii,
                    "total_input_characters": total_input_chars,
                    "total_retained_characters": total_retained_chars,
                    "total_characters_removed": max(0, total_input_chars - total_retained_chars),
                    "estimated_token_count": total_estimated_tokens,
                    "total_cleaning_time_seconds": total_compute_time,
                    "aggregate_cluster_throughput_docs_per_sec": avg_throughput,
                    "preview_samples": merged_preview_samples[:10],
                }, exec_stats, total_compute_time)
                zf.writestr("cleaning_audit_summary.json", json.dumps(cleaning_summary, indent=2).encode("utf-8"))
                summary_metadata["cleaning_summary"] = cleaning_summary
                summary_metadata["documents_retained"] = total_retained_docs
                summary_metadata["duplicates_removed"] = total_dups

            # 1. Distributed PyTorch Model Training (FedAvg): Package weights, preprocessor, and training report
            elif job_type in ("model_training", "training", "train", "ml_training", "nn_training", "fedavg", "pytorch"):
                training_mode = str(
                    job.get("training_mode")
                    or (job.get("rules") or {}).get("training_mode")
                    or "preset"
                ).strip().lower()
                preset = job.get("preset") or (job.get("rules") or {}).get("preset")
                current_round = int(job.get("current_round") or 1)
                total_rounds = int(job.get("total_rounds") or 1)

                weights_url = job.get("latest_global_weights_url")
                if weights_url and str(weights_url).startswith("minio://"):
                    weights_key = str(weights_url)[len("minio://"):].split("/", 1)[1]
                elif weights_url:
                    weights_key = str(weights_url)
                else:
                    weights_key = f"{job_id}/rounds/round_{current_round}/global_model.pt"

                weights_path = os.path.join(work_dir, "global_model.pt")
                _download_to_temp_file(weights_key, weights_path)
                if training_mode == "custom":
                    zf.write(weights_path, arcname="trained_weights.pt")
                else:
                    zf.write(weights_path, arcname="model.pt")
                    preproc_url = job.get("preprocessor_url")
                    if preproc_url:
                        if str(preproc_url).startswith("minio://"):
                            preproc_key = str(preproc_url)[len("minio://"):].split("/", 1)[1]
                        else:
                            preproc_key = str(preproc_url)
                        preproc_path = os.path.join(work_dir, "preprocessor.json")
                        _download_to_temp_file(preproc_key, preproc_path)
                        zf.write(preproc_path, arcname="preprocessor.json")

                round_history = list(job.get("round_history") or [])
                final_metrics = round_history[-1] if round_history else {}
                gpus_used = []
                for item in (job.get("chunk_details") or []):
                    dev = item.get("device")
                    if dev and "cpu" not in str(dev).lower() and dev not in gpus_used:
                        gpus_used.append(str(dev))

                worker_time_total = sum(exec_stats.get("worker_times_seconds", {}).values())
                if worker_time_total > 0:
                    total_compute_time = round(float(worker_time_total), 3)
                else:
                    chunk_times = [
                        float(c["execution_time_s"])
                        for c in (job.get("chunk_details") or [])
                        if c.get("execution_time_s") is not None
                    ]
                    if chunk_times:
                        total_compute_time = round(sum(chunk_times), 3)
                    else:
                        round_times = [
                            float(r["avg_shard_time_s"]) * int(r.get("shards_succeeded") or 1)
                            for r in round_history
                            if r.get("avg_shard_time_s") is not None
                        ]
                        total_compute_time = round(sum(round_times), 3)

                training_report = _attach_execution_stats({
                    "job_id": job_id,
                    "job_name": job.get("job_name", ""),
                    "dataset_type": "Model Training (PyTorch FedAvg)",
                    "training_mode": training_mode,
                    "preset": preset,
                    "total_rounds": total_rounds,
                    "rounds_completed": len(round_history),
                    "round_history": round_history,
                    "final_metrics": final_metrics,
                    "gpus_used": gpus_used,
                    "total_compute_time_seconds": total_compute_time,
                }, exec_stats, total_compute_time)

                zf.writestr("training_report.json", json.dumps(training_report, indent=2).encode("utf-8"))
                summary_metadata["training_summary"] = training_report

            # 3. Image Workloads: Organize into edges & enhanced directories
            else:
                for idx, f in enumerate(files):
                    fname = f["filename"]
                    if fname == f"{job_id}_master_results.zip":
                        continue
                    slice_path = os.path.join(work_dir, f"img_slice_{idx}_{os.path.basename(fname)}")
                    _download_to_temp_file(f["key"], slice_path)
                    if "edges_" in fname:
                        zf.write(slice_path, arcname=f"edges/{fname}")
                    elif "enhanced_" in fname:
                        zf.write(slice_path, arcname=f"enhanced/{fname}")
                    else:
                        zf.write(slice_path, arcname=f"raw/{fname}")

            zf.writestr("MANIFEST.json", json.dumps(summary_metadata, indent=2).encode("utf-8"))

        zip_size_bytes = os.path.getsize(master_zip_path)
        final_url = upload_from_path_or_bytes(
            storage,
            master_zip_path,
            master_key,
            content_type="application/zip",
        )
        return final_url, zip_size_bytes, master_key
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


class StateAggregator:
    @staticmethod
    async def stitch_results(job_id: str):
        """
        Gathers all micro-task output artifacts from MinIO, stitches them
        into a unified deliverable (cleaned CSV + audit summary, cleaned text
        corpus JSONL + audit summary, trained PyTorch model bundle, or
        organized image bundle), and writes the master deliverable archive.
        """
        logger.info(f"Stitching results for job {job_id}...")
        if hasattr(db.db.jobs, "find_one_and_update"):
            claimed = await db.db.jobs.find_one_and_update(
                {"job_id": job_id, "stitched": {"$ne": True}},
                {"$set": {"stitched": True}},
            )
            if not claimed:
                logger.info(f"Job {job_id} not found or already stitched/claimed; skipping.")
                return
            job = claimed
        else:
            job = await db.db.jobs.find_one({"job_id": job_id})
            if not job or job.get("stitched") is True:
                logger.info(f"Job {job_id} not found or already stitched; skipping.")
                return
            await db.db.jobs.update_one({"job_id": job_id}, {"$set": {"stitched": True}})

        if int(job.get("completed_chunks") or 0) == 0:
            completed_at_iso = job.get("completed_at") or datetime.now(timezone.utc).isoformat()
            await db.db.jobs.update_one(
                {"job_id": job_id},
                {
                    "$set": {
                        "status": "failed",
                        "stitched": False,
                        "completed_at": completed_at_iso,
                    }
                },
            )
            now = datetime.now(timezone.utc)
            await db.db.job_events.insert_one(
                {
                    "job_id": job_id,
                    "timestamp": now.isoformat(),
                    "created_at_dt": now,
                    "source": "ORCHESTRATOR",
                    "level": "ERROR",
                    "message": "Job failed: zero chunks completed successfully.",
                }
            )
            logger.warning(f"Job {job_id} had 0 completed chunks; marked failed instead of stitching.")
            return

        exec_stats = _compute_execution_stats(job)
        job_type = str(job.get("job_type", "image")).lower()

        try:
            files = await asyncio.to_thread(storage.list_results, job_id)
            summary_metadata = {
                "job_id": job_id,
                "job_name": job.get("job_name", ""),
                "job_type": job_type,
                "total_chunks": job.get("total_chunks", 0),
                "completed_chunks": job.get("completed_chunks", 0),
                "total_systems_used": exec_stats["total_systems_used"],
                "workers_participated": exec_stats["workers_participated"],
                "worker_chunks": exec_stats["worker_chunks"],
                "worker_times_seconds": exec_stats["worker_times_seconds"],
                "wall_time_seconds": exec_stats["wall_time_seconds"],
                "stitched_at": datetime.now(timezone.utc).isoformat(),
                "artifact_count": len(files),
            }

            final_url, zip_size_bytes, _ = await asyncio.to_thread(
                _build_master_zip_sync,
                job_id,
                job,
                files,
                exec_stats,
                summary_metadata,
            )

            update_doc = {
                "status": "completed",
                "progress": 100,
                "final_result_url": final_url,
                "stitched": True,
                "stitched_at": datetime.now(timezone.utc).isoformat(),
                "completed_at": exec_stats["completed_at"],
                "total_systems_used": exec_stats["total_systems_used"],
                "workers_participated": exec_stats["workers_participated"],
                "worker_chunks": exec_stats["worker_chunks"],
            }
            if exec_stats["wall_time_seconds"] is not None:
                update_doc["wall_time_seconds"] = exec_stats["wall_time_seconds"]
            if "cleaning_summary" in summary_metadata:
                update_doc["audit_summary"] = summary_metadata["cleaning_summary"]
                if "preview_samples" in summary_metadata["cleaning_summary"]:
                    update_doc["preview_samples"] = summary_metadata["cleaning_summary"]["preview_samples"]
            elif "training_summary" in summary_metadata:
                update_doc["audit_summary"] = summary_metadata["training_summary"]

            await db.db.jobs.update_one(
                {"job_id": job_id},
                {"$set": update_doc}
            )

            sys_count = exec_stats["total_systems_used"]
            wall_label = (
                f"{exec_stats['wall_time_seconds']}s wall time"
                if exec_stats["wall_time_seconds"] is not None
                else "completed"
            )
            exec_note = f"Across {sys_count} system(s) in {wall_label}."

            # Emit success event to timeline
            if "cleaning_summary" in summary_metadata:
                audit = summary_metadata["cleaning_summary"]
                if audit.get("dataset_type") == "Unstructured (Text/JSONL)" or "documents_retained" in audit:
                    msg = (
                        f"Unstructured (Text/JSONL) Corpus Cleaning finished! "
                        f"{audit['documents_retained']} clean docs produced "
                        f"({audit['low_quality_docs_dropped']} low-quality, "
                        f"{audit['total_duplicates_removed']} duplicates, "
                        f"{audit['total_pii_entities_masked']} PII scrubbed, "
                        f"~{audit['estimated_token_count']} tokens). {exec_note} "
                        f"Deliverable ready for download."
                    )
                else:
                    msg = f"Dataset cleaning complete! {audit['total_clean_rows']} clean rows produced ({audit['total_duplicates_removed']} duplicates dropped, {audit['total_pii_entities_masked']} PII scrubbed, {audit['total_null_cells_sanitized']} nulls sanitized). {exec_note} Deliverable ready for download."
            elif "training_summary" in summary_metadata:
                tsum = summary_metadata["training_summary"]
                fm = tsum.get("final_metrics") or {}
                loss_val = fm.get("val_loss") if fm.get("val_loss") is not None else fm.get("train_loss")
                acc_val = fm.get("val_accuracy") if fm.get("val_accuracy") is not None else fm.get("train_accuracy")
                msg = (
                    f"Distributed model training ({tsum.get('training_mode', 'preset')}) complete across "
                    f"{tsum.get('rounds_completed', 0)}/{tsum.get('total_rounds', 1)} rounds "
                    f"(loss={loss_val}, acc={acc_val}). {exec_note} Deliverable ready for download."
                )
            else:
                msg = f"Artifacts successfully stitched into master archive ({len(files)} files, {zip_size_bytes // 1024} KB). {exec_note} Ready for download."

            now = datetime.now(timezone.utc)
            event = {
                "job_id": job_id,
                "timestamp": now.isoformat(),
                "created_at_dt": now,
                "source": "ORCHESTRATOR",
                "level": "SUCCESS",
                "message": msg
            }
            await db.db.job_events.insert_one(event)
            logger.info(f"Job {job_id} successfully stitched into {final_url}!")

        except Exception as e:
            logger.error(f"Failed to stitch results for job {job_id}: {e}", exc_info=True)
            try:
                await db.db.jobs.update_one({"job_id": job_id}, {"$set": {"stitched": False}})
            except Exception:
                pass


def _reconstruct_training_manifest(
    job: Dict[str, Any],
    chunk_index: int,
    round_num: int,
) -> Optional[Dict[str, Any]]:
    """Rebuild a training shard manifest from shard_manifest_template if chunk_manifests lacks it."""
    for item in (job.get("shard_manifest_template") or []):
        if item.get("chunk_index") == chunk_index:
            return {
                "job_id": job.get("job_id"),
                "task_id": f"{job.get('job_id')}-r{round_num}-chunk-{chunk_index}",
                "job_type": "model_training",
                "raw_data_url": item["raw_data_url"],
                "chunk_index": chunk_index,
                "total_chunks": job.get("total_chunks", 1),
                "shards_per_round": job.get("shards_per_round", 1),
                "round": round_num,
                "total_rounds": job.get("total_rounds", 1),
                "compute_mode": job.get("compute_mode") or "gpu_only",
                "retry_count": 0,
                "rules": job.get("rules") or {},
                "training_mode": job.get("training_mode") or "preset",
                "preset": job.get("preset"),
                "preprocessor_url": job.get("preprocessor_url"),
                "custom_model_url": job.get("custom_model_url"),
                "global_weights_url": job.get("latest_global_weights_url"),
                "sample_count": item.get("sample_count"),
            }
    return None


async def _requeue_orphaned_chunks(dead_worker_ids: Set[str]) -> None:
    """Requeue in-flight chunks held by workers whose leases expired, or mark them permanently failed."""
    if not dead_worker_ids:
        return

    max_retries = get_settings().max_chunk_retries
    cursor = db.db.jobs.find({"status": "processing"})
    async for job in cursor:
        job_id = job.get("job_id")
        in_flight = dict(job.get("in_flight_chunks") or {})
        if not in_flight:
            continue

        completed_keys = set(job.get("completed_chunk_keys") or [])
        chunk_manifests = dict(job.get("chunk_manifests") or {})
        requeue_counts = dict(job.get("requeue_counts") or {})
        pool_id = job.get("pool_id") or "public_pool"
        is_training = job.get("job_type") == "model_training"
        current_round = int(job.get("current_round") or 1)

        for chunk_key, entry in in_flight.items():
            if not isinstance(entry, dict):
                continue
            wid = entry.get("worker_id")
            if wid not in dead_worker_ids:
                continue

            entry_round = int(entry.get("round") or 1)
            if is_training and entry_round != current_round:
                await db.db.jobs.update_one(
                    {"job_id": job_id},
                    {"$unset": {f"in_flight_chunks.{chunk_key}": ""}},
                )
                continue

            if chunk_key in completed_keys:
                await db.db.jobs.update_one(
                    {"job_id": job_id},
                    {"$unset": {f"in_flight_chunks.{chunk_key}": ""}},
                )
                continue

            prev_requeues = int(requeue_counts.get(chunk_key, entry.get("requeue_count", 0)) or 0)
            base_manifest = chunk_manifests.get(chunk_key)
            if base_manifest is None and is_training:
                base_manifest = _reconstruct_training_manifest(
                    job,
                    int(entry.get("chunk_index", 0)),
                    current_round,
                )

            now = datetime.now(timezone.utc)
            if prev_requeues < max_retries and base_manifest is not None:
                next_requeue = prev_requeues + 1
                requeued_task = dict(base_manifest)
                requeued_task["task_id"] = f"{job_id}-rq{next_requeue}-{uuid.uuid4().hex[:6]}"
                requeued_task["retry_count"] = int(requeued_task.get("retry_count", 0)) + 1
                requeued_task["requeue_count"] = next_requeue
                requeued_task = attach_presigned_urls(requeued_task, storage)

                claim_filter: Dict[str, Any] = {
                    "job_id": job_id,
                    "status": "processing",
                    "completed_chunk_keys": {"$ne": chunk_key},
                }
                if is_training:
                    claim_filter["current_round"] = current_round
                claim_ops = {
                    "$unset": {f"in_flight_chunks.{chunk_key}": ""},
                    "$inc": {f"requeue_counts.{chunk_key}": 1},
                }
                if hasattr(db.db.jobs, "find_one_and_update"):
                    claimed = await db.db.jobs.find_one_and_update(
                        claim_filter,
                        claim_ops,
                        return_document=True,
                    )
                    if not claimed:
                        continue
                else:
                    await db.db.jobs.update_one({"job_id": job_id}, claim_ops)

                await asyncio.to_thread(rabbitmq_client.publish_task, pool_id, requeued_task)
                await db.db.job_events.insert_one(
                    {
                        "job_id": job_id,
                        "timestamp": now.isoformat(),
                        "created_at_dt": now,
                        "source": "ORCHESTRATOR",
                        "level": "WARNING",
                        "message": (
                            f"[Node Reaper] Requeued orphaned chunk {chunk_key} from offline worker "
                            f"{wid} (attempt {next_requeue}/{max_retries})."
                        ),
                    }
                )
                logger.warning(
                    f"[Node Reaper] Requeued orphaned chunk {chunk_key} for job {job_id} from offline worker {wid}"
                )
            else:
                inc_ops: Dict[str, int] = {"failed_chunks": 1}
                if is_training:
                    inc_ops["round_failed_chunks"] = 1
                exhaust_filter: Dict[str, Any] = {
                    "job_id": job_id,
                    "status": "processing",
                    "completed_chunk_keys": {"$ne": chunk_key},
                }
                if is_training:
                    exhaust_filter["current_round"] = current_round
                exhaust_ops: Dict[str, Any] = {
                    "$unset": {f"in_flight_chunks.{chunk_key}": ""},
                    "$inc": inc_ops,
                    "$addToSet": {"completed_chunk_keys": chunk_key},
                }
                if hasattr(db.db.jobs, "find_one_and_update"):
                    updated_job = await db.db.jobs.find_one_and_update(
                        exhaust_filter,
                        exhaust_ops,
                        return_document=True,
                    )
                    if not updated_job:
                        continue
                else:
                    await db.db.jobs.update_one({"job_id": job_id}, exhaust_ops)
                    updated_job = await db.db.jobs.find_one({"job_id": job_id})

                completed_keys.add(chunk_key)
                await db.db.job_events.insert_one(
                    {
                        "job_id": job_id,
                        "timestamp": now.isoformat(),
                        "created_at_dt": now,
                        "source": "ORCHESTRATOR",
                        "level": "ERROR",
                        "message": (
                            f"[Node Reaper] Orphaned chunk {chunk_key} from offline worker {wid} "
                            f"exceeded max retries ({max_retries}) and was marked failed."
                        ),
                    }
                )

                if updated_job and updated_job.get("status") == "processing":
                    if is_training:
                        shards_per_round = int(
                            updated_job.get("shards_per_round") or updated_job.get("total_chunks") or 1
                        )
                        round_completed = int(updated_job.get("round_completed_chunks") or 0)
                        round_failed = int(updated_job.get("round_failed_chunks") or 0)
                        if round_completed + round_failed >= shards_per_round:
                            if round_completed == 0:
                                completed_at_iso = datetime.now(timezone.utc).isoformat()
                                wall_time_s = compute_wall_time_seconds(updated_job.get("created_at"), completed_at_iso)
                                fail_set: Dict[str, Any] = {
                                    "status": "failed",
                                    "round_aggregating": None,
                                    "completed_at": completed_at_iso,
                                    "total_systems_used": len(updated_job.get("workers_participated") or []),
                                }
                                if wall_time_s is not None:
                                    fail_set["wall_time_seconds"] = wall_time_s
                                await db.db.jobs.update_one({"job_id": job_id}, {"$set": fail_set})
                            else:
                                agg_claimed = None
                                if hasattr(db.db.jobs, "find_one_and_update"):
                                    agg_claimed = await db.db.jobs.find_one_and_update(
                                        {
                                            "job_id": job_id,
                                            "current_round": current_round,
                                            "round_aggregating": {"$ne": current_round},
                                            "status": "processing",
                                        },
                                        {"$set": {"round_aggregating": current_round}},
                                        return_document=True,
                                    )
                                else:
                                    await db.db.jobs.update_one(
                                        {"job_id": job_id},
                                        {"$set": {"round_aggregating": current_round}},
                                    )
                                    agg_claimed = updated_job
                                if agg_claimed is not None:
                                    from core.coordinator_tasks import execute_aggregate_round

                                    await execute_aggregate_round(
                                        job_id,
                                        current_round,
                                        db_obj=db,
                                        rmq_obj=rabbitmq_client,
                                        storage_obj=storage,
                                    )
                    else:
                        total = int(updated_job.get("total_chunks") or 1)
                        completed = int(updated_job.get("completed_chunks") or 0)
                        failed = int(updated_job.get("failed_chunks") or 0)
                        if completed + failed >= total:
                            completed_at_iso = datetime.now(timezone.utc).isoformat()
                            wall_time_s = compute_wall_time_seconds(updated_job.get("created_at"), completed_at_iso)
                            workers_used = updated_job.get("workers_participated") or []
                            if completed == 0:
                                fail_set = {
                                    "status": "failed",
                                    "completed_at": completed_at_iso,
                                    "total_systems_used": len(workers_used),
                                }
                                if wall_time_s is not None:
                                    fail_set["wall_time_seconds"] = wall_time_s
                                await db.db.jobs.update_one({"job_id": job_id}, {"$set": fail_set})
                            else:
                                stitch_set: Dict[str, Any] = {
                                    "status": "stitching",
                                    "progress": 100,
                                    "stitched": False,
                                    "completed_at": completed_at_iso,
                                    "total_systems_used": len(workers_used),
                                }
                                if wall_time_s is not None:
                                    stitch_set["wall_time_seconds"] = wall_time_s
                                await db.db.jobs.update_one({"job_id": job_id}, {"$set": stitch_set})


async def monitor_jobs():
    """
    Continuous background loop that:
    1. Pauses Redis leader/lease polling when 0 active/stitching jobs exist (Upstash quota protection).
    2. Acquires a Redis leader lock so only one orchestrator replica runs sweeps.
    3. Monitors finished processing jobs and recovers stalled stitching/unstitched jobs.
    4. Reaps expired worker leases (sub-15s TTL churn recovery) and requeues orphaned chunks.
    """
    logger.info("Starting background state aggregator & node reaper loop...")
    redis_manager.connect()
    instance_id = f"orch-{uuid.uuid4().hex[:8]}"

    while True:
        settings = get_settings()
        poll_interval = max(1, settings.coordinator_poll_interval_seconds or 4)
        idle_interval = max(1, settings.coordinator_idle_poll_seconds or 30)
        slept_interval = poll_interval
        try:
            if db.db is None:
                await asyncio.sleep(idle_interval)
                continue

            processing_jobs: List[Dict[str, Any]] = []
            async for job in db.db.jobs.find({"status": "processing"}):
                processing_jobs.append(job)

            stitching_jobs: List[Dict[str, Any]] = []
            async for job in db.db.jobs.find({"status": "stitching"}):
                stitching_jobs.append(job)

            unstitched_jobs: List[Dict[str, Any]] = []
            async for job in db.db.jobs.find({"status": "completed", "stitched": {"$ne": True}}):
                if job.get("stitched") is False or not job.get("final_result_url"):
                    unstitched_jobs.append(job)

            if not processing_jobs and not stitching_jobs and not unstitched_jobs:
                slept_interval = idle_interval
                await asyncio.sleep(idle_interval)
                continue

            is_leader = (
                redis_manager.acquire_leader_lock("monitor_jobs", instance_id, ttl=12)
                if hasattr(redis_manager, "acquire_leader_lock")
                else True
            )
            if not is_leader:
                await asyncio.sleep(poll_interval)
                continue

            # 1a. Recover stalled stitching / unstitched jobs
            for job in stitching_jobs + unstitched_jobs:
                if job.get("stitched"):
                    continue
                logger.info(f"Recovering stalled stitch for job {job['job_id']} (status={job.get('status')})...")
                await StateAggregator.stitch_results(job["job_id"])

            # 1b. Check for processing jobs that have completed all chunks but aren't stitched yet
            for job in processing_jobs:
                if job.get("stitched"):
                    continue
                if job.get("job_type") == "model_training" and job.get("current_round", 1) < job.get("total_rounds", 1):
                    continue
                total = int(job.get("total_chunks", 1) or 1)
                completed = int(job.get("completed_chunks", 0) or 0)
                failed = int(job.get("failed_chunks", 0) or 0)
                if completed >= total and total > 0:
                    logger.info(f"Job {job['job_id']} reached 100% completion ({completed}/{total}). Triggering stitcher...")
                    await StateAggregator.stitch_results(job["job_id"])
                elif completed + failed >= total and total > 0:
                    if completed == 0:
                        completed_at_iso = datetime.now(timezone.utc).isoformat()
                        await db.db.jobs.update_one(
                            {"job_id": job["job_id"]},
                            {"$set": {"status": "failed", "completed_at": completed_at_iso}},
                        )
                    else:
                        await StateAggregator.stitch_results(job["job_id"])

            # 2. Ephemeral Worker Churn Reaper: Update worker registry status & recover orphaned chunks
            active_ids = set(redis_manager.get_active_workers())
            worker_cursor = db.db.workers.find({"status": "online"})
            dead_workers: Set[str] = set()
            async for worker in worker_cursor:
                wid = worker.get("worker_id")
                if wid and wid not in active_ids:
                    await db.db.workers.update_one(
                        {"worker_id": wid},
                        {"$set": {"status": "offline", "last_churn": datetime.now(timezone.utc).isoformat()}}
                    )
                    dead_workers.add(wid)
                    logger.info(f"[Node Reaper] Worker {wid} lease expired (churn detected). Node marked OFFLINE.")

            if dead_workers:
                await _requeue_orphaned_chunks(dead_workers)

        except Exception as e:
            logger.error(f"Error in aggregator & reaper loop: {e}")

        await asyncio.sleep(slept_interval)
