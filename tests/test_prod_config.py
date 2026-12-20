import asyncio
import importlib.util
import os
import sys

import pytest
from fastapi.testclient import TestClient

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))

from core.config import (
    Settings,
    get_settings,
    reset_settings_cache,
    validate_production_settings,
)


_ENV_KEYS = (
    "DAEMON_ENV",
    "MONGO_URI",
    "MONGO_DB_NAME",
    "REDIS_URL",
    "RABBITMQ_URL",
    "RABBITMQ_HEARTBEAT",
    "MINIO_URL",
    "MINIO_PUBLIC_URL",
    "MINIO_ACCESS_KEY",
    "MINIO_SECRET_KEY",
    "MINIO_BUCKET",
    "CORS_ORIGINS",
    "API_AUTH_TOKEN",
    "WORKER_AUTH_TOKEN",
    "JOB_TOKEN_SECRET",
    "JWT_SECRET_KEY",
    "FRONTEND_URL",
    "MAX_UPLOAD_SIZE_BYTES",
    "COORDINATOR_IDLE_POLL_SECONDS",
    "WORKER_PUBLIC_RABBITMQ_URL",
    "EXPOSE_WORKER_COMMAND_TOKEN",
    "DOCS_ENABLED",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    reset_settings_cache()
    yield
    reset_settings_cache()


def test_development_defaults_and_validation():
    settings = get_settings(force_reload=True)
    assert isinstance(settings, Settings)
    assert settings.daemon_env == "development"
    assert settings.is_production is False
    assert settings.effective_mongo_uri == "mongodb://localhost:27017"
    assert settings.effective_redis_url == "redis://localhost:6379/0"
    assert settings.effective_rabbitmq_url == "amqp://guest:guest@localhost:5672/"
    assert settings.effective_minio_url == "http://localhost:9090"
    assert settings.effective_minio_public_url == "http://localhost:9090"
    assert settings.effective_minio_access_key == "Gaurav"
    assert settings.effective_minio_secret_key == "password123"
    assert settings.effective_cors_origins == ["*"]
    assert settings.effective_docs_enabled is True
    assert validate_production_settings(settings) == []


def test_production_missing_secrets_fails_fast(monkeypatch):
    monkeypatch.setenv("DAEMON_ENV", "production")
    for k in ("JWT_SECRET_KEY", "JOB_TOKEN_SECRET", "FRONTEND_URL"):
        monkeypatch.setenv(k, "")
    settings = get_settings(force_reload=True)
    assert settings.is_production is True
    assert settings.effective_docs_enabled is False
    assert settings.effective_cors_origins == []

    with pytest.raises(RuntimeError) as exc_info:
        validate_production_settings(settings)

    msg = str(exc_info.value)
    for expected_key in (
        "MINIO_ACCESS_KEY",
        "MINIO_SECRET_KEY",
        "RABBITMQ_URL",
        "MONGO_URI",
        "REDIS_URL",
        "MINIO_URL",
        "API_AUTH_TOKEN",
        "WORKER_AUTH_TOKEN",
        "JWT_SECRET_KEY",
        "JOB_TOKEN_SECRET",
        "FRONTEND_URL",
        "CORS_ORIGINS",
    ):
        assert expected_key in msg


@pytest.mark.parametrize("bad_access", ["Gaurav", "minioadmin"])
@pytest.mark.parametrize("bad_secret", ["password123", "minioadmin"])
def test_production_rejects_default_creds_wildcard_cors_and_short_tokens(
    monkeypatch, bad_access, bad_secret
):
    monkeypatch.setenv("DAEMON_ENV", "production")
    monkeypatch.setenv("MONGO_URI", "mongodb://mongo:27017")
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("RABBITMQ_URL", "amqp://guest:guest@rabbitmq:5672/")
    monkeypatch.setenv("MINIO_URL", "http://minio:9000")
    monkeypatch.setenv("MINIO_ACCESS_KEY", bad_access)
    monkeypatch.setenv("MINIO_SECRET_KEY", bad_secret)
    monkeypatch.setenv("API_AUTH_TOKEN", "short-token")
    monkeypatch.setenv("WORKER_AUTH_TOKEN", "tiny")
    monkeypatch.setenv("CORS_ORIGINS", "*")

    settings = get_settings(force_reload=True)
    with pytest.raises(RuntimeError) as exc_info:
        validate_production_settings(settings)

    msg = str(exc_info.value)
    assert "MINIO_ACCESS_KEY" in msg
    assert "MINIO_SECRET_KEY" in msg
    assert "RABBITMQ_URL" in msg
    assert "API_AUTH_TOKEN" in msg
    assert "WORKER_AUTH_TOKEN" in msg
    assert "CORS_ORIGINS" in msg


def test_production_valid_config_and_cors_parsing(monkeypatch):
    monkeypatch.setenv("DAEMON_ENV", "production")
    monkeypatch.setenv("MONGO_URI", "mongodb://prod-user:strong@mongo:27017/daemon_grid")
    monkeypatch.setenv("REDIS_URL", "redis://:strong@redis:6379/0")
    monkeypatch.setenv("RABBITMQ_URL", "amqp://daemon_prod:strong@rabbitmq:5672/")
    monkeypatch.setenv("MINIO_URL", "http://minio:9000")
    monkeypatch.setenv("MINIO_PUBLIC_URL", "https://minio.example.com")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "prod_minio_access_key")
    monkeypatch.setenv("MINIO_SECRET_KEY", "prod_minio_secret_key_987654")
    monkeypatch.setenv("API_AUTH_TOKEN", "api_prod_token_1234567890")
    monkeypatch.setenv("WORKER_AUTH_TOKEN", "worker_prod_token_1234567890")
    monkeypatch.setenv("JWT_SECRET_KEY", "jwt_prod_secret_key_at_least_32_characters_long")
    monkeypatch.setenv("JOB_TOKEN_SECRET", "job_prod_hmac_secret_at_least_32_characters_long")
    monkeypatch.setenv("FRONTEND_URL", "https://app.example.com")
    monkeypatch.setenv("CORS_ORIGINS", "https://app.example.com, https://admin.example.com")

    settings = get_settings(force_reload=True)
    assert validate_production_settings(settings) == []
    assert settings.effective_docs_enabled is False
    assert settings.effective_minio_public_url == "https://minio.example.com"
    assert settings.effective_cors_origins == [
        "https://app.example.com",
        "https://admin.example.com",
    ]

    monkeypatch.setenv("CORS_ORIGINS", '["https://json.example.com"]')
    monkeypatch.setenv("DOCS_ENABLED", "true")
    settings_json = get_settings(force_reload=True)
    assert validate_production_settings(settings_json) == []
    assert settings_json.effective_cors_origins == ["https://json.example.com"]
    assert settings_json.effective_docs_enabled is True


def _load_orchestrator_main():
    main_path = os.path.join(BASE_DIR, "orchestrator", "main.py")
    spec = importlib.util.spec_from_file_location("orchestrator_main_test", main_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_main_lifespan_fails_fast_in_production_and_gates_docs(monkeypatch):
    main_mod = _load_orchestrator_main()

    monkeypatch.setenv("DAEMON_ENV", "production")
    reset_settings_cache()

    async def _never_called():
        raise AssertionError("connect_to_mongo should not run when production validation fails")

    monkeypatch.setattr(main_mod, "connect_to_mongo", _never_called)

    async def _run_lifespan():
        async with main_mod.lifespan(main_mod.app):
            pass

    with pytest.raises(RuntimeError, match="Production configuration validation failed"):
        asyncio.run(_run_lifespan())

    # Also verify /docs exposure is disabled at boot when DAEMON_ENV=production
    monkeypatch.setenv("MONGO_URI", "mongodb://prod:pw@mongo:27017")
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("RABBITMQ_URL", "amqp://prod:pw@rabbitmq:5672/")
    monkeypatch.setenv("MINIO_URL", "http://minio:9000")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "prod_access_key")
    monkeypatch.setenv("MINIO_SECRET_KEY", "prod_secret_key_1234")
    monkeypatch.setenv("API_AUTH_TOKEN", "api_prod_token_1234567890")
    monkeypatch.setenv("WORKER_AUTH_TOKEN", "worker_prod_token_1234567890")
    monkeypatch.setenv("JWT_SECRET_KEY", "jwt_prod_secret_key_at_least_32_characters_long")
    monkeypatch.setenv("JOB_TOKEN_SECRET", "job_prod_hmac_secret_at_least_32_characters_long")
    monkeypatch.setenv("FRONTEND_URL", "https://app.example.com")
    monkeypatch.setenv("CORS_ORIGINS", "https://app.example.com")
    reset_settings_cache()

    prod_main = _load_orchestrator_main()
    assert prod_main.app.docs_url is None
    assert prod_main.app.openapi_url is None
    client = TestClient(prod_main.app, raise_server_exceptions=False)
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
