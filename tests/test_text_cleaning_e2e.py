import asyncio
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))
sys.path.insert(0, os.path.join(BASE_DIR, "worker"))

from core.aggregator import StateAggregator
from core.text_splitter import TextSplitter
from services.database import db
from services.storage import storage as orch_storage
import strategies.text_cleaning as text_strat_mod
from strategies.text_cleaning import TextCleaningStrategy


class _FakeJobsCollection:
    def __init__(self, initial_job: dict):
        self.jobs = {initial_job["job_id"]: dict(initial_job)}

    async def find_one(self, query: dict):
        return self.jobs.get(query.get("job_id"))

    async def update_one(self, query: dict, update: dict):
        job_id = query.get("job_id")
        if job_id in self.jobs and "$set" in update:
            self.jobs[job_id].update(update["$set"])


class _FakeEventsCollection:
    def __init__(self):
        self.events = []

    async def insert_one(self, event: dict):
        self.events.append(dict(event))


class _FakeDB:
    def __init__(self, initial_job: dict):
        self.jobs = _FakeJobsCollection(initial_job)
        self.job_events = _FakeEventsCollection()


def _make_prose(tag: str, extra: str = "") -> str:
    return (
        f"Distributed text preprocessing pipeline validation document {tag} demonstrates "
        "deterministic streaming partitioning across heterogeneous worker nodes, clean HTML "
        "extraction, boilerplate suppression, Unicode NFC normalization, token estimation, and "
        f"privacy-preserving credential redaction for enterprise LLM training corpora. {extra}"
    )


def test_text_pipeline_e2e():
    test_dir = tempfile.mkdtemp(prefix="daemon_test_text_e2e_")
    job_id = "test-text-job-201"

    orig_orch_upload_bytes = orch_storage.upload_bytes
    orig_orch_list_results = orch_storage.list_results
    orig_orch_download_file = orch_storage.download_file
    orig_worker_download = text_strat_mod.storage.download_data
    orig_worker_upload = text_strat_mod.storage.upload_result
    orig_db_attr = db.db

    try:
        dirty_jsonl_path = os.path.join(test_dir, "dirty_corpus.jsonl")

        doc_a_html = (
            "\ufeff<script>window.__evil=1;</script>"
            "<style>.hidden{display:none}</style>"
            "<p>Click here to accept cookies</p>"
            f"<p>Hello &amp; welcome! {_make_prose('Alpha')} "
            "Contact alice@example.com or 415-555-0199 from 10.24.8.12 with key "
            "sk-test1234567890abcdef1234 and JWT "
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U.</p>"
            "<p>All rights reserved</p>"
        )
        doc_b_cross = (
            "<p>Subscribe to our newsletter</p>"
            f"<p>{_make_prose('Bravo', 'Includes AKIAIOSFODNN7EXAMPLE and ghp_1234567890abcdef1234567890abcdef1234.')}</p>"
        )
        doc_c_unique = (
            "<p>Skip to main content</p>"
            f"<p>{_make_prose('Charlie', 'Additional context &mdash; clean paragraph without secrets.')}</p>"
        )
        doc_d_unique = f"\ufeff{_make_prose('Delta', 'Cafe\u0301 test\x00 string.')}"

        # 10 lines -> split_count=2 yields 5 docs in chunk 0 and 5 docs in chunk 1
        raw_lines = [
            json.dumps({"doc_id": "d0", "text": doc_a_html}),
            json.dumps({"doc_id": "d1_intra_dup", "text": doc_a_html}),
            json.dumps({"doc_id": "d2", "text": doc_b_cross}),
            json.dumps({"doc_id": "d3_short", "text": "Too short to pass filter."}),
            json.dumps({"doc_id": "d4_loop", "text": "aaaaaaaaaaaaaaaaaaaa " + _make_prose("Loop")}),
            json.dumps({"doc_id": "d5_cross_dup", "text": doc_b_cross}),
            json.dumps({"doc_id": "d6", "text": doc_c_unique}),
            json.dumps({"doc_id": "d7_symbols", "text": "{}[]$$%%^^&&**!!@@##~~{}[]$$%%^^&&**!!@@##~~"}),
            json.dumps({"doc_id": "d8", "text": doc_d_unique}),
            "{broken_json_line",
        ]

        with open(dirty_jsonl_path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(raw_lines) + "\n")

        minio_objects = {}

        def mock_upload_bytes(data: bytes, object_name: str, content_type: str = "application/octet-stream") -> str:
            minio_objects[object_name] = data
            return f"minio://daemon-jobs/{object_name}"

        def mock_list_results(target_job_id: str) -> list:
            prefix = f"{target_job_id}/results/"
            return [
                {
                    "key": key,
                    "filename": key.split("/")[-1],
                    "size": len(val),
                }
                for key, val in minio_objects.items()
                if key.startswith(prefix)
            ]

        def mock_download_file(object_key: str) -> bytes:
            if object_key not in minio_objects:
                raise KeyError(object_key)
            return minio_objects[object_key]

        def mock_worker_download(bucket: str, object_name: str, file_path: str):
            if object_name in minio_objects:
                with open(file_path, "wb") as f:
                    f.write(minio_objects[object_name])
                return file_path
            return None

        def mock_worker_upload(bucket: str, file_path: str, object_name: str) -> str:
            with open(file_path, "rb") as f:
                minio_objects[object_name] = f.read()
            return f"minio://{bucket}/{object_name}"

        orch_storage.upload_bytes = mock_upload_bytes
        orch_storage.list_results = mock_list_results
        orch_storage.download_file = mock_download_file
        text_strat_mod.storage.download_data = mock_worker_download
        text_strat_mod.storage.upload_result = mock_worker_upload

        rules = {
            "strip_html": True,
            "remove_boilerplate": True,
            "normalize_unicode": True,
            "quality_filter": True,
            "redact_pii": True,
            "deduplicate": True,
            "min_words": 30,
            "max_symbol_ratio": 0.35,
        }

        tasks = TextSplitter.partition_text(
            job_id=job_id,
            file_path=dirty_jsonl_path,
            split_count=2,
            rules=rules,
            compute_mode="cpu_only",
        )
        assert len(tasks) == 2
        assert all(t["compute_mode"] == "cpu_only" for t in tasks)
        assert all(t["job_type"] == "text_cleaning" for t in tasks)

        worker_results = []
        for task in tasks:
            res = TextCleaningStrategy.execute(task)
            assert res["status"] == "success"
            worker_results.append(res)

            audit_key = f"{job_id}/results/audit_chunk_{task['chunk_index']}.json"
            chunk_audit = json.loads(minio_objects[audit_key].decode("utf-8"))
            assert "drop_reasons" in chunk_audit
            assert "preview_samples" in chunk_audit

        from datetime import datetime, timedelta, timezone
        fake_db = _FakeDB({
            "job_id": job_id,
            "job_name": "E2E Text Benchmark",
            "job_type": "text_cleaning",
            "total_chunks": len(tasks),
            "completed_chunks": len(tasks),
            "workers_participated": ["node-01", "node-02"],
            "worker_chunks": {"node-01": 1, "node-02": 1},
            "created_at": (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat(),
            "rules": rules,
        })
        db.db = fake_db

        asyncio.run(StateAggregator.stitch_results(job_id))

        master_key = f"{job_id}/results/{job_id}_master_results.zip"
        assert master_key in minio_objects

        with zipfile.ZipFile(io.BytesIO(minio_objects[master_key]), "r") as zf:
            names = set(zf.namelist())
            assert f"cleaned_corpus_{job_id}.jsonl" in names
            assert "cleaning_audit_summary.json" in names
            assert "MANIFEST.json" in names
            assert any(n.startswith("slices/cleaned_chunk_") for n in names)
            assert any(n.startswith("slices/audit_chunk_") for n in names)

            corpus_lines = [
                line for line in zf.read(f"cleaned_corpus_{job_id}.jsonl").decode("utf-8").splitlines()
                if line.strip()
            ]
            assert len(corpus_lines) == 4, f"Expected 4 unique docs after cross-chunk dedup, got {len(corpus_lines)}"

            parsed_docs = [json.loads(line) for line in corpus_lines]
            combined_text = "\n".join(doc["text"] for doc in parsed_docs)

            assert "<script>" not in combined_text
            assert "window.__evil" not in combined_text
            assert "Click here to accept cookies" not in combined_text
            assert "All rights reserved" not in combined_text
            assert "Subscribe to our newsletter" not in combined_text
            assert "Skip to main content" not in combined_text
            assert "Hello & welcome!" in combined_text
            assert "[REDACTED_EMAIL]" in combined_text
            assert "[REDACTED_PHONE]" in combined_text
            assert "[REDACTED_IP]" in combined_text
            assert "[REDACTED_KEY]" in combined_text
            assert "[REDACTED_JWT]" in combined_text
            assert "alice@example.com" not in combined_text
            assert "sk-test1234567890abcdef1234" not in combined_text

            summary = json.loads(zf.read("cleaning_audit_summary.json").decode("utf-8"))
            assert summary["dataset_type"] == "Unstructured (Text/JSONL)"
            assert summary["total_documents_ingested"] == 10
            assert summary["documents_retained"] == 4
            assert summary["total_duplicates_removed"] == 2
            assert summary["drop_reasons"]["duplicate"] == 2
            assert summary["low_quality_docs_dropped"] == 4
            assert summary["drop_reasons"]["below_min_words"] == 1
            assert summary["drop_reasons"]["char_repetition_loop"] == 1
            assert summary["drop_reasons"]["high_symbol_ratio"] == 1
            assert summary["drop_reasons"]["empty_or_invalid_json"] == 1
            assert 1 <= len(summary["preview_samples"]) <= 10
            assert summary["total_systems_used"] == 2
            assert summary["workers_participated"] == ["node-01", "node-02"]
            assert summary["worker_chunks"] == {"node-01": 1, "node-02": 1}
            assert summary["wall_time_seconds"] is not None and summary["wall_time_seconds"] >= 1.5
            assert "effective_speedup" in summary

            manifest = json.loads(zf.read("MANIFEST.json").decode("utf-8"))
            assert manifest["total_systems_used"] == 2
            assert manifest["workers_participated"] == ["node-01", "node-02"]
            assert manifest["worker_chunks"] == {"node-01": 1, "node-02": 1}
            assert manifest["wall_time_seconds"] == summary["wall_time_seconds"]

        persisted_job = fake_db.jobs.jobs[job_id]
        assert persisted_job["status"] == "completed"
        assert persisted_job["total_systems_used"] == 2
        assert persisted_job["wall_time_seconds"] == summary["wall_time_seconds"]
        assert persisted_job["audit_summary"]["documents_retained"] == 4
        assert len(persisted_job["preview_samples"]) <= 10
        assert len(fake_db.job_events.events) == 1
        assert "Unstructured (Text/JSONL) Corpus Cleaning finished" in fake_db.job_events.events[0]["message"]
        assert "Across 2 system(s) in" in fake_db.job_events.events[0]["message"]
    finally:
        orch_storage.upload_bytes = orig_orch_upload_bytes
        orch_storage.list_results = orig_orch_list_results
        orch_storage.download_file = orig_orch_download_file
        text_strat_mod.storage.download_data = orig_worker_download
        text_strat_mod.storage.upload_result = orig_worker_upload
        db.db = orig_db_attr
        shutil.rmtree(test_dir, ignore_errors=True)


def test_text_pipeline_custom_field_and_dedup_disabled():
    test_dir = tempfile.mkdtemp(prefix="daemon_test_text_custom_")
    job_id = "test-text-job-202"

    orig_orch_upload_bytes = orch_storage.upload_bytes
    orig_orch_list_results = orch_storage.list_results
    orig_orch_download_file = orch_storage.download_file
    orig_worker_download = text_strat_mod.storage.download_data
    orig_worker_upload = text_strat_mod.storage.upload_result
    orig_db_attr = db.db

    try:
        jsonl_path = os.path.join(test_dir, "custom_field.jsonl")
        shared_body = _make_prose("CustomField", "Preserves duplicate when deduplicate is false.")
        with open(jsonl_path, "w", encoding="utf-8", newline="\n") as f:
            for idx in range(4):
                f.write(json.dumps({"doc_id": f"c-{idx}", "body": shared_body}) + "\n")

        minio_objects = {}

        orch_storage.upload_bytes = lambda data, obj, content_type="application/octet-stream": (
            minio_objects.__setitem__(obj, data) or f"minio://daemon-jobs/{obj}"
        )
        orch_storage.list_results = lambda jid: [
            {"key": k, "filename": k.split("/")[-1], "size": len(v)}
            for k, v in minio_objects.items()
            if k.startswith(f"{jid}/results/")
        ]
        orch_storage.download_file = lambda key: minio_objects[key]

        def mock_worker_download(bucket: str, object_name: str, file_path: str):
            with open(file_path, "wb") as f:
                f.write(minio_objects[object_name])
            return file_path

        def mock_worker_upload(bucket: str, file_path: str, object_name: str) -> str:
            with open(file_path, "rb") as f:
                minio_objects[object_name] = f.read()
            return f"minio://{bucket}/{object_name}"

        text_strat_mod.storage.download_data = mock_worker_download
        text_strat_mod.storage.upload_result = mock_worker_upload

        rules = {"text_field": "body", "deduplicate": False, "min_words": 10}
        tasks = TextSplitter.partition_text(
            job_id=job_id,
            file_path=jsonl_path,
            split_count=2,
            rules=rules,
            compute_mode="any",
        )
        for task in tasks:
            res = TextCleaningStrategy.execute(task)
            assert res["status"] == "success"

        fake_db = _FakeDB({
            "job_id": job_id,
            "job_name": "Custom Field No Dedup",
            "job_type": "text_cleaning",
            "total_chunks": len(tasks),
            "completed_chunks": len(tasks),
            "rules": rules,
        })
        db.db = fake_db

        asyncio.run(StateAggregator.stitch_results(job_id))

        with zipfile.ZipFile(io.BytesIO(minio_objects[f"{job_id}/results/{job_id}_master_results.zip"]), "r") as zf:
            corpus_lines = [
                json.loads(line)
                for line in zf.read(f"cleaned_corpus_{job_id}.jsonl").decode("utf-8").splitlines()
                if line.strip()
            ]
            assert len(corpus_lines) == 4
            assert all("body" in rec and "text" not in rec for rec in corpus_lines)
            summary = json.loads(zf.read("cleaning_audit_summary.json").decode("utf-8"))
            assert summary["total_duplicates_removed"] == 0
    finally:
        orch_storage.upload_bytes = orig_orch_upload_bytes
        orch_storage.list_results = orig_orch_list_results
        orch_storage.download_file = orig_orch_download_file
        text_strat_mod.storage.download_data = orig_worker_download
        text_strat_mod.storage.upload_result = orig_worker_upload
        db.db = orig_db_attr
        shutil.rmtree(test_dir, ignore_errors=True)


if __name__ == "__main__":
    test_text_pipeline_e2e()
    test_text_pipeline_custom_field_and_dedup_disabled()
