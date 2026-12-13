import asyncio
import logging
import io
import json
import zipfile
import hashlib
import numpy as np
from datetime import datetime, timezone
from services.database import db
from services.storage import storage
from services.redis_client import redis_manager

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


class StateAggregator:
    @staticmethod
    async def stitch_results(job_id: str):
        """
        Gathers all micro-task output artifacts from MinIO, stitches them
        into a unified deliverable (composite matrix, consolidated crypto proof, 
        or organized image bundle), and writes the master deliverable archive.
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

        exec_stats = _compute_execution_stats(job)
        job_type = str(job.get("job_type", "image")).lower()
        files = storage.list_results(job_id)
        
        master_zip_buffer = io.BytesIO()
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
            "artifact_count": len(files)
        }

        try:
            with zipfile.ZipFile(master_zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
                # 0. Structured CSV Cleaning Workloads: Concatenate clean chunks & compile audit summary
                if job_type in ("csv", "csv_cleaning", "tabular", "data_cleaning"):
                    csv_chunks = []
                    audit_payloads = []

                    for f in files:
                        fname = f["filename"]
                        file_bytes = storage.download_file(f["key"])
                        if fname.startswith("cleaned_chunk_") and fname.endswith(".csv"):
                            idx_str = fname.replace("cleaned_chunk_", "").replace(".csv", "")
                            try:
                                chunk_idx = int(idx_str)
                            except ValueError:
                                chunk_idx = 0
                            csv_chunks.append((chunk_idx, file_bytes.decode("utf-8", errors="replace")))
                        elif fname.startswith("audit_chunk_") and fname.endswith(".json"):
                            try:
                                audit_payloads.append(json.loads(file_bytes.decode("utf-8", errors="replace")))
                            except Exception:
                                pass
                        
                        # Archive raw chunk slice in deliverable
                        zf.writestr(f"slices/{fname}", file_bytes)

                    # Sort clean chunks in numerical sequence
                    csv_chunks.sort(key=lambda x: x[0])
                    master_csv_buffer = io.StringIO()
                    header_written = False
                    total_clean_rows = 0
                    global_seen_hashes = set()
                    cross_chunk_dups = 0

                    for chunk_idx, csv_text in csv_chunks:
                        lines = [line for line in csv_text.splitlines() if line.strip()]
                        if not lines:
                            continue
                        if not header_written:
                            master_csv_buffer.write(lines[0] + "\n")
                            header_written = True
                        for row_line in lines[1:]:
                            # Cross-chunk deduplication pass
                            row_hash = hashlib.md5(row_line.strip().encode("utf-8")).hexdigest()
                            if row_hash in global_seen_hashes:
                                cross_chunk_dups += 1
                                continue
                            global_seen_hashes.add(row_hash)
                            master_csv_buffer.write(row_line + "\n")
                            total_clean_rows += 1

                    master_csv_str = master_csv_buffer.getvalue()
                    zf.writestr(f"cleaned_master_{job_id}.csv", master_csv_str.encode("utf-8"))

                    # Aggregate audit telemetry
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
                        "columns": col_names
                    }, exec_stats, total_compute_time)
                    zf.writestr("cleaning_audit_summary.json", json.dumps(cleaning_summary, indent=2).encode("utf-8"))
                    summary_metadata["cleaning_summary"] = cleaning_summary
                    summary_metadata["clean_rows"] = total_clean_rows
                    summary_metadata["duplicates_removed"] = total_dups

                # 0b. Unstructured Text / JSONL Cleaning Workloads: Reassemble corpus & cross-chunk dedup
                elif job_type in ("text", "text_cleaning", "jsonl", "ndjson", "unstructured", "corpus", "llm_prep"):
                    text_chunks = []
                    audit_payloads = []

                    for f in files:
                        fname = f["filename"]
                        if fname == f"{job_id}_master_results.zip":
                            continue
                        file_bytes = storage.download_file(f["key"])
                        if fname.startswith("cleaned_chunk_") and fname.endswith(".jsonl"):
                            idx_str = fname.replace("cleaned_chunk_", "").replace(".jsonl", "")
                            try:
                                chunk_idx = int(idx_str)
                            except ValueError:
                                chunk_idx = 0
                            text_chunks.append((chunk_idx, file_bytes.decode("utf-8", errors="replace")))
                        elif fname.startswith("audit_chunk_") and fname.endswith(".json"):
                            try:
                                audit_payloads.append(json.loads(file_bytes.decode("utf-8", errors="replace")))
                            except Exception:
                                pass

                        zf.writestr(f"slices/{fname}", file_bytes)

                    text_chunks.sort(key=lambda x: x[0])
                    job_rules = job.get("rules") or {}
                    dedup_enabled = bool(job_rules.get("deduplicate", True))
                    preferred_field = job_rules.get("text_field")

                    master_jsonl_buffer = io.StringIO()
                    global_seen_hashes = set()
                    cross_chunk_dups = 0
                    total_retained_docs = 0
                    total_retained_chars = 0
                    total_estimated_tokens = 0

                    for _, jsonl_text in text_chunks:
                        for raw_line in jsonl_text.splitlines():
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

                            master_jsonl_buffer.write(stripped + "\n")
                            doc_chars = len(doc_text)
                            total_retained_docs += 1
                            total_retained_chars += doc_chars
                            total_estimated_tokens += max(1, round(doc_chars / 4))

                    zf.writestr(
                        f"cleaned_corpus_{job_id}.jsonl",
                        master_jsonl_buffer.getvalue().encode("utf-8"),
                    )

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

                # 1. Math / Matrix Workloads: Stitch sub-blocks into full composite matrix
                elif job_type in ("math", "matrix", "matrix_multiplication"):
                    slices = []
                    total_time_ms = 0
                    monte_carlo_estimates = []

                    for f in files:
                        file_bytes = storage.download_file(f["key"])
                        zf.writestr(f"chunks/{f['filename']}", file_bytes)
                        try:
                            data = json.loads(file_bytes.decode('utf-8'))
                            if "result_matrix_slice" in data:
                                slices.append((data.get("chunk_index", 0), np.array(data["result_matrix_slice"])))
                            if "compute_time_ms" in data:
                                total_time_ms += data["compute_time_ms"]
                            if "pi_monte_carlo" in data:
                                monte_carlo_estimates.append(data["pi_monte_carlo"])
                        except Exception:
                            pass

                    # Sort slices in chunk order and vertically stack
                    if slices:
                        slices.sort(key=lambda x: x[0])
                        full_matrix = np.vstack([s[1] for s in slices])
                        composite_result = {
                            "job_id": job_id,
                            "composite_shape": list(full_matrix.shape),
                            "frobenius_norm": float(np.linalg.norm(full_matrix)),
                            "total_compute_time_ms": total_time_ms,
                            "avg_monte_carlo_pi": round(float(np.mean(monte_carlo_estimates)), 6) if monte_carlo_estimates else None,
                            "matrix_elements": full_matrix.tolist()
                        }
                        composite_json = json.dumps(composite_result, indent=2).encode('utf-8')
                        zf.writestr("composite_matrix_result.json", composite_json)
                        summary_metadata["matrix_shape"] = list(full_matrix.shape)
                        summary_metadata["frobenius_norm"] = composite_result["frobenius_norm"]

                # 2. Cryptographic Workloads: Consolidate found keys & hash rates
                elif job_type in ("crypto", "cryptography", "pow"):
                    all_found = []
                    total_hashes = 0
                    total_duration = 0.0

                    for f in files:
                        file_bytes = storage.download_file(f["key"])
                        zf.writestr(f"batches/{f['filename']}", file_bytes)
                        try:
                            data = json.loads(file_bytes.decode('utf-8'))
                            if "found_preimages" in data:
                                all_found.extend(data["found_preimages"])
                            total_hashes += data.get("total_hashes_computed", 0)
                            total_duration += data.get("compute_duration_s", 0.0)
                        except Exception:
                            pass

                    crypto_summary = {
                        "job_id": job_id,
                        "total_preimages_found": len(all_found),
                        "found_preimages": all_found,
                        "total_hashes_computed": total_hashes,
                        "aggregate_duration_seconds": round(total_duration, 3),
                        "avg_cluster_hash_rate_hps": round(total_hashes / max(total_duration, 0.001), 1)
                    }
                    zf.writestr("consolidated_crypto_summary.json", json.dumps(crypto_summary, indent=2).encode('utf-8'))
                    summary_metadata["crypto_matches"] = len(all_found)
                    summary_metadata["total_hashes"] = total_hashes

                # 2b. Distributed PyTorch Model Training (FedAvg): Package weights, preprocessor, and training report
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

                    weights_bytes = storage.download_file(weights_key)
                    if training_mode == "custom":
                        zf.writestr("trained_weights.pt", weights_bytes)
                    else:
                        zf.writestr("model.pt", weights_bytes)
                        preproc_url = job.get("preprocessor_url")
                        if preproc_url:
                            if str(preproc_url).startswith("minio://"):
                                preproc_key = str(preproc_url)[len("minio://"):].split("/", 1)[1]
                            else:
                                preproc_key = str(preproc_url)
                            preproc_bytes = storage.download_file(preproc_key)
                            zf.writestr("preprocessor.json", preproc_bytes)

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
                    for f in files:
                        file_bytes = storage.download_file(f["key"])
                        fname = f["filename"]
                        if "edges_" in fname:
                            zf.writestr(f"edges/{fname}", file_bytes)
                        elif "enhanced_" in fname:
                            zf.writestr(f"enhanced/{fname}", file_bytes)
                        else:
                            zf.writestr(f"raw/{fname}", file_bytes)

                # Write manifest summary into the master ZIP
                zf.writestr("MANIFEST.json", json.dumps(summary_metadata, indent=2).encode('utf-8'))

            master_zip_bytes = master_zip_buffer.getvalue()
            master_key = f"{job_id}/results/{job_id}_master_results.zip"
            final_url = storage.upload_bytes(master_zip_bytes, master_key, content_type="application/zip")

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
                msg = f"Artifacts successfully stitched into master archive ({len(files)} files, {len(master_zip_bytes)//1024} KB). {exec_note} Ready for download."

            event = {
                "job_id": job_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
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


async def monitor_jobs():
    """
    Continuous background loop that:
    1. Monitors jobs where all tasks have finished to trigger the StateAggregator.
    2. Reaps expired worker leases (sub-15s TTL churn recovery) and updates worker registry status.
    """
    logger.info("Starting background state aggregator & node reaper loop...")
    redis_manager.connect()

    while True:
        try:
            # 1. Check for processing jobs that have completed all chunks but aren't stitched yet
            cursor = db.db.jobs.find({"status": "processing"})
            async for job in cursor:
                if job.get("stitched"):
                    continue
                if job.get("job_type") == "model_training" and job.get("current_round", 1) < job.get("total_rounds", 1):
                    continue
                total = job.get("total_chunks", 1)
                completed = job.get("completed_chunks", 0)
                if completed >= total and total > 0:
                    logger.info(f"Job {job['job_id']} reached 100% completion ({completed}/{total}). Triggering stitcher...")
                    await StateAggregator.stitch_results(job["job_id"])

            # 2. Ephemeral Worker Churn Reaper: Update worker registry status based on active leases
            active_ids = set(redis_manager.get_active_workers())
            worker_cursor = db.db.workers.find({"status": "online"})
            async for worker in worker_cursor:
                wid = worker.get("worker_id")
                if wid and wid not in active_ids:
                    # Lease expired: mark offline
                    await db.db.workers.update_one(
                        {"worker_id": wid},
                        {"$set": {"status": "offline", "last_churn": datetime.now(timezone.utc).isoformat()}}
                    )
                    logger.info(f"[Node Reaper] Worker {wid} lease expired (churn detected). Node marked OFFLINE.")

        except Exception as e:
            logger.error(f"Error in aggregator & reaper loop: {e}")

        # Poll every 4 seconds
        await asyncio.sleep(4)
