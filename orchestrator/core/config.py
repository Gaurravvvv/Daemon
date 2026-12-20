import json
import os
import secrets
from typing import List, Literal, Optional, Tuple

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PROCESS_JOB_TOKEN_SECRET = secrets.token_hex(32)
_DEFAULT_MINIO_ACCESS_KEYS = {"Gaurav", "minioadmin"}
_DEFAULT_MINIO_SECRET_KEYS = {"password123", "minioadmin"}


class Settings(BaseSettings):
    """Centralized configuration for the DaeMon orchestrator."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    daemon_env: Literal["development", "production"] = Field(default="development", alias="DAEMON_ENV")
    mongo_uri: Optional[str] = Field(default=None, alias="MONGO_URI")
    mongo_db_name: str = Field(default="daemon_grid", alias="MONGO_DB_NAME")
    redis_url: Optional[str] = Field(default=None, alias="REDIS_URL")
    rabbitmq_url: Optional[str] = Field(default=None, alias="RABBITMQ_URL")
    rabbitmq_heartbeat: int = Field(default=60, alias="RABBITMQ_HEARTBEAT")
    minio_url: Optional[str] = Field(default=None, alias="MINIO_URL")
    minio_public_url: Optional[str] = Field(default=None, alias="MINIO_PUBLIC_URL")
    minio_access_key: Optional[str] = Field(default=None, alias="MINIO_ACCESS_KEY")
    minio_secret_key: Optional[str] = Field(default=None, alias="MINIO_SECRET_KEY")
    minio_bucket: str = Field(default="daemon-jobs", alias="MINIO_BUCKET")
    minio_region: str = Field(default="us-east-1", alias="MINIO_REGION")
    s3_addressing_style: Literal["auto", "path", "virtual"] = Field(default="auto", alias="S3_ADDRESSING_STYLE")
    orchestrator_role: Literal["all", "api", "coordinator"] = Field(default="all", alias="ORCHESTRATOR_ROLE")
    coordinator_queue: str = Field(default="daemon.coordinator.tasks", alias="COORDINATOR_QUEUE")
    coordinator_async_dispatch: Optional[bool] = Field(default=None, alias="COORDINATOR_ASYNC_DISPATCH")
    coordinator_poll_interval_seconds: int = Field(default=4, alias="COORDINATOR_POLL_INTERVAL_SECONDS")
    coordinator_idle_poll_seconds: int = Field(default=30, alias="COORDINATOR_IDLE_POLL_SECONDS")
    coordinator_port: int = Field(default=8001, alias="COORDINATOR_PORT")
    worker_public_rabbitmq_url: Optional[str] = Field(default=None, alias="WORKER_PUBLIC_RABBITMQ_URL")
    expose_worker_command_token: bool = Field(default=True, alias="EXPOSE_WORKER_COMMAND_TOKEN")
    cors_origins_raw: Optional[str] = Field(default=None, alias="CORS_ORIGINS")
    api_auth_token: Optional[str] = Field(default=None, alias="API_AUTH_TOKEN")
    worker_auth_token: Optional[str] = Field(default=None, alias="WORKER_AUTH_TOKEN")
    job_token_secret: Optional[str] = Field(default=None, alias="JOB_TOKEN_SECRET")
    jwt_secret_key: Optional[str] = Field(default=None, alias="JWT_SECRET_KEY")
    jwt_expire_minutes: int = Field(default=1440, alias="JWT_EXPIRE_MINUTES")
    google_client_id: Optional[str] = Field(default=None, alias="GOOGLE_CLIENT_ID")
    google_client_secret: Optional[str] = Field(default=None, alias="GOOGLE_CLIENT_SECRET")
    google_redirect_uri: Optional[str] = Field(default=None, alias="GOOGLE_REDIRECT_URI")
    frontend_url: Optional[str] = Field(default=None, alias="FRONTEND_URL")
    smtp_host: Optional[str] = Field(default=None, alias="SMTP_HOST")
    smtp_port: int = Field(default=587, alias="SMTP_PORT")
    smtp_user: Optional[str] = Field(default=None, alias="SMTP_USER")
    smtp_password: Optional[str] = Field(default=None, alias="SMTP_PASSWORD")
    smtp_from_email: Optional[str] = Field(default=None, alias="SMTP_FROM_EMAIL")
    otp_ttl_seconds: int = Field(default=600, alias="OTP_TTL_SECONDS")
    rate_limit_enabled: bool = Field(default=True, alias="RATE_LIMIT_ENABLED")
    rate_limit_window_seconds: int = Field(default=60, alias="RATE_LIMIT_WINDOW_SECONDS")
    trust_proxy_headers: bool = Field(default=False, alias="TRUST_PROXY_HEADERS")
    docs_enabled: Optional[bool] = Field(default=None, alias="DOCS_ENABLED")
    max_upload_size_bytes: Optional[int] = Field(default=None, alias="MAX_UPLOAD_SIZE_BYTES")
    presigned_url_ttl_seconds: int = Field(default=3600, alias="PRESIGNED_URL_TTL_SECONDS")
    event_ttl_seconds: int = Field(default=604800, alias="EVENT_TTL_SECONDS")
    max_chunk_retries: int = Field(default=3, alias="MAX_CHUNK_RETRIES")

    @field_validator("daemon_env", mode="before")
    @classmethod
    def _normalize_daemon_env(cls, value: object) -> object:
        if value is None:
            return "development"
        if isinstance(value, str):
            cleaned = value.strip().lower()
            return cleaned or "development"
        return value

    @field_validator("docs_enabled", "coordinator_async_dispatch", "max_upload_size_bytes", mode="before")
    @classmethod
    def _normalize_optional_bool(cls, value: object) -> object:
        if isinstance(value, str) and value.strip() == "":
            return None
        return value

    @field_validator("orchestrator_role", mode="before")
    @classmethod
    def _normalize_orchestrator_role(cls, value: object) -> object:
        if value is None:
            return "all"
        if isinstance(value, str):
            cleaned = value.strip().lower()
            return cleaned or "all"
        return value

    @property
    def is_production(self) -> bool:
        return self.daemon_env == "production"

    @property
    def effective_mongo_uri(self) -> str:
        val = (self.mongo_uri or "").strip()
        if val:
            return val
        return "" if self.is_production else "mongodb://localhost:27017"

    @property
    def effective_redis_url(self) -> str:
        val = (self.redis_url or "").strip()
        if val:
            return val
        return "" if self.is_production else "redis://localhost:6379/0"

    @property
    def effective_rabbitmq_url(self) -> str:
        val = (self.rabbitmq_url or "").strip()
        if val:
            return val
        return "" if self.is_production else "amqp://guest:guest@localhost:5672/"

    @property
    def effective_minio_url(self) -> str:
        val = (self.minio_url or "").strip()
        if val:
            return val
        return "" if self.is_production else "http://localhost:9090"

    @property
    def effective_minio_public_url(self) -> str:
        val = (self.minio_public_url or "").strip()
        if val:
            return val
        return self.effective_minio_url

    @property
    def effective_minio_access_key(self) -> str:
        val = (self.minio_access_key or "").strip()
        if val:
            return val
        return "" if self.is_production else "Gaurav"

    @property
    def effective_minio_secret_key(self) -> str:
        val = (self.minio_secret_key or "").strip()
        if val:
            return val
        return "" if self.is_production else "password123"

    @property
    def effective_cors_origins(self) -> List[str]:
        raw = (self.cors_origins_raw or "").strip()
        if not raw:
            return [] if self.is_production else ["*"]
        if raw.startswith("["):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [str(item).strip() for item in parsed if str(item).strip()]
            except Exception:
                pass
        return [item.strip() for item in raw.split(",") if item.strip()]

    @property
    def effective_docs_enabled(self) -> bool:
        if self.docs_enabled is not None:
            return self.docs_enabled
        return not self.is_production

    @property
    def effective_coordinator_async(self) -> bool:
        if self.coordinator_async_dispatch is not None:
            return self.coordinator_async_dispatch
        return self.orchestrator_role == "api"

    @property
    def effective_job_token_secret(self) -> str:
        if self.job_token_secret and self.job_token_secret.strip():
            return self.job_token_secret.strip()
        if self.api_auth_token and self.api_auth_token.strip():
            return self.api_auth_token.strip()
        return _PROCESS_JOB_TOKEN_SECRET

    @property
    def effective_jwt_secret(self) -> str:
        if self.jwt_secret_key and self.jwt_secret_key.strip():
            return self.jwt_secret_key.strip()
        if self.job_token_secret and self.job_token_secret.strip():
            return self.job_token_secret.strip()
        return _PROCESS_JOB_TOKEN_SECRET

    @property
    def effective_frontend_url(self) -> str:
        raw = (self.frontend_url or "").strip().rstrip("/")
        if raw:
            return raw
        return "" if self.is_production else "http://localhost:5555"

    @property
    def effective_max_upload_size_bytes(self) -> int:
        """Return Render-safe 250 MB upload cap in production unless explicitly overridden."""
        if self.max_upload_size_bytes is not None:
            val = self.max_upload_size_bytes
            if val > 0:
                return val
        if self.is_production:
            return 250 * 1024 * 1024
        return 2 * 1024 * 1024 * 1024

    @property
    def effective_google_redirect_uri(self) -> str:
        raw = (self.google_redirect_uri or "").strip()
        if raw:
            return raw
        return "" if self.is_production else "http://localhost:8000/api/v1/auth/google/callback"


_cached_settings: Optional[Settings] = None
_cached_env_snapshot: Optional[Tuple[Tuple[str, str], ...]] = None


def reset_settings_cache() -> None:
    """Clear the cached Settings instance so subsequent calls re-read environment variables."""
    global _cached_settings, _cached_env_snapshot
    _cached_settings = None
    _cached_env_snapshot = None


def get_settings(force_reload: bool = False) -> Settings:
    """Return cached Settings, reloading automatically if os.environ changed or force_reload=True."""
    global _cached_settings, _cached_env_snapshot
    env_snapshot = tuple(sorted(os.environ.items()))
    if force_reload or _cached_settings is None or env_snapshot != _cached_env_snapshot:
        _cached_settings = Settings()
        _cached_env_snapshot = env_snapshot
    return _cached_settings


def validate_production_settings(settings: Optional[Settings] = None) -> List[str]:
    """Validate mandatory production secrets and fail fast with RuntimeError if misconfigured."""
    active = settings or get_settings()
    if active.daemon_env != "production":
        return []

    errors: List[str] = []

    minio_access = active.effective_minio_access_key
    if not minio_access or minio_access in _DEFAULT_MINIO_ACCESS_KEYS:
        errors.append("MINIO_ACCESS_KEY must be set to a non-default credential")

    minio_secret = active.effective_minio_secret_key
    if not minio_secret or minio_secret in _DEFAULT_MINIO_SECRET_KEYS:
        errors.append("MINIO_SECRET_KEY must be set to a non-default credential")

    rabbitmq_url = active.effective_rabbitmq_url
    if not rabbitmq_url:
        errors.append("RABBITMQ_URL must be set")
    elif "guest:guest@" in rabbitmq_url:
        errors.append("RABBITMQ_URL must not use default guest:guest credentials")

    if not active.effective_mongo_uri:
        errors.append("MONGO_URI must be set")

    if not active.effective_redis_url:
        errors.append("REDIS_URL must be set")

    if not active.effective_minio_url:
        errors.append("MINIO_URL must be set")

    api_token = (active.api_auth_token or "").strip()
    if len(api_token) < 16 or "CHANGE_ME" in api_token.upper():
        errors.append("API_AUTH_TOKEN must be set and at least 16 characters")

    worker_token = (active.worker_auth_token or "").strip()
    if len(worker_token) < 16 or "CHANGE_ME" in worker_token.upper():
        errors.append("WORKER_AUTH_TOKEN must be set and at least 16 characters")

    jwt_secret = (active.jwt_secret_key or "").strip()
    if len(jwt_secret) < 32 or "CHANGE_ME" in jwt_secret.upper():
        errors.append("JWT_SECRET_KEY must be set to a non-placeholder secret of at least 32 characters")

    job_token_secret = (active.job_token_secret or "").strip()
    if len(job_token_secret) < 32 or "CHANGE_ME" in job_token_secret.upper():
        errors.append("JOB_TOKEN_SECRET must be set to a non-placeholder secret of at least 32 characters")

    frontend_url = (active.effective_frontend_url or "").strip()
    if not frontend_url or "localhost" in frontend_url.lower() or "127.0.0.1" in frontend_url:
        errors.append("FRONTEND_URL must be set to a non-localhost production origin")

    cors_origins = active.effective_cors_origins
    if not cors_origins or "*" in cors_origins:
        errors.append("CORS_ORIGINS must define explicit origins and cannot contain '*'")

    if errors:
        raise RuntimeError("Production configuration validation failed: " + "; ".join(errors))

    return []
