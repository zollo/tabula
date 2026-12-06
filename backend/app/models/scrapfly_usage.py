"""Scrapfly credits Tabula spent, per calendar month (UTC)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class ScrapflyUsage(Base):
    __tablename__ = "scrapfly_usage"

    # "2026-12"
    period: Mapped[str] = mapped_column(String(7), primary_key=True)
    # Credits charged this month. A request reserves its worst-case cost before
    # it is sent and is settled to what Scrapfly billed once it answers (see
    # services/scrapfly_budget.py), so concurrent workers can't overspend.
    credits_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    requests: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # The account's remaining credits, as Scrapfly last reported them.
    account_remaining: Mapped[int | None] = mapped_column(Integer, nullable=True)
    account_remaining_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
