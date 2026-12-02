"""Database engine, session factory, and the declarative base (zollo_platform.db)."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from zollo_platform.db import Database, session_factory

from app.config import settings

# NullPool when DB_NULL_POOL is set (tests) and always for SQLite.
database = Database(settings.database_url, null_pool=settings.db_null_pool)
engine = database.engine
AsyncSessionLocal = database.sessions
# FastAPI dependency yielding a database session.
get_db = database.get_db


def create_worker_engine() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """A short-lived engine + sessionmaker for Celery tasks.

    Celery runs each task in a fresh ``asyncio.run`` loop. A pooled connection is bound
    to the loop that created it, so reusing the app's shared engine across loops raises
    "attached to a different loop". The worker engine uses ``NullPool``; the caller
    disposes it per run.
    """
    worker_engine = database.worker_engine()
    return worker_engine, session_factory(worker_engine)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""
