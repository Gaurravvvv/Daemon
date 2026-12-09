import json
import os
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "worker"))

import consumer as worker_consumer
import strategies.text_cleaning as text_cleaning_mod
from strategies.text_cleaning import TextCleaningStrategy


def _run_strategy_with_lines(lines, rules=None, chunk_index=0):
    """Execute TextCleaningStrategy.execute against mocked MinIO storage."""
    payload_bytes = ("\n".join(lines) + "\n").encode("utf-8")
    uploaded = {}

    orig_download = text_cleaning_mod.storage.download_data
    orig_upload = text_cleaning_mod.storage.upload_result

    def mock_download(bucket, object_name, file_path):
        with open(file_path, "wb") as f:
            f.write(payload_bytes)
        return file_path

    def mock_upload(bucket, file_path, object_name):
        with open(file_path, "rb") as f:
            uploaded[object_name] = f.read()
        return f"minio://{bucket}/{object_name}"

    text_cleaning_mod.storage.download_data = mock_download
    text_cleaning_mod.storage.upload_result = mock_upload
    try:
        task_payload = {
            "task_id": f"test-task-{chunk_index}",
            "job_id": "job-text-unit",
            "chunk_index": chunk_index,
            "raw_data_url": f"minio://daemon-jobs/job-text-unit/chunks/chunk_{chunk_index}.jsonl",
            "rules": rules or {},
        }
        result = TextCleaningStrategy.execute(task_payload)
    finally:
        text_cleaning_mod.storage.download_data = orig_download
        text_cleaning_mod.storage.upload_result = orig_upload

    clean_key = f"job-text-unit/results/cleaned_chunk_{chunk_index}.jsonl"
    audit_key = f"job-text-unit/results/audit_chunk_{chunk_index}.json"
    clean_records = [
        json.loads(line)
        for line in uploaded[clean_key].decode("utf-8").splitlines()
        if line.strip()
    ]
    audit = json.loads(uploaded[audit_key].decode("utf-8"))
    return result, clean_records, audit


def test_html_script_and_entity_stripping():
    html_text = (
        "<script>alert('xss')</script>"
        "<style>body{color:red;}</style>"
        "<noscript>Enable JS</noscript>"
        "<p>Hello &amp; welcome to distributed NLP processing for large language "
        "models and modern retrieval augmented generation pipelines across edge "
        "compute clusters today with reliable throughput, deterministic schema "
        "normalization, fault tolerant execution, and comprehensive observability "
        "for enterprise corpus preparation.</p>"
    )
    line = json.dumps({"doc_id": "html-1", "text": html_text})
    result, clean_records, audit = _run_strategy_with_lines([line])

    assert result["status"] == "success"
    assert len(clean_records) == 1
    cleaned = clean_records[0]["text"]
    assert "<script>" not in cleaned
    assert "alert" not in cleaned
    assert "<style>" not in cleaned
    assert "Enable JS" not in cleaned
    assert "Hello & welcome" in cleaned
    assert audit["html_tags_stripped"] == 1


def test_boilerplate_and_unicode_normalization():
    raw_text = (
        "\ufeffClick here to accept cookies\n"
        "Distributed systems transform unstructured web data into clean\x00 "
        "token streams for cafe\u0301 research\u00e2\u20ac\u2122s modern retrieval "
        "and language modeling workloads across heterogeneous compute nodes today, "
        "enabling scalable data curation, consistent unicode representation, and "
        "reliable downstream indexing across distributed worker pools.\n"
        "All rights reserved"
    )
    line = json.dumps({"doc_id": "bp-1", "text": raw_text})
    result, clean_records, audit = _run_strategy_with_lines([line])

    assert result["retained_documents"] == 1
    cleaned = clean_records[0]["text"]
    assert "accept cookies" not in cleaned.lower()
    assert "all rights reserved" not in cleaned.lower()
    assert "\ufeff" not in cleaned
    assert "\x00" not in cleaned
    assert "caf\u00e9" in cleaned
    assert "research's" in cleaned
    assert audit["boilerplate_lines_removed"] == 2


def test_quality_filters_min_words_symbol_ratio_and_repetition():
    valid_doc = json.dumps(
        {
            "doc_id": "valid-1",
            "text": (
                "Distributed worker pipelines evaluate incoming text chunks using "
                "deterministic heuristics so downstream language model training runs "
                "receive clean prose without noisy artifacts, boilerplate banners, "
                "encoding corruption, or truncated low value fragments across clusters."
            ),
        }
    )
    short_doc = json.dumps({"doc_id": "short-1", "text": "Too short to keep."})
    symbol_doc = json.dumps(
        {"doc_id": "sym-1", "text": ("$$%%^^&&**{{}}[[ ]] " * 20).strip()}
    )
    repeat_doc = json.dumps(
        {
            "doc_id": "rep-1",
            "text": (
                "Valid prefix words to ensure sufficient word count across this "
                "synthetic document before hitting a degenerate character loop "
                + ("a" * 16)
                + " end of document."
            ),
        }
    )
    invalid_json_line = "{not valid json"

    result, clean_records, audit = _run_strategy_with_lines(
        [valid_doc, short_doc, symbol_doc, repeat_doc, invalid_json_line]
    )

    assert result["retained_documents"] == 1
    assert len(clean_records) == 1
    assert clean_records[0]["doc_id"] == "valid-1"
    assert result["low_quality_dropped"] == 4
    assert audit["drop_reasons"]["below_min_words"] == 1
    assert audit["drop_reasons"]["high_symbol_ratio"] == 1
    assert audit["drop_reasons"]["char_repetition_loop"] == 1
    assert audit["drop_reasons"]["empty_or_invalid_json"] == 1


def test_pii_and_credential_scrubbing():
    secret_prose = (
        "Engineering incident report from distributed pipeline team covering service "
        "authentication and network telemetry across production nodes. Contact "
        "alice.dev@example.org or call (555) 234-5678 from host 192.168.10.42. "
        "Rotated JWT eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U "
        "and header Bearer tok_1234567890abcdef plus keys sk-proj1234567890abcdef1234, "
        "AKIAIOSFODNN7EXAMPLE, and ghp_1234567890abcdefghij123456 immediately."
    )
    line = json.dumps({"doc_id": "pii-1", "text": secret_prose})
    result, clean_records, audit = _run_strategy_with_lines([line])

    assert result["retained_documents"] == 1
    assert result["pii_masked"] >= 6
    cleaned = clean_records[0]["text"]
    assert "[REDACTED_EMAIL]" in cleaned
    assert "[REDACTED_PHONE]" in cleaned
    assert "[REDACTED_IP]" in cleaned
    assert "[REDACTED_JWT]" in cleaned
    assert "[REDACTED_KEY]" in cleaned
    assert "alice.dev@example.org" not in cleaned
    assert "192.168.10.42" not in cleaned
    assert "eyJhbGciOi" not in cleaned
    assert "AKIAIOSFODNN7EXAMPLE" not in cleaned
    assert "ghp_1234567890" not in cleaned
    assert "sk-proj1234567890" not in cleaned
    assert "sk-proj" not in audit["preview_samples"][0]["clean_snippet"]


def test_intra_chunk_dedup_token_estimate_and_preview_bounds():
    long_prose = (
        "Large scale distributed preprocessing improves corpus quality by removing "
        "exact duplicate records and estimating downstream token budgets reliably. "
        * 12
    ).strip()
    dup_variant = "  " + long_prose.lower().replace("  ", " ") + "  "
    other_prose = (
        "Second unique document covering federated worker coordination, MinIO slice "
        "streaming, and resilient fault tolerance across edge compute clusters today, "
        "ensuring every distributed partition maintains strict schema consistency, "
        "reproducible audit telemetry, and clean UTF-8 formatting for downstream training."
    )
    third_prose = (
        "Third distinct document describing deterministic audit generation and "
        "privacy preserving credential redaction for enterprise AI training corpora, "
        "verifying that arbitrary JSONL sources sanitize sensitive identifiers before "
        "final master corpus stitching and archive packaging across worker nodes."
    )
    short_dropped = "Short dropped sample."

    lines = [
        json.dumps({"doc_id": "d1", "text": long_prose}),
        json.dumps({"doc_id": "d2", "text": dup_variant}),
        json.dumps({"doc_id": "d3", "text": other_prose}),
        json.dumps({"doc_id": "d4", "text": third_prose}),
        json.dumps({"doc_id": "d5", "text": short_dropped}),
    ]
    result, clean_records, audit = _run_strategy_with_lines(lines)

    assert result["duplicates_removed"] == 1
    assert audit["drop_reasons"]["duplicate"] == 1
    assert result["retained_documents"] == 3
    assert len(clean_records) == 3
    assert result["estimated_tokens"] > 0
    assert len(audit["preview_samples"]) <= 3
    statuses = {s["status"] for s in audit["preview_samples"]}
    assert "retained" in statuses and "dropped" in statuses
    for sample in audit["preview_samples"]:
        assert len(sample["dirty_snippet"]) <= 600
        assert len(sample["clean_snippet"]) <= 600


def test_text_field_dual_key_safety():
    cleanable_content = (
        "<p>Primary article content for distributed cleaning verification with "
        "enough words to satisfy minimum word threshold and verify email redaction "
        "for security.audit@corp.org across worker pipelines today, while keeping "
        "metadata intact and preventing any uncleaned duplicate fields from leaking "
        "into downstream training datasets or audit previews.</p>"
    )
    dual_key_record = {
        "id": "rec-1",
        "text": "<script>evil()</script> sk-leakedkey1234567890abcdef",
        "content": cleanable_content,
    }
    content_only_record = {
        "id": "rec-2",
        "content": cleanable_content.replace("security.audit@corp.org", "ops@corp.org"),
    }

    lines = [json.dumps(dual_key_record), json.dumps(content_only_record)]
    result, clean_records, _ = _run_strategy_with_lines(
        lines, rules={"text_field": "content"}
    )

    assert result["retained_documents"] == 2
    first, second = clean_records
    assert first["id"] == "rec-1"
    assert "<p>" not in first["content"]
    assert "[REDACTED_EMAIL]" in first["content"]
    assert "<script>" not in first.get("text", "")
    assert "sk-leakedkey" not in first.get("text", "")
    assert second["id"] == "rec-2"
    assert "[REDACTED_EMAIL]" in second["content"]


def test_consumer_dispatches_text_cleaning():
    cons = worker_consumer.TaskConsumer(
        pool_id="public_pool", orchestrator_url="http://localhost:8000"
    )
    ch = MagicMock()
    method = SimpleNamespace(delivery_tag=42)

    payload = {
        "task_id": "task-tc-1",
        "job_id": "job-tc-1",
        "chunk_index": 0,
        "total_chunks": 2,
        "job_type": "text_cleaning",
        "compute_mode": "any",
        "raw_data_url": "minio://daemon-jobs/job-tc-1/chunks/chunk_0.jsonl",
        "rules": {"strip_html": True},
    }

    fake_result = {
        "task_id": "task-tc-1",
        "status": "success",
        "retained_documents": 12,
        "duplicates_removed": 2,
        "low_quality_dropped": 3,
        "pii_masked": 4,
        "estimated_tokens": 1500,
        "throughput": 240,
    }

    orig_execute = worker_consumer.TextCleaningStrategy.execute
    orig_get = worker_consumer.requests.get
    orig_post = worker_consumer.requests.post

    emitted_events = []

    def mock_get(url, timeout=5):
        resp = MagicMock()
        resp.ok = True
        resp.json.return_value = {"status": "running"}
        return resp

    def mock_post(url, json=None, timeout=5):
        if url.endswith("/events"):
            emitted_events.append(json)
            resp = MagicMock()
            resp.ok = True
            return resp
        resp = MagicMock()
        resp.ok = True
        resp.json.return_value = {"progress": 50}
        return resp

    mock_exec = MagicMock(return_value=fake_result)
    worker_consumer.TextCleaningStrategy.execute = mock_exec
    worker_consumer.requests.get = mock_get
    worker_consumer.requests.post = mock_post
    try:
        cons.process_message(
            ch, method, None, json.dumps(payload).encode("utf-8")
        )
    finally:
        worker_consumer.TextCleaningStrategy.execute = orig_execute
        worker_consumer.requests.get = orig_get
        worker_consumer.requests.post = orig_post

    mock_exec.assert_called_once()
    ch.basic_ack.assert_called_once_with(delivery_tag=42)
    success_msgs = [e["message"] for e in emitted_events if e.get("level") == "SUCCESS"]
    assert len(success_msgs) == 1
    assert "docs/s" in success_msgs[0]
    assert "tokens" in success_msgs[0]
