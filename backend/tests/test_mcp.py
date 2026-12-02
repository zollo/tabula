"""MCP server: API-key auth, tools generated from the OpenAPI schema, and an AI client
tracking an account and reading its archive over real calls."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.main import app, mcp
from app.mcp_server import EXCLUDED, build_operations, tools_document
from tests.test_tracking import backfill_all

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


def _api_key(client, headers) -> str:
    return client.post("/api/api-keys", json={"name": "test"}, headers=headers).json()["key"]


def _key(client, headers) -> dict[str, str]:
    return {**MCP_HEADERS, "Authorization": f"Bearer {_api_key(client, headers)}"}


def _rpc(client, headers, method, params=None, id_=1, url="/mcp"):
    body = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        body["params"] = params
    resp = client.post(url, headers=headers, content=json.dumps(body))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _initialize(client, headers, url="/mcp"):
    return _rpc(
        client,
        headers,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1"},
        },
        url=url,
    )


def _call(client, headers, name, arguments):
    return _rpc(client, headers, "tools/call", {"name": name, "arguments": arguments})["result"]


# ---------------------------------------------------------------- drift checks


def test_every_operation_is_a_tool_or_excluded_with_a_reason():
    """New routes become tools automatically; exclusions must name real operations."""
    spec = app.openapi()
    operation_ids = {op["operationId"] for item in spec["paths"].values() for op in item.values()}
    assert set(EXCLUDED) <= operation_ids, f"stale EXCLUDED: {set(EXCLUDED) - operation_ids}"
    assert all(reason.strip() for reason in EXCLUDED.values())
    assert {t.name for t in mcp.tools()} == operation_ids - set(EXCLUDED)


def test_tool_schemas_and_descriptions():
    tools = {t.name: t for t in mcp.tools()}
    create = tools["create_tracking"].input_schema
    assert set(create["required"]) == {"platform", "handle"}
    assert "profile URL" in create["properties"]["handle"]["description"]
    posts = tools["list_posts"].input_schema["properties"]
    assert {"account_id", "q", "kind", "since", "until", "limit", "offset"} <= set(posts)
    assert tools["list_posts"].annotations.read_only_hint is True
    assert tools["delete_tracking"].annotations.destructive_hint is True
    # Descriptions come from the route docstrings.
    assert "backfilled" in tools["create_tracking"].description
    assert all(t.description for t in tools.values())


def test_published_tool_list_is_current():
    """docs/mcp-tools.json must match what the server serves (CI regenerates it too)."""
    published = Path(__file__).resolve().parents[2] / "docs" / "mcp-tools.json"
    expected = json.loads(json.dumps(tools_document(mcp)))
    assert json.loads(published.read_text()) == expected, (
        "docs/mcp-tools.json is stale: run `make openapi`"
    )


def test_build_operations_rejects_operations_without_ids():
    spec = {"paths": {"/api/x": {"get": {"responses": {}}}}}
    with pytest.raises(ValueError, match="operation_id"):
        build_operations(spec)


# ---------------------------------------------------------------- endpoint


def test_mcp_requires_a_key(client):
    assert client.post("/mcp", headers=MCP_HEADERS, content="{}").status_code == 401
    bad = {**MCP_HEADERS, "Authorization": "Bearer tabula_nope"}
    resp = client.post("/mcp", headers=bad, content="{}")
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"
    assert "tabula_" in resp.json()["detail"]


def test_mcp_tools_list(client, user):
    _, headers = user
    headers = _key(client, headers)
    init = _initialize(client, headers)
    assert init["result"]["serverInfo"]["name"] == "tabula"
    assert "list_posts" in init["result"]["instructions"]
    tools = _rpc(client, headers, "tools/list", {}, id_=2)["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"list_trackings", "create_tracking", "list_posts", "whoami"} <= names
    assert not names & {"login", "create_api_key", "update_system_settings", "delete_user"}


def test_key_in_the_url(client, user):
    """For clients that only take a URL (claude.ai connectors)."""
    _, headers = user
    url = f"/mcp?key={_api_key(client, headers)}"
    _initialize(client, MCP_HEADERS, url=url)
    result = _rpc(
        client, MCP_HEADERS, "tools/call", {"name": "whoami", "arguments": {}}, id_=2, url=url
    )["result"]
    assert result["structuredContent"]["email"] == "user@example.com"


def test_mcp_tracking_workflow(client, enabled_user, fake_platform, queued):
    _, user_headers = enabled_user
    headers = _key(client, user_headers)
    _initialize(client, headers)

    options = _call(client, headers, "get_tracking_options", {})
    assert not options.get("isError"), options

    created = _call(
        client,
        headers,
        "create_tracking",
        {"platform": "bluesky", "handle": "@Alice", "scan_interval_minutes": None},
    )
    assert not created.get("isError"), created
    tracking = created["structuredContent"]
    account_id = tracking["social_account"]["id"]
    assert queued == [("backfill", account_id)]

    dup = _call(client, headers, "create_tracking", {"platform": "bluesky", "handle": "alice"})
    assert dup["isError"] is True

    backfill_all(account_id)
    page = _call(client, headers, "list_posts", {"account_id": account_id, "limit": 5})
    assert page["structuredContent"]["total"] == 250
    assert page["structuredContent"]["items"][0]["external_id"] == "p249"

    # Models often send null for every optional argument: those mean "leave it alone".
    paused = _call(
        client,
        headers,
        "update_tracking",
        {"tracking_id": tracking["id"], "is_paused": True, "scan_interval_minutes": None},
    )
    assert not paused.get("isError"), paused
    assert paused["structuredContent"]["is_paused"] is True
    assert paused["structuredContent"]["scan_interval_minutes"] == tracking["scan_interval_minutes"]

    # The user sees the same state in the REST API.
    listed = client.get("/api/trackings", headers=user_headers).json()
    assert listed[0]["is_paused"] is True
