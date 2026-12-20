import os
import re
import time
import json
import tempfile
import hashlib
import logging
import unicodedata
from html import unescape
from html.parser import HTMLParser
from typing import Dict, Any, List, Set, Optional, Tuple
from storage import should_use_presigned_download, should_use_presigned_upload, storage

logger = logging.getLogger(__name__)

TEXT_FIELD_CANDIDATES: Tuple[str, ...] = (
    "text",
    "content",
    "body",
    "document",
    "raw_text",
    "passage",
)

# Common UTF-8-as-Latin-1 mojibake and invisible prefix repairs
MOJIBAKE_REPLACEMENTS: Tuple[Tuple[str, str], ...] = (
    ("\u00e2\u20ac\u2122", "'"),
    ("\u00e2\u20ac\u0153", '"'),
    ("\u00e2\u20ac\u009d", '"'),
    ("\u00e2\u20ac\u201c", "-"),
    ("\u00e2\u20ac\u201d", "--"),
    ("\u00e2\u20ac\u00a6", "..."),
    ("\u00c2\u00a0", " "),
    ("\u00a0", " "),
    ("\ufeff", ""),
)

# Line-level web boilerplate / navigation noise filters (case-insensitive)
BOILERPLATE_LINE_REGEXES: Tuple[re.Pattern, ...] = (
    re.compile(r"click here to accept cookies", re.IGNORECASE),
    re.compile(r"we use cookies", re.IGNORECASE),
    re.compile(r"accept all cookies", re.IGNORECASE),
    re.compile(r"all rights reserved", re.IGNORECASE),
    re.compile(r"subscribe to our newsletter", re.IGNORECASE),
    re.compile(r"skip to main content", re.IGNORECASE),
    re.compile(r"^\s*back to top\s*$", re.IGNORECASE),
    re.compile(
        r"^\s*(?:terms of service|privacy policy)\s*\|\s*(?:privacy policy|terms of service|cookie policy).*$",
        re.IGNORECASE,
    ),
)

# Compiled PII & credential redaction regexes (applied in strict precedence order)
JWT_REGEX = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
BEARER_REGEX = re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*")
API_KEY_REGEX = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{16,})\b"
)
EMAIL_REGEX = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_REGEX = re.compile(
    r"(?<!\d)(?:\+?\d{1,3}[-.\s]?)?(?:\(\d{3}\)|\b\d{3})[-.\s]?\d{3}[-.\s]?\d{4}(?!\d)"
)
SSN_CC_REGEX = re.compile(
    r"\b(?:\d{4}[-\s]?){3}\d{4}\b|\b\d{3}-\d{2}-\d{4}\b"
)
IPV4_REGEX = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b"
)

PII_REDACTION_RULES: Tuple[Tuple[re.Pattern, str], ...] = (
    (JWT_REGEX, "[REDACTED_JWT]"),
    (BEARER_REGEX, "Bearer [REDACTED_KEY]"),
    (API_KEY_REGEX, "[REDACTED_KEY]"),
    (EMAIL_REGEX, "[REDACTED_EMAIL]"),
    (PHONE_REGEX, "[REDACTED_PHONE]"),
    (SSN_CC_REGEX, "[REDACTED_ID]"),
    (IPV4_REGEX, "[REDACTED_IP]"),
)

# Heuristic quality / repetition detectors
SINGLE_CHAR_REPEAT_REGEX = re.compile(r"(.)\1{11,}")
SHORT_UNIT_REPEAT_REGEX = re.compile(r"(.{1,4}?)\1{7,}")
UNCLOSED_HTML_FRAG_REGEX = re.compile(r"<[a-zA-Z!/][^>\n]*$")
MULTI_BLANK_LINES_REGEX = re.compile(r"\n{3,}")
HORIZONTAL_WS_REGEX = re.compile(r"[ \t]+")


class _HTMLTextExtractor(HTMLParser):
    """Zero-dependency HTML tag, script/style block, and entity stripper."""

    SKIP_TAGS = {"script", "style", "noscript", "svg", "head"}
    BLOCK_TAGS = {"p", "br", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._parts: List[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        tag_lower = tag.lower()
        if tag_lower in self.SKIP_TAGS:
            self._skip_depth += 1
        elif tag_lower in self.BLOCK_TAGS and self._skip_depth == 0:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower in self.SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag_lower in self.BLOCK_TAGS and self._skip_depth == 0:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def get_text(self) -> str:
        extracted = unescape("".join(self._parts))
        return UNCLOSED_HTML_FRAG_REGEX.sub("", extracted)


def _strip_html(text: str) -> str:
    """Strip HTML tags, script/style payloads, and decode entities."""
    extractor = _HTMLTextExtractor()
    extractor.feed(text)
    extractor.close()
    return extractor.get_text()


def _remove_boilerplate_lines(text: str) -> Tuple[str, int]:
    """Drop web boilerplate lines and collapse excess blank lines."""
    kept_lines: List[str] = []
    removed_count = 0
    for line in text.splitlines():
        if any(pattern.search(line) for pattern in BOILERPLATE_LINE_REGEXES):
            removed_count += 1
            continue
        kept_lines.append(line)
    cleaned = MULTI_BLANK_LINES_REGEX.sub("\n\n", "\n".join(kept_lines))
    return cleaned, removed_count


def _normalize_unicode_and_ws(text: str) -> str:
    """Repair common mojibake, normalize NFC, strip Cc/Cf control chars, and clean spacing."""
    for bad, good in MOJIBAKE_REPLACEMENTS:
        if bad in text:
            text = text.replace(bad, good)

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = unicodedata.normalize("NFC", text)
    text = "".join(
        ch
        for ch in text
        if ch in ("\n", "\t") or unicodedata.category(ch) not in ("Cc", "Cf")
    )

    normalized_lines = [
        HORIZONTAL_WS_REGEX.sub(" ", line).strip() for line in text.split("\n")
    ]
    return MULTI_BLANK_LINES_REGEX.sub("\n\n", "\n".join(normalized_lines)).strip()


def _has_repetition_loop(text: str) -> bool:
    """Detect degenerate character/unit loops or excessive repeated lines."""
    if SINGLE_CHAR_REPEAT_REGEX.search(text) or SHORT_UNIT_REPEAT_REGEX.search(text):
        return True
    non_empty_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(non_empty_lines) >= 4:
        dup_ratio = (len(non_empty_lines) - len(set(non_empty_lines))) / len(
            non_empty_lines
        )
        if dup_ratio > 0.40:
            return True
    return False


def _symbol_ratio(text: str) -> float:
    """Compute fraction of non-whitespace characters that are non-alphanumeric."""
    non_space_count = 0
    symbol_count = 0
    for ch in text:
        if ch.isspace():
            continue
        non_space_count += 1
        if not ch.isalnum():
            symbol_count += 1
    return symbol_count / max(non_space_count, 1)


def _extract_text_field(
    record: Dict[str, Any], preferred_field: Optional[str]
) -> Tuple[Optional[str], Optional[str]]:
    """Resolve the active text key and value from a JSONL record."""
    if preferred_field and preferred_field in record:
        val = record[preferred_field]
        if isinstance(val, str):
            return preferred_field, val
        if val is not None:
            return preferred_field, str(val)
        return preferred_field, ""

    for key in TEXT_FIELD_CANDIDATES:
        if key in record:
            val = record[key]
            if isinstance(val, str):
                return key, val
            if val is not None:
                return key, str(val)
            return key, ""

    return None, None


def _build_preview_samples(
    retained_previews: List[Dict[str, Any]],
    dropped_previews: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Cap preview samples at 3 per chunk, keeping both retained and dropped examples."""
    if dropped_previews and retained_previews:
        return retained_previews[:2] + dropped_previews[:1]
    if retained_previews:
        return retained_previews[:3]
    return dropped_previews[:3]


class TextCleaningStrategy:
    """
    Zero-Dependency 6-Stage Unstructured Text / JSONL Cleaning Engine.
    Sanitizes raw scraped documents from MinIO into token-ready JSONL slices
    with per-chunk audit metrics, drop reason counts, and bounded previews.
    """

    @staticmethod
    def execute(task_payload: dict) -> dict:
        task_id = task_payload.get("task_id", "unknown")
        job_id = task_payload.get("job_id", "unknown")
        chunk_index = task_payload.get("chunk_index", 0)
        raw_data_url = task_payload.get("raw_data_url", "")
        raw_data_get_url = task_payload.get("raw_data_get_url")
        put_urls = task_payload.get("result_put_urls") or {}
        rules = task_payload.get("rules") or {}

        do_html = rules.get("strip_html", True)
        do_boilerplate = rules.get("remove_boilerplate", True)
        do_unicode = rules.get("normalize_unicode", True)
        do_quality = rules.get("quality_filter", True)
        do_dedup = rules.get("deduplicate", True)
        do_pii = rules.get("redact_pii", rules.get("scrub_pii", True))
        min_words = int(rules.get("min_words", 30))
        max_symbol_ratio = float(rules.get("max_symbol_ratio", 0.35))
        preferred_text_field = rules.get("text_field")

        logger.info(
            f"[TextCleaningStrategy] Starting task {task_id} for job {job_id} (chunk {chunk_index})"
        )

        use_presigned_in = should_use_presigned_download(storage, raw_data_get_url)
        bucket = os.environ.get("MINIO_BUCKET", "daemon-jobs")
        object_name = ""
        if raw_data_url and str(raw_data_url).startswith("minio://"):
            parts = str(raw_data_url)[len("minio://"):].split("/", 1)
            if len(parts) != 2 or not parts[0] or not parts[1]:
                raise ValueError(f"Malformed MinIO URL: {raw_data_url}")
            bucket = parts[0]
            object_name = parts[1]
        elif not use_presigned_in:
            raise ValueError(f"Invalid raw_data_url format: {raw_data_url}")

        temp_dir = os.path.join(tempfile.gettempdir(), "daemon_worker")
        os.makedirs(temp_dir, exist_ok=True)
        local_chunk_path = os.path.join(temp_dir, f"{task_id}_in.jsonl")
        local_clean_path = os.path.join(temp_dir, f"{task_id}_clean.jsonl")
        local_audit_path = os.path.join(temp_dir, f"{task_id}_audit.json")

        try:
            if use_presigned_in:
                downloaded = storage.download_from_url(raw_data_get_url, local_chunk_path)
            else:
                downloaded = storage.download_data(bucket, object_name, local_chunk_path)
            if not downloaded:
                raise Exception("Failed to download text chunk from MinIO")

            start_time = time.time()
            input_doc_count = 0
            retained_doc_count = 0
            duplicates_removed = 0
            dropped_empty = 0
            dropped_short = 0
            dropped_symbol_noise = 0
            dropped_repetition = 0
            html_docs_cleaned = 0
            boilerplate_lines_removed = 0
            pii_masked = 0
            input_chars = 0
            retained_chars = 0
            estimated_tokens = 0

            seen_doc_hashes: Set[str] = set()
            retained_previews: List[Dict[str, Any]] = []
            dropped_previews: List[Dict[str, Any]] = []

            def _record_drop(
                doc_id: str, reason: str, raw_sample: str
            ) -> None:
                if len(dropped_previews) < 3:
                    dropped_previews.append(
                        {
                            "doc_id": doc_id,
                            "status": "dropped",
                            "drop_reason": reason,
                            "dirty_snippet": raw_sample[:600],
                            "clean_snippet": "",
                            "dirty_chars": len(raw_sample),
                            "clean_chars": 0,
                            "estimated_tokens": 0,
                        }
                    )

            with open(local_chunk_path, "r", encoding="utf-8", errors="replace") as in_f, \
                 open(local_clean_path, "w", encoding="utf-8") as out_f:

                for raw_line in in_f:
                    stripped_line = raw_line.strip()
                    if not stripped_line:
                        continue

                    input_doc_count += 1
                    fallback_doc_id = f"chunk_{chunk_index}_doc_{input_doc_count}"

                    # Stage 0: Parse JSON line and extract text field
                    try:
                        record = json.loads(stripped_line)
                    except json.JSONDecodeError:
                        dropped_empty += 1
                        input_chars += len(stripped_line)
                        _record_drop(fallback_doc_id, "empty_or_invalid_json", stripped_line)
                        continue

                    if not isinstance(record, dict) or record.get("_invalid_json"):
                        dropped_empty += 1
                        input_chars += len(stripped_line)
                        _record_drop(fallback_doc_id, "empty_or_invalid_json", stripped_line)
                        continue

                    doc_id = str(
                        record.get("doc_id")
                        or record.get("id")
                        or fallback_doc_id
                    )
                    key_used, raw_text = _extract_text_field(
                        record, preferred_text_field
                    )
                    if not key_used or not raw_text or not raw_text.strip():
                        dropped_empty += 1
                        input_chars += len(raw_text or "")
                        _record_drop(doc_id, "empty_or_invalid_json", raw_text or stripped_line)
                        continue

                    input_chars += len(raw_text)
                    clean_text = raw_text

                    # Stage 1: HTML & Entity Stripping
                    if do_html and ("<" in clean_text or "&" in clean_text):
                        after_html = _strip_html(clean_text)
                        if after_html != clean_text:
                            html_docs_cleaned += 1
                        clean_text = after_html

                    # Stage 2: Boilerplate & Navigation Removal
                    if do_boilerplate:
                        clean_text, bp_removed = _remove_boilerplate_lines(clean_text)
                        boilerplate_lines_removed += bp_removed

                    # Stage 3: Unicode & Control-Char Normalization
                    if do_unicode:
                        clean_text = _normalize_unicode_and_ws(clean_text)
                    else:
                        clean_text = clean_text.strip()

                    if not clean_text:
                        dropped_empty += 1
                        _record_drop(doc_id, "empty_or_invalid_json", raw_text)
                        continue

                    # Stage 4: Heuristic Quality Filtering & Intra-Chunk Deduplication
                    if do_quality:
                        if _has_repetition_loop(clean_text):
                            dropped_repetition += 1
                            _record_drop(doc_id, "char_repetition_loop", raw_text)
                            continue
                        if _symbol_ratio(clean_text) > max_symbol_ratio:
                            dropped_symbol_noise += 1
                            _record_drop(doc_id, "high_symbol_ratio", raw_text)
                            continue
                        if len(clean_text.split()) < min_words:
                            dropped_short += 1
                            _record_drop(doc_id, "below_min_words", raw_text)
                            continue

                    if do_dedup:
                        norm_for_hash = " ".join(clean_text.lower().split())
                        doc_hash = hashlib.sha256(
                            norm_for_hash.encode("utf-8")
                        ).hexdigest()
                        if doc_hash in seen_doc_hashes:
                            duplicates_removed += 1
                            _record_drop(doc_id, "duplicate", raw_text)
                            continue
                        seen_doc_hashes.add(doc_hash)

                    # Stage 5: PII & Credential Scrubbing
                    if do_pii:
                        for pattern, replacement in PII_REDACTION_RULES:
                            clean_text, match_count = pattern.subn(
                                replacement, clean_text
                            )
                            pii_masked += match_count

                    # Stage 6: Token Estimation, Dual-Key Safety & Preview Capture
                    doc_chars = len(clean_text)
                    doc_tokens = max(1, round(doc_chars / 4))
                    retained_chars += doc_chars
                    estimated_tokens += doc_tokens
                    retained_doc_count += 1

                    record[key_used] = clean_text
                    if key_used != "text" and "text" in record:
                        record["text"] = clean_text

                    out_f.write(json.dumps(record, ensure_ascii=False) + "\n")

                    if len(retained_previews) < 3:
                        retained_previews.append(
                            {
                                "doc_id": doc_id,
                                "status": "retained",
                                "drop_reason": None,
                                "dirty_snippet": raw_text[:600],
                                "clean_snippet": clean_text[:600],
                                "dirty_chars": len(raw_text),
                                "clean_chars": doc_chars,
                                "estimated_tokens": doc_tokens,
                            }
                        )

            elapsed = round(time.time() - start_time, 3)
            throughput = int(input_doc_count / max(elapsed, 0.001))
            low_quality_dropped = (
                dropped_empty
                + dropped_short
                + dropped_symbol_noise
                + dropped_repetition
            )
            characters_removed = max(0, input_chars - retained_chars)
            preview_samples = _build_preview_samples(
                retained_previews, dropped_previews
            )

            audit_metrics = {
                "task_id": task_id,
                "job_id": job_id,
                "chunk_index": chunk_index,
                "input_documents": input_doc_count,
                "retained_documents": retained_doc_count,
                "duplicates_removed": duplicates_removed,
                "low_quality_dropped": low_quality_dropped,
                "drop_reasons": {
                    "empty_or_invalid_json": dropped_empty,
                    "below_min_words": dropped_short,
                    "high_symbol_ratio": dropped_symbol_noise,
                    "char_repetition_loop": dropped_repetition,
                    "duplicate": duplicates_removed,
                },
                "html_tags_stripped": html_docs_cleaned,
                "boilerplate_lines_removed": boilerplate_lines_removed,
                "pii_masked": pii_masked,
                "input_characters": input_chars,
                "retained_characters": retained_chars,
                "characters_removed": characters_removed,
                "estimated_tokens": estimated_tokens,
                "duration_seconds": elapsed,
                "throughput_docs_per_sec": throughput,
                "preview_samples": preview_samples,
            }

            with open(local_audit_path, "w", encoding="utf-8") as af:
                json.dump(audit_metrics, af, indent=2)

            clean_object_key = f"{job_id}/results/cleaned_chunk_{chunk_index}.jsonl"
            audit_object_key = f"{job_id}/results/audit_chunk_{chunk_index}.json"

            if should_use_presigned_upload(storage, put_urls.get("clean")):
                storage.upload_to_url(put_urls["clean"], local_clean_path)
                clean_url = f"minio://{bucket}/{clean_object_key}"
            else:
                clean_url = storage.upload_result(bucket, local_clean_path, clean_object_key)

            if should_use_presigned_upload(storage, put_urls.get("audit")):
                storage.upload_to_url(put_urls["audit"], local_audit_path)
                audit_url = f"minio://{bucket}/{audit_object_key}"
            else:
                audit_url = storage.upload_result(bucket, local_audit_path, audit_object_key)

            logger.info(
                f"[TextCleaningStrategy] Chunk {chunk_index} finished in {elapsed}s: "
                f"{input_doc_count} in -> {retained_doc_count} out "
                f"({low_quality_dropped} low-quality, {duplicates_removed} dups, "
                f"{pii_masked} PII, ~{estimated_tokens} tokens) at {throughput} docs/s"
            )

            return {
                "task_id": task_id,
                "status": "success",
                "clean_url": clean_url,
                "audit_url": audit_url,
                "input_documents": input_doc_count,
                "retained_documents": retained_doc_count,
                "duplicates_removed": duplicates_removed,
                "low_quality_dropped": low_quality_dropped,
                "pii_masked": pii_masked,
                "characters_removed": characters_removed,
                "estimated_tokens": estimated_tokens,
                "duration": elapsed,
                "throughput": throughput,
            }

        finally:
            for path in (local_chunk_path, local_clean_path, local_audit_path):
                if os.path.exists(path):
                    try:
                        os.remove(path)
                    except Exception:
                        pass
