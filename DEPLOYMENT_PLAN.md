# DaeMon Studio — \$0 Global Deployment Plan

This guide explains how to host **DaeMon Studio** globally on public HTTPS URLs at **\$0 cost**, so anyone (evaluators, teammates, or volunteer GPU/CPU nodes anywhere in the world) can use the platform without Tailscale, VPNs, or local firewall port forwarding.

---

## The \$0 Global Architecture (How Everything Connects)

```mermaid
flowchart TD
    User["Users & Examiners (Browser)"] -->|HTTPS| Vercel["Web Studio (dashboard/) - Vercel Free"]
    Vercel -->|REST + JWT| API["Microservice 1: orchestrator-api - Render Free (512 MB RAM)"]

    API -->|Users, Jobs, Logs| Mongo[("MongoDB Atlas M0 - Free 512 MB")]
    API -->|Rate Limits, OTP, Leases| Redis[("Upstash Redis - Free")]
    API -->|Chunk Tasks & coordinator_tasks| AMQP[("CloudAMQP Little Lemur - Free amqps://")]
    API -->|Raw Datasets & Presigned HTTPS URLs| S3[("Backblaze B2 / Cloudflare R2 - Free 10 GB")]

    AMQP -->|coordinator_tasks| Coord["Microservice 2: orchestrator-coordinator - Hugging Face Spaces (16 GB RAM Free)"]
    Coord -->|FedAvg CPU PyTorch + Master ZIP Stitch| S3
    Coord -->|Round Metrics & Orphan Recovery| Mongo
    Coord -->|Leader Lock & Lease Checks| Redis

    Worker["Volunteer Workers Worldwide (daemon-worker / daemon-worker-train)"] -->|amqps:// Tasks| AMQP
    Worker -->|HTTPS Presigned Shard GET/PUT| S3
    Worker -->|Heartbeat & Task Complete HTTPS| API
```

---

## Service-by-Service Breakdown

### 1. Web Studio (`dashboard/`) -> **Vercel (Free)**
- **Role:** Public Next.js web application (`/`, `/login`, `/signup`, `/profile`, `/orchestrator`, `/worker`).
- **URL:** Global HTTPS CDN URL (for example, `https://daemon-studio.vercel.app`).
- **Why Vercel:** Native Next.js hosting, automatic HTTPS, global CDN, permanent \$0 Hobby tier.
- **Required Env Var on Vercel:**
  - `NEXT_PUBLIC_API_URL=https://daemon-api.onrender.com` *(your `orchestrator-api` URL, with no trailing slash)*

---

### 2. Microservice 1: `orchestrator-api` -> **Render Free Web Service (512 MB RAM)**
- **Role:** Stateless HTTP API plane handling:
  - Google OAuth, Email OTP Signup, Forgot Password, JWT auth, and Profile Studio (`/api/v1/auth/*`)
  - Redis-backed tiered rate limiting across API routes
  - Dataset uploads, CSV/Text/Training chunk splitting, live log queries, and artifact downloads
  - Worker registration, 5s heartbeats, and `task_complete` event ingestion
- **Why it fits Render Free:** By separating heavy PyTorch (`torch`), FedAvg aggregation, and master ZIP stitching into `orchestrator-coordinator`, `orchestrator-api` needs **zero `torch` dependencies** (~150–200 MB RAM) and comfortably runs inside Render's 512 MB free limit.
- **Important Free-Tier Note:** Render Free web services spin down after 15 minutes of inactivity (30–50s cold wake-up). You can keep an optional lightweight uptime monitor pinging `/healthz` every 10 minutes during demos.

---

### 3. Microservice 2: `orchestrator-coordinator` -> **Hugging Face Spaces Free Docker Space (16 GB RAM)** *(or Oracle Always Free VM)*
- **Role:** Stateful background processing plane running:
  - `FedAvgCoordinator` (PyTorch CPU weight averaging + holdout validation metrics)
  - `StateAggregator.stitch_results` (cross-chunk CSV/JSONL deduplication and master ZIP streaming)
  - `monitor_jobs()` background reaper (dead-worker lease churn detection + orphan chunk requeuing)
- **Why Hugging Face Spaces / Oracle Free:** PyTorch + large ZIP assembly easily exceeds 512 MB RAM. A free **Docker Space** on Hugging Face provides **2 vCPUs and 16 GB RAM at \$0** (with a lightweight `/healthz` HTTP server on port `7860` keeping the container alive). Oracle Cloud Always Free ARM VM (4 OCPUs, 24 GB RAM) is an equally strong alternative if you already have an Oracle account.

---

### 4. Global \$0 Managed Infrastructure (No VPS or Port Forwarding Needed)

| Component | Free Provider | Free Allowance | Connection Protocol | Replaces Local |
| :--- | :--- | :--- | :--- | :--- |
| **Database** | **MongoDB Atlas (M0 Sandbox)** | 512 MB storage, shared cluster | `mongodb+srv://...` (TLS) | Local MongoDB (`27017`) |
| **Cache / Locks / OTP / Rate Limits** | **Upstash Redis** | 500K commands/month, 256 MB | `rediss://...` (TLS) | Local Redis (`6379`) |
| **Task Queue** | **CloudAMQP (Little Lemur)** | 1M messages/month, shared RabbitMQ | `amqps://...` (TLS) | Local RabbitMQ (`5672`) |
| **Object Storage** | **Backblaze B2** or **Cloudflare R2** | 10 GB storage, S3-compatible API | `https://...` (SigV4 Presigned URLs) | Local MinIO (`9090`) |

> **Why CloudAMQP + B2/R2 matter:** Instead of opening ports on your home router or requiring teammates to join a VPN/Tailscale, every volunteer worker node anywhere in the world connects over encrypted **`amqps://`** (CloudAMQP) and **HTTPS presigned URLs** (B2/R2).

---

### 5. Volunteer Compute Workers (`daemon-worker` & `daemon-worker-train`)
Anyone anywhere in the world with Docker (CPU or NVIDIA GPU) runs the single command generated in `/worker`:
- **CPU Data Cleaning Workers:** `daemon-worker` (`csv_cleaning`, `text_cleaning`)
- **GPU Training & Image Workers:** `daemon-worker-train` (`model_training`, `image`)

Workers only need outbound internet access (`HTTPS` to `orchestrator-api` + S3/R2/B2, and `AMQPS` to CloudAMQP) — zero inbound firewall configuration required.

---

## Production Environment Checklist

Before launching the global deployment, configure these in your host dashboards (and **never** commit real secrets to Git):

1. **Google Cloud Console (OAuth):**
   - Authorized JavaScript Origin: `https://daemon-studio.vercel.app`
   - Authorized Redirect URI: `https://daemon-api.onrender.com/api/v1/auth/google/callback`
2. **Backend (`orchestrator-api` & `orchestrator-coordinator`):**
   - `DAEMON_ENV=production`
   - `CORS_ORIGINS=https://daemon-studio.vercel.app`
   - `FRONTEND_URL=https://daemon-studio.vercel.app`
   - `GOOGLE_REDIRECT_URI=https://daemon-api.onrender.com/api/v1/auth/google/callback`
   - `TRUST_PROXY_HEADERS=true` *(so Render's `X-Forwarded-For` real client IP is used for rate limiting)*
   - `DOCS_ENABLED=false`
   - Strong random secrets for `JWT_SECRET_KEY`, `API_AUTH_TOKEN`, `WORKER_AUTH_TOKEN`, `JOB_TOKEN_SECRET`
   - Managed URLs for `MONGO_URI`, `REDIS_URL`, `RABBITMQ_URL`, `MINIO_URL` (`MINIO_PUBLIC_URL`), `MINIO_REGION`, `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY`, `MINIO_BUCKET`
   - Gmail App Password credentials (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`)
3. **Vercel (`dashboard/`):**
   - `NEXT_PUBLIC_API_URL=https://daemon-api.onrender.com`

---

## Keep-Alive Setup (Preventing Free-Tier Sleep)

Render Free web services sleep after **15 minutes** of inactivity, and Hugging Face Spaces Free Docker Spaces sleep after **48 hours** of inactivity. You can keep both responsive at **\$0**:

1. **Always Ping `/healthz` (Never `/readyz`):**
   - `GET /healthz` is **exempt from rate limiting** and does not touch MongoDB, Redis, RabbitMQ, or S3/R2 — so it consumes zero **Upstash Redis** monthly quota.
2. **Use `cron-job.org` or `UptimeRobot` (Free Tier):**
   - Add an HTTP `GET` monitor for **`https://daemon-api.onrender.com/healthz`** every **10 minutes** (more reliable timing than GitHub Actions scheduled workflows, which can jitter 5–20 minutes).
   - Optionally add a second monitor for **`https://<your-hf-space>.hf.space/healthz`** every **6–12 hours** to keep the coordinator awake.
3. **Render Monthly Quota Note (750 Free Hours):**
   - Render provides **750 free instance hours/month** per workspace (~720–744 hours in a month), so keeping **1** Render Free service (`orchestrator-api`) awake 24/7 fits inside the free allowance. Running `orchestrator-coordinator` on Hugging Face Spaces avoids exceeding that monthly hour limit.
