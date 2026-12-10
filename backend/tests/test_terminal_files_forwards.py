"""Tests for Stage 3: online exec, files, logs+metric parsing, processes, port forwards+proxy, drivemount."""

from __future__ import annotations

import asyncio

import asyncssh
import pytest

from app.services.demo_backend import demo_store
from app.services.log_parser import parse_log_analysis
from app.services.runtime_exec import DriveMountState, RuntimeExecutor
from app.services.ssh_mux import (
    ManagedSSHConnection,
    SSHMuxManager,
    build_pty_command,
    sanitize_tmux_session,
)
from app.services.telemetry import telemetry_poller


@pytest.mark.asyncio
async def test_exec_files_logs_processes_and_forwards(client):
    demo_store.reset()
    await client.post("/api/v1/auth/setup", json={"username": "admin", "password": "AdminPassword123!"})
    await telemetry_poller.poll_once()

    ep = "m-s-demo-a100-01"

    # 1. Online code exec (JSON + SSE)
    r = await client.post(
        f"/api/v1/sessions/{ep}/exec",
        json={"code": "print('hello colab')", "kind": "python"},
    )
    assert r.status_code == 200
    assert len(r.json()["outputs"]) >= 1

    r_sse = await client.post(
        f"/api/v1/sessions/{ep}/exec/stream",
        json={"code": "nvidia-smi", "kind": "shell"},
    )
    assert r_sse.status_code == 200
    assert "event: done" in r_sse.text

    # 2. Remote Files: list, upload, preview, download, mkdir, delete, protected path guard
    r = await client.get(f"/api/v1/sessions/{ep}/files?path=content")
    assert r.status_code == 200
    names = [i["name"] for i in r.json()["items"]]
    assert "train.log" in names

    r = await client.post(
        f"/api/v1/sessions/{ep}/files/upload",
        data={"dir_path": "content"},
        files={"file": ("hello.txt", b"hello world 123\n", "text/plain")},
    )
    assert r.status_code == 200
    assert r.json()["path"] == "content/hello.txt"

    r = await client.get(f"/api/v1/sessions/{ep}/files/preview?path=content/hello.txt")
    assert r.status_code == 200
    assert "hello world 123" in r.json()["content"]

    r = await client.get(f"/api/v1/sessions/{ep}/files/download?path=content/hello.txt")
    assert r.status_code == 200
    assert r.content == b"hello world 123\n"

    r = await client.post(
        f"/api/v1/sessions/{ep}/files/mkdir",
        json={"dir_path": "content", "folder_name": "outputs"},
    )
    assert r.status_code == 200

    # Protected path cannot be deleted
    r = await client.delete(f"/api/v1/sessions/{ep}/files?path=content")
    assert r.status_code == 400

    # Normal file delete works
    r = await client.delete(f"/api/v1/sessions/{ep}/files?path=content/hello.txt")
    assert r.status_code == 200

    # 3. Log tail + tqdm progress & Loss curve extraction
    r = await client.get(f"/api/v1/sessions/{ep}/logs/tail?path=content/train.log&lines=100")
    assert r.status_code == 200
    log_data = r.json()
    assert log_data["progress"]["pct"] == 45.0
    assert "loss" in log_data["metric_series"]
    assert len(log_data["metric_series"]["loss"]) >= 4
    assert log_data["latest_metrics"]["loss"] == 0.4521

    # 4. Processes: scan, protected block, kill
    r = await client.get(f"/api/v1/sessions/{ep}/processes")
    assert r.status_code == 200
    procs = r.json()["processes"]
    assert any(p["pid"] == 1421 for p in procs)

    # Protected process (jupyter-server PID 88) rejected
    r = await client.post(f"/api/v1/sessions/{ep}/processes/kill", json={"pid": 88, "force": True})
    assert r.status_code == 400

    # Normal process killed
    r = await client.post(f"/api/v1/sessions/{ep}/processes/kill", json={"pid": 1421, "force": False})
    assert r.status_code == 200
    assert r.json()["signal"] == "SIGTERM"

    # 5. Port forward: reject reserved 8080, open 7860 with custom slug, test domain-path auth proxy
    r = await client.post("/api/v1/forwards", json={"endpoint": ep, "remote_port": 8080})
    assert r.status_code == 400

    r = await client.post(
        "/api/v1/forwards",
        json={"endpoint": ep, "remote_port": 7860, "slug": "gradio", "label": "Gradio UI", "protocol": "http"},
    )
    assert r.status_code == 201
    fwd = r.json()
    assert fwd["status"] == "active"
    assert fwd["proxy_url"] == "/p/gradio/"

    # Authenticated Cookie JWT accesses /p/gradio/ and /p/gradio (redirects to /p/gradio/)
    r_redir = await client.get("/p/gradio", follow_redirects=False)
    assert r_redir.status_code == 307
    assert r_redir.headers["location"] == "/p/gradio/"

    r_proxy = await client.get("/p/gradio/")
    assert r_proxy.status_code == 200
    assert "Colab Hub Demo Forwarded Service" in r_proxy.text
    assert "7860" in r_proxy.text

    # Backward-compatible legacy proxy path still works
    r_legacy = await client.get(fwd["legacy_proxy_url"])
    assert r_legacy.status_code == 200

    # Create API key and verify unauthenticated access is blocked (302 for browser HTML, 401 for API)
    api_key = (
        await client.post("/api/v1/auth/api-keys", json={"name": "proxy-key", "scopes": ["read", "write"]})
    ).json()["raw_key"]
    saved_cookies = dict(client.cookies)
    client.cookies.clear()

    r_unauth_api = await client.get("/p/gradio/", headers={"Accept": "application/json"})
    assert r_unauth_api.status_code == 401

    r_unauth_browser = await client.get("/p/gradio/", headers={"Accept": "text/html"}, follow_redirects=False)
    assert r_unauth_browser.status_code == 302
    assert r_unauth_browser.headers["location"].startswith("/login?next=/p/gradio/")

    # API key Bearer token grants access to forwarded service (e.g. vLLM / llama.cpp OpenAI endpoint)
    r_key_proxy = await client.get("/p/gradio/", headers={"Authorization": f"Bearer {api_key}"})
    assert r_key_proxy.status_code == 200

    for k, v in saved_cookies.items():
        client.cookies.set(k, v)

    r = await client.delete(f"/api/v1/forwards/{fwd['id']}")
    assert r.status_code == 200

    # 6. DriveMount demo
    r = await client.post(f"/api/v1/sessions/{ep}/drivemount", json={"mount_path": "/content/drive"})
    assert r.status_code == 200
    assert r.json()["status"] == "completed"


def test_log_parser_detects_fatal_error():
    sample = (
        "step 10/100 loss=1.500\n"
        "step 20/100 loss=1.100\n"
        "Traceback (most recent call last):\n"
        "RuntimeError: CUDA out of memory.\n"
    )
    res = parse_log_analysis(sample)
    assert res["ended_fatal"] is True
    assert res["error_count"] >= 2
    assert len(res["metric_series"]["loss"]) == 2


def test_drivemount_confirm_and_cancel_state_transitions():
    executor = RuntimeExecutor()
    st_starting = DriveMountState(
        mount_id="m-starting",
        endpoint="ep-1",
        account_email="user@example.com",
        mount_path="/content/drive",
        status="starting",
        message="正在初始化 Google Drive 挂载...",
    )
    executor._drive_mounts[st_starting.mount_id] = st_starting

    res_cancel = executor.confirm_drivemount("m-starting", cancel=True)
    assert res_cancel["status"] == "failed"
    assert res_cancel["consent_url"] is None
    assert st_starting.cancelled is True
    assert st_starting.confirm_event.is_set()

    st_waiting = DriveMountState(
        mount_id="m-waiting",
        endpoint="ep-1",
        account_email="user@example.com",
        mount_path="/content/drive",
        status="waiting_consent",
        consent_url="https://accounts.google.com/consent",
        message="请授权",
    )
    executor._drive_mounts[st_waiting.mount_id] = st_waiting

    res_confirm = executor.confirm_drivemount("m-waiting", cancel=False)
    assert res_confirm["status"] == "mounting"
    assert res_confirm["consent_url"] is None
    assert st_waiting.cancelled is False
    assert st_waiting.confirm_event.is_set()


def test_build_pty_command_tmux_options_and_sanitization():
    assert sanitize_tmux_session("  ") == "colabhub"
    assert sanitize_tmux_session("tab; rm -rf /") == "tab-rm-rf"
    assert len(sanitize_tmux_session("a" * 80)) == 32

    cmd_on = build_pty_command(
        cols=10,
        rows=5,
        use_tmux=True,
        tmux_session="colabhub-2",
        tmux_mouse=True,
    )
    assert "history-limit 20000" in cmd_on
    assert "mouse on" in cmd_on
    assert "set-clipboard on" in cmd_on
    assert "terminal-features ',xterm*:clipboard'" in cmd_on
    assert "window-size latest" in cmd_on
    assert "-x 20 -y 8" in cmd_on
    assert "attach-session -t colabhub-2" in cmd_on

    cmd_off = build_pty_command(
        cols=120,
        rows=36,
        use_tmux=True,
        tmux_session="colabhub",
        tmux_mouse=False,
    )
    assert "mouse off" in cmd_off

    cmd_direct = build_pty_command(use_tmux=False)
    assert "tmux" not in cmd_direct
    assert "exec ${SHELL:-/bin/bash} -l" in cmd_direct


@pytest.mark.asyncio
async def test_ssh_mux_recycles_connection_on_channel_open_error():
    class _FakeConn:
        def __init__(self, fail_open: bool = False):
            self.fail_open = fail_open
            self.closed = False
            self.created_cmds: list[str] = []

        def is_closed(self) -> bool:
            return self.closed

        def close(self) -> None:
            self.closed = True

        async def create_process(self, cmd: str, **_kwargs):
            self.created_cmds.append(cmd)
            if self.fail_open:
                raise asyncssh.ChannelOpenError(1, "open failed")
            return {"ok": True, "cmd": cmd}

    mgr = SSHMuxManager()
    bad_conn = _FakeConn(fail_open=True)
    good_conn = _FakeConn(fail_open=False)
    recycled_endpoints: list[str] = []

    async def _fake_get_conn(_db, _endpoint: str):
        return bad_conn

    async def _fake_recycle(_db, endpoint: str):
        recycled_endpoints.append(endpoint)
        return good_conn

    mgr.get_connection = _fake_get_conn  # type: ignore[method-assign]
    mgr.recycle_connection = _fake_recycle  # type: ignore[method-assign]

    proc = await mgr.open_pty(None, "m-s-test-01", cols=100, rows=30, use_tmux=True)  # type: ignore[arg-type]
    assert proc["ok"] is True
    assert recycled_endpoints == ["m-s-test-01"]
    assert len(bad_conn.created_cmds) == 1
    assert len(good_conn.created_cmds) == 1

    # ManagedSSHConnection.is_alive detects finished bridge task immediately
    done_task = asyncio.create_task(asyncio.sleep(0))
    await done_task
    managed = ManagedSSHConnection(
        endpoint="m-s-test-01",
        conn=good_conn,  # type: ignore[arg-type]
        bridge_server=None,  # type: ignore[arg-type]
        bridge_tasks=[done_task],
    )
    assert managed.is_alive() is False
