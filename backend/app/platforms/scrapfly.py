"""X (Twitter) through the Scrapfly web scraping API (https://scrapfly.io).

Scrapfly loads `https://x.com/<handle>` in its own cloud browser and returns the
background (XHR) requests the page made. Tabula reads the same GraphQL JSON the
browser source does (`UserByScreenName` for the profile, `UserTweets` for the
timeline) and parses it with the browser source's code, so there's no HTML
scraping. No X login is involved: this only sees what a signed-out visitor sees,
which is the profile and its most recent timeline page or so. There is no
cursor to walk further back, so a backfill ends after the first page; scans
keep collecting new posts from then on, and posts that scroll off that page
between two scans are missed (the scanner flags a likely gap).

Every request costs credits (see services/scrapfly_budget.py): about 6 on a
datacenter IP, 30 on a residential one, and up to `max_request_cost` when the
Unblocker is on. Each request first reserves its worst case from Tabula's
monthly budget and is settled to the billed amount from `X-Scrapfly-Api-Cost`.
The Unblocker and residential proxies are off unless an admin turns them on.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote

import httpx

from app.models.platform import Platform
from app.platforms.base import (
    Page,
    PlatformError,
    PlatformNotConfigured,
    ProfileInfo,
    ProfileNotFound,
)
from app.platforms.browser.x import parse_timeline, parse_user, timeline_problem

API_URL = "https://api.scrapfly.io"
X_URL = "https://x.com"
# Scrapfly's own read timeout is 155 s; wait a little longer than that.
TIMEOUT_SECONDS = 165
# Seconds between requests across all workers (the free plan runs 5 at once).
REQUEST_INTERVAL_SECONDS = 5
# Pause everyone this long after Scrapfly answers 429 (concurrency or quota).
THROTTLED_HOLD_SECONDS = 10 * 60
# Pause everyone this long after 402 (a payment problem on the account).
PAYMENT_HOLD_SECONDS = 6 * 60 * 60


class Pacer(Protocol):
    async def wait(self) -> None: ...

    async def hold(self, seconds: float): ...


class Budget(Protocol):
    async def reserve(self, estimate: int) -> str: ...

    async def settle(
        self, period: str, estimate: int, billed: int | None, remaining: int | None
    ) -> None: ...

    async def refund(self, period: str, estimate: int) -> None: ...


@dataclass
class ScrapflyOptions:
    unblocker: bool = False
    residential: bool = False
    max_request_cost: int = 40

    @property
    def estimate(self) -> int:
        return estimate_cost(
            unblocker=self.unblocker,
            residential=self.residential,
            max_request_cost=self.max_request_cost,
        )


def estimate_cost(*, unblocker: bool, residential: bool, max_request_cost: int) -> int:
    """Worst-case credits for one rendered page, before response bandwidth.

    Without the Unblocker the price is fixed: proxy (1 or 25) plus rendering (5).
    With it, Scrapfly may upgrade the request up to `max_request_cost`
    (sent as `cost_budget`), so that is what's reserved.
    """
    fixed = (25 if residential else 1) + 5
    return max(fixed, max_request_cost) if unblocker else fixed


def _int(value: str | None) -> int | None:
    try:
        return int(float(value)) if value not in (None, "") else None
    except ValueError:
        return None


def _xhr_bodies(body: dict, fragment: str) -> tuple[bool, list[Any]]:
    """(whether the page made a request matching `fragment`, its parsed JSON bodies)."""
    browser = ((body.get("result") or {}).get("browser_data")) or {}
    calls = browser.get("xhr_call") or browser.get("xhr_calls") or []
    seen = False
    bodies: list[Any] = []
    for call in calls if isinstance(calls, list) else []:
        if not isinstance(call, dict) or fragment not in str(call.get("url", "")):
            continue
        seen = True
        content = (call.get("response") or {}).get("body")
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except ValueError:
                continue
        if isinstance(content, (dict, list)):
            bodies.append(content)
    return seen, bodies


class XScrapflyClient:
    platform = Platform.x

    def __init__(
        self,
        api_key: str,
        budget: Budget,
        pacer: Pacer,
        options: ScrapflyOptions | None = None,
        *,
        api_url: str = API_URL,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        if not api_key:
            raise PlatformNotConfigured("No Scrapfly API key is set (SCRAPFLY_API_KEY)")
        self.api_key = api_key
        self.budget = budget
        self.pacer = pacer
        self.options = options or ScrapflyOptions()
        self.api_url = api_url.rstrip("/")
        self._transport = transport

    def _params(self, url: str, wait_for: str) -> dict[str, str]:
        params = {
            "key": self.api_key,
            "url": url,
            "render_js": "true",
            # Done once the page's own GraphQL call came back.
            "wait_for_selector": f"xhr:{wait_for}",
            "rendering_wait": "2000",
            "country": "us",
            "tags": "tabula",
        }
        if self.options.residential:
            params["proxy_pool"] = "public_residential_pool"
        if self.options.unblocker:
            params["asp"] = "true"
            # Never below the fixed price, or every request would be refused.
            params["cost_budget"] = str(self.options.estimate)
        return params

    async def _scrape(self, url: str, wait_for: str) -> dict:
        """Render `url` through Scrapfly and return its JSON answer."""
        estimate = self.options.estimate
        period = await self.budget.reserve(estimate)
        try:
            await self.pacer.wait()
        except BaseException:
            await self.budget.refund(period, estimate)
            raise
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=self._transport) as c:
                resp = await c.get(f"{self.api_url}/scrape", params=self._params(url, wait_for))
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            await self.budget.refund(period, estimate)
            raise PlatformError(f"Could not reach Scrapfly: {exc}", retryable=True) from exc
        except httpx.HTTPError as exc:
            # It may have been billed: keep the reservation.
            await self.budget.settle(period, estimate, None, None)
            raise PlatformError(f"Scrapfly request failed: {exc}", retryable=True) from exc

        billed = _int(resp.headers.get("x-scrapfly-api-cost"))
        if billed is None and resp.status_code >= 400:
            billed = 0  # refused requests aren't billed
        await self.budget.settle(
            period, estimate, billed, _int(resp.headers.get("x-scrapfly-remaining-api-credit"))
        )
        return await self._check(resp)

    async def _check(self, resp: httpx.Response) -> dict:
        code = resp.headers.get("x-scrapfly-reject-code", "")
        try:
            body = resp.json()
        except ValueError:
            body = None
        message = ""
        if isinstance(body, dict):
            message = str(body.get("message") or ((body.get("result") or {}).get("error") or {})
                          .get("message") or "")
        detail = f"{code or resp.status_code}{': ' + message if message else ''}"
        if resp.status_code == 401:
            raise PlatformNotConfigured(f"Scrapfly rejected the API key ({detail})")
        if resp.status_code == 402:
            await self.pacer.hold(PAYMENT_HOLD_SECONDS)
            raise PlatformError(f"Scrapfly account has a billing problem ({detail})",
                                retryable=True)
        if resp.status_code == 429:
            await self.pacer.hold(THROTTLED_HOLD_SECONDS)
            raise PlatformError(f"Scrapfly throttled the request ({detail})", retryable=True)
        if resp.status_code >= 400:
            # Scrapfly says whether trying again can help; a page X refused
            # (blocked IP) is a retryable upstream error.
            hint = resp.headers.get("x-scrapfly-reject-retryable", "")
            retryable = hint.lower() != "false" if hint else resp.status_code >= 500
            if "COST_BUDGET" in code:
                detail += " (raise the per-request credit cap)"
            raise PlatformError(f"Scrapfly couldn't load the page ({detail})",
                                retryable=retryable)
        if not isinstance(body, dict) or not isinstance(body.get("result"), dict):
            raise PlatformError("Scrapfly returned an unexpected response", retryable=True)
        return body

    async def resolve(self, handle: str) -> ProfileInfo:
        username = handle.strip().lstrip("@")
        body = await self._scrape(f"{X_URL}/{quote(username)}", "UserByScreenName")
        seen, bodies = _xhr_bodies(body, "/UserByScreenName")
        if not seen:
            # Billed, so not retried on its own (scans try again at their interval).
            raise PlatformError(
                "X didn't load the profile through Scrapfly (blocked? try the Unblocker "
                "or residential proxies)"
            )
        profile = parse_user(bodies)
        if profile is None:
            raise ProfileNotFound(f"X account @{username} not found, suspended or protected")
        return profile

    async def fetch_page(self, profile: ProfileInfo, cursor: str | None = None) -> Page:
        if cursor is not None:
            # Signed out, only the newest timeline page is reachable.
            return Page(posts=[], next_cursor=None)
        body = await self._scrape(f"{X_URL}/{quote(profile.handle)}", "UserTweets")
        seen, bodies = _xhr_bodies(body, "/UserTweets")
        # These pages were billed, so a backfill doesn't retry them every half
        # hour (scans try again at their own interval, and see the same page).
        if not seen:
            raise PlatformError(
                "X didn't load the timeline through Scrapfly (blocked? try the Unblocker "
                "or residential proxies)"
            )
        if problem := timeline_problem(bodies):
            raise PlatformError(problem)
        return Page(posts=parse_timeline(bodies, profile), next_cursor=None)


async def account_info(
    api_key: str, *, api_url: str = API_URL, transport: httpx.AsyncBaseTransport | None = None
) -> dict:
    """The account's plan and credit usage from `GET /account` (costs no credits)."""
    if not api_key:
        raise PlatformNotConfigured("No Scrapfly API key is set (SCRAPFLY_API_KEY)")
    try:
        async with httpx.AsyncClient(timeout=30, transport=transport) as c:
            resp = await c.get(f"{api_url.rstrip('/')}/account", params={"key": api_key})
    except httpx.HTTPError as exc:
        raise PlatformError(f"Could not reach Scrapfly: {exc}", retryable=True) from exc
    if resp.status_code == 401:
        raise PlatformNotConfigured("Scrapfly rejected the API key")
    try:
        body = resp.json()
    except ValueError:
        body = None
    if resp.status_code >= 400 or not isinstance(body, dict):
        raise PlatformError(f"Scrapfly account lookup failed ({resp.status_code})",
                            retryable=True)
    sub = body.get("subscription") or {}
    usage = ((sub.get("usage") or {}).get("scrape")) or {}
    period = sub.get("period") or {}
    return {
        "plan": sub.get("plan_name"),
        "period_start": period.get("start"),
        "period_end": period.get("end"),
        "used": _int(str(usage.get("current"))) if usage.get("current") is not None else None,
        "limit": _int(str(usage.get("limit"))) if usage.get("limit") is not None else None,
        "remaining": (
            _int(str(usage.get("remaining"))) if usage.get("remaining") is not None else None
        ),
        "concurrency_limit": usage.get("concurrent_limit"),
    }
