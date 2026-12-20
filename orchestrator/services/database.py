import logging
from typing import Any
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import OperationFailure

from core.config import get_settings

logger = logging.getLogger(__name__)


class MongoDB:
    client: Any = None
    db: Any = None


db = MongoDB()


async def ensure_indexes() -> None:
    """Create production MongoDB indexes including BSON Date TTL retention on job_events."""
    if db.db is None:
        return
    settings = get_settings()
    await db.db.jobs.create_index("job_id", unique=True)
    await db.db.jobs.create_index("created_by")
    await db.db.workers.create_index("worker_id", unique=True)
    await db.db.users.create_index("user_id", unique=True)
    await db.db.users.create_index("email", unique=True)
    await db.db.job_events.create_index([("job_id", 1), ("timestamp", 1)])
    try:
        await db.db.job_events.create_index("created_at_dt", expireAfterSeconds=settings.event_ttl_seconds)
    except OperationFailure as exc:
        if getattr(exc, "code", None) == 85 or "IndexOptionsConflict" in str(exc):
            logger.warning(
                "MongoDB job_events TTL index already exists with different options (%s); keeping existing index.",
                exc,
            )
        else:
            raise


async def connect_to_mongo():
    logger.info("Connecting to MongoDB...")
    settings = get_settings()
    mongo_uri = settings.effective_mongo_uri
    db.client = AsyncIOMotorClient(
        mongo_uri,
        serverSelectionTimeoutMS=10000,
        connectTimeoutMS=10000,
    )
    db.db = db.client[settings.mongo_db_name]
    try:
        await ensure_indexes()
    except Exception as exc:
        if settings.is_production:
            raise
        logger.warning(f"Could not verify MongoDB indexes on startup ({exc}); continuing in development mode.")
    logger.info("Successfully connected to MongoDB.")


async def close_mongo_connection():
    logger.info("Closing MongoDB connection...")
    if db.client:
        db.client.close()
        db.client = None
        db.db = None
    logger.info("MongoDB connection closed.")
