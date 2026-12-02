"""Liveness/readiness endpoints and build info."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from zollo_platform.health import health_router

from app.api.deps import get_current_user
from app.config import settings
from app.db import get_db
from app.models.user import User
from app.schemas.meta import BuildInfo

router = APIRouter(tags=["health"])
# GET /health (liveness) and GET /health/ready (database), the same in every Zollo app.
# The probes take this router's "health" tag.
router.include_router(health_router(get_db, env=settings.env, tags=[]))


@router.get("/build-info", response_model=BuildInfo, tags=["meta"], operation_id="build_info")
async def build_info(_: User = Depends(get_current_user)) -> BuildInfo:
    """Current build plus the URLs integrations need. Requires authentication."""
    base = settings.public_url.rstrip("/")
    return BuildInfo(
        version=settings.app_version,
        git_commit=settings.git_commit,
        build_time=settings.build_time,
        environment=settings.env,
        public_url=base,
        api_docs_url=f"{base}/docs",
        openapi_url=f"{base}/openapi.json",
    )
