import csv
import gc
import logging
import os
from typing import Any, Dict, List
import uuid

from services.storage import attach_presigned_urls, storage, upload_from_path_or_bytes

logger = logging.getLogger(__name__)


class CSVSplitter:
    """
    Streaming row-aware CSV partitioner.
    Splits arbitrary CSV datasets into N contiguous logical-row chunks using csv.reader
    (preserving quoted newlines), distributing the header row across all chunk slices.
    """

    @staticmethod
    def _flush_csv_chunk(
        job_id: str,
        chunk_local_path: str,
        chunk_idx: int,
        effective_splits: int,
        row_count: int,
        rules: Dict[str, Any],
    ) -> dict:
        chunk_filename = f"chunk_{chunk_idx}.csv"
        object_key = f"{job_id}/chunks/{chunk_filename}"
        try:
            minio_url = upload_from_path_or_bytes(
                storage,
                chunk_local_path,
                object_key,
                content_type="text/csv",
            )
        finally:
            if os.path.exists(chunk_local_path):
                try:
                    os.remove(chunk_local_path)
                except Exception:
                    pass

        task_id = f"{job_id}-task-{uuid.uuid4().hex[:6]}"
        return attach_presigned_urls(
            {
                "job_id": job_id,
                "task_id": task_id,
                "job_type": "csv_cleaning",
                "raw_data_url": minio_url,
                "chunk_index": chunk_idx,
                "total_chunks": effective_splits,
                "row_count": row_count,
                "compute_mode": "cpu_only",
                "retry_count": 0,
                "rules": rules,
            },
            storage,
        )

    @staticmethod
    def partition_csv(
        job_id: str,
        csv_file_path: str,
        split_count: int = 10,
        rules: Dict[str, Any] = None,
    ) -> List[dict]:
        rules = rules or {
            "deduplicate": True,
            "clean_headers": True,
            "standardize_nulls": True,
            "redact_pii": True,
            "standardize_dates": True,
            "null_threshold_pct": 80,
        }

        if not os.path.exists(csv_file_path):
            raise FileNotFoundError(f"CSV file not found at: {csv_file_path}")

        # 1. First pass: extract header and count logical CSV data rows
        logger.info(f"[CSVSplitter] Analyzing CSV structure for job {job_id}...")
        header_row = None
        total_data_rows = 0

        with open(csv_file_path, "r", encoding="utf-8", errors="replace", newline="") as f:
            reader = csv.reader(f)
            header_row = next(reader, None)
            if header_row:
                for row in reader:
                    if any(cell.strip() for cell in row):
                        total_data_rows += 1

        if not header_row or not any(cell.strip() for cell in header_row):
            raise ValueError("Uploaded CSV file is empty or missing a header row.")

        logger.info(
            f"[CSVSplitter] Header found. Total data rows: {total_data_rows}. Slicing into {split_count} partitions..."
        )

        if total_data_rows == 0:
            return []

        effective_splits = min(max(1, split_count), max(1, total_data_rows))
        base_size, remainder = divmod(total_data_rows, effective_splits)

        tasks: List[dict] = []
        temp_dir = os.path.dirname(os.path.abspath(csv_file_path))

        # 2. Second pass: stream logical rows directly into temp chunk files without buffering chunks in RAM
        with open(csv_file_path, "r", encoding="utf-8", errors="replace", newline="") as f:
            reader = csv.reader(f)
            next(reader, None)  # skip header

            current_chunk_idx = 0
            current_row_count = 0
            target_size = base_size + (1 if current_chunk_idx < remainder else 0)
            chunk_local_path = None
            chunk_f = None
            chunk_writer = None

            try:
                for row in reader:
                    if not any(cell.strip() for cell in row):
                        continue

                    if chunk_f is None:
                        chunk_filename = f"chunk_{current_chunk_idx}.csv"
                        chunk_local_path = os.path.join(temp_dir, f"{job_id}_{chunk_filename}")
                        chunk_f = open(chunk_local_path, "w", encoding="utf-8", newline="")
                        chunk_writer = csv.writer(chunk_f, lineterminator="\n")
                        chunk_writer.writerow(header_row)

                    chunk_writer.writerow(row)
                    current_row_count += 1

                    if current_row_count >= target_size:
                        chunk_f.close()
                        chunk_f = None
                        chunk_writer = None
                        tasks.append(
                            CSVSplitter._flush_csv_chunk(
                                job_id=job_id,
                                chunk_local_path=chunk_local_path,
                                chunk_idx=current_chunk_idx,
                                effective_splits=effective_splits,
                                row_count=current_row_count,
                                rules=rules,
                            )
                        )
                        chunk_local_path = None
                        current_chunk_idx += 1
                        current_row_count = 0
                        target_size = base_size + (1 if current_chunk_idx < remainder else 0)

                if chunk_f is not None and current_row_count > 0:
                    chunk_f.close()
                    chunk_f = None
                    chunk_writer = None
                    tasks.append(
                        CSVSplitter._flush_csv_chunk(
                            job_id=job_id,
                            chunk_local_path=chunk_local_path,
                            chunk_idx=current_chunk_idx,
                            effective_splits=effective_splits,
                            row_count=current_row_count,
                            rules=rules,
                        )
                    )
                    chunk_local_path = None
            finally:
                if chunk_f is not None:
                    try:
                        chunk_f.close()
                    except Exception:
                        pass
                if chunk_local_path and os.path.exists(chunk_local_path):
                    try:
                        os.remove(chunk_local_path)
                    except Exception:
                        pass

        gc.collect()
        logger.info(f"[CSVSplitter] Successfully created and staged {len(tasks)} CSV chunks in MinIO.")
        return tasks

