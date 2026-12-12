"""Tests for Colab Notebook publishing/downloading and background safe GPU auto-sniping."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import nbformat
import pytest

from app.mcp_server import (
    mcp_cancel_snipe_task,
    mcp_create_snipe_task,
    mcp_list_snipe_tasks,
    mcp_publish_template_to_colab,
    mcp_save_template_to_mounted_drive,
)
from app.services.colab_notebook import _publish_via_drive_sync
from app.services.demo_backend import demo_store
from app.services.snipe_service import classify_assign_error, snipe_manager
from app.services.telemetry import telemetry_poller


async def _wait_snipe_done(client, task_id: str, timeout: float = 5.0) -> dict:
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        r = await client.get(f"/api/v1/snipe-tasks/{task_id}")
        assert r.status_code == 200
        data = r.json()
        if data["status"] not in ("queued", "running"):
            return data
        await asyncio.sleep(0.05)
    raise AssertionError(f"Snipe task {task_id} did not finish within {timeout}s")


def test_classify_assign_error():
    assert classify_assign_error("Colab temporarily out of T4 capacity or restricted (HTTP 503) (outcome=2).")[0] == "retry"
    assert classify_assign_error("Google Colab 拒绝分配 T4（outcome=5 / DENYLISTED）：当前账号可能触发了风控限制")[0] == "skip_account"
    assert classify_assign_error("Too many concurrent Colab sessions or quota exceeded (HTTP 412).")[0] == "skip_account"
    assert classify_assign_error("Stored OAuth token is invalid or missing refresh_token; please re-authorize.")[0] == "skip_account"
    assert classify_assign_error("Account is not entitled to H100 (HTTP 400).")[0] == "skip_pair"
    assert classify_assign_error("Google Colab compute units required for A100 (HTTP 402).")[0] == "skip_pair"
    assert classify_assign_error("Google Colab rate limit / quota exceeded (HTTP 429).")[0] == "backoff"


def test_drive_api_v3_multipart_create_update_and_fallback():
    calls: list[tuple[str, str, dict, bytes | None, dict | None]] = []

    class FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.ok = 200 <= status_code < 300
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

    class FakeAuthSession:
        def __init__(self, responses: list[FakeResp]):
            self._responses = list(responses)

        def request(self, method, url, params=None, headers=None, data=None, json=None, timeout=None):
            calls.append((method, url, params or {}, data, json))
            return self._responses.pop(0)

    fake_creds = SimpleNamespace(scopes=["https://www.googleapis.com/auth/drive.file"])
    nb_bytes = b'{"cells":[],"metadata":{},"nbformat":4,"nbformat_minor":5}'

    # 1. Create folder + create file
    sess = FakeAuthSession(
        [
            FakeResp(200, {"files": []}),  # folder query -> not found
            FakeResp(200, {"id": "folder-01", "name": "Colab Hub"}),  # folder create
            FakeResp(200, {"id": "file-01", "name": "train.ipynb", "parents": ["folder-01"], "webViewLink": "https://drive.google.com/file/d/file-01/view"}),
        ]
    )
    created = _publish_via_drive_sync(
        sess,
        fake_creds,
        filename="train.ipynb",
        ipynb_bytes=nb_bytes,
        folder_name="Colab Hub",
        existing_file_id=None,
        force_new=False,
    )
    assert created["file_id"] == "file-01"
    assert created["updated"] is False
    assert created["colab_url"] == "https://colab.research.google.com/drive/file-01"
    assert calls[2][0] == "POST"
    assert b"application/vnd.google.colaboratory" in (calls[2][3] or b"")
    assert b"folder-01" in (calls[2][3] or b"")

    # 2. Update existing file -> 404 in Drive -> auto-recreates cleanly
    calls.clear()
    sess2 = FakeAuthSession(
        [
            FakeResp(404, {"error": {"message": "File not found"}}),  # PATCH returns 404
            FakeResp(200, {"files": [{"id": "folder-01", "name": "Colab Hub"}]}),  # reuse folder
            FakeResp(200, {"id": "file-02", "name": "train.ipynb", "parents": ["folder-01"]}),
        ]
    )
    recreated = _publish_via_drive_sync(
        sess2,
        fake_creds,
        filename="train.ipynb",
        ipynb_bytes=nb_bytes,
        folder_name="Colab Hub",
        existing_file_id="file-01",
        force_new=False,
    )
    assert recreated["file_id"] == "file-02"
    assert recreated["updated"] is False
    assert calls[0][0] == "PATCH"
    assert calls[2][0] == "POST"

    # 3. Missing drive.file scope raises clear guidance
    bad_creds = SimpleNamespace(scopes=["https://www.googleapis.com/auth/colaboratory"])
    with pytest.raises(RuntimeError, match="drive.file"):
        _publish_via_drive_sync(
            FakeAuthSession([]),
            bad_creds,
            filename="train.ipynb",
            ipynb_bytes=nb_bytes,
            folder_name="Colab Hub",
            existing_file_id=None,
            force_new=False,
        )


@pytest.mark.asyncio
async def test_template_publish_colab_mounted_drive_download_and_mcp(client):
    demo_store.reset()
    await client.post("/api/v1/auth/setup", json={"username": "admin", "password": "AdminPassword123!"})
    await telemetry_poller.poll_once()

    accs = (await client.get("/api/v1/accounts")).json()
    assert len(accs) >= 2
    acc1 = accs[0]

    # Create a shell template and a notebook template
    r_sh = await client.post(
        "/api/v1/templates",
        json={
            "name": "环境初始化",
            "description": "Install PyTorch & deps",
            "kind": "shell",
            "content": "nvidia-smi\npip install -q transformers\n",
        },
    )
    assert r_sh.status_code == 201
    sh_tpl = r_sh.json()

    # Download shell template converted as valid .ipynb notebook
    r_dl_nb = await client.get(f"/api/v1/templates/{sh_tpl['id']}/download?as_notebook=true")
    assert r_dl_nb.status_code == 200
    assert ".ipynb" in r_dl_nb.headers["content-disposition"]
    parsed_nb = nbformat.reads(r_dl_nb.text, as_version=4)
    assert parsed_nb.metadata["colab"]["provenance"] == []
    assert any("%%bash" in c.source for c in parsed_nb.cells if c.cell_type == "code")

    # Download raw shell script when as_notebook=false
    r_dl_raw = await client.get(f"/api/v1/templates/{sh_tpl['id']}/download?as_notebook=false")
    assert r_dl_raw.status_code == 200
    assert "nvidia-smi" in r_dl_raw.text

    # Publish to Colab (first time creates new file)
    r_pub1 = await client.post(
        f"/api/v1/templates/{sh_tpl['id']}/publish-colab",
        json={"google_account_id": acc1["id"], "folder_name": "Colab Hub"},
    )
    assert r_pub1.status_code == 200
    pub1 = r_pub1.json()
    assert pub1["updated"] is False
    assert pub1["colab_url"].startswith("https://colab.research.google.com/drive/")
    assert pub1["filename"].endswith(".ipynb")

    # Second publish for same account updates in-place (same file_id)
    r_pub2 = await client.post(
        f"/api/v1/templates/{sh_tpl['id']}/publish-colab",
        json={"google_account_id": acc1["id"], "folder_name": "Colab Hub"},
    )
    assert r_pub2.status_code == 200
    pub2 = r_pub2.json()
    assert pub2["updated"] is True
    assert pub2["file_id"] == pub1["file_id"]

    # force_new creates a distinct file_id
    r_pub3 = await client.post(
        f"/api/v1/templates/{sh_tpl['id']}/publish-colab",
        json={"google_account_id": acc1["id"], "folder_name": "Colab Hub", "force_new": True},
    )
    assert r_pub3.status_code == 200
    assert r_pub3.json()["updated"] is False
    assert r_pub3.json()["file_id"] != pub1["file_id"]

    # Template detail includes colab_links
    r_detail = await client.get(f"/api/v1/templates/{sh_tpl['id']}")
    assert acc1["id"] in r_detail.json()["colab_links"]

    # Save to mounted Drive succeeds on m-s-demo-a100-01 (has MyDrive)
    r_md = await client.post(
        f"/api/v1/templates/{sh_tpl['id']}/save-mounted-drive",
        json={"endpoint": "m-s-demo-a100-01", "dir_path": "content/drive/MyDrive/Colab Notebooks"},
    )
    assert r_md.status_code == 200
    saved_path = r_md.json()["path"]
    assert saved_path.startswith("content/drive/MyDrive/Colab Notebooks/")
    assert saved_path.endswith(".ipynb")
    assert saved_path in demo_store.runtimes["m-s-demo-a100-01"].files

    # Save to mounted Drive fails cleanly on m-s-demo-t4-02 (Drive not mounted)
    r_md_fail = await client.post(
        f"/api/v1/templates/{sh_tpl['id']}/save-mounted-drive",
        json={"endpoint": "m-s-demo-t4-02"},
    )
    assert r_md_fail.status_code == 424
    assert "挂载 Google Drive" in r_md_fail.json()["detail"]

    # Unlink colab link
    r_un = await client.delete(f"/api/v1/templates/{sh_tpl['id']}/colab-links/{acc1['id']}")
    assert r_un.status_code == 200
    assert r_un.json()["removed"] is True

    # MCP publish & mounted drive save
    mcp_pub = await mcp_publish_template_to_colab(template_id=sh_tpl["id"], google_account_id=acc1["id"])
    assert mcp_pub["colab_url"].startswith("https://colab.research.google.com/drive/")
    mcp_md = await mcp_save_template_to_mounted_drive(template_id=sh_tpl["id"], endpoint="m-s-demo-a100-01")
    assert mcp_md["ok"] is True


@pytest.mark.asyncio
async def test_auto_snipe_retry_503_circuit_breaker_fallback_auto_job_and_mcp(client):
    demo_store.reset()
    prev_cap = snipe_manager.sleep_cap_sec
    snipe_manager.sleep_cap_sec = 0.02
    try:
        await client.post("/api/v1/auth/setup", json={"username": "admin", "password": "AdminPassword123!"})
        await telemetry_poller.poll_once()

        # Increase concurrency limit so multiple sniped sessions can coexist in tests
        r_set = await client.put("/api/v1/settings", json={"max_concurrent_sessions_per_account": 10})
        assert r_set.status_code == 200

        accs = (await client.get("/api/v1/accounts")).json()
        acc1 = next(a for a in accs if a["email"] == "researcher@example.com")
        acc2 = next(a for a in accs if a["email"] == "gpu-pool@example.com")

        # 1. Retry HTTP 503 (outcome=2) twice, succeed on attempt 3
        demo_store.assign_failures[(acc1["email"], "T4")] = [
            "Colab temporarily out of T4 capacity or restricted (HTTP 503) (outcome=2).",
            "Colab temporarily out of T4 capacity or restricted (HTTP 503) (outcome=2).",
        ]
        r1 = await client.post(
            "/api/v1/snipe-tasks",
            json={
                "name": "Snipe T4",
                "account_ids": [acc1["id"]],
                "accelerators": ["T4"],
                "interval_sec": 1,
                "max_attempts": 10,
                "max_wait_min": 5,
            },
        )
        assert r1.status_code == 201
        done1 = await _wait_snipe_done(client, r1.json()["id"])
        assert done1["status"] == "succeeded"
        assert done1["attempts_made"] == 3
        assert done1["acquired_accelerator"] == "T4"
        assert done1["acquired_endpoint"] is not None
        assert done1["acquired_colab_url"].startswith("https://colab.research.google.com/")

        # 2. Multi-account rotation + outcome=5 (DENYLISTED) circuit breaker + auto-run template
        r_tpl = await client.post(
            "/api/v1/templates",
            json={"name": "Auto Train", "kind": "python", "content": "print('auto train started')"},
        )
        tpl_id = r_tpl.json()["id"]

        demo_store.assign_failures[(acc1["email"], "T4")] = [
            "Google Colab 拒绝分配 T4（outcome=5 / DENYLISTED）：当前账号可能触发了风控限制"
        ]
        demo_store.assign_failures[(acc2["email"], "T4")] = [
            "Colab temporarily out of T4 capacity or restricted (HTTP 503) (outcome=2)."
        ]
        r2 = await client.post(
            "/api/v1/snipe-tasks",
            json={
                "name": "Rotate Accounts + Auto Job",
                "account_ids": [acc1["id"], acc2["id"]],
                "accelerators": ["T4"],
                "interval_sec": 1,
                "max_attempts": 10,
                "auto_job": {
                    "source_type": "local_template",
                    "source_ref": tpl_id,
                    "parameters": {"lr": 0.001},
                },
            },
        )
        assert r2.status_code == 201
        done2 = await _wait_snipe_done(client, r2.json()["id"])
        assert done2["status"] == "succeeded"
        assert acc1["id"] in done2["skipped_account_ids"]
        assert acc1["id"] in done2["skipped_reasons"]
        assert done2["acquired_account_id"] == acc2["id"]
        assert done2["triggered_job_id"] is not None

        # 3. Hardware fallback: H100 -> HTTP 400 (skip pair) -> acquires L4
        demo_store.assign_failures[(acc1["email"], "H100")] = [
            "Account is not entitled to H100 (HTTP 400)."
        ]
        r3 = await client.post(
            "/api/v1/snipe-tasks",
            json={
                "name": "Fallback H100 to L4",
                "account_ids": [acc1["id"]],
                "accelerators": ["H100", "L4"],
                "interval_sec": 1,
                "max_attempts": 5,
            },
        )
        assert r3.status_code == 201
        done3 = await _wait_snipe_done(client, r3.json()["id"])
        assert done3["status"] == "succeeded"
        assert done3["acquired_accelerator"] == "L4"
        assert f"{acc1['id']}:H100" in done3["skipped_reasons"]

        # 4. All candidates circuit-broken -> fails immediately instead of looping
        demo_store.assign_failures[(acc1["email"], "A100")] = [
            "Google Colab 拒绝分配 A100（outcome=5 / DENYLISTED）"
        ]
        r4 = await client.post(
            "/api/v1/snipe-tasks",
            json={
                "name": "All Denylisted",
                "account_ids": [acc1["id"]],
                "accelerators": ["A100"],
                "interval_sec": 1,
                "max_attempts": 20,
            },
        )
        done4 = await _wait_snipe_done(client, r4.json()["id"])
        assert done4["status"] == "failed"
        assert done4["attempts_made"] == 1

        # 5. MCP create / list / cancel + REST delete
        snipe_manager.sleep_cap_sec = None  # let cancel catch it mid-sleep
        demo_store.assign_failures[(acc2["email"], "T4")] = [
            "Colab temporarily out of T4 capacity or restricted (HTTP 503) (outcome=2)."
        ] * 5
        mcp_created = await mcp_create_snipe_task(
            account_ids=[acc2["id"]],
            accelerators=["T4"],
            name="MCP Cancel Test",
            interval_sec=60,
            max_attempts=10,
        )
        await asyncio.sleep(0.1)
        listed = await mcp_list_snipe_tasks(include_finished=True)
        assert any(t["id"] == mcp_created["id"] for t in listed)

        cancelled = await mcp_cancel_snipe_task(mcp_created["id"])
        assert cancelled["status"] == "cancelled"

        r_del = await client.delete(f"/api/v1/snipe-tasks/{mcp_created['id']}")
        assert r_del.status_code == 200
    finally:
        await snipe_manager.stop()
        snipe_manager.sleep_cap_sec = prev_cap
