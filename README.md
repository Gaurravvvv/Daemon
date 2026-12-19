# DaeMon Compute Grid

<div align="center">

![DaeMon](https://img.shields.io/badge/DaeMon-Distributed%20Compute%20Grid-F59E0B?style=for-the-badge&logo=docker&logoColor=black)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![Next.js 16](https://img.shields.io/badge/Next.js%2016-000000?style=for-the-badge&logo=next.js&logoColor=white)
![PyTorch CUDA](https://img.shields.io/badge/PyTorch%20CUDA%2012.4-EE4C2C?style=for-the-badge&logo=pytorch&logoColor=white)
![RabbitMQ](https://img.shields.io/badge/RabbitMQ-FF6600?style=for-the-badge&logo=rabbitmq&logoColor=white)
![MinIO S3](https://img.shields.io/badge/MinIO%20S3-C72C48?style=for-the-badge&logo=minio&logoColor=white)

**Pool spare CPU and GPU power across multiple laptops or servers to clean large datasets and train AI models together.**

</div>

---

## Contents

1. [What DaeMon Does](#what-daemon-does)
2. [How the System Is Organized](#how-the-system-is-organized)
3. [Architecture Diagram](#architecture-diagram)
4. [Supported Workloads](#supported-workloads)
5. [Accounts, Security & Rate Limiting](#accounts-security--rate-limiting)
6. [Quick Start on Master PC (Windows)](#quick-start-on-master-pc-windows)
7. [Connecting Worker PCs (Same PC, LAN, Tailscale, or Cloud)](#connecting-worker-pcs-same-pc-lan-tailscale-or-cloud)
8. [How Distributed Model Training Works](#how-distributed-model-training-works)
9. [Manual Setup (Step by Step)](#manual-setup-step-by-step)
10. [Global \$0 Cloud Deployment](#global-0-cloud-deployment)
11. [Automated Tests](#automated-tests)
12. [API Endpoints](#api-endpoints)
13. [Project Folder Structure](#project-folder-structure)
14. [Academic Project Info](#academic-project-info)

---

## What DaeMon Does

Cleaning massive datasets and training deep neural networks on a single laptop is slow, and paid cloud GPUs are expensive. Meanwhile, teammates, lab computers, and friends often have idle CPUs and GPUs sitting unused.

**DaeMon** turns those machines into one shared compute grid:
- One **Master** splits a large uploaded dataset into smaller balanced chunks and stores them in S3-compatible object storage (**MinIO** locally, or **Backblaze B2 / Cloudflare R2** in the cloud).
- **Workers** (Docker containers running on volunteer or private PCs) pick up chunks over **RabbitMQ**, process them on CPU or GPU, and upload the results back using short-lived presigned URLs.
- A dedicated **Coordinator** merges cleaned chunks (with cross-chunk deduplication) or averages PyTorch model weights across rounds (**FedAvg**), producing a downloadable ZIP and JSON audit report.

Key highlights:
- **Simple to join:** A teammate builds or pulls one Docker container and runs a single command copied straight from the dashboard.
- **Live telemetry:** Progress bars, live worker logs, loss/accuracy round charts, Dirty-vs-Clean previews, and an interactive **Cluster Nodes Topology** visualizer update in real time.
- **Fault tolerant:** Workers renew a Redis heartbeat lease every 5 seconds. If a laptop disconnects mid-job, the Coordinator detects the expired 15-second lease and automatically re-queues the unfinished chunk to another healthy worker.

---

## How the System Is Organized

DaeMon uses a clean **5-plane microservice architecture**:

1. **Web Studio (`dashboard/`, Next.js 16 on port `5555`):**
   - Warm Amber & Obsidian UI (dark mode default + light toggle) with an animated landing page at `/`.
   - Unified Sign In (`/login`), Email OTP Sign Up (`/signup`), inline **Forgot Password**, Google OAuth (`/auth/callback`), and **Profile Studio** (`/profile`).
   - Any signed-in user can switch freely between **Orchestrator** (submit & track *their own* jobs, inspect the interactive Cluster Nodes topology at `/orchestrator/nodes`, download ZIP/JSON reports) and **Worker** (copy ready-to-run worker commands and monitor active pools at `/worker`).
2. **Orchestrator API (`orchestrator/api_main.py`, port `8000`):**
   - **Stateless & PyTorch-free** (~150-200 MB RAM footprint, fits inside Render Free's 512 MB limit).
   - Handles auth, tiered Redis rate limiting, dataset uploads & chunk splitting, presigned S3/MinIO URL generation, job queries, downloads, and worker heartbeats.
   - Instead of blocking HTTP requests when a job or training round finishes, it pushes a lightweight message to the durable `daemon.coordinator.tasks` queue.
3. **Orchestrator Coordinator (`orchestrator/coordinator_main.py`, port `8001` locally / `7860` on HF Spaces):**
   - Stateful background plane containing CPU **PyTorch** (`torch`).
   - Consumes `daemon.coordinator.tasks` to run **FedAvg** weight averaging + validation (`FedAvgCoordinator`) and master deduplication + ZIP building (`StateAggregator`), while running the Redis leader-locked `monitor_jobs()` recovery reaper.
4. **Data, Queue & Cache Infrastructure:**
   - **MongoDB (`27017`):** Stores `users`, `jobs`, `workers`, and TTL-indexed `job_events`.
   - **Redis (`6379`):** Stores 15s worker leases, signup/reset OTP hashes, Google OAuth one-time codes, leader locks, and API rate-limit counters.
   - **RabbitMQ (`5672` / `15672`):** Delivers compute tasks (`public_pool`, `private_cluster_01`, etc.) and `daemon.coordinator.tasks`.
   - **MinIO / S3 (`9090` / `9091`):** Stores raw uploads, split shards, round checkpoints, and final stitched ZIPs.
5. **Compute Workers (`worker/`):**
   - Lightweight CPU image (`daemon-worker`) for data cleaning and GPU/CUDA image (`daemon-worker-train`) for PyTorch training and CUDA image batches.

---

## Architecture Diagram

```mermaid
flowchart TD
    User(["User / Researcher / Worker Donor"])
    UI["Web Studio (Next.js 16, Port 5555)"]
    API["Orchestrator API (FastAPI, Zero PyTorch, Port 8000)"]
    Coord["Orchestrator Coordinator (FedAvg + Stitcher + Reaper, Port 8001)"]

    Mongo[("MongoDB (Users, Jobs, Workers, Logs)")]
    Redis[("Redis (Leases, OTP, Rate Limits, Locks)")]
    Rabbit[("RabbitMQ (Worker Pools + coordinator_tasks)")]
    S3[("MinIO / S3 Storage (Presigned GET/PUT)")]

    W1["daemon-worker (CPU: CSV & Text Cleaning)"]
    W2["daemon-worker-train (GPU CUDA: Model Training & Image)"]

    User -->|1. Auth, Upload & Monitor| UI
    UI -->|2. REST API + JWT| API
    API -->|3. Save Jobs & Users| Mongo
    API -->|4. Stream Raw Data & Shards| S3
    API -->|5. Queue Pool Tasks| Rabbit
    API -->|6. Rate Limits, OTP & Heartbeat TTL| Redis

    Rabbit -->|7a. Chunk Tasks| W1
    Rabbit -->|7b. Training / Image Tasks| W2

    W1 -->|8a. Presigned Shard GET/PUT| S3
    W2 -->|8b. Presigned Weights GET/PUT| S3

    W1 -->|9. Heartbeats, Logs & Task Complete| API
    W2 -->|9. Heartbeats, Logs & Task Complete| API

    API -->|10. Publish aggregate_round / stitch_job| Rabbit
    Rabbit -->|11. Consume coordinator_tasks| Coord
    Coord -->|12. PyTorch FedAvg + Master ZIP| S3
    Coord -->|13. Update Round Metrics & Status| Mongo
    UI -->|14. Download Final ZIP & JSON Report| User
```

---

## Supported Workloads

DaeMon enforces clean compute routing so CPU jobs stay fast on regular laptops and GPU jobs always get CUDA hardware:

| Job Type | Accepted Input | What It Does | Runs On | Final Output |
| :--- | :--- | :--- | :--- | :--- |
| **Structured CSV Cleaning** (`csv_cleaning`) | `.csv` | Fixes column headers, removes duplicate rows (within and across chunks), standardizes null values, masks PII (emails/phones/cards), and normalizes dates. | **CPU Only** (`daemon-worker`) | `cleaned_master_{job_id}.csv` + `cleaning_audit_summary.json` ZIP |
| **Unstructured Text Cleaning** (`text_cleaning`) | `.jsonl`, `.ndjson`, `.txt`, `.md`, `.html`, `.zip` | Cleans LLM/RAG corpora: strips HTML tags & boilerplate, fixes Unicode (NFC), filters low-quality noise, masks secrets/PII, and deduplicates documents by SHA-256 hash. | **CPU Only** (`daemon-worker`) | `cleaned_corpus_{job_id}.jsonl` + Dirty-vs-Clean UI preview + ZIP |
| **Distributed GPU Model Training** (`model_training`) | `.csv`, `.jsonl`/`.txt`, or image `.zip` | Multi-round PyTorch **FedAvg** across GPU workers. Supports 4 Built-in Presets (no code) or AST-sandboxed custom `model.py`, with automatic OOM batch-size halving. | **GPU Only** (`daemon-worker-train`) | `model.pt` + `preprocessor.json` (Preset) or `trained_weights.pt` (Custom) + `training_report.json` |
| **GPU Image Processing** (`image`) | `.zip` of images | Applies distributed Sobel edge detection and adaptive contrast enhancement with ZIP-slip validation and automatic CPU NumPy fallback if CUDA is unavailable inside the container. | **GPU Only** (`daemon-worker-train`) | `edges/` + `enhanced/` PNG archive + `MANIFEST.json` |

---

## Accounts, Security & Rate Limiting

- **Email + Password Registration with 6-Digit OTP:** Sign up at `/signup`. A 6-digit HMAC-hashed verification code (valid for 10 minutes, max 5 wrong tries, 60-second resend cooldown) is sent over SMTP TLS (`SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD`) — or printed in the API terminal when SMTP is unconfigured in local dev.
- **Google OAuth 2.0 (Passwordless):** Click **Continue with Google** on `/login` or `/signup` (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`). OAuth accounts can add a local password anytime from `/profile` or **Forgot password?**.
- **Forgot Password (Email OTP Reset):** Click **Forgot password?** on `/login` to receive a 6-digit reset OTP and choose a new password (`/api/v1/auth/forgot-password` -> `/api/v1/auth/reset-password`). Never reveals whether an email is registered (returns a generic `202` message and sends no email if absent).
- **Per-User Job Isolation & Role Switching:** Signed-in users can switch freely between **Orchestrator** and **Worker** via the header menu, left sidebar rail, or `/profile`. Orchestrator lists are scoped to `created_by` (`GET /api/v1/jobs?scope=mine`), and only the job owner (or operator API token) can halt or delete a job.
- **Tiered Redis Rate Limiting:**
  - **Strict limits** on auth endpoints (`/login`, `/signup`, `/verify-otp`, `/resend-otp`, `/forgot-password`, `/reset-password`, `/google/*`, `/password`), job password checks, uploads, and downloads.
  - **Generous polling limits** on `/jobs`, `/jobs/{id}`, `/events`, and `/workers`.
  - **Per-worker-ID limits** on `/workers/{id}/heartbeat`, `/task_claim`, and `/task_complete` so multiple GPUs behind one NAT/Wi-Fi IP never throttle each other.
  - **Never limited:** `/healthz` and `/readyz`.
- **Custom Code Sandbox & Archive Safety:** Custom `model.py` scripts pass AST inspection (`ast_sandbox.py`) blocking unsafe imports/builtins and must run in `private_cluster_01` or with a hashed job access password; ZIP uploads enforce ZIP-slip path checks and `MAX_UPLOAD_SIZE_BYTES` streaming limits.

---

## Quick Start on Master PC (Windows)

Before running locally, copy [.env.example](.env.example) to `.env` and fill in your `JWT_SECRET_KEY`, optional Google OAuth keys, and Gmail SMTP App Password (or leave SMTP blank in dev to read OTPs from the API terminal).

Then run one command from the repository root:

```cmd
start.bat
```

What `start_grid.bat` does automatically:
1. Finds or creates a Python virtual environment (`venv\` or `orchestrator\venv\`) and activates it.
2. Verifies **every package** in `orchestrator\requirements.txt` inside the `venv` (installing any missing packages before continuing).
3. Checks Docker Desktop and starts RabbitMQ, Redis, MongoDB, and MinIO (`docker-compose up -d`).
4. Frees ports `8000`, `8001`, and `5555` if already occupied.
5. Starts **`orchestrator-api`** (`api_main.py` on port `8000`) and **`orchestrator-coordinator`** (`coordinator_main.py` on port `8001`).
6. Installs dashboard npm packages if needed, starts the **Next.js Dashboard** on port `5555`, and opens `http://localhost:5555`.

---

## Connecting Worker PCs (Same PC, LAN, Tailscale, or Cloud)

DaeMon uses two specialized worker images:

| Worker Image | Purpose | Build Command |
| :--- | :--- | :--- |
| `daemon-worker` | CPU data cleaning (`csv_cleaning`, `text_cleaning`) | `docker build -t daemon-worker ./worker` |
| `daemon-worker-train` | GPU PyTorch training & CUDA images (`model_training`, `image`) | `docker build -f worker/Dockerfile.train -t daemon-worker-train ./worker` |

Inside the Dashboard (`/worker` or `/worker/job/[id]`), DaeMon automatically detects the Master network IP and generates the exact one-line `docker run` command for your selected job or pool.

### Same PC as Master
```powershell
# CPU cleaning worker:
docker run --rm -it --add-host=host.docker.internal:host-gateway -e POOL_ID="public_pool" daemon-worker

# GPU training / image worker:
docker run --rm -it --gpus all --add-host=host.docker.internal:host-gateway -e POOL_ID="public_pool" daemon-worker-train
```

### Remote Worker PC (LAN, Tailscale, or Global Cloud)
Replace `<MASTER_IP>` (or your public cloud URLs from [DEPLOYMENT_PLAN.md](DEPLOYMENT_PLAN.md)) and set `WORKER_AUTH_TOKEN` if enabled on the backend:

```powershell
# GPU Training Worker:
docker run --rm -it --gpus all -e ORCHESTRATOR_URL="http://<MASTER_IP>:8000" -e RABBITMQ_URL="amqp://guest:guest@<MASTER_IP>:5672/" -e MINIO_URL="http://<MASTER_IP>:9090" -e POOL_ID="public_pool" daemon-worker-train

# CPU Cleaning Worker:
docker run --rm -it -e ORCHESTRATOR_URL="http://<MASTER_IP>:8000" -e RABBITMQ_URL="amqp://guest:guest@<MASTER_IP>:5672/" -e MINIO_URL="http://<MASTER_IP>:9090" -e POOL_ID="public_pool" daemon-worker
```

For private jobs targeting `private_cluster_01`, set `-e POOL_ID="private_cluster_01"`.

*(Native non-Docker Windows workers can also be launched with `start_worker.bat`.)*

---

## How Distributed Model Training Works

1. **Split & Preprocess:** `TrainingSplitter` partitions your dataset into balanced shards, saves `preprocessor.json`, and holds out 15% validation data on the Master for Built-in Presets.
2. **Distributed Local Epochs:** Connected GPU workers download shards over presigned URLs, train locally for `local_epochs` (with automatic OOM batch halving down to batch size 4), and upload `weights_chunk_*.pt` + metrics JSON.
3. **Async Coordinator FedAvg:** When all shards of Round `R` finish, `orchestrator-api` sends `aggregate_round` to `orchestrator-coordinator` via RabbitMQ. The Coordinator averages weights on CPU (`FedAvgCoordinator`), evaluates holdout validation loss/accuracy, and either dispatches Round `R+1` or triggers final packaging (`StateAggregator`).

**Built-in Presets (No Code Needed):**
- `tabular_classifier` (`.csv` categorical target) -> outputs `model.pt`, `preprocessor.json`, `training_report.json`
- `tabular_regressor` (`.csv` numeric target) -> outputs `model.pt`, `preprocessor.json`, `training_report.json`
- `text_classifier` (`.jsonl`/`.ndjson`/`.txt`) -> outputs `model.pt`, `preprocessor.json`, `training_report.json`
- `image_cnn` (`.zip` with class folders) -> outputs `model.pt`, `preprocessor.json`, `training_report.json`

**Custom `model.py` Mode:** Download `model.py` from the deploy modal, customize `build_model` and `train_shard`, and upload -> outputs `trained_weights.pt` + `training_report.json`.

---

## Manual Setup (Step by Step)

### 1. Start Infrastructure
```bash
docker-compose up -d
```

| Service | Port | Web Console |
| :--- | :--- | :--- |
| **RabbitMQ** | `5672`, `15672` | `http://localhost:15672` |
| **MinIO** | `9090` (API), `9091` (Console) | `http://localhost:9091` |
| **MongoDB** | `27017` | `mongodb://localhost:27017` |
| **Redis** | `6379` | — |

### 2. Start Split Orchestrator Microservices
```powershell
cd orchestrator
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt

# Terminal 1 - Stateless API (port 8000, zero PyTorch)
$env:ORCHESTRATOR_ROLE="api"; $env:COORDINATOR_ASYNC_DISPATCH="true"
python -m uvicorn api_main:app --reload --host 0.0.0.0 --port 8000

# Terminal 2 - Stateful Coordinator (port 8001, FedAvg + Master Stitcher + Reaper)
$env:ORCHESTRATOR_ROLE="coordinator"; $env:COORDINATOR_PORT="8001"
python -m uvicorn coordinator_main:app --host 0.0.0.0 --port 8001
```

### 3. Start Next.js Dashboard
```powershell
cd dashboard
npm install
npm run dev -- -p 5555
```
Open `http://localhost:5555`.

---

## Global \$0 Cloud Deployment

Want to host the entire project globally on public HTTPS URLs with **\$0 cloud cost**? See **[DEPLOYMENT_PLAN.md](DEPLOYMENT_PLAN.md)** for the full setup covering:
- **Vercel (Free)** for `dashboard/`
- **Render Free (512 MB RAM)** for `orchestrator-api` *(works because PyTorch was moved out)* + free 10-minute `/healthz` keep-alive monitor
- **Hugging Face Spaces Free Docker (16 GB RAM)** *(or Oracle Always Free VM)* for `orchestrator-coordinator`
- **MongoDB Atlas M0**, **Upstash Redis**, **CloudAMQP Little Lemur (`amqps://`)**, and **Backblaze B2 / Cloudflare R2 (presigned HTTPS)**
- Full containerized self-hosted Compose setup in [docker-compose.prod.yml](docker-compose.prod.yml) + [deploy/nginx.conf](deploy/nginx.conf)

---

## Automated Tests

Run the automated verification suites:

```powershell
# All 127 backend unit, security, rate-limit, microservice, and E2E workload tests
.\venv\Scripts\python.exe -m pytest tests/ -q

# Dashboard TypeScript, ESLint, and Next.js production build
cd dashboard; .\node_modules\.bin\tsc.cmd --noEmit; .\node_modules\.bin\eslint.cmd src --max-warnings=0; .\node_modules\.bin\next.cmd build

# Production Docker Compose & split Dockerfile checks
docker compose --env-file .env.example -f docker-compose.prod.yml config -q
docker build --check -f orchestrator/Dockerfile.api ./orchestrator
docker build --check -f orchestrator/Dockerfile.coordinator ./orchestrator
```

---

## API Endpoints

### Health & Auth (`/api/v1/auth`)
| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/healthz`, `/readyz` | Liveness and MongoDB/Redis/RabbitMQ/S3 readiness probes |
| `POST` | `/api/v1/auth/signup` | Register with email/password and send 6-digit Email OTP |
| `POST` | `/api/v1/auth/verify-otp` | Verify signup OTP, create MongoDB user, and issue JWT |
| `POST` | `/api/v1/auth/resend-otp` | Resend signup OTP (60s cooldown) |
| `POST` | `/api/v1/auth/login` | Sign in with email & password (JWT) |
| `POST` | `/api/v1/auth/forgot-password` | Request 6-digit password-reset OTP (anti-enumeration safe) |
| `POST` | `/api/v1/auth/reset-password` | Verify reset OTP and update/set local password |
| `GET` | `/api/v1/auth/google/login` | Start Google OAuth 2.0 consent flow |
| `GET` | `/api/v1/auth/google/callback` | Verify Google user and redirect with single-use exchange code |
| `POST` | `/api/v1/auth/google/exchange` | Exchange one-time OAuth code for app JWT |
| `GET` | `/api/v1/auth/me` | Fetch authenticated user profile & job count |
| `PATCH` | `/api/v1/auth/profile` | Update name, default workspace role, and preferred pool |
| `POST` | `/api/v1/auth/password` | Change existing password or set local password on OAuth account |

### Jobs, Training & Workers (`/api/v1`)
| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/v1/jobs` | List active pool jobs (or `?scope=mine` for Orchestrator owner isolation) |
| `POST` | `/api/v1/jobs/upload_and_submit` | Stream upload, split into chunks, stage in storage, and queue tasks |
| `POST` | `/api/v1/jobs/submit` | Submit a job referencing an existing storage key |
| `POST` | `/api/v1/jobs/{job_id}/verify_password` | Verify access password and issue signed job token |
| `GET` | `/api/v1/jobs/{job_id}` | Get job progress, round history, audit summary, and worker metrics |
| `GET` | `/api/v1/jobs/{job_id}/preview` | Get Dirty-vs-Clean text preview samples and drop counts |
| `GET` | `/api/v1/jobs/{job_id}/events` | Stream job & worker logs (`?after=<iso_timestamp>`) |
| `POST` | `/api/v1/jobs/{job_id}/events` | Push live log events (Worker auth) |
| `POST` | `/api/v1/jobs/{job_id}/task_claim` | Claim chunk lease for orphan recovery (Worker auth) |
| `POST` | `/api/v1/jobs/{job_id}/task_complete` | Report chunk completion/metrics and trigger Coordinator handoff |
| `PUT` | `/api/v1/jobs/{job_id}/halt` | Stop an active job (owner/admin only) |
| `DELETE` | `/api/v1/jobs/{job_id}` | Delete a job and its event logs (owner/admin only) |
| `GET` | `/api/v1/jobs/{job_id}/results` | List result artifacts for a job |
| `GET` | `/api/v1/jobs/{job_id}/download` | Stream master stitched deliverable ZIP |
| `GET` | `/api/v1/jobs/{job_id}/report.json` | Download full JSON execution report |
| `GET` | `/api/v1/training/starter_model.py` | Download custom PyTorch `model.py` template |
| `POST` | `/api/v1/workers/register` | Register a compute node and capabilities (Worker auth) |
| `POST` | `/api/v1/workers/{worker_id}/heartbeat` | Renew 15-second Redis worker lease (Worker auth) |
| `GET` | `/api/v1/workers` | List cluster workers and live online/offline status |
| `GET` | `/api/v1/network-info` | Detect Master LAN/Tailscale IP for remote worker commands |

---

## Project Folder Structure

```text
DaeMon/
├── docker-compose.yml              # Local RabbitMQ, Redis, MongoDB, and MinIO services
├── docker-compose.prod.yml         # Full production Compose stack (Nginx, Dashboard, API, Coordinator, Infra)
├── deploy/nginx.conf               # Reverse proxy config with streaming buffer rules & forwarded IP headers
├── .env.example                    # Environment configuration template (never commit real .env)
├── pyrefly.toml                    # Pyrefly IDE static checker configuration
├── start.bat                       # Shortcut launcher calling start_grid.bat
├── start_grid.bat                  # Master launcher: venv verify, Docker, API (:8000), Coordinator (:8001), UI (:5555)
├── start_worker.bat                # Native Windows worker launcher
├── DEPLOYMENT_PLAN.md              # Step-by-step $0 global deployment blueprint
├── README.md                       # Project documentation
│
├── orchestrator/                   # Control Plane Microservices
│   ├── api_main.py                 # Stateless API ASGI entrypoint (zero PyTorch)
│   ├── coordinator_main.py         # Stateful Coordinator entrypoint (FedAvg + Stitcher + Reaper + /healthz)
│   ├── main.py                     # Compatibility facade (combined mode / tests)
│   ├── Dockerfile.api              # Slim PyTorch-free API Docker image
│   ├── Dockerfile.coordinator      # CPU PyTorch Coordinator Docker image
│   ├── Dockerfile                  # Legacy single-container orchestrator Dockerfile
│   ├── requirements-api.txt        # Slim API dependencies (no torch)
│   ├── requirements-coordinator.txt# Coordinator dependencies (+ torch)
│   ├── requirements.txt            # Combined dependencies for local development
│   ├── api/
│   │   ├── routes.py               # Job, training, worker, download & readiness endpoints
│   │   └── auth_routes.py          # Signup OTP, login JWT, Google OAuth, Forgot/Reset Password & profile routes
│   ├── core/
│   │   ├── app_factory.py          # Shared FastAPI app/middleware/lifespan builder
│   │   ├── config.py               # Env-driven Pydantic settings & production validation
│   │   ├── security.py             # PBKDF2 password hashing, JWT, HMAC tokens & OTP hashing
│   │   ├── rate_limit.py           # Redis-backed tiered rate limiter
│   │   ├── coordinator_tasks.py    # Async FedAvg & stitch execution handlers
│   │   ├── aggregator.py           # Master cross-chunk deduplication, ZIP builder & monitor_jobs()
│   │   ├── fedavg.py               # Weighted Federated Averaging & preset validation
│   │   ├── nn_presets.py           # 4 GB VRAM-safe PyTorch preset models
│   │   ├── ast_sandbox.py          # Custom model.py AST safety validator
│   │   ├── csv_splitter.py         # Streaming CSV partitioner
│   │   ├── text_splitter.py        # Document-aware Text / JSONL / ZIP partitioner
│   │   ├── training_splitter.py    # Training dataset splitter + preprocessor.json + starter template
│   │   └── splitter.py             # Image / archive partitioner
│   ├── models/                     # Pydantic request & response schemas
│   └── services/                   # MongoDB, RabbitMQ, Redis, S3/MinIO, Mailer & job helpers
│
├── worker/                         # Distributed Worker Daemon
│   ├── Dockerfile                  # Lightweight CPU cleaning worker (daemon-worker)
│   ├── Dockerfile.train            # PyTorch CUDA 12.4 training/image worker (daemon-worker-train)
│   ├── main.py                     # Hardware probe, capability registration & heartbeat thread
│   ├── consumer.py                 # RabbitMQ consumer, transient retry/requeue & telemetry reporting
│   ├── storage.py                  # Presigned HTTPS shard transfer helpers
│   └── strategies/                 # CSV, Text, Image, and Model Training execution strategies
│
├── dashboard/                      # Next.js 16 + Tailwind CSS Web Studio
│   └── src/app/
│       ├── page.tsx                # Animated showcase landing page
│       ├── login/page.tsx          # Email/JWT Sign In, Google OAuth & inline 2-step Forgot Password
│       ├── signup/page.tsx         # 2-step Email OTP Sign Up & Google OAuth
│       ├── auth/callback/page.tsx  # Google OAuth callback handler
│       ├── role-select/page.tsx    # Workspace role gateway
│       └── (dashboard)/
│           ├── orchestrator/       # Jobs console, Quick Deploy modal, Cluster Nodes visualizer (/nodes), job/[id]
│           ├── worker/             # Worker pool browser, one-line Docker commands & live stream (job/[id])
│           └── profile/            # Account settings, password management & workspace switching
│
├── tests/                          # Automated pytest suites (127 tests across all phases)
