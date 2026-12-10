"""Tests for Stage 1: setup wizard, cookie JWT auth, RBAC, API keys, settings encryption, audit."""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_setup_login_rbac_apikey_and_audit(client):
    # 1. Uninitialized state
    r = await client.get("/api/v1/auth/status")
    assert r.status_code == 200
    assert r.json()["initialized"] is False

    # 2. First user becomes admin
    r = await client.post(
        "/api/v1/auth/setup",
        json={"username": "admin", "password": "StrongPassword123!", "display_name": "Root Admin"},
    )
    assert r.status_code == 201
    assert r.json()["role"] == "admin"
    assert "colab_hub_session" in r.cookies

    # 3. Second setup attempt is locked out
    r = await client.post(
        "/api/v1/auth/setup",
        json={"username": "hacker", "password": "StrongPassword123!"},
    )
    assert r.status_code == 403

    # 4. Admin creates a regular user
    r = await client.post(
        "/api/v1/users",
        json={"username": "alice", "password": "AlicePassword123!", "role": "user"},
    )
    assert r.status_code == 201
    alice_id = r.json()["id"]

    # 5. Admin updates settings including secret GitHub PAT (stored encrypted, hidden on GET)
    r = await client.put(
        "/api/v1/settings",
        json={"default_auto_stop_idle_min": 45, "github_pat": "ghp_secret_value_999"},
    )
    assert r.status_code == 200
    assert r.json()["default_auto_stop_idle_min"] == 45
    assert r.json()["github_pat_configured"] is True
    assert r.json()["github_pat"] is None

    # 6. Admin creates a personal API key
    r = await client.post(
        "/api/v1/auth/api-keys",
        json={"name": "agent-mcp", "scopes": ["read", "write", "mcp"]},
    )
    assert r.status_code == 201
    raw_key = r.json()["raw_key"]
    assert raw_key.startswith("ch_")

    # 7. Audit logs contain setup, user.create, settings.update (with redacted secret!), api_key.create
    r = await client.get("/api/v1/audit")
    assert r.status_code == 200
    actions = [item["action"] for item in r.json()["items"]]
    assert "auth.setup_admin" in actions
    assert "user.create" in actions
    assert "settings.update" in actions
    settings_audit = next(i for i in r.json()["items"] if i["action"] == "settings.update")
    assert settings_audit["details"]["github_pat"] == "***REDACTED***"

    # 8. Logout & login as regular user alice (verify X-Forwarded-Proto: https sets Secure cookie)
    await client.post("/api/v1/auth/logout")
    r_https = await client.post(
        "/api/v1/auth/login",
        json={"username": "alice", "password": "AlicePassword123!"},
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.5"},
    )
    assert r_https.status_code == 200
    assert "secure" in r_https.headers.get("set-cookie", "").lower()

    # Re-login over plain HTTP testserver so httpx sends the non-Secure cookie
    client.cookies.clear()
    r = await client.post(
        "/api/v1/auth/login",
        json={"username": "alice", "password": "AlicePassword123!"},
        headers={"X-Forwarded-For": "203.0.113.5"},
    )
    assert r.status_code == 200

    # 9. Regular user cannot list/create users or write global settings
    assert (await client.get("/api/v1/users")).status_code == 403
    assert (await client.put("/api/v1/settings", json={"default_auto_stop_idle_min": 10})).status_code == 403

    # 10. Regular user sees only their own audit logs (cannot see admin's actions)
    r = await client.get("/api/v1/audit")
    assert r.status_code == 200
    assert all(item["actor_user_id"] == alice_id for item in r.json()["items"])

    # 11. Personal API key works without cookies
    client.cookies.clear()
    r = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {raw_key}"})
    assert r.status_code == 200
    assert r.json()["username"] == "admin"

    # 12. CSV export works
    r = await client.get("/api/v1/audit/export?fmt=csv", headers={"Authorization": f"Bearer {raw_key}"})
    assert r.status_code == 200
    assert "auth.setup_admin" in r.text
