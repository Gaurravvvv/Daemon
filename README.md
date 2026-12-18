# DaeMon Compute Grid

<div align="center">

![DaeMon](https://img.shields.io/badge/DaeMon-Distributed%20Compute%20Grid-0052CC?style=for-the-badge&logo=docker&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![Next.js 16](https://img.shields.io/badge/Next.js%2016-000000?style=for-the-badge&logo=next.js&logoColor=white)
![PyTorch CUDA](https://img.shields.io/badge/PyTorch%20CUDA%2012.4-EE4C2C?style=for-the-badge&logo=pytorch&logoColor=white)
![RabbitMQ](https://img.shields.io/badge/RabbitMQ-FF6600?style=for-the-badge&logo=rabbitmq&logoColor=white)
![MinIO](https://img.shields.io/badge/MinIO%20S3-C72C48?style=for-the-badge&logo=minio&logoColor=white)

**Share CPU and GPU power across multiple laptops or PCs to clean datasets and train AI models together.**

</div>

---

## Contents

1. [What DaeMon Does](#what-daemon-does)
2. [How It Works (Simple Overview)](#how-it-works-simple-overview)
3. [Architecture Diagram](#architecture-diagram)
4. [Supported Job Types](#supported-job-types)
5. [Quick Start on Master PC (Windows)](#quick-start-on-master-pc-windows)
6. [Connecting Worker PCs (Same PC or Across Network)](#connecting-worker-pcs-same-pc-or-across-network)
7. [How Model Training Works](#how-model-training-works)
8. [Manual Setup (Step by Step)](#manual-setup-step-by-step)
9. [Test Data & Automated Tests](#test-data--automated-tests)
10. [API Endpoints](#api-endpoints)
11. [Project Folder Structure](#project-folder-structure)
12. [Academic Project Info](#academic-project-info)

---

## What DaeMon Does

Big data cleaning and AI model training take a long time on a single laptop. Cloud GPUs cost money per hour. At the same time, friends, teammates, or lab PCs often have idle CPUs and GPUs sitting unused.

**DaeMon** lets one **Master PC** split a big job into small pieces, send those pieces to connected **Worker PCs** (over your local Wi-Fi/LAN or Tailscale), and combine the finished pieces back into one final file.

Main benefits:
- **Simple to join:** A teammate only runs one Docker command on their PC. No complex manual setup is needed on their machine.
- **Live updates:** You can watch progress bars, logs, GPU/CPU usage, and training loss charts update in real time on the web dashboard.
- **Fault tolerant:** Workers send a heartbeat every 5 seconds. If a teammate closes their laptop or disconnects, the Master notices within 15 seconds and automatically gives that piece to another active worker.

---

## How It Works (Simple Overview)

DaeMon has 4 main parts:

1. **Web Dashboard (`dashboard/`, port `5555`):**
   A Warm Amber Studio Next.js web UI starting with a showcase home page at `/` and a top-right Profile switcher (`admin` / `admin` to open the **Orchestrator** console, or direct **Worker** access with no password needed). On smaller phone screens, a friendly notice asks you to open the compute console on a laptop or desktop computer. Inside the Orchestrator, a Compact Deploy modal gives you drag-and-drop dataset uploads (with Advanced Settings tucked away by default), and a 3-Tab Job Inspector (`Overview & Metrics`, `Live Logs`, and `Output & Preview`) lets you track progress, inspect charts/previews, and download final results.
2. **Master Orchestrator (`orchestrator/`, port `8000`):**
   A FastAPI server that splits your uploaded file into chunks, tracks progress in MongoDB and Redis, merges results (or averages PyTorch weights across rounds), and serves downloads.
3. **Storage and Queue (`docker-compose.yml`):**
   - **MinIO (`9090` / `9091`):** Stores large uploaded files, data chunks, and output files.
   - **RabbitMQ (`5672` / `15672`):** Sends small task messages to available workers (`prefetch_count=1`).
   - **MongoDB (`27017`):** Saves job details, rules, logs, and round metrics.
   - **Redis (`6379`):** Tracks live worker heartbeats with a 15-second expiry timer.
4. **Worker Containers (`worker/`):**
   Docker containers that pull chunks from MinIO, process them on GPU or CPU, and upload finished chunks back to MinIO.

---

## Architecture Diagram

```mermaid
flowchart TD
    Admin([Admin / Master PC])
    Worker([Teammate / Worker PC])

    UI["Web Dashboard (Next.js, Port 5555)"]
    API["FastAPI Orchestrator (Port 8000)"]
    Splitter["Splitter (Splits file into chunks)"]
    Aggregator["Aggregator (Merges outputs / FedAvg)"]
    Mongo[("MongoDB (Port 27017)")]
    Redis[("Redis Heartbeats (Port 6379)")]
    Rabbit[("RabbitMQ Queue (Port 5672)")]
    MinIO[("MinIO Storage (Port 9090)")]

    W1["Worker Container (GPU / CUDA)"]
    W2["Worker Container (CPU)"]

    Admin -->|1. Upload file and settings| UI
    UI -->|2. Send job request| API
    API -->|3. Save job info| Mongo
    API -->|4. Store raw upload| MinIO
    API -->|5. Split into chunks| Splitter
    Splitter -->|6. Queue chunk tasks| Rabbit

    Worker -->|Run docker command| W1
    W1 -->|Heartbeat every 5s| API
    API -->|Refresh 15s TTL| Redis

    Rabbit -->|7. Push task| W1
    Rabbit -->|7. Push task| W2

    W1 <-->|8. Download chunk and upload result| MinIO
    W2 <-->|8. Download chunk and upload result| MinIO

    W1 -->|9. Report progress and metrics| API
    W2 -->|9. Report progress and metrics| API
    API -->|10. Live logs and progress| UI

    Aggregator -->|11. Merge chunks / average weights| MinIO
    UI -->|12. Download final ZIP or JSON| Admin
```

---

## Supported Job Types

| Job Type | What It Does | Runs On | Final Output |
| :--- | :--- | :--- | :--- |
| **Structured CSV Cleaning** | Cleans messy `.csv` files: fixes column headers, removes duplicate rows, clears null placeholders, masks emails/phones/cards, and normalizes dates. | GPU (CuPy) or CPU (NumPy) | `cleaned_master_{job_id}.csv` + audit report ZIP |
| **Unstructured Text / JSONL Cleaning** | Cleans `.jsonl`, `.ndjson`, `.txt`, `.md`, `.html`, or `.zip` text files for LLM/RAG prep: strips HTML, removes cookie/nav boilerplate, fixes Unicode, removes short/noisy junk, masks PII/secrets, and removes duplicate documents across chunks. | CPU (Python stdlib) | `cleaned_corpus_{job_id}.jsonl` + audit report ZIP |
| **Model Training (Distributed GPU)** | Trains PyTorch neural networks across worker GPUs over multiple rounds using Federated Averaging (FedAvg). Supports Built-in Presets (no code) or your own `model.py`. | NVIDIA GPU (`torch.cuda`) with CPU fallback in Hybrid mode | `model.pt` + `preprocessor.json` (Preset) or `trained_weights.pt` (Custom) + `training_report.json` |
| **Image Processing** | Applies Sobel edge detection and contrast enhancement to images inside `.zip`. | GPU (CuPy) or CPU (NumPy) | Processed images ZIP |

---

## Quick Start on Master PC (Windows)

Run one command from the project root folder:

```cmd
start.bat
```

(`start.bat` launches `start_grid.bat`.)

What `start_grid.bat` automatically does for you:
1. Checks for a Python virtual environment (`venv\` or `orchestrator\venv\`). If none exists, it creates `orchestrator\venv\` and activates it.
2. Checks **every package** listed in `orchestrator\requirements.txt` (including `torch`, `numpy`, `fastapi`, `Pillow`, etc.) inside that `venv`.
3. If any package is missing, it installs them into the active `venv` and re-verifies all packages before continuing.
4. Checks that Docker Desktop is running and starts RabbitMQ, Redis, MongoDB, and MinIO via `docker-compose up -d`.
5. Starts the **FastAPI Orchestrator** on port `8000` inside the verified `venv`.
6. Installs dashboard npm packages (if missing) and starts the **Next.js Dashboard** on port `5555`, then opens `http://localhost:5555` in your browser.

---

## Connecting Worker PCs (Same PC or Across Network)

DaeMon uses two worker Docker images so regular cleaning jobs stay small and fast while PyTorch stays isolated for AI training:

| Task Type | Docker Image | Dockerfile | Build Command |
| :--- | :--- | :--- | :--- |
| CSV, Text, Image | `daemon-worker` | `worker/Dockerfile` | `docker build -t daemon-worker ./worker` |
| Distributed GPU Model Training | `daemon-worker-train` | `worker/Dockerfile.train` | `docker build -f worker/Dockerfile.train -t daemon-worker-train ./worker` |

Note: You can also copy the exact `docker build` and `docker run` commands directly from `/worker` or `/worker/job/[id]` in the Dashboard.

### Option 1: Worker on the Same PC as Master

```powershell
# For CSV / Text / Image (with GPU):
docker run --rm -it --gpus all --add-host=host.docker.internal:host-gateway -e POOL_ID="public_pool" daemon-worker

# For CSV / Text / Image (CPU only):
docker run --rm -it --add-host=host.docker.internal:host-gateway -e POOL_ID="public_pool" -e FORCE_CPU=1 daemon-worker

# For Distributed Model Training (PyTorch GPU):
docker run --rm -it --gpus all --add-host=host.docker.internal:host-gateway -e POOL_ID="public_pool" daemon-worker-train
```

### Option 2: Worker on a Friend's PC (LAN or Tailscale)

On a teammate's PC:
1. They only need to clone the repo and build the worker image (`daemon-worker` or `daemon-worker-train`). They should **not** run `start_grid.bat` or `docker-compose up`.
2. On the **Master PC**, allow inbound TCP ports `8000` (API), `5672` (RabbitMQ), and `9090` (MinIO) in Windows Firewall.
3. Connect both PCs on the same Wi-Fi/LAN or Tailscale network, replace `<MASTER_IP>` with the Master PC's IP, and run:

```powershell
# Training worker with NVIDIA GPU:
docker run --rm -it --gpus all -e ORCHESTRATOR_URL="http://<MASTER_IP>:8000" -e RABBITMQ_URL="amqp://guest:guest@<MASTER_IP>:5672/" -e MINIO_URL="http://<MASTER_IP>:9090" -e POOL_ID="public_pool" daemon-worker-train

# General cleaning/compute worker (CPU-only laptop):
docker run --rm -it -e ORCHESTRATOR_URL="http://<MASTER_IP>:8000" -e RABBITMQ_URL="amqp://guest:guest@<MASTER_IP>:5672/" -e MINIO_URL="http://<MASTER_IP>:9090" -e POOL_ID="public_pool" -e FORCE_CPU=1 daemon-worker
```

If you submit a job to `Private_cluster_01`, set `-e POOL_ID="private_cluster_01"`.

### Option 3: Native Python Worker (Windows Host Only)

If you want to run a non-Docker local worker directly on Windows:

```cmd
start_worker.bat
```

---

## How Model Training Works

DaeMon trains PyTorch models across multiple workers using **Federated Averaging (FedAvg)**:
1. The Master splits your dataset into balanced shards and holds out 15% of Preset datasets on the Master for validation.
2. In **Round 1**, each connected GPU worker downloads a shard, trains locally for `local_epochs`, and sends updated weights (`weights_chunk_*.pt`) + loss/accuracy metrics back.
3. The Master safely averages the model weights on CPU (`FedAvgCoordinator`), computes validation metrics for Preset models, and sends the updated global weights out for **Round 2**, continuing up to your configured number of rounds.
4. If a GPU runs out of memory (for example on a 4 GB laptop GPU), the worker automatically cuts batch size in half down to 4 before falling back to CPU (when allowed).
5. You can monitor live round loss/accuracy charts on `/orchestrator/job/[id]` and download `Download JSON` or `Download ZIP`.

### Mode 1: Built-in Presets (No Code Needed)
Choose **Built-in Presets** in the New Job form and pick one of:
- **Tabular Classifier (MLP)** — `.csv` files with a category target column
- **Tabular Regressor (MLP)** — `.csv` files with a numeric target column
- **Text Classifier (CNN)** — `.jsonl`, `.ndjson`, or `.txt` files with text and label fields
- **Image Classifier (CNN)** — `.zip` containing class folders of images

Download ZIP gives: `model.pt`, `preprocessor.json`, and `training_report.json`.

### Mode 2: Custom `model.py` Upload
Choose **Custom model.py** in the New Job form:
1. Click **Download Starter model.py** to get a ready-to-edit PyTorch template implementing `build_model` and `train_shard`.
2. Custom scripts are checked by an AST safety sandbox (no dangerous imports like `os`, `sys`, `subprocess`, or `eval`) and must be submitted to **Private_cluster_01** or with an **Access Password** (anonymous `public_pool` custom code uploads are blocked).
3. Download ZIP gives: `trained_weights.pt` and `training_report.json`.

---

## Manual Setup (Step by Step)

If you prefer launching each service yourself instead of `start_grid.bat`:

### 1. Prerequisites
- Docker Desktop running
- Python 3.10+
- Node.js 18+ and npm
- (Optional for GPU workers) NVIDIA GPU drivers + CUDA support in Docker

### 2. Start Infrastructure
```bash
docker-compose up -d
```

| Service | Port | Web UI / Default Login |
| :--- | :--- | :--- |
| **RabbitMQ** | `5672`, `15672` | `http://localhost:15672` (`guest` / `guest`) |
| **MinIO** | `9090` (API), `9091` (UI) | `http://localhost:9091` (`Gaurav` / `password123`) |
| **MongoDB** | `27017` | `mongodb://localhost:27017` |
| **Redis** | `6379` | In-memory cache |

### 3. Start FastAPI Orchestrator
```powershell
cd orchestrator
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m uvicorn main:app --reload --host 0.0.0.0 --port 8000
```
API docs: `http://localhost:8000/docs`

### 4. Start Next.js Dashboard
```powershell
cd dashboard
npm install
npm run dev -- -p 5555
```
Dashboard: `http://localhost:5555`

---

## Test Data & Automated Tests

Generate sample test datasets from the repository root:

```powershell
# Dirty CSV benchmark (~50 MB with duplicates, PII, and missing-value placeholders)
python generate_dirty_csv.py

# Dirty unstructured text / JSONL corpus
python generate_dirty_text.py --docs 1000 --output datasets/sample_dirty_text.jsonl --format jsonl
python generate_dirty_text.py --docs 200 --output datasets/sample_dirty_text.txt --format txt

# Sample image archive payload for Image Processing
python generate_test_images.py
```

Run the automated test suite and frontend build check:

```powershell
# Backend, AST sandbox, worker strategies, FedAvg, production, and workload tests (111 tests)
python -m pytest tests/ -q
# Or run with verbose test names:
python -m pytest tests/ -v

# Dashboard TypeScript, ESLint, and Next.js production build checks
cd dashboard; npx tsc --noEmit; npx eslint src --max-warnings=0; npm run build
```

---

## API Endpoints

All endpoints are served under `http://localhost:8000/api/v1`:

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/v1/jobs` | List all jobs |
| `POST` | `/api/v1/jobs/upload_and_submit` | Upload dataset (and optional `model.py`), partition chunks, and queue tasks |
| `POST` | `/api/v1/jobs/submit` | Submit a job referencing an existing storage key |
| `POST` | `/api/v1/jobs/{job_id}/verify_password` | Verify access password for protected jobs |
| `GET` | `/api/v1/jobs/{job_id}` | Get job status, progress, round history, audit summary, and worker metrics |
| `GET` | `/api/v1/jobs/{job_id}/preview` | Get Dirty vs Clean text preview diffs and drop-reason counts |
| `GET` | `/api/v1/jobs/{job_id}/events` | Stream job and worker logs (`?after=<iso_timestamp>`) |
| `POST` | `/api/v1/jobs/{job_id}/events` | Append an execution event log |
| `POST` | `/api/v1/jobs/{job_id}/task_complete` | Report chunk completion/metrics and trigger FedAvg or final stitching |
| `PUT` | `/api/v1/jobs/{job_id}/halt` | Stop an active job |
| `DELETE` | `/api/v1/jobs/{job_id}` | Delete a job and its logs |
| `GET` | `/api/v1/jobs/{job_id}/results` | List generated output files in MinIO |
| `GET` | `/api/v1/jobs/{job_id}/download` | Download final ZIP (`{job_id}_master_results.zip`) |
| `GET` | `/api/v1/jobs/{job_id}/report.json` | Download full JSON execution report (`workers`, `round_history`, `gpus_used`, timing) |
| `GET` | `/api/v1/training/starter_model.py` | Download the starter `model.py` template for custom PyTorch training |
| `POST` | `/api/v1/workers/register` | Register a worker node and hardware/runtime capabilities |
| `POST` | `/api/v1/workers/{worker_id}/heartbeat` | Refresh a worker's 15-second Redis lease |
| `GET` | `/api/v1/workers` | List currently active workers |
| `GET` | `/api/v1/network-info` | Return detected Master LAN/Tailscale IP for remote worker setup |

---

## Project Folder Structure

```text
DaeMon/
├── docker-compose.yml              # RabbitMQ, Redis, MongoDB, and MinIO services
├── start.bat                       # Shortcut launcher calling start_grid.bat
├── start_grid.bat                  # Master launcher: auto venv, full req verify, Docker, API, UI
├── start_worker.bat                # Native Windows worker launcher
├── README.md                       # Main project guide
│
├── orchestrator/                   # FastAPI Master Control Plane
│   ├── main.py                     # App startup and CORS setup
│   ├── requirements.txt            # Master Python dependencies (including torch & Pillow)
│   ├── api/routes.py               # REST routes for jobs, FedAvg, previews, reports, workers
│   ├── core/
│   │   ├── ast_sandbox.py          # Custom model.py AST safety check and scoped open()
│   │   ├── nn_presets.py           # 4 GB VRAM-safe PyTorch preset architectures
│   │   ├── training_splitter.py    # Training dataset splitter + preprocessor.json + starter model.py
│   │   ├── fedavg.py               # Sample-weighted Federated Averaging + CPU validation
│   │   ├── csv_splitter.py         # CSV chunk splitter
│   │   ├── text_splitter.py        # Text / JSONL / ZIP chunk splitter
│   │   ├── splitter.py             # General payload splitter
│   │   └── aggregator.py           # Final output merger and ZIP builder
│   ├── models/schemas.py           # Pydantic API models
│   └── services/                   # MongoDB, RabbitMQ, Redis, and MinIO wrappers
│
├── worker/                         # Distributed Worker Daemon
│   ├── Dockerfile                  # CUDA 12.4 + CuPy worker image (daemon-worker)
│   ├── Dockerfile.train            # PyTorch 2.5.1 + CUDA 12.4 training image (daemon-worker-train)
│   ├── requirements.txt            # Base worker dependencies
│   ├── requirements-train.txt      # Training worker extra dependencies
│   ├── main.py                     # Hardware probe (torch.cuda / CuPy), capability registration, heartbeat
│   ├── consumer.py                 # RabbitMQ consumer, GPU/CPU routing, telemetry reporting
│   ├── storage.py                  # MinIO download/upload helpers
│   └── strategies/
│       ├── ast_sandbox.py          # Byte-identical sandbox validator & scoped open()
│       ├── nn_presets.py           # Byte-identical PyTorch preset models
│       ├── model_training.py       # Preset + custom model.py training loop with OOM batch halving
│       ├── csv_cleaning.py         # CSV cleaning strategy
│       ├── text_cleaning.py        # 6-stage unstructured text cleaning strategy
│       └── image_processing.py     # Image edge detection & contrast strategy
│
├── dashboard/                      # Next.js 16 + Tailwind CSS Web UI (Warm Amber Studio)
│   └── src/app/
│       ├── page.tsx                # Showcase landing page and 3-step overview
│       ├── role-select/page.tsx    # Choose Orchestrator or Worker view
│       └── (dashboard)/
│           ├── orchestrator/       # Compact Deploy modal, cluster metrics, and 3-tab job inspector (job/[id])
│           └── worker/             # Worker pool browser, Docker/script commands, and telemetry stream (job/[id])
│
├── tests/                          # Automated pytest suites (111 tests)
│   ├── test_ast_sandbox.py
│   ├── test_training_splitter.py
│   ├── test_training_presets_worker.py
│   ├── test_custom_model_worker.py
│   ├── test_fedavg_aggregator.py
│   ├── test_orchestrator_training_routes.py
│   ├── test_model_training_e2e.py
│   ├── test_csv_cleaning_e2e.py
│   ├── test_text_splitter.py
│   ├── test_text_cleaning_worker.py
│   ├── test_text_cleaning_e2e.py
│   ├── test_orchestrator_text_routes.py
│   ├── test_phase5_workload_cleanup.py
│   └── test_prod_*.py              # Production auth, config, streaming, presigned, queue, and health tests
│
└── generate_*.py                   # Sample dataset and payload generators
```

---

## Academic Project Info

- **Project:** DaeMon — Distributed Compute Grid for Dataset Cleaning and Multi-GPU Model Training
- **Department:** Artificial Intelligence and Data Science, MET Bhujbal Knowledge City, Institute of Engineering, Nashik, India
- **Documents:** `DaeMon_Project_Abstract.docx` / `.pdf` and `survey paper/`
