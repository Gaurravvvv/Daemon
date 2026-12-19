FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN groupadd -g 10001 daemon && \
    useradd -u 10001 -g daemon -m -s /bin/sh daemon

# Install CPU-only PyTorch explicitly from the CPU index to avoid multi-GB CUDA wheel bloat
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu "torch>=2.5.1,<3.0.0"

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=daemon:daemon . .

USER daemon

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
