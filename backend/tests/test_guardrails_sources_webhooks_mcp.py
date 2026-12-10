"""Tests for Stage 4: guardrails, Drive/GitHub on-demand template reuse, webhooks, and MCP server."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.database import get_session_factory
from app.models import SessionMeta, utcnow
from app.services.demo_backend import demo_store
from app.services.source_fetcher import rewrite_source_url
from app.services.telemetry import telemetry_poller
from app.services.webhook_service import format_provider_payload


def test_source_url_rewriting():
    st, url, fn = rewrite_source_url("https://github.com/org/repo/blob/main/notebooks/train.ipynb")
    assert st == "github"
    assert url == "https://raw.githubusercontent.com/org/repo/main/notebooks/train.ipynb"
    assert fn == "train.ipynb"

    st, url, fn = rewrite_source_url("https://colab.research.google.com/github/org/repo/blob/main/demo.ipynb")
    assert st == "github"
    assert url == "https://raw.githubusercontent.com/org/repo/main/demo.ipynb"
    assert fn == "demo.ipynb"

    st, url, _ = rewrite_source_url("https://colab.research.google.com/drive/1AbCdEfGhIjKlMnOpQrStUvWxYz")
    assert st == "drive_url"
    assert url == "https://drive.google.com/uc?export=download&id=1AbCdEfGhIjKlMnOpQrStUvWxYz"


def test_webhook_provider_formatters():
    for prov in ("generic", "feishu", "dingtalk", "slack", "discord", "telegram"):
        body, headers, qparams = format_provider_payload(
            prov,
            event_type="account.low_balance",
            title="Low Balance",
            message="Balance is 10 CU",
            details={"balance": 10},
            secret="my-secret",
        )
        assert isinstance(body, dict)
        if prov == "generic":
            assert headers["X-Colab-Hub-Signature"].startswith("sha256=")
        if prov == "dingtalk":
            assert "sign" in qparams and "timestamp" in qparams
        if prov == "feishu":
            assert "sign" in body


@pytest.mark.asyncio
async def test_drive_source_reuse_webhooks_guardrails_and_mcp(client):
    demo_store.reset()
    await client.post("/api/v1/auth/setup", json={"username": "admin", "password": "AdminPassword123!"})
    await telemetry_poller.poll_once()

    ep = "m-s-demo-a100-01"

    # 1. Browse mounted Google Drive on demo A100 session & preview notebook (no template library!)
    r = await client.get(f"/api/v1/sources/drive/browse?endpoint={ep}&path=content/drive/MyDrive/colab-templates")
    assert r.status_code == 200
    items = r.json()["items"]
    assert any(i["name"] == "finetune_lora.ipynb" and i["kind"] == "notebook" for i in items)

    r = await client.post(
        "/api/v1/sources/preview",
        json={
            "source_type": "drive_mount",
            "source_ref": "content/drive/MyDrive/colab-templates/finetune_lora.ipynb",
            "endpoint": ep,
        },
    )
    assert r.status_code == 200
    prev = r.json()
    assert prev["kind"] == "notebook"
    param_names = [p["name"] for p in prev["notebook"]["parameters"]]
    assert "model_name" in param_names and "epochs" in param_names

    # 2. One-click reuse into a brand-new session with setup_env.sh + parameters
    accounts = (await client.get("/api/v1/accounts")).json()
    r = await client.post(
        "/api/v1/jobs/run",
        json={
            "source_type": "drive_mount",
            "source_ref": "content/drive/MyDrive/colab-templates/finetune_lora.ipynb",
            "source_endpoint": ep,
            "create_session": {
                "google_account_id": accounts[0]["id"],
                "alias": "reused-lora",
                "accelerator": "T4",
                "group_name": "finetune",
                "tags": ["lora", "auto"],
            },
            "setup_script_type": "drive_mount",
            "setup_script_ref": "content/drive/MyDrive/colab-templates/setup_env.sh",
            "parameters": {"model_name": "Qwen/Qwen2.5-14B", "epochs": 5},
        },
    )
    assert r.status_code == 201
    job_id = r.json()["id"]
    await asyncio.sleep(0.15)
    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "completed"
    assert job["progress_pct"] == 100.0
    assert len(job["output_files"]) >= 2

    # 3. Webhook CRUD + real local HTTP echo receiver test
    received_payloads = []

    async def _wh_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        raw = await reader.read(65536)
        received_payloads.append(raw.decode("utf-8", errors="replace"))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()

    srv = await asyncio.start_server(_wh_handler, "127.0.0.1", 0)
    wh_port = srv.sockets[0].getsockname()[1]
    try:
        r = await client.post(
            "/api/v1/webhooks",
            json={
                "name": "Ops Hook",
                "provider": "generic",
                "url": f"http://127.0.0.1:{wh_port}/hook",
                "secret": "wh-secret",
                "events": ["webhook.test", "session.guard_stop", "account.low_balance"],
                "cooldown_sec": 60,
            },
        )
        assert r.status_code == 201
        wh_id = r.json()["id"]

        r_test = await client.post(f"/api/v1/webhooks/{wh_id}/test")
        assert r_test.status_code == 200
        assert r_test.json()["success"] is True
        assert len(received_payloads) >= 1

        # 4. Trigger idle auto-stop guardrail cleanly
        target_ep = job["endpoint"]
        await client.patch(f"/api/v1/sessions/{target_ep}", json={"auto_stop_idle_min": 1})
        telemetry_poller._idle_since[target_ep] = utcnow() - timedelta(minutes=5)
        await telemetry_poller.poll_once()

        factory = get_session_factory()
        async with factory() as db:
            meta = (await db.execute(select(SessionMeta).where(SessionMeta.endpoint == target_ep))).scalar_one()
            assert meta.status == "stopped"

        # Check guardrail audit log exists
        audits = (await client.get("/api/v1/audit?actor_type=guardrail")).json()["items"]
        assert any(a["action"] == "guardrail.auto_stop.idle_timeout" for a in audits)

        # 5. Watchdog arm/cancel API
        r = await client.post(
            f"/api/v1/sessions/{ep}/watchdog/arm",
            json={"max_runtime_min": 120, "auto_stop_idle_min": 30},
        )
        assert r.status_code == 200
        assert r.json()["armed"] is True

        r = await client.post(f"/api/v1/sessions/{ep}/watchdog/cancel")
        assert r.status_code == 200
        assert r.json()["armed"] is False

        # 6. MCP Streamable HTTP endpoint requires Bearer API key & works end-to-end
        r_noauth = await client.post(
            "/mcp/",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert r_noauth.status_code == 401

        api_key = (
            await client.post("/api/v1/auth/api-keys", json={"name": "mcp-test", "scopes": ["read", "write", "mcp"]})
        ).json()["raw_key"]

        # Test MCP tool execution directly & over Streamable HTTP
        from app.mcp_server import mcp_server

        async with mcp_server.session_manager.run():
            r_tools = await client.post(
                "/mcp/",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Accept": "application/json, text/event-stream",
                },
            )
            assert r_tools.status_code == 200
            tool_names = [t["name"] for t in r_tools.json()["result"]["tools"]]
            assert "list_accounts" in tool_names
            assert "start_session" in tool_names
            assert "run_remote_source" in tool_names

            r_call = await client.post(
                "/mcp/",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "list_accounts", "arguments": {}},
                },
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Accept": "application/json, text/event-stream",
                },
            )
            assert r_call.status_code == 200
            assert "researcher@example.com" in r_call.text
    finally:
        srv.close()
