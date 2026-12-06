"""System settings (admins) and the tracking options every user needs."""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_admin, get_current_user
from app.core.errors import Invalid
from app.db import get_db
from app.models.platform import PLATFORM_LABELS, Platform
from app.models.system_settings import SystemSettings
from app.models.user import User
from app.platforms import scrapfly
from app.platforms.base import PlatformError
from app.schemas.settings import (
    PlatformOption,
    ScrapflyAccountRead,
    ScrapflyUsageRead,
    SystemSettingsRead,
    SystemSettingsUpdate,
    TrackingOptions,
)
from app.services import scrapfly_budget, settings_service

router = APIRouter(tags=["settings"])


async def _read(db: AsyncSession, row: SystemSettings) -> SystemSettingsRead:
    creds = settings_service.platform_credentials(row)
    usage = await scrapfly_budget.current_usage(db)
    return SystemSettingsRead(
        allow_registration=row.allow_registration,
        enabled_platforms=[Platform(p) for p in row.enabled_platforms],
        min_scan_interval_minutes=row.min_scan_interval_minutes,
        default_scan_interval_minutes=row.default_scan_interval_minutes,
        max_trackings_per_user=row.max_trackings_per_user,
        backfill_max_posts=row.backfill_max_posts,
        credentials=settings_service.credential_sources(row),
        credential_values={
            k: creds[k] for k, secret in settings_service.CREDENTIAL_FIELDS.items() if not secret
        },
        platform_sources={p: settings_service.platform_source(row, p) for p in Platform},
        browser_platforms=list(settings_service.BROWSER_PLATFORMS),
        public_platforms=list(settings_service.PUBLIC_PLATFORMS),
        archive_platforms=list(settings_service.ARCHIVE_PLATFORMS),
        scrapfly_platforms=list(settings_service.SCRAPFLY_PLATFORMS),
        browser_page_interval_seconds=row.browser_page_interval_seconds,
        browser_daily_page_cap=row.browser_daily_page_cap,
        public_request_interval_seconds=row.public_request_interval_seconds,
        scrapfly_monthly_credit_budget=row.scrapfly_monthly_credit_budget,
        scrapfly_max_request_cost=row.scrapfly_max_request_cost,
        scrapfly_unblocker=row.scrapfly_unblocker,
        scrapfly_residential=row.scrapfly_residential,
        scrapfly_usage=ScrapflyUsageRead(
            period=scrapfly_budget.period_of(datetime.now(UTC)),
            credits_used=usage.credits_used if usage else 0,
            requests=usage.requests if usage else 0,
            account_remaining=usage.account_remaining if usage else None,
            account_remaining_at=usage.account_remaining_at if usage else None,
            updated_at=usage.updated_at if usage else None,
        ),
    )


@router.get("/settings", response_model=SystemSettingsRead, operation_id="get_system_settings")
async def get_system_settings(
    _: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)
) -> SystemSettingsRead:
    return await _read(db, await settings_service.get(db))


@router.patch(
    "/settings", response_model=SystemSettingsRead, operation_id="update_system_settings"
)
async def update_system_settings(
    payload: SystemSettingsUpdate,
    _: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
) -> SystemSettingsRead:
    changes = payload.model_dump(exclude_unset=True, exclude={"credentials"})
    row = await settings_service.update(db, changes, payload.credentials)
    return await _read(db, row)


@router.get(
    "/settings/scrapfly-account",
    response_model=ScrapflyAccountRead,
    operation_id="get_scrapfly_account",
)
async def get_scrapfly_account(
    _: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)
) -> ScrapflyAccountRead:
    """Check the Scrapfly key and the account's credits (costs no credits)."""
    row = await settings_service.get(db)
    key = settings_service.platform_credentials(row)["scrapfly_api_key"]
    try:
        info = await scrapfly.account_info(key)
    except PlatformError as exc:
        raise Invalid(str(exc)) from exc
    if info.get("remaining") is not None:
        await scrapfly_budget.CreditBudget(db, row.scrapfly_monthly_credit_budget).record_remaining(
            info["remaining"]
        )
    return ScrapflyAccountRead(**info)


@router.get("/options", response_model=TrackingOptions, operation_id="get_tracking_options")
async def get_tracking_options(
    _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> TrackingOptions:
    """Platforms users may track and the scan-frequency limits."""
    row = await settings_service.get(db)
    return TrackingOptions(
        platforms=[
            PlatformOption(
                value=p,
                label=PLATFORM_LABELS[p],
                enabled=p.value in row.enabled_platforms,
                configured=await settings_service.platform_ready(db, row, p),
            )
            for p in Platform
        ],
        min_scan_interval_minutes=row.min_scan_interval_minutes,
        default_scan_interval_minutes=row.default_scan_interval_minutes,
        max_trackings_per_user=row.max_trackings_per_user,
    )
