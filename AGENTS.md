# DaeMon Workspace Engineering Rules

Always design, implement, and modify code with the assumption that DaeMon will be deployed and run in production.

## Production-Deployment Standards

1. **Configuration & Networking (No Hardcoded Localhost):**
   - Never hardcode machine-specific hostnames, `127.0.0.1`, or `localhost` inside core backend, worker, or container logic when an environment variable or runtime config should be used (always read from `os.environ` / settings / API configuration with safe defaults).
   - Keep CORS, storage endpoints, queue connections, and URLs configurable via environment variables for multi-host / LAN / cloud deployment.

2. **Security & Input Validation:**
   - Validate and sanitize all user-supplied uploads, archive entries (ZIP-slip checks), file paths, JSON configs, and custom code uploads (AST + runtime sandboxing) before staging or executing.
   - Never log, expose, or hardcode production secrets or credentials in frontend code, API responses, or error tracebacks.

3. **Concurrency, Atomicity & Fault Tolerance:**
   - Use atomic database state transitions (e.g., MongoDB `find_one_and_update` / Redis TTL leases) to prevent duplicate work, race conditions, or stale worker updates under multi-node concurrency.
   - Wrap resource-heavy operations (CUDA allocations, temp directories, file streams, HTTP calls) with bounded timeouts, cleanup in `finally:` blocks, and safe fallbacks (e.g., OOM batch halving / CPU fallback).

4. **Packaging, Dependencies & Verification:**
   - Every runtime import must be declared in the corresponding `requirements.txt`, `Dockerfile*`, or `package.json` and verified before startup or release.
   - Keep frontend, worker, and orchestrator builds clean (`pytest`, `tsc --noEmit`, `next build`, Docker build checks) with zero emojis, zero debug leftovers, and concise error handling.
