import gc
import io
import json
import logging
import os
import posixpath
import uuid
import zipfile
from typing import Any, Dict, Iterable, Iterator, List, Optional

from services.storage import attach_presigned_urls, storage, upload_from_path_or_bytes

logger = logging.getLogger(__name__)

DEFAULT_TEXT_FIELDS = ("text", "content", "body", "document", "raw_text", "passage")

DEFAULT_TEXT_RULES: Dict[str, Any] = {
    "strip_html": True,
    "remove_boilerplate": True,
    "normalize_unicode": True,
    "quality_filter": True,
    "redact_pii": True,
    "deduplicate": True,
    "min_words": 30,
    "max_symbol_ratio": 0.35,
    "text_field": None,
}

JSONL_EXTENSIONS = (".jsonl", ".ndjson")
HTML_EXTENSIONS = (".html", ".htm")
TEXT_EXTENSIONS = (".txt", ".md")
SUPPORTED_CORPUS_EXTENSIONS = JSONL_EXTENSIONS + HTML_EXTENSIONS + TEXT_EXTENSIONS
TXT_LINE_BATCH_SIZE = 20


class TextSplitter:
    """Streaming, document-aware corpus partitioner for unstructured text jobs.

    Normalizes `.jsonl`, `.ndjson`, `.txt`, `.md`, `.html`, `.htm`, and `.zip`
    corpora into document-aligned `.jsonl` chunks staged in MinIO without
    splitting records across chunk boundaries or loading entire files into RAM.
    """

    @staticmethod
    def _is_safe_zip_member(member_name: str) -> bool:
        """Return True iff an archive entry path is relative and free of traversal."""
        if not member_name or not isinstance(member_name, str):
            return False
        if "\x00" in member_name:
            return False

        normalized = member_name.replace("\\", "/")
        if normalized.startswith("/"):
            return False

        raw_parts = normalized.split("/")
        if ":" in raw_parts[0]:
            return False
        if any(part == ".." for part in raw_parts):
            return False

        norm_path = posixpath.normpath(normalized)
        if norm_path.startswith("/") or norm_path == ".." or norm_path.startswith("../"):
            return False
        if ".." in norm_path.split("/"):
            return False

        return True

    @staticmethod
    def _extract_text_key(record: Dict[str, Any], preferred_field: Optional[str]) -> Optional[str]:
        """Return the first matching text key in a JSONL dict, or None if absent."""
        if not isinstance(record, dict):
            return None

        candidates = ([preferred_field] if preferred_field else []) + list(DEFAULT_TEXT_FIELDS)
        for key in candidates:
            if key in record:
                val = record[key]
                if isinstance(val, str) or (val is not None and not isinstance(val, (dict, list))):
                    return key
        return None

    @staticmethod
    def _iter_txt_documents(raw_text: str) -> List[str]:
        """Split plain-text corpora into document units via a delimiter cascade."""
        if not raw_text:
            return []

        normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")

        if "<|endoftext|>" in normalized:
            parts = normalized.split("<|endoftext|>")
        elif "\n\n\n" in normalized:
            parts = normalized.split("\n\n\n")
        elif "\n\n" in normalized:
            parts = normalized.split("\n\n")
        else:
            lines = [line.strip() for line in normalized.splitlines() if line.strip()]
            parts = [
                "\n".join(lines[i : i + TXT_LINE_BATCH_SIZE])
                for i in range(0, len(lines), TXT_LINE_BATCH_SIZE)
            ]

        return [part.strip() for part in parts if part and part.strip()]

    @staticmethod
    def _normalize_jsonl_line(
        line: str,
        doc_idx: int,
        source_file: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Parse one JSONL line into a canonical document dict without duplicating text keys."""
        stripped = line.strip()
        if not stripped:
            return None

        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            record: Dict[str, Any] = {"_raw_line": stripped, "_invalid_json": True}
            if source_file:
                record["source_file"] = source_file
            return record

        if isinstance(parsed, dict):
            record = dict(parsed)
            if not record.get("doc_id"):
                fallback_id = record.get("id")
                record["doc_id"] = (
                    fallback_id
                    if (fallback_id is not None and fallback_id != "")
                    else f"doc_{doc_idx}"
                )
        else:
            record = {"doc_id": f"doc_{doc_idx}", "text": str(parsed)}

        if source_file:
            record["source_file"] = source_file
        return record

    @staticmethod
    def _iter_stream_documents(
        text_stream: Iterable[str],
        ext: str,
        start_idx: int,
        source_file: Optional[str] = None,
    ) -> Iterator[Dict[str, Any]]:
        """Yield canonical JSONL dicts from an open text stream according to file extension."""
        idx = start_idx

        if ext in JSONL_EXTENSIONS:
            for line in text_stream:
                record = TextSplitter._normalize_jsonl_line(line, idx, source_file=source_file)
                if record is not None:
                    yield record
                    idx += 1
            return

        raw_text = text_stream.read()
        if ext in HTML_EXTENSIONS:
            if raw_text.strip():
                record: Dict[str, Any] = {"doc_id": f"doc_{idx}", "text": raw_text}
                del raw_text
                if source_file:
                    record["source_file"] = source_file
                yield record
            return

        docs = TextSplitter._iter_txt_documents(raw_text)
        del raw_text
        docs.reverse()
        while docs:
            doc_text = docs.pop()
            record = {"doc_id": f"doc_{idx}", "text": doc_text}
            if source_file:
                record["source_file"] = source_file
            yield record
            idx += 1

    @staticmethod
    def _iter_documents(file_path: str, text_field: Optional[str] = None) -> Iterator[Dict[str, Any]]:
        """Stream canonical document dicts from `.jsonl`, `.ndjson`, `.txt`, `.html`, `.md`, or `.zip`."""
        _ = text_field
        ext = os.path.splitext(file_path)[1].lower()

        if ext == ".zip":
            doc_idx = 0
            with zipfile.ZipFile(file_path, "r") as zf:
                infos = zf.infolist()
                # Validate all archive entries upfront so unsafe paths fail before streaming docs.
                for info in infos:
                    if not TextSplitter._is_safe_zip_member(info.filename):
                        raise ValueError(f"Unsafe ZIP path detected: {info.filename}")

                for info in infos:
                    if info.is_dir():
                        continue
                    member_ext = os.path.splitext(info.filename)[1].lower()
                    if member_ext not in SUPPORTED_CORPUS_EXTENSIONS:
                        continue
                    with zf.open(info, "r") as raw_member:
                        with io.TextIOWrapper(raw_member, encoding="utf-8", errors="replace") as text_stream:
                            for doc in TextSplitter._iter_stream_documents(
                                text_stream,
                                member_ext,
                                doc_idx,
                                source_file=info.filename,
                            ):
                                yield doc
                                doc_idx += 1
            return

        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            for doc in TextSplitter._iter_stream_documents(f, ext, 0):
                yield doc

    @staticmethod
    def _flush_chunk(
        job_id: str,
        temp_dir: str,
        chunk_idx: int,
        effective_splits: int,
        chunk_docs: List[Dict[str, Any]],
        compute_mode: str,
        rules: Dict[str, Any],
    ) -> dict:
        """Write a chunk JSONL temporarily, upload to MinIO, clean up local file, and build manifest."""
        chunk_filename = f"chunk_{chunk_idx}.jsonl"
        chunk_local_path = os.path.join(temp_dir, f"{job_id}_{chunk_filename}")
        object_key = f"{job_id}/chunks/{chunk_filename}"

        try:
            with open(chunk_local_path, "w", encoding="utf-8", newline="\n") as chunk_f:
                for doc in chunk_docs:
                    chunk_f.write(json.dumps(doc, ensure_ascii=False) + "\n")
            minio_url = upload_from_path_or_bytes(
                storage,
                chunk_local_path,
                object_key,
                content_type="application/x-ndjson",
            )
        finally:
            try:
                if os.path.exists(chunk_local_path):
                    os.remove(chunk_local_path)
            except Exception:
                pass

        return attach_presigned_urls({
            "job_id": job_id,
            "task_id": f"{job_id}-task-{uuid.uuid4().hex[:6]}",
            "job_type": "text_cleaning",
            "raw_data_url": minio_url,
            "chunk_index": chunk_idx,
            "total_chunks": effective_splits,
            "doc_count": len(chunk_docs),
            "compute_mode": compute_mode,
            "retry_count": 0,
            "rules": rules,
        }, storage)

    @staticmethod
    def partition_text(
        job_id: str,
        file_path: str,
        split_count: int = 10,
        rules: Dict[str, Any] = None,
        compute_mode: str = "cpu_only",
    ) -> List[dict]:
        """Partition an unstructured corpus into document-aligned JSONL chunks in MinIO."""
        merged_rules = {**DEFAULT_TEXT_RULES, **(rules or {})}

        if not os.path.exists(file_path):
            raise FileNotFoundError(f"Corpus file not found at: {file_path}")

        text_field = merged_rules.get("text_field")

        logger.info(f"[TextSplitter] Analyzing corpus structure for job {job_id}...")
        total_docs = sum(1 for _ in TextSplitter._iter_documents(file_path, text_field=text_field))

        if total_docs == 0:
            raise ValueError("Uploaded corpus contains zero non-empty documents.")

        effective_splits = min(max(1, split_count), max(1, total_docs))
        base_size, remainder = divmod(total_docs, effective_splits)

        logger.info(
            f"[TextSplitter] Found {total_docs} documents. Partitioning into {effective_splits} chunks..."
        )

        tasks: List[dict] = []
        temp_dir = os.path.dirname(os.path.abspath(file_path))
        current_chunk_idx = 0
        current_chunk_docs: List[Dict[str, Any]] = []
        target_size = base_size + (1 if current_chunk_idx < remainder else 0)

        for doc in TextSplitter._iter_documents(file_path, text_field=text_field):
            current_chunk_docs.append(doc)
            if len(current_chunk_docs) >= target_size:
                tasks.append(
                    TextSplitter._flush_chunk(
                        job_id=job_id,
                        temp_dir=temp_dir,
                        chunk_idx=current_chunk_idx,
                        effective_splits=effective_splits,
                        chunk_docs=current_chunk_docs,
                        compute_mode=compute_mode,
                        rules=merged_rules,
                    )
                )
                current_chunk_idx += 1
                current_chunk_docs = []
                target_size = base_size + (1 if current_chunk_idx < remainder else 0)

        if current_chunk_docs:
            tasks.append(
                TextSplitter._flush_chunk(
                    job_id=job_id,
                    temp_dir=temp_dir,
                    chunk_idx=current_chunk_idx,
                    effective_splits=effective_splits,
                    chunk_docs=current_chunk_docs,
                    compute_mode=compute_mode,
                    rules=merged_rules,
                )
            )
            current_chunk_docs.clear()

        gc.collect()
        logger.info(f"[TextSplitter] Successfully created and staged {len(tasks)} JSONL chunks in MinIO.")
        return tasks
