"""Personal API keys: shown once, hashed at rest, usable as a bearer token, revocable."""
from __future__ import annotations

import asyncio

from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.models.api_key import ApiKey


def _create(client, headers, name="Claude"):
    resp = client.post("/api/api-keys", json={"name": name}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_create_list_use_and_revoke(client, user):
    _, alice = user
    created = _create(client, alice)
    key = created["key"]
    assert key.startswith("tabula_") and len(key) > 40
    assert created["prefix"] == key[:12]

    # Listed without the key itself.
    listed = client.get("/api/api-keys", headers=alice).json()
    assert [k["name"] for k in listed] == ["Claude"]
    assert "key" not in listed[0]
    assert listed[0]["last_used_at"] is None

    # Only a hash is stored.
    async def stored() -> list[ApiKey]:
        async with AsyncSessionLocal() as db:
            return list((await db.execute(select(ApiKey))).scalars())

    rows = asyncio.run(stored())
    assert len(rows) == 1 and key not in (rows[0].key_hash, rows[0].prefix)

    # Works as a bearer token for the REST API, and records the use.
    as_key = {"Authorization": f"Bearer {key}"}
    me = client.get("/api/auth/me", headers=as_key)
    assert me.status_code == 200 and me.json()["email"] == "user@example.com"
    assert client.get("/api/api-keys", headers=alice).json()[0]["last_used_at"] is not None

    assert client.delete(f"/api/api-keys/{created['id']}", headers=alice).status_code == 204
    assert client.get("/api/auth/me", headers=as_key).status_code == 401
    assert client.get("/api/api-keys", headers=alice).json() == []


def test_keys_cannot_manage_keys_or_change_password(client, enabled_user, fake_platform, queued):
    _, alice = enabled_user
    as_key = {"Authorization": f"Bearer {_create(client, alice)['key']}"}
    assert client.get("/api/api-keys", headers=as_key).status_code == 403
    assert client.post("/api/api-keys", json={"name": "x"}, headers=as_key).status_code == 403
    resp = client.patch("/api/auth/me", json={"new_password": "hijacked-123"}, headers=as_key)
    assert resp.status_code == 403
    assert client.delete("/api/auth/google/link", headers=as_key).status_code == 403
    # Tracking with a key is fine.
    body = {"platform": "bluesky", "handle": "alice"}
    assert client.post("/api/trackings", json=body, headers=as_key).status_code == 201


def test_keys_are_per_user(client, admin, user):
    _, alice = user
    bob = admin
    created = _create(client, alice)
    assert client.get("/api/api-keys", headers=bob).json() == []
    assert client.delete(f"/api/api-keys/{created['id']}", headers=bob).status_code == 404
    assert client.get("/api/api-keys", headers=alice).json()[0]["id"] == created["id"]


def test_bad_keys_are_rejected(client, user):
    _, alice = user
    _create(client, alice)
    for token in ("tabula_not-a-real-key", "tabula_"):
        resp = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 401
    assert client.post("/api/api-keys", json={"name": ""}, headers=alice).status_code == 422


def test_key_limit(client, user, monkeypatch):
    _, alice = user
    from app.services import api_key_service

    monkeypatch.setattr(api_key_service, "MAX_KEYS_PER_USER", 2)
    _create(client, alice, "a")
    _create(client, alice, "b")
    resp = client.post("/api/api-keys", json={"name": "c"}, headers=alice)
    assert resp.status_code == 422 and "at most 2" in resp.json()["detail"]


def test_last_used_is_throttled(client, user):
    _, alice = user
    as_key = {"Authorization": f"Bearer {_create(client, alice)['key']}"}
    client.get("/api/auth/me", headers=as_key)
    first = client.get("/api/api-keys", headers=alice).json()[0]["last_used_at"]
    client.get("/api/auth/me", headers=as_key)
    assert client.get("/api/api-keys", headers=alice).json()[0]["last_used_at"] == first


def test_deleting_a_user_deletes_their_keys(client, admin, user):
    user_id, alice = user
    as_key = {"Authorization": f"Bearer {_create(client, alice)['key']}"}
    assert client.delete(f"/api/users/{user_id}", headers=admin).status_code == 204
    assert client.get("/api/auth/me", headers=as_key).status_code == 401

    async def remaining() -> int:
        async with AsyncSessionLocal() as db:
            return len(list((await db.execute(select(ApiKey))).scalars()))

    assert asyncio.run(remaining()) == 0


def test_access_log_redacts_keys():
    """Keys passed as ?key= (URL-only MCP clients) never reach the logs: the handlers
    tabula's app configures redact them."""
    import logging

    import app.main  # noqa: F401  (configures logging)

    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4", "POST", "/mcp?key=tabula_secret&x=1", "1.1", 200), None,
    )
    handlers = logging.getLogger().handlers
    assert handlers
    for handler in handlers:
        assert handler.filter(record)
    assert "tabula_secret" not in record.getMessage()
    assert "/mcp?key=[redacted]&x=1" in record.getMessage()


def test_blank_names_are_rejected(client, user):
    _, alice = user
    assert client.post("/api/api-keys", json={"name": "   "}, headers=alice).status_code == 422
    assert _create(client, alice, "  Claude  ")["name"] == "Claude"
