"""Smoke test: the FastAPI app builds, its schema generates, and the worker imports."""
from __future__ import annotations


def test_app_and_openapi_build():
    from app.main import app

    assert app.title == "Tabula"
    paths = app.openapi()["paths"]
    assert "/api/health" in paths
    assert "/api/trackings" in paths
    assert "/api/accounts/{account_id}/export" in paths
    assert "/api/settings" in paths
    # Starting Google sign-in works anonymously; only linking needs a session.
    assert {} in paths["/api/auth/google/authorize"]["post"]["security"]


def test_worker_registers_tasks():
    from app.workers.celery_app import celery_app

    names = set(celery_app.tasks)
    assert {
        "app.workers.tasks.schedule_due_work",
        "app.workers.tasks.scan_account",
        "app.workers.tasks.backfill_account",
    } <= names
    assert "schedule-due-work" in celery_app.conf.beat_schedule


def test_production_refuses_placeholder_secret():
    import pytest
    from pydantic import ValidationError

    from app.config import Settings

    with pytest.raises(ValidationError):
        Settings(TABULA_ENV="production", SECRET_KEY="change-me")
    assert Settings(TABULA_ENV="production", SECRET_KEY="x" * 64).env == "production"


def test_metrics_label_full_route_templates(client):
    """Prometheus /metrics labels requests by their full route template (with /api)."""
    client.get("/api/accounts/00000000-0000-0000-0000-000000000000")
    metrics = client.get("/metrics").text
    assert 'route="/api/accounts/{account_id}"' in metrics


def test_secrets_saved_before_the_platform_switch_stay_readable():
    """Credentials encrypted with Tabula's own Fernet key (before zollo-platform) still
    decrypt, and an unreadable one still raises SecretDecryptionError."""
    import base64
    import hashlib

    import pytest
    from cryptography.fernet import Fernet

    from app.config import settings
    from app.core.security import SecretDecryptionError, decrypt_secret, encrypt_secret

    digest = hashlib.sha256(f"tabula-secret:{settings.secret_key}".encode()).digest()
    legacy = Fernet(base64.urlsafe_b64encode(digest)).encrypt(b"bearer-token").decode()
    assert decrypt_secret(legacy) == "bearer-token"
    assert decrypt_secret(encrypt_secret("x")) == "x"
    with pytest.raises(SecretDecryptionError):
        decrypt_secret("not-a-token")


def test_worker_logs_json():
    """Celery's setup_logging hook routes worker and beat logs through the JSON handler."""
    import logging

    from celery.signals import setup_logging

    from app.workers import celery_app  # noqa: F401  (connects the hook)

    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    try:
        setup_logging.send(sender=None, loglevel=logging.WARNING)
        assert root.handlers[0].formatter.service == "tabula-worker"
        assert root.level == logging.WARNING
    finally:
        root.handlers = saved_handlers
        root.setLevel(saved_level)
