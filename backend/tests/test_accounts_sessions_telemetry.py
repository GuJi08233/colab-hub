"""Tests for Stage 2: multi-account OAuth, session lifecycle, grouping/tags, telemetry & spend."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from app.config import settings
from app.database import get_session_factory
from app.models import SessionMeta
from app.services.demo_backend import demo_store
from app.services.telemetry import (
    _decode_colab_json,
    compute_spend_since,
    parse_colab_resources_payload,
    parse_vm_metrics_output,
    telemetry_poller,
)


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

    # Reject T4 if min_vram_gb=40 (424 avoids Cloudflare swallowing JSON 502 responses)
    r_fail = await client.post(
        "/api/v1/sessions",
        json={
            "google_account_id": first_acc_id,
            "alias": "too-small",
            "accelerator": "T4",
            "min_vram_gb": 40,
        },
    )
    assert r_fail.status_code == 424
    assert "min_vram_gb" in r_fail.json()["detail"]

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


def test_colab_xssi_and_resources_payload_parsing():
    # Real Google Colab `/api/colab/resources` payload reports gpuUtilization in 0.0..1.0 ratio
    raw = ")]}'\n" + (
        '{"memory":{"totalBytes":"13616353280","freeBytes":"9321385984"},'
        '"gpus":[{"name":"Tesla T4","memoryUsedBytes":"2147483648","memoryTotalBytes":"16106127360",'
        '"gpuUtilization":0.475,"memoryUtilization":0.19,"everUsed":true}],'
        '"disks":[{"filesystem":{"label":"/content","totalBytes":"120903335936","usedBytes":"42949672960"}}]}'
    )
    decoded = _decode_colab_json(raw)
    parsed = parse_colab_resources_payload(decoded)
    assert parsed is not None
    assert parsed["ram_total_gib"] == 12.68
    assert parsed["ram_used_gib"] == 4.0
    assert parsed["vram_used_gib"] == 2.0
    assert parsed["vram_total_gib"] == 15.0
    assert parsed["gpu_util_pct"] == 47.5
    assert parsed["gpu_name"] == "Tesla T4"
    assert parsed["vram_mib"] == 15360
    assert parsed["disk_used_gib"] == 40.0
    assert parsed["disk_total_gib"] == 112.6

    # Edge cases for GPU utilization normalization: 0.0 -> 0%, 0.01 -> 1%, 1.0 -> 100%, >1.0 stays 0..100%
    for raw_u, expected_pct in [
        ({"gpuUtilization": 0.0}, 0.0),
        ({"gpuUtilization": 0.01}, 1.0),
        ({"gpuUtilization": 0.2}, 20.0),
        ({"gpuUtilization": 1.0}, 100.0),
        ({"gpuUtilization": 78.5}, 78.5),
        ({"gpuUtilizationPercent": 1.0}, 1.0),
    ]:
        p = parse_colab_resources_payload(
            {
                "gpus": [
                    {
                        "name": "Tesla T4",
                        "memoryUsedBytes": 1024**3,
                        "memoryTotalBytes": 15 * (1024**3),
                        **raw_u,
                    }
                ]
            }
        )
        assert p is not None
        assert p["gpu_util_pct"] == expected_pct

    # jupyter-resource-usage /api/metrics/v1 format
    jru = parse_colab_resources_payload({"rss": 2 * (1024 ** 3), "limits": {"memory": {"rss": 16 * (1024 ** 3)}}})
    assert jru is not None
    assert jru["ram_used_gib"] == 2.0
    assert jru["ram_total_gib"] == 16.0

    # Empty/unrecognized returns None so SSH fallback triggers
    assert parse_colab_resources_payload({}) is None


def test_parse_vm_metrics_output():
    out = (
        "some banner\n"
        '__CH_METRICS__{"ram_used_gib":3.5,"ram_total_gib":12.67,"vram_used_gib":4.2,"vram_total_gib":15.0,'
        '"gpu_util_pct":63.0,"disk_used_gib":38.1,"disk_total_gib":112.6,"gpu_name":"Tesla T4","vram_mib":15360}\n'
    )
    m = parse_vm_metrics_output(out)
    assert m is not None
    assert m["ram_used_gib"] == 3.5
    assert m["vram_total_gib"] == 15.0
    assert m["gpu_util_pct"] == 63.0
    assert m["gpu_name"] == "Tesla T4"
    assert m["vram_mib"] == 15360


@pytest.mark.asyncio
async def test_telemetry_ssh_fallback_db_hydration_and_refresh_api(client):
    demo_store.reset()
    r = await client.post(
        "/api/v1/auth/setup",
        json={"username": "admin", "password": "AdminPassword123!"},
    )
    assert r.status_code == 201
    await telemetry_poller.poll_once()

    sessions = (await client.get("/api/v1/sessions")).json()
    target = next(s for s in sessions if s["accelerator"] == "T4")
    ep = target["endpoint"]

    # Manual refresh endpoint works in demo mode & returns UTC ISO sampled_at
    ref = await client.post(f"/api/v1/sessions/{ep}/telemetry/refresh")
    assert ref.status_code == 200
    assert ref.json()["ok"] is True
    assert ref.json()["latest_metrics"]["ram_total_gib"] > 0

    # Clear in-memory cache (simulates VPS container restart) and verify DB hydration
    telemetry_poller._latest_metrics.pop(ep, None)
    detail = (await client.get(f"/api/v1/sessions/{ep}")).json()
    assert detail["latest_metrics"] is not None
    assert detail["latest_metrics"]["ram_total_gib"] > 0
    assert detail["latest_metrics"]["sampled_at"].endswith("+00:00")
    listed = (await client.get("/api/v1/sessions")).json()
    listed_t4 = next(s for s in listed if s["endpoint"] == ep)
    assert listed_t4["latest_metrics"] is not None

    # Verify non-demo HTTP 404 -> SSH probe fallback + GPU metadata backfill
    factory = get_session_factory()
    async with factory() as db:
        from sqlalchemy import select

        meta = (await db.execute(select(SessionMeta).where(SessionMeta.endpoint == ep))).scalar_one()
        meta.gpu_name = None
        meta.vram_mib = None
        await db.commit()

        fake_ssh_stdout = (
            '__CH_METRICS__{"ram_used_gib":5.1,"ram_total_gib":12.67,"vram_used_gib":6.4,"vram_total_gib":15.0,'
            '"gpu_util_pct":78.5,"disk_used_gib":41.2,"disk_total_gib":112.6,"gpu_name":"Tesla T4","vram_mib":15360}\n'
        )
        old_demo = settings.demo_mode
        settings.demo_mode = False
        try:
            with (
                patch(
                    "app.services.telemetry.colab_manager.ensure_fresh_proxy",
                    new=AsyncMock(return_value=("https://mock-runtime.colab.googleusercontent.com", "tok")),
                ),
                patch(
                    "app.services.telemetry._fetch_http_proxy_telemetry_sync",
                    return_value=(None, 42.5, False, True, True, "/api/colab/resources HTTP 404"),
                ),
                patch(
                    "app.services.telemetry.ssh_mux.run_command_with_proxy",
                    new=AsyncMock(return_value=(0, fake_ssh_stdout, "")),
                ),
            ):
                sample = await telemetry_poller.collect_session_metrics(db, meta, force=True)
                await db.commit()
        finally:
            settings.demo_mode = old_demo

        assert sample is not None
        assert sample["source"] == "ssh"
        assert sample["ram_used_gib"] == 5.1
        assert sample["vram_used_gib"] == 6.4
        assert sample["gpu_util_pct"] == 78.5
        assert sample["proxy_latency_ms"] == 42.5
        assert meta.gpu_name == "Tesla T4"
        assert meta.vram_mib == 15360
