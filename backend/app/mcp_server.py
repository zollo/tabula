"""MCP server, served over streamable HTTP at /mcp.

The tools are generated from the REST API's own OpenAPI schema when the app starts
(zollo_platform.mcp): every operation becomes a tool named after its `operationId`,
and a call runs the real REST route in-process with the caller's bearer token (same
validation, permissions and errors). A new route is a new tool with no extra code.
Operations that make no sense for an AI client are listed in `EXCLUDED` with the
reason; `tests/test_mcp.py` fails if an entry there goes stale, and CI fails if
`docs/mcp-tools.json` (the published tool list) differs from what the code serves.

Auth: `Authorization: Bearer <API key>` (a session token works too), or `?key=<API
key>` on the URL for clients that only take a URL. The transport is stateless, so
any number of backend replicas can serve it.
"""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from zollo_platform import mcp as platform_mcp
from zollo_platform.mcp import MCP_PATH, OpenAPIMCP, Operation, ToolOptions, tools_document

from app.config import settings
from app.db import AsyncSessionLocal
from app.models.user import User
from app.services import user_service

__all__ = [
    "EXCLUDED",
    "INSTRUCTIONS",
    "MCP_PATH",
    "SERVER_NAME",
    "Operation",
    "build_operations",
    "create_mcp",
    "tools_document",
]

SERVER_NAME = "tabula"

INSTRUCTIONS = """\
Tabula archives the posts of social media accounts (X, Bluesky, Reddit) that the user
tracks, and keeps scanning them for new posts. These tools act as the user who owns
the API key.

* list_trackings shows what the user tracks; each tracking carries its social account
  (id, handle, post count, scan and backfill status).
* list_posts reads an account's archive, newest first: `q` searches the text, `kind`,
  `since` and `until` filter, `limit`/`offset` page through it.
* create_tracking starts tracking a handle or profile URL (get_tracking_options lists
  the enabled platforms and the scan-interval limits). History is backfilled in the
  background, so a new account's posts arrive over the following minutes.
* update_tracking changes the scan interval or pauses; scan_tracking_now scans within
  a minute; delete_tracking stops tracking but keeps the archive.
* Accounts that need approval can browse but can't track until an admin enables them.
"""

# Operations that are not exposed as tools, and why. Everything else is.
EXCLUDED: dict[str, str] = {
    "health": "Infrastructure probe.",
    "readiness": "Infrastructure probe.",
    "login": "MCP clients authenticate with an API key.",
    "register": "MCP clients authenticate with an API key.",
    "auth_config": "Only tells the sign-in page what to render.",
    "google_authorize": "Browser sign-in flow.",
    "google_login": "Browser sign-in flow.",
    "google_link": "Browser sign-in flow; needs a password sign-in.",
    "google_unlink": "Needs a password sign-in, not an API key.",
    "update_me": "Changing the password needs a password sign-in, not an API key.",
    "list_api_keys": "API keys can't manage API keys.",
    "create_api_key": "API keys can't manage API keys.",
    "revoke_api_key": "API keys can't manage API keys.",
    "export_posts": "Returns a file download; list_posts returns the same posts as data.",
    "list_users": "Account management stays in the web UI.",
    "create_user": "Account management stays in the web UI.",
    "update_user": "Account management stays in the web UI.",
    "delete_user": "Account management stays in the web UI.",
    "get_system_settings": "Admin configuration (platform credentials) stays in the web UI.",
    "update_system_settings": "Admin configuration (platform credentials) stays in the web UI.",
    "get_scrapfly_account": "Admin configuration (the Scrapfly account) stays in the web UI.",
    "list_browser_sessions": "Saved browser logins are admin configuration.",
    "create_browser_session": "Saved browser logins are admin configuration.",
    "update_browser_session": "Saved browser logins are admin configuration.",
    "delete_browser_session": "Saved browser logins are admin configuration.",
}

UNAUTHORIZED = (
    "An API key is required: send 'Authorization: Bearer tabula_…'. "
    "Create one in Tabula under Account → AI tools."
)
_OPTIONS = ToolOptions(excluded=EXCLUDED)


def build_operations(spec: dict[str, Any]) -> dict[str, Operation]:
    """The tools generated from an OpenAPI spec, keyed by operationId."""
    return platform_mcp.build_operations(spec, _OPTIONS)


async def _resolve_user(token: str) -> User | None:
    async with AsyncSessionLocal() as db:
        return await user_service.resolve_token(db, token)


def create_mcp(app: FastAPI) -> OpenAPIMCP:
    """Tabula's MCP server for `app` (call `.mount()` once the API routes are added)."""
    return OpenAPIMCP(
        app,
        name=SERVER_NAME,
        title="Tabula",
        version=settings.app_version,
        instructions=INSTRUCTIONS,
        website_url=settings.public_url or None,
        excluded=EXCLUDED,
        resolve_user=_resolve_user,
        unauthorized_detail=UNAUTHORIZED,
    )
