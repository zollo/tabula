"""A monthly Scrapfly credit budget shared by every worker and the API.

Scrapfly bills each request in API credits (1 for a datacenter IP, 25 for a
residential one, +5 for browser rendering, more if the Unblocker escalates), and
the free plan is 1,000 credits a month. Before each request, `reserve` charges
its worst-case cost to the month's row with a conditional UPDATE, so concurrent
workers can't spend past the budget; `settle` then corrects the charge to what
Scrapfly reports it billed (`X-Scrapfly-Api-Cost`). A request that never got an
answer keeps its reserved cost: overcounting is the safe side.

When the budget or the account itself is spent, `reserve` raises
`BudgetExhausted`, which the scanner treats like any other throttle: scans and
backfills wait instead of failing.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.scrapfly_usage import ScrapflyUsage
from app.platforms.base import BudgetExhausted

# How long to wait before trying again when Scrapfly says the account is out.
ACCOUNT_EMPTY_RETRY = timedelta(hours=6)
# How often a spent budget is checked again (free: no request is sent), so a
# budget an admin raises takes effect without waiting for the next month.
BUDGET_RECHECK = timedelta(hours=6)


def _aware(dt: datetime) -> datetime:
    # SQLite hands back naive datetimes.
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def period_of(now: datetime) -> str:
    return f"{now.year:04d}-{now.month:02d}"


def next_period_start(now: datetime) -> datetime:
    year, month = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
    return datetime(year, month, 1, tzinfo=UTC)


class CreditBudget:
    def __init__(self, db: AsyncSession, monthly_budget: int, *, now=None):
        self.db = db
        self.monthly_budget = monthly_budget
        self._now = now or (lambda: datetime.now(UTC))

    async def _ensure(self, period: str) -> ScrapflyUsage | None:
        row = await self.db.get(ScrapflyUsage, period, populate_existing=True)
        if row is None:
            try:
                async with self.db.begin_nested():
                    self.db.add(ScrapflyUsage(period=period, credits_used=0, requests=0))
            except IntegrityError:
                pass  # another worker created it first
            row = await self.db.get(ScrapflyUsage, period, populate_existing=True)
        return row

    async def reserve(self, estimate: int) -> str:
        """Charge `estimate` credits to this month, or raise BudgetExhausted.

        Returns the period charged, for `settle`. Commits, so other workers see it.
        """
        now = self._now()
        period = period_of(now)
        row = await self._ensure(period)
        # A stale figure is retried once in a while: the account may have renewed.
        fresh = row is not None and row.account_remaining_at is not None and (
            _aware(row.account_remaining_at) > now - ACCOUNT_EMPTY_RETRY
        )
        if fresh and row.account_remaining is not None:
            if row.account_remaining < estimate:
                await self.db.commit()
                raise BudgetExhausted(
                    f"The Scrapfly account has {row.account_remaining} credits left "
                    f"(a request may cost {estimate})",
                    now + ACCOUNT_EMPTY_RETRY,
                )
        result = await self.db.execute(
            update(ScrapflyUsage)
            .where(
                ScrapflyUsage.period == period,
                ScrapflyUsage.credits_used + estimate <= self.monthly_budget,
            )
            .values(credits_used=ScrapflyUsage.credits_used + estimate, updated_at=now)
        )
        await self.db.commit()
        if not result.rowcount:
            raise BudgetExhausted(
                f"Tabula's Scrapfly budget of {self.monthly_budget} credits for {period} "
                "is spent (raise it under Settings → Collection sources)",
                min(next_period_start(now), now + BUDGET_RECHECK),
            )
        return period

    async def settle(
        self, period: str, estimate: int, billed: int | None, remaining: int | None
    ) -> None:
        """Replace the reserved `estimate` with what Scrapfly billed (if it said)."""
        values: dict = {
            "requests": ScrapflyUsage.requests + 1,
            "updated_at": self._now(),
        }
        if billed is not None:
            values["credits_used"] = ScrapflyUsage.credits_used + (billed - estimate)
        if remaining is not None:
            values["account_remaining"] = remaining
            values["account_remaining_at"] = values["updated_at"]
        await self.db.execute(
            update(ScrapflyUsage).where(ScrapflyUsage.period == period).values(values)
        )
        await self.db.commit()

    async def refund(self, period: str, estimate: int) -> None:
        """The request never reached Scrapfly: give the reservation back."""
        await self.db.execute(
            update(ScrapflyUsage)
            .where(ScrapflyUsage.period == period)
            .values(credits_used=ScrapflyUsage.credits_used - estimate)
        )
        await self.db.commit()

    async def record_remaining(self, remaining: int) -> None:
        """Store the account's remaining credits (from the free /account call)."""
        now = self._now()
        period = period_of(now)
        await self._ensure(period)
        await self.db.execute(
            update(ScrapflyUsage)
            .where(ScrapflyUsage.period == period)
            .values(account_remaining=remaining, account_remaining_at=now, updated_at=now)
        )
        await self.db.commit()


async def current_usage(db: AsyncSession, now: datetime | None = None) -> ScrapflyUsage | None:
    period = period_of(now or datetime.now(UTC))
    return (
        await db.execute(select(ScrapflyUsage).where(ScrapflyUsage.period == period))
    ).scalar_one_or_none()


async def check_account(db: AsyncSession, cfg) -> dict:
    """The Scrapfly account's plan and credits (a free call); stores the balance."""
    from app.core.errors import Invalid
    from app.platforms import scrapfly
    from app.platforms.base import PlatformError
    from app.services import settings_service

    key = settings_service.platform_credentials(cfg)["scrapfly_api_key"]
    try:
        info = await scrapfly.account_info(key)
    except PlatformError as exc:
        raise Invalid(str(exc)) from exc
    if info.get("remaining") is not None:
        await CreditBudget(db, cfg.scrapfly_monthly_credit_budget).record_remaining(
            info["remaining"]
        )
    return info
