"""Tests for Stage 2: multi-account OAuth, session lifecycle, grouping/tags, telemetry & spend."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.services.demo_backend import demo_store
from app.services.telemetry import compute_spend_since, telemetry_poller


@pytest.mark.asyncio
async def test_multi_account_sessions_groups_tags_and_telemetry(client):
    demo_store.reset()

    # Setup admin
    r = await client.post(
        "/api/v1/auth/setup",
        json={"username": "admin", "password": "AdminPassword123!"},
    )
    assert r.status_code == 201

    # Poll once to seed demo accounts & discover demo runtimes
    summary = await telemetry_poller.poll_once()
    assert summary["accounts_count"] == 2
    assert summary["active_sessions"] == 3
    assert any(a["kind"] == "orphan_detected" for a in summary["anomalies"])

    # List Google accounts
    r = await client.get("/api/v1/accounts")
    assert r.status_code == 200
    accounts = r.json()
    assert len(accounts) == 2
    first_acc_id = accounts[0]["id"]

    # Add a 3rd Google account via headless 2-step OAuth
    r = await client.post("/api/v1/accounts/oauth/start")
    assert r.status_code == 200
    flow_id = r.json()["flow_id"]

    r = await client.post(
        "/api/v1/accounts/oauth/exchange",
        json={"flow_id": flow_id, "code": "ml-team@example.com", "label": "ML Team"},
    )
    assert r.status_code == 201
    assert r.json()["email"] == "ml-team@example.com"
    new_acc_id = r.json()["id"]

    # Create a session with group & tags
    r = await client.post(
        "/api/v1/sessions",
        json={
            "google_account_id": new_acc_id,
            "alias": "lora-run-1",
            "accelerator": "A100",
            "high_mem": True,
            "min_vram_gb": 40,
            "group_name": "training",
            "tags": ["lora", "qwen"],
            "keep_alive_enabled": True,
        },
    )
    assert r.status_code == 201
    sess = r.json()
    ep = sess["endpoint"]
    assert sess["group_name"] == "training"
    assert sess["tags"] == ["lora", "qwen"]
    assert sess["keep_alive_enabled"] is True
    assert sess["auto_stop_idle_min"] == 0  # mutually exclusive with keep-alive

    # Reject T4 if min_vram_gb=40
    r_fail = await client.post(
        "/api/v1/sessions",
        json={
            "google_account_id": first_acc_id,
            "alias": "too-small",
            "accelerator": "T4",
            "min_vram_gb": 40,
        },
    )
    assert r_fail.status_code == 502

    # Filter sessions by group and tag
    r = await client.get("/api/v1/sessions?group=training&tag=lora")
    assert r.status_code == 200
    assert len(r.json()) == 1
    assert r.json()[0]["endpoint"] == ep

    # Taxonomy summary
    r = await client.get("/api/v1/sessions/taxonomy")
    assert r.status_code == 200
    assert any(g["name"] == "training" for g in r.json()["groups"])
    assert any(t["name"] == "qwen" for t in r.json()["tags"])

    # Session detail with metrics history
    r = await client.get(f"/api/v1/sessions/{ep}")
    assert r.status_code == 200
    assert len(r.json()["metrics_history"]) >= 1

    # Update tags & switch to auto-stop idle (disables keep-alive)
    r = await client.patch(
        f"/api/v1/sessions/{ep}",
        json={"tags": ["lora", "prod"], "auto_stop_idle_min": 20},
    )
    assert r.status_code == 200
    assert r.json()["keep_alive_enabled"] is False
    assert r.json()["auto_stop_idle_min"] == 20

    # Restart kernel
    r = await client.post(f"/api/v1/sessions/{ep}/restart-kernel")
    assert r.status_code == 200
    assert r.json()["ok"] is True

    # Analytics overview & usage history
    r = await client.get("/api/v1/analytics/overview")
    assert r.status_code == 200
    ov = r.json()
    assert ov["active_sessions_count"] == 4
    assert ov["total_balance_cu"] > 0

    r = await client.get("/api/v1/analytics/usage-history?hours=24")
    assert r.status_code == 200
    assert len(r.json()["series"]) >= 2

    # Stop session
    r = await client.post(f"/api/v1/sessions/{ep}/stop")
    assert r.status_code == 200
    assert r.json()["status"] == "stopped"


def test_compute_spend_ignores_topups():
    t0 = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
    samples = [
        (t0, 100.0),
        (t0 + timedelta(hours=1), 90.0),   # spent 10
        (t0 + timedelta(hours=2), 190.0),  # topped up +100 (ignored!)
        (t0 + timedelta(hours=3), 182.5),  # spent 7.5
    ]
    assert compute_spend_since(samples, t0) == 17.5
