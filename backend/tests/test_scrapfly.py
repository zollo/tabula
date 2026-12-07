"""X through Scrapfly: the credit budget, the client, and the wiring."""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app import platforms
from app.db import AsyncSessionLocal
from app.models.scrapfly_usage import ScrapflyUsage
from app.models.social_account import SocialAccount
from app.platforms import BudgetExhausted, PlatformError, PlatformNotConfigured, ProfileNotFound
from app.platforms.scrapfly import ScrapflyOptions, XScrapflyClient, estimate_cost
from app.services import scan_service
from app.services.scrapfly_budget import CreditBudget, next_period_start

PROFILE = platforms.ProfileInfo(external_id="42", handle="alice", display_name="Alice")
USER = {"data": {"user": {"result": {"__typename": "User", "rest_id": "42",
                                     "core": {"screen_name": "Alice", "name": "Alice A"},
                                     "legacy": {}}}}}


def _tweet(tid: int, author: str = "42") -> dict:
    return {"__typename": "Tweet", "rest_id": str(tid),
            "core": {"user_results": {"result": {"rest_id": author}}},
            "legacy": {"full_text": f"tweet {tid}", "user_id_str": author,
                       "created_at": "Wed Oct 10 20:19:24 +0000 2018"}}


def _timeline(*tweets: dict) -> dict:
    entries = [{"content": {"itemContent": {"tweet_results": {"result": t}}}} for t in tweets]
    return {"data": {"user": {"result": {"timeline": {"timeline": {
        "instructions": [{"type": "TimelineAddEntries", "entries": entries}]}}}}}}


def _page(*calls: tuple[str, dict], cost=6, remaining=900, status=200, **headers):
    body = {"result": {"status_code": 200, "browser_data": {"xhr_call": [
        {"url": f"https://x.com/i/api/graphql/abc/{name}?variables=1",
         "response": {"status": 200, "body": json.dumps(data)}}
        for name, data in calls
    ]}}}
    return httpx.Response(status, json=body, headers={
        "x-scrapfly-api-cost": str(cost), "x-scrapfly-remaining-api-credit": str(remaining),
        **headers})


class FakePacer:
    def __init__(self):
        self.waits = 0
        self.holds: list[float] = []

    async def wait(self):
        self.waits += 1

    async def hold(self, seconds):
        self.holds.append(seconds)


class FakeBudget:
    def __init__(self):
        self.reserved: list[int] = []
        self.settled: list[tuple] = []
        self.refunded: list[int] = []

    async def reserve(self, estimate):
        self.reserved.append(estimate)
        return "2026-12"

    async def settle(self, period, estimate, billed, remaining):
        self.settled.append((estimate, billed, remaining))

    async def refund(self, period, estimate):
        self.refunded.append(estimate)


class Scrapfly:
    """A scripted Scrapfly API: answers requests in order, records them."""

    def __init__(self, *responses: httpx.Response):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responses.pop(0)

    def client(self, budget=None, pacer=None, options=None):
        return XScrapflyClient("sf-key", budget or FakeBudget(), pacer or FakePacer(), options,
                               transport=httpx.MockTransport(self))


def _db(fn):
    async def go():
        async with AsyncSessionLocal() as db:
            return await fn(db)

    return asyncio.run(go())


# ── Cost estimates and the budget ───────────────────────────────────────


def test_cost_estimates():
    assert estimate_cost(unblocker=False, residential=False, max_request_cost=40) == 6
    assert estimate_cost(unblocker=False, residential=True, max_request_cost=40) == 30
    # With the Unblocker, Scrapfly may escalate up to the cap, so reserve the cap.
    assert estimate_cost(unblocker=True, residential=False, max_request_cost=40) == 40
    assert estimate_cost(unblocker=True, residential=True, max_request_cost=10) == 30
    assert next_period_start(datetime(2026, 12, 6, tzinfo=UTC)) == datetime(2027, 1, 1, tzinfo=UTC)


def test_budget_reserves_settles_and_stops(client):
    now = datetime(2026, 12, 6, 12, tzinfo=UTC)

    async def go(db):
        budget = CreditBudget(db, 20, now=lambda: now)
        period = await budget.reserve(6)
        assert period == "2026-12"
        await budget.settle(period, 6, 1, 999)  # billed less than reserved
        await budget.reserve(6)
        await budget.reserve(6)
        await budget.refund(period, 6)  # never reached Scrapfly
        await budget.reserve(6)
        row = await db.get(ScrapflyUsage, "2026-12", populate_existing=True)
        assert (row.credits_used, row.requests, row.account_remaining) == (13, 1, 999)
        with pytest.raises(BudgetExhausted) as exc:
            await budget.reserve(8)  # 13 + 8 > 20
        # Checked again within hours, so a raised budget applies the same day.
        assert exc.value.retry_at == now + timedelta(hours=6)
        await budget.reserve(7)  # exactly fills it
        # Next month starts from zero.
        later = CreditBudget(db, 20, now=lambda: datetime(2027, 1, 1, tzinfo=UTC))
        assert await later.reserve(20) == "2027-01"

    _db(go)


def test_budget_respects_the_account_balance(client):
    now = datetime(2026, 12, 6, 12, tzinfo=UTC)

    async def go(db):
        budget = CreditBudget(db, 1000, now=lambda: now)
        await budget.settle(await budget.reserve(6), 6, 6, 4)  # Scrapfly: 4 left
        with pytest.raises(BudgetExhausted, match="4 credits left"):
            await budget.reserve(6)
        # A request that reports no balance doesn't make the old figure fresh.
        await budget.settle("2026-12", 0, 0, None)
        with pytest.raises(BudgetExhausted):
            await budget.reserve(6)
        # Hours later the figure is stale: one request may find it renewed.
        stale = CreditBudget(db, 1000, now=lambda: now + timedelta(hours=13))
        await stale.reserve(6)

    _db(go)


# ── The client ──────────────────────────────────────────────────────────


def test_resolve_reads_the_profile_and_charges_the_budget():
    sf = Scrapfly(_page(("UserByScreenName", USER), cost=6, remaining=994))
    budget, pacer = FakeBudget(), FakePacer()
    profile = asyncio.run(sf.client(budget, pacer).resolve("@Alice"))
    assert (profile.external_id, profile.handle, profile.display_name) == ("42", "Alice", "Alice A")
    params = sf.requests[0].url.params
    assert sf.requests[0].url.path == "/scrape"
    assert params["url"] == "https://x.com/Alice" and params["key"] == "sf-key"
    assert params["render_js"] == "true" and params["wait_for_selector"] == "xhr:UserByScreenName"
    # Off unless an admin opts in.
    assert "asp" not in params and "proxy_pool" not in params and "cost_budget" not in params
    assert budget.reserved == [6] and budget.settled == [(6, 6, 994)] and pacer.waits == 1


def test_opt_in_unblocker_and_residential_proxies():
    sf = Scrapfly(_page(("UserByScreenName", USER), cost=31))
    budget = FakeBudget()
    options = ScrapflyOptions(unblocker=True, residential=True, max_request_cost=45)
    asyncio.run(sf.client(budget, options=options).resolve("alice"))
    params = sf.requests[0].url.params
    assert params["asp"] == "true" and params["cost_budget"] == "45"
    assert params["proxy_pool"] == "public_residential_pool"
    assert budget.reserved == [45] and budget.settled == [(45, 31, 900)]


def test_unknown_profiles_and_blocked_pages():
    sf = Scrapfly(
        _page(("UserByScreenName", {"data": {"user": {"result": {"__typename":
                                                                  "UserUnavailable"}}}})),
        _page(),  # X never made the call: blocked, not "not found"
    )
    client = sf.client()

    async def go():
        with pytest.raises(ProfileNotFound):
            await client.resolve("ghost")
        with pytest.raises(PlatformError) as exc:
            await client.resolve("alice")
        assert not exc.value.retryable and "blocked" in str(exc.value)

    asyncio.run(go())


def test_fetch_page_reads_the_signed_out_timeline():
    sf = Scrapfly(_page(("UserTweets", _timeline(_tweet(101), _tweet(105), _tweet(7, "99")))))
    client = sf.client()

    async def go():
        page = await client.fetch_page(PROFILE)
        older = await client.fetch_page(PROFILE, "anything")
        return page, older

    page, older = asyncio.run(go())
    assert [p.external_id for p in page.posts] == ["105", "101"]  # newest first, own posts
    assert page.next_cursor is None
    assert sf.requests[0].url.params["wait_for_selector"] == "xhr:UserTweets"
    # No way further back signed out: a backfill ends after one page, at no cost.
    assert older.posts == [] and older.next_cursor is None and len(sf.requests) == 1


def test_scrapfly_errors():
    sf = Scrapfly(
        httpx.Response(401, json={"message": "Invalid API key"}),
        httpx.Response(429, json={"message": "quota"}),
        httpx.Response(422, json={"message": "too expensive"}, headers={
            "x-scrapfly-reject-code": "ERR::SCRAPE::COST_BUDGET_LIMIT",
            "x-scrapfly-reject-retryable": "false"}),
        httpx.Response(422, json={"message": "upstream 403"}, headers={
            "x-scrapfly-reject-code": "ERR::SCRAPE::BAD_UPSTREAM_RESPONSE",
            "x-scrapfly-reject-retryable": "true", "x-scrapfly-api-cost": "0"}),
        _page(("UserTweets", {"errors": [{"message": "Rate limit exceeded"}]})),
    )
    budget, pacer = FakeBudget(), FakePacer()
    client = sf.client(budget, pacer)

    async def go():
        with pytest.raises(PlatformNotConfigured):
            await client.resolve("alice")
        with pytest.raises(PlatformError) as throttled:
            await client.resolve("alice")
        with pytest.raises(PlatformError) as capped:
            await client.resolve("alice")
        with pytest.raises(PlatformError) as upstream:
            await client.resolve("alice")
        with pytest.raises(PlatformError) as x_error:
            await client.fetch_page(PROFILE)
        return throttled.value, capped.value, upstream.value, x_error.value

    throttled, capped, upstream, x_error = asyncio.run(go())
    assert throttled.retryable and pacer.holds == [600]
    assert not capped.retryable and "per-request credit cap" in str(capped)
    assert upstream.retryable
    assert not x_error.retryable and "Rate limit exceeded" in str(x_error)
    # Refused requests aren't billed.
    assert [s[1] for s in budget.settled] == [0, 0, 0, 0, 6]


def test_unreachable_scrapfly_refunds_the_reservation():
    def refuse(request):
        raise httpx.ConnectError("no route")

    budget = FakeBudget()
    client = XScrapflyClient("k", budget, FakePacer(), transport=httpx.MockTransport(refuse))
    with pytest.raises(PlatformError):
        asyncio.run(client.resolve("alice"))
    assert budget.reserved == [6] and budget.refunded == [6] and budget.settled == []


def test_a_key_is_required():
    with pytest.raises(PlatformNotConfigured):
        XScrapflyClient("", FakeBudget(), FakePacer())


# ── Wiring ──────────────────────────────────────────────────────────────


@pytest.fixture
def scrapfly_x(monkeypatch):
    sf = Scrapfly()
    built = []

    def get_scrapfly_client(platform, api_key, budget, pacer, options):
        built.append((api_key, budget, pacer, options))
        return XScrapflyClient(api_key, budget, FakePacer(), options,
                               transport=httpx.MockTransport(sf))

    monkeypatch.setattr(platforms, "get_scrapfly_client", get_scrapfly_client)
    sf.built = built
    return sf


def test_scrapfly_source_settings(client, admin, enabled_user):
    _, headers = enabled_user
    body = client.get("/api/settings", headers=admin).json()
    assert body["scrapfly_platforms"] == ["x"]
    assert body["scrapfly_monthly_credit_budget"] == 800
    assert body["scrapfly_unblocker"] is False and body["scrapfly_residential"] is False
    assert body["scrapfly_usage"]["credits_used"] == 0
    assert body["credentials"]["scrapfly_api_key"] == "unset"
    for platform in ("reddit", "bluesky"):
        bad = {"platform_sources": {platform: "scrapfly"}}
        assert client.patch("/api/settings", headers=admin, json=bad).status_code == 422

    resp = client.patch("/api/settings", headers=admin, json={
        "platform_sources": {"x": "scrapfly"}, "scrapfly_monthly_credit_budget": 500,
        "scrapfly_unblocker": True, "scrapfly_max_request_cost": 35})
    assert resp.status_code == 200, resp.text
    assert resp.json()["platform_sources"]["x"] == "scrapfly"
    options = client.get("/api/options", headers=headers).json()["platforms"]
    assert next(p for p in options if p["value"] == "x")["configured"] is False  # no key yet

    client.patch("/api/settings", headers=admin,
                 json={"credentials": {"scrapfly_api_key": "sf-secret"}})
    body = client.get("/api/settings", headers=admin).json()
    assert body["credentials"]["scrapfly_api_key"] == "saved"
    assert "sf-secret" not in json.dumps(body)
    options = client.get("/api/options", headers=headers).json()["platforms"]
    assert next(p for p in options if p["value"] == "x")["configured"] is True
    assert client.get("/api/settings/scrapfly-account", headers=headers).status_code == 403


def test_adding_and_scanning_through_scrapfly(client, admin, enabled_user, queued, scrapfly_x):
    _, headers = enabled_user
    client.patch("/api/settings", headers=admin, json={
        "platform_sources": {"x": "scrapfly"}, "scrapfly_monthly_credit_budget": 15,
        "credentials": {"scrapfly_api_key": "sf-secret"}})
    scrapfly_x.responses.append(_page(("UserByScreenName", USER), cost=6))
    resp = client.post("/api/trackings", json={"platform": "x", "handle": "@alice"},
                       headers=headers)
    assert resp.status_code == 201, resp.text
    account = resp.json()["social_account"]
    assert queued == [("backfill", account["id"])]  # API workers, not the browser queue
    api_key, _, pacer, options = scrapfly_x.built[0]
    assert api_key == "sf-secret" and pacer.key == "scrapfly" and options.estimate == 6

    scrapfly_x.responses.append(_page(("UserTweets", _timeline(_tweet(5), _tweet(9))), cost=6))

    async def backfill(db):
        row = await db.get(SocialAccount, uuid.UUID(account["id"]))
        more = await scan_service.backfill(db, row, pages=5)
        return more, row.post_count, row.backfill_status

    assert _db(backfill) == (False, 2, "complete")

    # 12 of 15 credits spent: the next scan can't reserve 6, so it waits
    # (without calling Scrapfly) and says why.
    async def scan(db):
        row = await db.get(SocialAccount, uuid.UUID(account["id"]))
        await scan_service.scan(db, row)
        return row.last_error, row.next_scan_at

    error, next_scan_at = _db(scan)
    assert "budget of 15 credits" in error
    assert next_scan_at is not None
    assert len(scrapfly_x.requests) == 2
    usage = client.get("/api/settings", headers=admin).json()["scrapfly_usage"]
    assert (usage["credits_used"], usage["requests"]) == (12, 2)


def test_cap_below_the_residential_price_is_refused(client, admin):
    resp = client.patch("/api/settings", headers=admin, json={
        "scrapfly_unblocker": True, "scrapfly_residential": True,
        "scrapfly_max_request_cost": 10})
    assert resp.status_code == 422 and "at least 30" in resp.text


def test_scrapfly_account_check(client, admin, monkeypatch):
    from app.platforms import scrapfly

    async def account_info(key):
        assert key == "sf-secret"
        return {"plan": "FREE", "used": 60, "limit": 1000, "remaining": 940,
                "period_start": "2026-12-01", "period_end": "2027-01-01",
                "concurrency_limit": 5}

    assert client.get("/api/settings/scrapfly-account", headers=admin).status_code == 422
    client.patch("/api/settings", headers=admin,
                 json={"credentials": {"scrapfly_api_key": "sf-secret"}})
    monkeypatch.setattr(scrapfly, "account_info", account_info)
    resp = client.get("/api/settings/scrapfly-account", headers=admin)
    assert resp.status_code == 200, resp.text
    assert resp.json()["remaining"] == 940
    usage = client.get("/api/settings", headers=admin).json()["scrapfly_usage"]
    assert usage["account_remaining"] == 940


def test_account_info_parses_the_answer():
    from app.platforms.scrapfly import account_info

    def answer(request):
        assert request.url.path == "/account" and request.url.params["key"] == "k"
        return httpx.Response(200, json={"subscription": {
            "plan_name": "FREE", "period": {"start": "2026-12-01", "end": "2027-01-01"},
            "usage": {"scrape": {"current": 60, "limit": 1000, "remaining": 940,
                                 "concurrent_limit": 5}}}})

    info = asyncio.run(account_info("k", transport=httpx.MockTransport(answer)))
    assert info == {"plan": "FREE", "period_start": "2026-12-01", "period_end": "2027-01-01",
                    "used": 60, "limit": 1000, "remaining": 940, "concurrency_limit": 5}


def test_scrapfly_scans_flag_gaps_and_leaving_scrapfly_backfills_again(
    client, admin, enabled_user, queued, scrapfly_x
):
    _, headers = enabled_user
    client.patch("/api/settings", headers=admin, json={
        "platform_sources": {"x": "scrapfly"}, "credentials": {"scrapfly_api_key": "k"}})
    scrapfly_x.responses += [
        _page(("UserByScreenName", USER)),
        _page(("UserTweets", _timeline(_tweet(5), _tweet(9)))),
        _page(("UserTweets", _timeline(_tweet(12), _tweet(11), _tweet(9), _tweet(5)))),
        _page(("UserTweets", _timeline(_tweet(30), _tweet(20), _tweet(1)))),  # 1: pinned
    ]
    account = client.post("/api/trackings", json={"platform": "x", "handle": "alice"},
                          headers=headers).json()["social_account"]

    async def go(db):
        row = await db.get(SocialAccount, uuid.UUID(account["id"]))
        await scan_service.backfill(db, row, pages=5)
        await scan_service.scan(db, row)  # overlaps: fine
        overlapped = row.last_error
        await scan_service.scan(db, row)  # no overlap but a pinned post: likely gap
        return overlapped, row.last_error, row.backfill_status

    overlapped, gap, status = _db(go)
    assert overlapped is None and "Possible gap" in gap and status == "complete"

    # Scrapfly's backfill never reached older history: another source redoes it.
    client.patch("/api/settings", headers=admin, json={"platform_sources": {"x": "api"}})

    async def status_of(db):
        row = await db.get(SocialAccount, uuid.UUID(account["id"]), populate_existing=True)
        return row.backfill_status

    assert _db(status_of) == "pending"


def test_cost_cap_never_goes_below_the_fixed_price():
    sf = Scrapfly(_page(("UserByScreenName", USER), cost=30))
    options = ScrapflyOptions(unblocker=True, residential=True, max_request_cost=10)
    asyncio.run(sf.client(options=options).resolve("alice"))
    assert sf.requests[0].url.params["cost_budget"] == "30"
