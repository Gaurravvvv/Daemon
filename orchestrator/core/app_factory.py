import asyncio
from contextlib import asynccontextmanager
import logging
import os
import sys
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from api.auth_routes import router as auth_router
from api.routes import _detect_master_network, evaluate_readiness, router as api_router
from core.config import get_settings, reset_settings_cache, validate_production_settings
from services.database import close_mongo_connection, connect_to_mongo, db
from services.rabbitmq import rabbitmq_client
from services.redis_client import redis_manager
from services.storage import storage

logger = logging.getLogger(__name__)


def create_orchestrator_app(
    include_monitor: bool = False,
    hooks_namespace: Optional[Dict[str, Any]] = None,
) -> FastAPI:
    """Create the FastAPI ASGI application for either stateless API or combined local mode."""

    def _hook(name: str, default: Any) -> Any:
        if hooks_namespace is not None and name in hooks_namespace:
            return hooks_namespace[name]
        return default

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings = get_settings()
        validate_production_settings(settings)
        target_storage = _hook("storage", storage)
        if not settings.is_production and not (os.environ.get("MINIO_PUBLIC_URL") or "").strip():
            try:
                parsed_minio = urlparse(settings.effective_minio_url)
                if parsed_minio.hostname in ("localhost", "127.0.0.1"):
                    detected_ip = _detect_master_network().get("master_ip")
                    if detected_ip and detected_ip not in ("localhost", "127.0.0.1", "host.docker.internal"):
                        netloc = f"{detected_ip}:{parsed_minio.port}" if parsed_minio.port else detected_ip
                        os.environ["MINIO_PUBLIC_URL"] = parsed_minio._replace(netloc=netloc).geturl()
                        reset_settings_cache()
                        if hasattr(target_storage, "_init_clients"):
                            target_storage._init_clients()
                        logger.info("Auto-configured dev MINIO_PUBLIC_URL=%s", os.environ["MINIO_PUBLIC_URL"])
            except Exception as exc:
                logger.warning("Could not auto-configure dev MINIO_PUBLIC_URL: %s", exc)

        connect_fn = _hook("connect_to_mongo", connect_to_mongo)
        close_fn = _hook("close_mongo_connection", close_mongo_connection)
        rmq_obj = _hook("rabbitmq_client", rabbitmq_client)
        redis_obj = _hook("redis_manager", redis_manager)

        await connect_fn()
        redis_obj.connect()
        rmq_obj.connect()

        run_monitor = include_monitor and settings.orchestrator_role != "api"
        if run_monitor:
            monitor_fn = _hook("monitor_jobs", None)
            if monitor_fn is None:
                from core.aggregator import monitor_jobs as _default_monitor

                monitor_fn = _default_monitor
            app.state.aggregator_task = asyncio.create_task(monitor_fn())
        else:
            app.state.aggregator_task = None

        yield

        task = getattr(app.state, "aggregator_task", None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        rmq_obj.close()
        redis_obj.close()
        await close_fn()

    boot_settings = get_settings()
    app = FastAPI(
        title="DaeMon Grid Orchestrator API",
        description="Control-plane API for distributed compute grid",
        version="1.0.0",
        docs_url="/docs" if boot_settings.effective_docs_enabled else None,
        redoc_url="/redoc" if boot_settings.effective_docs_enabled else None,
        openapi_url="/openapi.json" if boot_settings.effective_docs_enabled else None,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def catch_unhandled_backend_errors(request: Request, call_next):
        """Propagate rate-limit headers and return sanitized JSON 503 inside CORSMiddleware."""
        try:
            response = await call_next(request)
            rl_headers = getattr(request.state, "rate_limit_headers", None)
            if isinstance(rl_headers, dict):
                for header_name, header_val in rl_headers.items():
                    response.headers.setdefault(header_name, header_val)
            return response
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

    app.add_middleware(
        CORSMiddleware,
        allow_origins=boot_settings.effective_cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(api_router)
    app.include_router(auth_router)

    @app.get("/healthz")
    async def healthz():
        settings = get_settings()
        return {
            "status": "ok",
            "service": "orchestrator-api",
            "role": settings.orchestrator_role,
            "env": settings.daemon_env,
        }

    @app.get("/readyz")
    async def readyz():
        eval_fn = _hook("evaluate_readiness", evaluate_readiness)
        return await eval_fn(
            db_obj=_hook("db", db),
            redis_obj=_hook("redis_manager", redis_manager),
            rmq_obj=_hook("rabbitmq_client", rabbitmq_client),
            storage_obj=_hook("storage", storage),
        )

    @app.get("/")
    async def root():
        return {
            "status": "online",
            "service": "daemon-orchestrator-api",
            "role": get_settings().orchestrator_role,
        }

    return app
