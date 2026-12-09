# DaeMon Empirical Evaluation Report

**Evaluated:** 2026-12-09  
**Evaluation Scripts & Raw Results:**
- [run_evaluation.py](file:///c:/Users/VICTUS/OneDrive/Desktop/4th%20Year%20Project/DaeMon/evaluation/run_evaluation.py) -> [evaluation_results.json](file:///c:/Users/VICTUS/OneDrive/Desktop/4th%20Year%20Project/DaeMon/evaluation/evaluation_results.json)
- [run_live_grid_eval.py](file:///c:/Users/VICTUS/OneDrive/Desktop/4th%20Year%20Project/DaeMon/evaluation/run_live_grid_eval.py) -> [live_grid_results.json](file:///c:/Users/VICTUS/OneDrive/Desktop/4th%20Year%20Project/DaeMon/evaluation/live_grid_results.json)

---

## 1. How DaeMon Should Be Evaluated (Evaluation Framework)

1. **Automated Correctness & Regression Verification:** Run the Python unit/route/E2E suite (`python -m pytest tests/ -v`) and frontend compilation checks (`npx tsc --noEmit`, `npm run build`).
2. **Data Quality & Cross-Chunk Determinism:** Compare clean retained counts across $K = 1, 2, 4$ parallel workers to verify `StateAggregator` eliminates cross-chunk boundary duplicates identically to single-node runs.
3. **Security & Sanitization Integrity:** Verify Zip-Slip (`../../`) archive path rejection, XSS `<script>`/`<style>` removal, secret/PII redaction recall, and dual-key stale `"text"` safety.
4. **Parallel Throughput & Amdahl Scaling:** Measure sequential split (`split_s`), parallel worker cleaning (`worker_s`), and sequential master stitching (`agg_s`) across $K \in \{1, 2, 4\}$ warm workers for both CSV and unstructured JSONL workloads.
5. **Live Infrastructure & Sub-15s Churn Fault Tolerance:** Exercise real HTTP ingestion (`FastAPI`), `MinIO` S3 transfers, `RabbitMQ` AMQP dispatch, `MongoDB` state updates, `Redis` 15s TTL heartbeat leases, and kill a live worker mid-job to measure automatic failover recovery.

---

## 2. Software Quality & Build Verification

| Check | Command | Exit Code | Observed Timing | Result |
|---|---|---:|---:|---|
| Full Python Test Suite | `python -m pytest tests/ -v` | `0` | `5.19 s` (`3.00 s` pytest core) | **20 passed, 0 failed, 0 skipped** |
| Dashboard TypeScript Check | `cd dashboard; npx tsc --noEmit` | `0` | `4.34 s` | **0 errors** |
| Next.js 16 Production Build | `cd dashboard; npm run build` | `0` | `14.89 s` | **All 7 routes compiled** |

---

## 3. Security & Adversarial Sanitization Probes

| Probe | Attack / Fault Vector Tested | Measured Result |
|---|---|---|
| Zip-Slip Path Traversal (`T-02-01`) | `.zip` archive with `../../outside.txt` passed to `TextSplitter.partition_text` | **PASSED** (`ValueError: Unsafe ZIP path detected` before streaming) |
| XSS / HTML Script Removal (`T-02-02`) | Raw `<script>alert(1)</script><style>body{}</style>` in web document | **PASSED** (`0` script/style tags left; React text-node preview only) |
| Secret & PII Redaction Recall | Embedded `sk-...`, `ghp_...`, `AKIA...`, JWT (`eyJ...`), IPv4, email | **PASSED** (`100%` replaced with `[REDACTED_*]` placeholders) |
| Dual-Key Leakage Safety | JSONL with `text_field="content"` and stale uncleaned `"text"` key | **PASSED** (stale `"text"` updated; zero secret/XSS leakage) |
| Output Leak Scan (`3,000` Docs & `55,000` Rows) | Regex audit over full stitched master `.jsonl` & `.csv` deliverables | **0 leaked `<script>`, 0 secrets/JWTs, 0 emails** across all runs |

---

## 4. Parallel Scaling Benchmarks (`1` vs. `2` vs. `4` Warm Workers)

### A. Phase 1 — Structured CSV Cleaning (`55,000` Total Rows = `50,000` Unique + `5,000` Duplicates, `4.89 MB`)

| Workers (`K`) | Chunks | Split (`s`) | Workers (`s`) | Stitch (`s`) | Total (`s`) | Speedup | Throughput (`rows/s`) | Clean Rows Retained | Duplicates Removed | PII Masked | Nulls Cleaned |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 4 | 0.1856 | 1.6656 | 0.1036 | **1.9548** | **1.00x** | 28,136.4 | 50,000 | 5,000 | 92,709 | 23,424 |
| 2 | 4 | 0.1918 | 0.5865 | 0.0772 | **0.8554** | **2.29x** | 64,298.6 | 50,000 | 5,000 | 92,709 | 23,424 |
| 4 | 8 | 0.2544 | 0.3548 | 0.0696 | **0.6787** | **2.88x** | 81,031.5 | 50,000 | 5,000 | 93,854 | 23,707 |

### B. Phase 2 — Unstructured Text / JSONL Cleaning (`3,000` Dirty Web Documents, `2.14 MB`)

| Workers (`K`) | Chunks | Split (`s`) | Workers (`s`) | Stitch (`s`) | Total (`s`) | Speedup | Throughput (`docs/s`) | Retained Docs | Quality Drops (`short/sym/rep`) | Duplicates (`cross-chunk`) | Secrets/PII Masked |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 4 | 0.2905 | 2.4911 | 0.0538 | **2.8354** | **1.00x** | 1,058.0 | 1,890 (63.0%) | 898 (`399/303/196`) | 212 (`163`) | 5,505 |
| 2 | 4 | 0.2822 | 0.9065 | 0.0366 | **1.2253** | **2.31x** | 2,448.3 | 1,890 (63.0%) | 898 (`399/303/196`) | 212 (`163`) | 5,505 |
| 4 | 8 | 0.3824 | 0.6177 | 0.0355 | **1.0356** | **2.74x** | 2,896.9 | 1,890 (63.0%) | 898 (`399/303/196`) | 212 (`187`) | 5,572 |

---

## 5. Live Distributed Stack Evaluation (Docker `RabbitMQ` + `MinIO` + `Redis` + `MongoDB` + `FastAPI` + Workers)

Executed [run_live_grid_eval.py](file:///c:/Users/VICTUS/OneDrive/Desktop/4th%20Year%20Project/DaeMon/evaluation/run_live_grid_eval.py) on isolated pool `eval_pool_test` with `2` live workers (`live_workers_registered = 2`).

| Live Workload Test | Input Size | Chunks Completed | Wall-Clock Time | Worker Throughput | Deliverable & Audit Verification |
|---|---|---:|---:|---:|---|
| **Live Text / JSONL E2E (`job-1775`)** | 500 docs (`341,098` chars) | **6 / 6** | **2.025 s** | **1,219 docs/s** | `315` retained (`63.0%`), `150` quality drops, `35` dups, `920` PII/secrets masked, `57,587` est. tokens; `/preview` returned `10` samples; downloaded `31,307`-byte ZIP with `cleaned_corpus_job-1775.jsonl` + `cleaning_audit_summary.json` |
| **Live CSV E2E (`job-9112`)** | 5,500 rows (7 cols) | **5 / 5** | **1.110 s** | **31,609 rows/s** | Exact `5,000` clean rows (`90.91%`), `500` dups, `2,297` null cells sanitized, `9,368` PII masked, snake-case headers in downloaded `cleaned_master_job-9112.csv` |
| **Live Worker Crash Churn (`job-2615`)** | 1,500 docs (10 chunks) — Worker 1 killed `0.2 s` after dispatch | **10 / 10** (`0` failed) | **3.783 s** | — | **RabbitMQ** redelivered orphaned chunks to Worker 2; **Redis 15s TTL lease** evicted dead Worker 1 (`is_live = false`, `redis_15s_lease_evicted_dead_worker = true`) |

---

## 6. Observed Limitations

1. **Multi-Machine WAN Benchmark:** Live runs above executed on a single host (`127.0.0.1`); teammate Tailscale/ZeroTier multi-PC benchmarks remain to be captured across separate networks.
2. **CPU vs. CUDA Workers:** Live evaluation workers ran with `FORCE_CPU=1` for text/CSV pipelines (`daemon-worker` GPU kernels target `image` and `matrix`).
3. **`orchestrator/venv` Packages:** System `Python 3.13.1` includes `numpy` and `pytest`, whereas `orchestrator/venv` omits both unless installed.
4. **Deduplication Mode:** Deduplication uses exact normalized hashing (SHA-256 / MD5), not fuzzy MinHash/SimHash.

---

## 7. Re-Running Evaluation Anytime

```powershell
python evaluation\run_evaluation.py
python evaluation\run_live_grid_eval.py
```
