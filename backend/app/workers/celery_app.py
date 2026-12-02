"""Celery application + beat schedule for scans and backfills."""
from __future__ import annotations

import logging

from celery import Celery
from celery.signals import setup_logging
from zollo_platform.observability import configure_logging

from app.config import settings

celery_app = Celery("tabula", broker=settings.redis_url, backend=settings.redis_url)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    result_expires=3600,
    # Fail fast when the API publishes and Redis is down (dispatch.py logs it).
    broker_connection_timeout=3,
    # API-based work goes to `default`; browser collection and lookups go to
    # `browser` (see dispatch.queue_for), served by the browser worker.
    task_default_queue="default",
    # Browser tasks are slow; don't let one process hoard several of them.
    worker_prefetch_multiplier=1,
    # Every tick, queue the accounts that are due for a scan, and any backfill
    # that is pending or looks abandoned.
    beat_schedule={
        "schedule-due-work": {
            "task": "app.workers.tasks.schedule_due_work",
            "schedule": float(settings.scheduler_tick_seconds),
        }
    },
)


@setup_logging.connect
def _json_logs(loglevel: int | str | None = None, **_: object) -> None:
    """Worker and beat log JSON lines to stdout like the API, instead of Celery's format
    (still at the --loglevel they were started with)."""
    if isinstance(loglevel, int):
        loglevel = logging.getLevelName(loglevel)
    configure_logging("tabula-worker", level=loglevel or "INFO")


celery_app.autodiscover_tasks(["app.workers"])

from app.workers import tasks  # noqa: E402,F401  (register tasks)
