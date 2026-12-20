import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import os
import threading
from typing import Dict

os.environ.setdefault("ORCHESTRATOR_ROLE", "coordinator")

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from api.routes import evaluate_readiness
from core.aggregator import monitor_jobs
from core.config import get_settings, validate_production_settings
from core.coordinator_tasks import handle_coordinator_payload
from services.database import close_mongo_connection, connect_to_mongo, db
from services.rabbitmq import rabbitmq_client
from services.redis_client import redis_manager
from services.storage import storage

logger = logging.getLogger(__name__)


async def _mark_coordinator_job_failed(job_id: str, err: Exception) -> None:
    """Best-effort mark an active job failed after coordinator task retries are exhausted."""
    if not job_id or db.db is None:
        return
    try:
        now = datetime.now(timezone.utc)
        await db.db.jobs.update_one(
            {"job_id": job_id, "status": {"$in": ["partitioning", "processing", "stitching"]}},
            {
                "$set": {
                    "status": "failed",
                    "round_aggregating": None,
                    "completed_at": now.isoformat(),
                }
            },
        )
        await db.db.job_events.insert_one(
            {
                "job_id": job_id,
                "timestamp": now.isoformat(),
                "created_at_dt": now,
                "source": "COORDINATOR",
                "level": "ERROR",
                "message": f"Coordinator task exhausted retries and marked job failed: {err}",
            }
        )
    except Exception as mark_err:
        logger.warning("Could not mark job %s failed after retry exhaustion: %s", job_id, mark_err)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    validate_production_settings(settings)

    await connect_to_mongo()
    redis_manager.connect()
    rabbitmq_client.connect()

    loop = asyncio.get_running_loop()
    stop_event = threading.Event()

    def _sync_dispatch(payload: Dict[str, object]) -> None:
        future = asyncio.run_coroutine_threadsafe(
            handle_coordinator_payload(dict(payload)),
            loop,
        )
        future.result()

    def _sync_on_exhausted(payload: Dict[str, object], err: Exception) -> None:
        job_id = str(payload.get("job_id") or "").strip()
        if not job_id:
            return
        future = asyncio.run_coroutine_threadsafe(
            _mark_coordinator_job_failed(job_id, err),
            loop,
        )
        future.result(timeout=5)

    consumer_thread = threading.Thread(
        target=rabbitmq_client.consume_coordinator_tasks,
        args=(_sync_dispatch, stop_event),
        kwargs={"on_exhausted": _sync_on_exhausted},
        name="coordinator-rmq-consumer",
        daemon=True,
    )
    consumer_thread.start()
    app.state.started = True
    app.state.stop_event = stop_event
    app.state.consumer_thread = consumer_thread
    app.state.monitor_task = asyncio.create_task(monitor_jobs())

    logger.info(
        "Orchestrator Coordinator online (queue=%s, env=%s)",
        settings.coordinator_queue,
        settings.daemon_env,
    )
    try:
        yield
    finally:
        stop_event.set()
        monitor_task = getattr(app.state, "monitor_task", None)
        if monitor_task is not None:
            monitor_task.cancel()
            await asyncio.gather(monitor_task, return_exceptions=True)
        if consumer_thread.is_alive():
            consumer_thread.join(timeout=3)
        app.state.started = False
        app.state.consumer_thread = None
        app.state.monitor_task = None
        rabbitmq_client.close()
        redis_manager.close()
        await close_mongo_connection()


app = FastAPI(
    title="DaeMon Grid Coordinator",
    description="Stateful FedAvg & master aggregation coordinator",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


@app.get("/")
async def root():
    return {
        "status": "online",
        "service": "daemon-orchestrator-coordinator",
        "queue": get_settings().coordinator_queue,
    }


@app.get("/healthz")
async def healthz():
    settings = get_settings()
    started = bool(getattr(app.state, "started", False))
    consumer_thread = getattr(app.state, "consumer_thread", None)
    monitor_task = getattr(app.state, "monitor_task", None)

    consumer_alive = bool(consumer_thread and consumer_thread.is_alive())
    monitor_alive = bool(monitor_task and not monitor_task.done())

    if started:
        healthy = consumer_alive and monitor_alive
    else:
        healthy = True
        if consumer_thread is not None and not consumer_alive:
            healthy = False
        if monitor_task is not None and not monitor_alive:
            healthy = False

    if not healthy:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unhealthy",
                "service": "orchestrator-coordinator",
                "consumer_alive": consumer_alive,
                "monitor_alive": monitor_alive,
                "env": settings.daemon_env,
            },
        )

    return {
        "status": "ok",
        "service": "orchestrator-coordinator",
        "consumer_alive": consumer_alive,
        "monitor_alive": monitor_alive,
        "env": settings.daemon_env,
    }


@app.get("/readyz")
async def readyz():
    return await evaluate_readiness(
        db_obj=db,
        redis_obj=redis_manager,
        rmq_obj=rabbitmq_client,
        storage_obj=storage,
    )


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT") or os.environ.get("COORDINATOR_PORT") or "8001")
    uvicorn.run("coordinator_main:app", host="0.0.0.0", port=port)
