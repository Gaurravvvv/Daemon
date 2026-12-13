import asyncio
from contextlib import asynccontextmanager
import logging
import os
from typing import Dict
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from api.routes import _detect_master_network, evaluate_readiness, router as api_router
from core.aggregator import monitor_jobs
from core.config import get_settings, reset_settings_cache, validate_production_settings
from services.database import close_mongo_connection, connect_to_mongo, db
from services.rabbitmq import rabbitmq_client
from services.redis_client import redis_manager
from services.storage import storage

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    settings = get_settings()
    validate_production_settings(settings)
    if not settings.is_production and not (os.environ.get("MINIO_PUBLIC_URL") or "").strip():
        try:
            parsed_minio = urlparse(settings.effective_minio_url)
            if parsed_minio.hostname in ("localhost", "127.0.0.1"):
                detected_ip = _detect_master_network().get("master_ip")
                if detected_ip and detected_ip not in ("localhost", "127.0.0.1", "host.docker.internal"):
                    netloc = f"{detected_ip}:{parsed_minio.port}" if parsed_minio.port else detected_ip
                    os.environ["MINIO_PUBLIC_URL"] = parsed_minio._replace(netloc=netloc).geturl()
                    reset_settings_cache()
                    if hasattr(storage, "_init_clients"):
                        storage._init_clients()
                    logger.info("Auto-configured dev MINIO_PUBLIC_URL=%s", os.environ["MINIO_PUBLIC_URL"])
        except Exception as exc:
            logger.warning("Could not auto-configure dev MINIO_PUBLIC_URL: %s", exc)
    await connect_to_mongo()
    redis_manager.connect()
    rabbitmq_client.connect()
    # Spawn the background aggregator loop
    app.state.aggregator_task = asyncio.create_task(monitor_jobs())
    yield
    # Shutdown
    task = getattr(app.state, "aggregator_task", None)
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    rabbitmq_client.close()
    redis_manager.close()
    await close_mongo_connection()


_boot_settings = get_settings()

app = FastAPI(
    title="DaeMon Grid Orchestrator",
    description="Master orchestrator for distributed compute grid",
    version="1.0.0",
    docs_url="/docs" if _boot_settings.effective_docs_enabled else None,
    redoc_url="/redoc" if _boot_settings.effective_docs_enabled else None,
    openapi_url="/openapi.json" if _boot_settings.effective_docs_enabled else None,
    lifespan=lifespan,
)


# Register error-guard middleware BEFORE CORSMiddleware so CORS runs outermost
@app.middleware("http")
async def catch_unhandled_backend_errors(request: Request, call_next):
    """Return sanitized JSON 503 inside CORSMiddleware when DB/infra is unreachable."""
    try:
        return await call_next(request)
    except Exception:
        logger.exception("Unhandled error during %s %s", request.method, request.url.path)
        allowed_origins = get_settings().effective_cors_origins
        origin = request.headers.get("origin")
        cors_headers: Dict[str, str] = {}
        if "*" in allowed_origins:
            cors_headers["Access-Control-Allow-Origin"] = "*"
        elif origin and origin in allowed_origins:
            cors_headers["Access-Control-Allow-Origin"] = origin
        return JSONResponse(
            status_code=503,
            content={"detail": "Service temporarily unavailable"},
            headers=cors_headers,
        )


# CORS config to allow the React dashboard to connect (added after custom middleware -> outermost)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_boot_settings.effective_cors_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register our REST API endpoints
app.include_router(api_router)


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "env": get_settings().daemon_env}


@app.get("/readyz")
async def readyz():
    return await evaluate_readiness(
        db_obj=db,
        redis_obj=redis_manager,
        rmq_obj=rabbitmq_client,
        storage_obj=storage,
    )


@app.get("/")
async def root():
    return {"status": "online", "service": "daemon-orchestrator"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
