FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd -g 10001 worker && \
    useradd -u 10001 -g worker -m -s /bin/sh worker

WORKDIR /app

# Install lightweight CPU-only dependencies first for Docker caching
COPY requirements.txt .
RUN python3 -m pip install --no-cache-dir --upgrade pip && \
    python3 -m pip install --no-cache-dir -r requirements.txt

# Copy worker source code
COPY --chown=worker:worker . .

RUN mkdir -p /tmp/daemon_worker && \
    chown -R worker:worker /app /tmp/daemon_worker

# Non-secret default pool; runtime endpoints and auth tokens are injected via -e
ENV POOL_ID="public_pool"

USER worker

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, tempfile, time; p=os.path.join(tempfile.gettempdir(), 'daemon_worker_alive'); assert os.path.exists(p) and (time.time() - os.path.getmtime(p)) < 30"

# Start the CPU cleaning worker
CMD ["python", "-u", "main.py"]
