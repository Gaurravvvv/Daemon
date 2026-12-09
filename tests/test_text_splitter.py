import json
import os
import shutil
import sys
import tempfile
import zipfile

import pytest

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))

from core.text_splitter import TextSplitter
from services.storage import storage


@pytest.fixture
def splitter_env():
    """Provide an isolated temp directory and restore mocked MinIO uploads after each test."""
    test_dir = tempfile.mkdtemp(prefix="daemon_test_text_splitter_")
    uploaded_chunks = {}
    upload_content_types = {}
    original_upload_bytes = storage.upload_bytes

    def mock_upload_bytes(
        data: bytes,
        object_name: str,
        content_type: str = "application/octet-stream",
    ) -> str:
        uploaded_chunks[object_name] = data
        upload_content_types[object_name] = content_type
        return f"minio://daemon-jobs/{object_name}"

    storage.upload_bytes = mock_upload_bytes
    try:
        yield test_dir, uploaded_chunks, upload_content_types
    finally:
        storage.upload_bytes = original_upload_bytes
        shutil.rmtree(test_dir, ignore_errors=True)


def _decode_uploaded_records(uploaded_chunks: dict) -> list:
    """Parse all uploaded JSONL chunk objects in chunk order."""
    records = []
    for object_name in sorted(uploaded_chunks.keys()):
        raw_lines = uploaded_chunks[object_name].decode("utf-8").splitlines()
        for line in raw_lines:
            if line.strip():
                records.append(json.loads(line))
    return records


def test_jsonl_partitioning_and_compute_mode(splitter_env):
    test_dir, uploaded_chunks, upload_content_types = splitter_env
    jsonl_path = os.path.join(test_dir, "corpus.jsonl")

    with open(jsonl_path, "w", encoding="utf-8") as f:
        for i in range(7):
            record = {
                "id": f"rec-{i}",
                "source": f"wiki-{i % 2}",
                "content": f"Document {i} contains unstructured prose for distributed cleaning.",
            }
            f.write(json.dumps(record) + "\n")

    tasks = TextSplitter.partition_text(
        job_id="job-jsonl-01",
        file_path=jsonl_path,
        split_count=3,
        rules={"text_field": "content", "redact_pii": False, "min_words": 0},
        compute_mode="gpu_only",
    )

    assert len(tasks) == 3
    assert sum(task["doc_count"] for task in tasks) == 7

    for idx, task in enumerate(tasks):
        assert task["job_id"] == "job-jsonl-01"
        assert task["job_type"] == "text_cleaning"
        assert task["compute_mode"] == "gpu_only"
        assert task["chunk_index"] == idx
        assert task["total_chunks"] == 3
        assert task["raw_data_url"].endswith(".jsonl")
        assert task["rules"]["text_field"] == "content"
        assert task["rules"]["redact_pii"] is False
        assert task["rules"]["min_words"] == 0

    for object_name, ctype in upload_content_types.items():
        assert object_name.startswith("job-jsonl-01/chunks/chunk_")
        assert object_name.endswith(".jsonl")
        assert ctype == "application/x-ndjson"

    parsed_records = _decode_uploaded_records(uploaded_chunks)
    assert len(parsed_records) == 7
    for rec in parsed_records:
        assert "source" in rec
        assert "content" in rec
        assert "text" not in rec
        assert "doc_id" in rec


def test_txt_delimiter_cascade(splitter_env):
    test_dir, uploaded_chunks, _ = splitter_env

    delimiters = [
        ("endoftext", "<|endoftext|>"),
        ("triple_newline", "\n\n\n"),
        ("double_newline", "\n\n"),
    ]

    for idx, (label, delim) in enumerate(delimiters):
        uploaded_chunks.clear()
        txt_path = os.path.join(test_dir, f"{label}.txt")
        docs = [
            f"Paragraph alpha for {label} first line.\nSecond line stays inside doc zero.",
            f"Paragraph beta for {label} first line.\nSecond line stays inside doc one.",
            f"Paragraph gamma for {label} first line.\nSecond line stays inside doc two.",
        ]
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write(delim.join(docs))

        tasks = TextSplitter.partition_text(
            job_id=f"job-txt-{idx}",
            file_path=txt_path,
            split_count=3,
            compute_mode="cpu_only",
        )

        assert len(tasks) > 1
        assert len(tasks) == 3
        assert all(task["compute_mode"] == "cpu_only" for task in tasks)

        records = _decode_uploaded_records(uploaded_chunks)
        assert len(records) == 3
        assert [rec["text"] for rec in records] == docs


def test_split_count_caps_at_total_docs(splitter_env):
    test_dir, _, _ = splitter_env
    jsonl_path = os.path.join(test_dir, "small.jsonl")

    with open(jsonl_path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"text": "First standalone document."}) + "\n")
        f.write(json.dumps({"text": "Second standalone document."}) + "\n")

    tasks = TextSplitter.partition_text(
        job_id="job-cap-01",
        file_path=jsonl_path,
        split_count=10,
    )

    assert len(tasks) == 2
    for task in tasks:
        assert task["total_chunks"] == 2
        assert task["doc_count"] == 1


def test_zip_corpus_unpacking_and_zip_slip_rejection(splitter_env):
    test_dir, uploaded_chunks, _ = splitter_env

    valid_zip_path = os.path.join(test_dir, "valid_corpus.zip")
    with zipfile.ZipFile(valid_zip_path, "w") as zf:
        zf.writestr("nested/a.txt", "Alpha document one.\n\nAlpha document two.")
        zf.writestr(
            "nested/b.jsonl",
            json.dumps({"id": "b1", "text": "Beta JSONL document one."})
            + "\n"
            + json.dumps({"id": "b2", "text": "Beta JSONL document two."})
            + "\n",
        )
        zf.writestr("nested/ignore.bin", b"\x00\x01\x02")

    tasks = TextSplitter.partition_text(
        job_id="job-zip-01",
        file_path=valid_zip_path,
        split_count=2,
    )

    assert len(tasks) == 2
    assert sum(task["doc_count"] for task in tasks) == 4
    records = _decode_uploaded_records(uploaded_chunks)
    assert len(records) == 4
    assert all("source_file" in rec and rec["source_file"] for rec in records)
    assert {rec["source_file"] for rec in records} == {"nested/a.txt", "nested/b.jsonl"}

    malicious_zip_path = os.path.join(test_dir, "evil_corpus.zip")
    with zipfile.ZipFile(malicious_zip_path, "w") as zf:
        zf.writestr("../../evil.txt", "malicious payload")

    with pytest.raises(ValueError, match="Unsafe ZIP path"):
        TextSplitter.partition_text(
            job_id="job-zip-evil",
            file_path=malicious_zip_path,
            split_count=2,
        )


def test_empty_corpus_raises_value_error(splitter_env):
    test_dir, _, _ = splitter_env

    empty_txt = os.path.join(test_dir, "empty.txt")
    with open(empty_txt, "w", encoding="utf-8") as f:
        f.write("   \n\n   \t  ")

    with pytest.raises(ValueError):
        TextSplitter.partition_text(job_id="job-empty-txt", file_path=empty_txt)

    empty_jsonl = os.path.join(test_dir, "empty.jsonl")
    with open(empty_jsonl, "w", encoding="utf-8") as f:
        f.write("\n   \n")

    with pytest.raises(ValueError):
        TextSplitter.partition_text(job_id="job-empty-jsonl", file_path=empty_jsonl)


def test_invalid_jsonl_line_and_utf8_replace(splitter_env):
    test_dir, uploaded_chunks, _ = splitter_env
    mixed_path = os.path.join(test_dir, "mixed.ndjson")

    with open(mixed_path, "wb") as f:
        f.write(b'{"text": "Valid doc with bad byte \xff"}\n')
        f.write(b"{not valid json\n")

    tasks = TextSplitter.partition_text(
        job_id="job-mixed-01",
        file_path=mixed_path,
        split_count=2,
    )

    assert len(tasks) == 2
    records = _decode_uploaded_records(uploaded_chunks)
    assert len(records) == 2
    assert "\ufffd" in records[0]["text"]
    assert records[1]["_invalid_json"] is True
    assert records[1]["_raw_line"] == "{not valid json"
