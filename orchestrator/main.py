import os

from api.routes import evaluate_readiness
from core.aggregator import monitor_jobs
from core.app_factory import create_orchestrator_app
from services.database import close_mongo_connection, connect_to_mongo, db
from services.rabbitmq import rabbitmq_client
from services.redis_client import redis_manager
from services.storage import storage

app = create_orchestrator_app(
    include_monitor=True,
    hooks_namespace=globals(),
)
lifespan = app.router.lifespan_context

if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=True)
