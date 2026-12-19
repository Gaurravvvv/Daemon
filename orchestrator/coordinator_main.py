import asyncio
from contextlib import asynccontextmanager
import logging
import os
import threading
from typing import Dict

os.environ.setdefault("ORCHESTRATOR_ROLE", "coordinator")

from fastapi import FastAPI

from api.routes import evaluate_readiness
from core.aggregator import monitor_jobs
from core.config import get_settings, validate_production_settings
from core.coordinator_tasks import handle_coordinator_payload
from services.database import close_mongo_connection, connect_to_mongo, db
from services.rabbitmq import rabbitmq_client
from services.redis_client import redis_manager
from services.storage import storage

logger = logging.getLogger(__name__)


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

    consumer_thread = threading.Thread(
        target=rabbitmq_client.consume_coordinator_tasks,
        args=(_sync_dispatch, stop_event),
        name="coordinator-rmq-consumer",
        daemon=True,
    )
    consumer_thread.start()
    app.state.stop_event = stop_event
    app.state.consumer_thread = consumer_thread
    app.state.monitor_task = asyncio.create_task(monitor_jobs())

    logger.info(
        "Orchestrator Coordinator online (queue=%s, env=%s)",
        settings.coordinator_queue,
        settings.daemon_env,
    )
    yield

    stop_event.set()
    monitor_task = getattr(app.state, "monitor_task", None)
    if monitor_task is not None:
        monitor_task.cancel()
        await asyncio.gather(monitor_task, return_exceptions=True)
    if consumer_thread.is_alive():
        consumer_thread.join(timeout=3)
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
    consumer_thread = getattr(app.state, "consumer_thread", None)
    return {
        "status": "ok",
        "service": "orchestrator-coordinator",
        "consumer_alive": bool(consumer_thread and consumer_thread.is_alive()),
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
