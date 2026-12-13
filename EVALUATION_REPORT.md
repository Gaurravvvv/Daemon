# DaeMon Evaluation Report

**Date:** 2026-12-13  
**Result Storage:** [evaluation_results.json](file:///c:/Users/VICTUS/OneDrive/Desktop/4th%20Year%20Project/DaeMon/evaluation/evaluation_results.json) and [live_grid_results.json](file:///c:/Users/VICTUS/OneDrive/Desktop/4th%20Year%20Project/DaeMon/evaluation/live_grid_results.json)

---

## 1. Software & Build Checks

All code, build, and Docker checks passed after Phase 4 production changes.

| Check | What It Verifies | Time | Result |
|---|---|---:|---|
| Python Test Suite | Unit, security, route, worker, FedAvg, and E2E tests | 12.33 s | **100 passed, 0 failed** |
| Dashboard TypeScript | Type checking across all Next.js files | 3.60 s | **0 errors** |
| Dashboard Build | Production Next.js build (`output: standalone`) | 15.83 s | **Passed (7/7 routes)** |
| Production Compose & Dockerfiles | `docker-compose.prod.yml` and all 4 Dockerfiles | - | **Passed (0 warnings)** |

---

## 2. Security & Safety Checks

| Check | What We Tested | Result |
|---|---|---|
| Bad ZIP Path (`Zip-Slip`) | Uploaded a ZIP trying to write outside the folder (`../../`) | **Blocked** |
| Harmful HTML / Scripts | Uploaded documents containing `<script>` and `<style>` tags | **Removed (0 left)** |
| Private Data & Secret Keys | Uploaded emails, phone numbers, API keys, and JWT tokens | **100% Masked (0 leaked)** |
| Locked Training Downloads | Tried downloading password-protected `custom model.py` weights without password | **Blocked (`401`), unlocked with token** |

---

## 3. Live End-to-End Evaluation (All 3 Workloads)

These tests ran live through FastAPI, RabbitMQ, MinIO (presigned URLs), Redis, MongoDB, and live worker processes (`eval_pool_test`, `2` worker nodes).

| Workload Tested | Input Dataset | Total Time | Nodes Used | Final Outcome |
|---|---|---:|---:|---|
| **1. Structured Data (CSV)** | 5,500 rows (`5` chunks) | 3.79 s | 2 | **5,000 clean rows kept**, 500 duplicates removed, 2,410 nulls fixed, 9,265 PII masked |
| **2. Non-Structured Data (Text/JSONL)** | 500 docs (`6` chunks) | 6.61 s | 2 | **315 clean docs kept**, 151 low-quality dropped, 34 duplicates removed, 916 secrets/PII masked |
| **3. Custom `model.py` Training** | 3,000 CSV rows (`3` rounds, `12` shards) | 10.05 s | 2 | **89.33% accuracy** (`trained_weights.pt` + reports downloaded with token) |
| **4. Worker Crash Recovery** | 1,500 docs (`10` chunks, 1 worker killed mid-job) | 12.72 s | 2 -> 1 | **10 / 10 chunks finished**, `0` failed, dead worker evicted after 15s TTL |

---

## 4. Custom `model.py` Round-by-Round Learning

Tested [datasets/custom_model.py](file:///c:/Users/VICTUS/OneDrive/Desktop/4th%20Year%20Project/DaeMon/datasets/custom_model.py) on [datasets/sample_training_data.csv](file:///c:/Users/VICTUS/OneDrive/Desktop/4th%20Year%20Project/DaeMon/datasets/sample_training_data.csv) across 3 FedAvg rounds (`2,549` training samples split across `4` shards per round). Loss went down cleanly and accuracy improved every round:

| Round | Loss (Lower is Better) | Accuracy (Higher is Better) | Shards Done |
|---|---:|---:|---:|
| Round 1 | 0.3158 | 87.29% | 4 / 4 |
| Round 2 | 0.2783 | 88.51% | 4 / 4 |
| Round 3 | 0.2609 | 89.33% | 4 / 4 |

---

## 5. Speed Improvement With More Workers (1 vs 2 vs 4 Workers)

### A. Structured CSV Cleaning (55,000 Input Rows, 50,000 Clean Output Rows)

| Workers | Chunks | Total Time | Speedup | Speed (Rows / sec) |
|---:|---:|---:|---:|---:|
| 1 worker | 4 | 1.73 s | 1.00x | 31,868 |
| 2 workers | 4 | 0.82 s | 2.11x | 67,214 |
| 4 workers | 8 | 0.64 s | 2.68x | 85,500 |

### B. Non-Structured Text / JSONL Cleaning (3,000 Input Docs, 1,890 Clean Output Docs)

| Workers | Chunks | Total Time | Speedup | Speed (Docs / sec) |
|---:|---:|---:|---:|---:|
| 1 worker | 4 | 2.26 s | 1.00x | 1,326 |
| 2 workers | 4 | 1.20 s | 1.88x | 2,497 |
| 4 workers | 8 | 0.93 s | 2.43x | 3,218 |

---

## 6. How to Re-Run These Tests

```powershell
# Run all automated tests
python -m pytest tests/ -v

# Run 1 vs 2 vs 4 worker speed and security benchmarks
python evaluation\run_evaluation.py

# Run live end-to-end evaluation (CSV, Text, Custom model.py, Crash failover)
python evaluation\run_live_grid_eval.py
```
