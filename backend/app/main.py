"""Tabula FastAPI application: REST API at /api, MCP at /mcp."""
from __future__ import annotations

import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from zollo_platform.errors import install_error_handler
from zollo_platform.mcp import MCP_PATH
from zollo_platform.observability import install_observability

from app.api.routes import api_router
from app.config import settings
from app.db import AsyncSessionLocal
from app.mcp_server import create_mcp
from app.models.user import UserRole
from app.services import user_service

logger = logging.getLogger("tabula")

DESCRIPTION = """\
Tabula archives the posts of social media accounts (X, Bluesky, Reddit) that
its users choose to track, and lets them browse and export the archive.

* Authenticate with `Authorization: Bearer <token>`: a session token from
  `POST /api/auth/login` or Google sign-in, or a personal API key (`tabula_…`,
  created under Account → AI tools).
* The same operations are **MCP tools** over streamable HTTP at `/mcp`
  (authenticate with an API key).
* Self-registered users must be enabled by an admin before they can track.
"""


async def _bootstrap_admin() -> None:
    """Create the initial admin account if it does not exist yet."""
    async with AsyncSessionLocal() as db:
        if await user_service.get_by_email(db, settings.bootstrap_admin_email):
            return
        password = settings.bootstrap_admin_password or secrets.token_urlsafe(12)
        await user_service.create_user(
            db,
            email=settings.bootstrap_admin_email,
            password=password,
            display_name="Admin",
            role=UserRole.admin,
        )
        if settings.bootstrap_admin_password:
            logger.info("Bootstrapped admin %s", settings.bootstrap_admin_email)
        else:
            logger.warning(
                "Bootstrapped admin %s with generated password %s "
                "(set BOOTSTRAP_ADMIN_PASSWORD to choose one)",
                settings.bootstrap_admin_email,
                password,
            )


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    try:
        await _bootstrap_admin()
    except Exception:  # noqa: BLE001
        # Don't crash the API if bootstrap fails (e.g. migrations not yet run).
        logger.exception("Admin bootstrap failed; continuing")
    async with mcp.lifespan():
        yield


app = FastAPI(
    title="Tabula",
    description=DESCRIPTION,
    version=settings.app_version,
    lifespan=lifespan,
)
mcp = create_mcp(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# JSON logs with request ids, Prometheus metrics at /metrics; ?key= is redacted.
install_observability(app, service="tabula")
install_error_handler(app)

app.include_router(api_router)
mcp.mount()


@app.get("/", include_in_schema=False)
async def root() -> dict:
    return {"name": "Tabula", "version": app.version, "docs": "/docs", "mcp": MCP_PATH}
