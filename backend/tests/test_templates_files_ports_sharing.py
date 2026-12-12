"""Tests for online exec SSE/JKC patch, local templates + MCP, rich file ops, port scanner, and forward sharing."""

from __future__ import annotations

import asyncio
import json

import pytest
from jupyter_kernel_client.wsclient import JupyterSubprotocol, KernelWebSocketClient

from app.mcp_server import (
    mcp_create_template,
    mcp_delete_template,
    mcp_get_template,
    mcp_list_templates,
    mcp_list_vm_ports,
    mcp_update_template,
)
from app.services.demo_backend import demo_store
from app.services.runtime_exec import _patch_jupyter_kernel_client
from app.services.ssh_mux import ActiveForwardHandle, ssh_mux
from app.services.telemetry import telemetry_poller


def test_jupyter_kernel_client_default_protocol_patch():
    _patch_jupyter_kernel_client()
    client = KernelWebSocketClient(
        "ws://127.0.0.1:8080/api/kernels/k1/channels",
        subprotocol=JupyterSubprotocol.DEFAULT,
        extra_params={"colab-runtime-proxy-token": "secret-tok"},
        session="sess-abc",
    )
    assert client._colab_extra_params == {"colab-runtime-proxy-token": "secret-tok"}
    assert client.session.session == "sess-abc"

    # Standard Jupyter DEFAULT JSON frame omits top-level msg_id/msg_type
    raw = json.dumps(
        {
            "channel": "iopub",
            "header": {"msg_id": "m-1", "msg_type": "stream"},
            "parent_header": {"msg_id": "p-1"},
            "metadata": {},
            "content": {"name": "stdout", "text": "CUDA: True\n"},
        }
    )
    client._on_message(None, raw)
    queued = client._iopub_msg_queue.get_nowait()
    assert queued["msg_id"] == "m-1"
    assert queued["msg_type"] == "stream"
    assert queued["content"]["text"] == "CUDA: True\n"


@pytest.mark.asyncio
async def test_exec_stream_headers_and_error_delivery(client):
    demo_store.reset()
    await client.post("/api/v1/auth/setup", json={"username": "admin", "password": "AdminPassword123!"})
    await telemetry_poller.poll_once()

    r_ok = await client.post(
        "/api/v1/sessions/m-s-demo-a100-01/exec/stream",
        json={"code": "print('ok')", "kind": "python"},
    )
    assert r_ok.status_code == 200
    assert r_ok.headers.get("x-accel-buffering") == "no"
    assert ": connected" in r_ok.text
    assert "event: done" in r_ok.text

    # Nonexistent endpoint must stream an error payload BEFORE event: done
    r_err = await client.post(
        "/api/v1/sessions/m-s-nonexistent/exec/stream",
        json={"code": "print('hi')", "kind": "python"},
    )
    assert r_err.status_code == 200
    assert '"output_type": "error"' in r_err.text
    assert r_err.text.index('"output_type": "error"') < r_err.text.index("event: done")


@pytest.mark.asyncio
async def test_local_templates_crud_upload_import_run_and_mcp(client):
    demo_store.reset()
    await client.post("/api/v1/auth/setup", json={"username": "admin", "password": "AdminPassword123!"})
    await telemetry_poller.poll_once()

    # 1. Create a multi-cell notebook template
    r_nb = await client.post(
        "/api/v1/templates",
        json={
            "name": "ComfyUI Launcher",
            "description": "Start ComfyUI on port 8188",
            "kind": "notebook",
            "tags": ["comfyui", "gpu"],
            "cells": [
                {"cell_type": "markdown", "source": "# Launch ComfyUI"},
                {"cell_type": "code", "source": 'port = 8188 # @param {type:"integer"}\nprint("Port:", port)'},
            ],
        },
    )
    assert r_nb.status_code == 201
    nb_tpl = r_nb.json()
    assert nb_tpl["filename"] == "ComfyUI_Launcher.ipynb"
    assert nb_tpl["cell_count"] == 2
    assert "Port:" in nb_tpl["merged_code"]
    assert nb_tpl["notebook"]["parameters"][0]["name"] == "port"

    # 2. Upload a shell script file
    r_up = await client.post(
        "/api/v1/templates/upload",
        data={"name": "Install Deps", "tags": "setup,bash"},
        files={"file": ("install.sh", b"#!/bin/bash\npip install -q torch\n", "text/x-shellscript")},
    )
    assert r_up.status_code == 201
    sh_tpl = r_up.json()
    assert sh_tpl["kind"] == "shell"
    assert sh_tpl["source_origin"] == "upload"

    # 3. Import from mounted Drive file into local templates
    r_imp = await client.post(
        "/api/v1/templates/import-source",
        json={
            "source_type": "drive_mount",
            "source_ref": "content/drive/MyDrive/colab-templates/finetune_lora.ipynb",
            "endpoint": "m-s-demo-a100-01",
            "name": "LoRA Imported",
        },
    )
    assert r_imp.status_code == 201
    imp_tpl = r_imp.json()
    assert imp_tpl["kind"] == "notebook"
    assert imp_tpl["source_origin"] == "imported"

    # 4. List & filter templates
    r_list = await client.get("/api/v1/templates?kind=notebook&q=ComfyUI")
    assert r_list.status_code == 200
    assert len(r_list.json()) == 1
    assert r_list.json()[0]["id"] == nb_tpl["id"]

    # 5. Update template
    r_upd = await client.patch(
        f"/api/v1/templates/{nb_tpl['id']}",
        json={"description": "Updated ComfyUI launcher", "tags": ["comfyui", "v2"]},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["description"] == "Updated ComfyUI launcher"

    # 6. Run local template as reuse job
    r_run = await client.post(
        "/api/v1/jobs/run",
        json={
            "source_type": "local_template",
            "source_ref": nb_tpl["id"],
            "target_endpoint": "m-s-demo-a100-01",
            "parameters": {"port": 8188},
        },
    )
    assert r_run.status_code == 201
    assert r_run.json()["source_type"] == "local_template"

    # 7. MCP template tools CRUD
    mcp_created = await mcp_create_template(
        name="MCP Quick Check",
        kind="python",
        content="print('from mcp')",
        tags=["mcp", "diag"],
    )
    assert mcp_created["source_origin"] == "mcp"
    listed = await mcp_list_templates(query="MCP Quick")
    assert any(t["id"] == mcp_created["id"] for t in listed)
    fetched = await mcp_get_template(mcp_created["id"])
    assert "from mcp" in fetched["content"]
    updated = await mcp_update_template(mcp_created["id"], description="edited via mcp")
    assert updated["description"] == "edited via mcp"
    deleted = await mcp_delete_template(mcp_created["id"])
    assert deleted["ok"] is True


@pytest.mark.asyncio
async def test_rich_remote_files_rename_chmod_edit_batch_delete(client):
    demo_store.reset()
    await client.post("/api/v1/auth/setup", json={"username": "admin", "password": "AdminPassword123!"})
    await telemetry_poller.poll_once()

    ep = "m-s-demo-a100-01"

    # List returns rich metadata (mode/perms/owner/group)
    r_list = await client.get(f"/api/v1/sessions/{ep}/files?path=content")
    assert r_list.status_code == 200
    items = r_list.json()["items"]
    train_py = next(i for i in items if i["name"] == "train.py")
    assert train_py["mode"] == "0644"
    assert train_py["perms"].endswith("rw-r--r--")
    assert train_py["owner"] == "root"

    # Chmod file to 0755
    r_chmod = await client.post(
        f"/api/v1/sessions/{ep}/files/chmod",
        json={"paths": ["content/train.py"], "mode": "755", "recursive": False},
    )
    assert r_chmod.status_code == 200
    r_list2 = await client.get(f"/api/v1/sessions/{ep}/files?path=content")
    train_py2 = next(i for i in r_list2.json()["items"] if i["name"] == "train.py")
    assert train_py2["mode"] == "0755"
    assert train_py2["perms"].endswith("rwxr-xr-x")

    # Invalid chmod rejected
    r_bad = await client.post(
        f"/api/v1/sessions/{ep}/files/chmod",
        json={"paths": ["content/train.py"], "mode": "999"},
    )
    assert r_bad.status_code == 422

    # Edit file content
    r_save = await client.put(
        f"/api/v1/sessions/{ep}/files/content",
        json={"path": "content/train.py", "content": "print('edited content')\n"},
    )
    assert r_save.status_code == 200
    r_prev = await client.get(f"/api/v1/sessions/{ep}/files/preview?path=content/train.py")
    assert r_prev.json()["content"] == "print('edited content')\n"

    # Rename file
    r_ren = await client.post(
        f"/api/v1/sessions/{ep}/files/rename",
        json={"path": "content/train.py", "new_name": "train_v2.py"},
    )
    assert r_ren.status_code == 200
    assert r_ren.json()["new_path"] == "content/train_v2.py"

    # Batch delete (mix of deletable + protected path)
    r_bdel = await client.post(
        f"/api/v1/sessions/{ep}/files/batch-delete",
        json={"paths": ["content/train_v2.py", "content"]},
    )
    assert r_bdel.status_code == 200
    bdel = r_bdel.json()
    assert "content/train_v2.py" in bdel["deleted"]
    assert len(bdel["errors"]) == 1
    assert bdel["errors"][0]["path"] == "content"


async def _start_echo_headers_server():
    async def _handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            req_line = (await asyncio.wait_for(reader.readline(), timeout=2.0)).decode("latin-1").strip()
            path = req_line.split(" ")[1] if len(req_line.split(" ")) >= 2 else "/"
            hdrs: dict[str, str] = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=2.0)
                if line in (b"\r\n", b"\n", b""):
                    break
                k, _, v = line.decode("latin-1").partition(":")
                hdrs[k.strip().lower()] = v.strip()
            payload = json.dumps({"path": path, "headers": hdrs}).encode("utf-8")
            resp = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: application/json\r\n"
                f"Content-Length: {len(payload)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii") + payload
            writer.write(resp)
            await writer.drain()
        finally:
            writer.close()

    srv = await asyncio.start_server(_handler, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


@pytest.mark.asyncio
async def test_listening_ports_and_forward_public_and_header_token_sharing(client):
    demo_store.reset()
    await client.post("/api/v1/auth/setup", json={"username": "admin", "password": "AdminPassword123!"})
    await telemetry_poller.poll_once()

    ep = "m-s-demo-a100-01"

    # 1. Scan listening ports via API & MCP
    r_ports = await client.get(f"/api/v1/sessions/{ep}/ports")
    assert r_ports.status_code == 200
    ports = r_ports.json()["ports"]
    assert any(p["port"] == 8188 and p["suggested_label"] == "ComfyUI" for p in ports)
    assert any(p["port"] == 8080 and p["is_reserved"] is True for p in ports)

    mcp_ports = await mcp_list_vm_ports(ep)
    assert len(mcp_ports["ports"]) >= 3

    # 2. Create public forward and attach echo server
    r_fwd = await client.post(
        "/api/v1/forwards",
        json={
            "endpoint": ep,
            "remote_port": 8188,
            "slug": "share-api",
            "label": "Shared API",
            "protocol": "http",
            "access_mode": "public",
        },
    )
    assert r_fwd.status_code == 201
    fwd = r_fwd.json()
    assert fwd["access_mode"] == "public"

    # Replace demo listener with header-echo server to verify stripped headers/query params
    echo_srv, echo_port = await _start_echo_headers_server()
    old_handle = ssh_mux._forwards[fwd["id"]]
    old_handle.listener.close()
    ssh_mux._forwards[fwd["id"]] = ActiveForwardHandle(
        forward_id=fwd["id"],
        slug=fwd["slug"],
        endpoint=ep,
        remote_port=8188,
        local_host="127.0.0.1",
        local_port=echo_port,
        listener=echo_srv,
        access_mode="public",
    )

    saved_cookies = dict(client.cookies)
    try:
        # Public access works with NO cookies and NO auth headers
        client.cookies.clear()
        r_pub = await client.get("/p/share-api/v1/models")
        assert r_pub.status_code == 200
        assert r_pub.json()["path"] == "/v1/models"

        # Restore admin cookie to switch access_mode live -> header_token
        for k, v in saved_cookies.items():
            client.cookies.set(k, v)
        r_patch = await client.patch(
            f"/api/v1/forwards/{fwd['id']}",
            json={
                "access_mode": "header_token",
                "auth_header_name": "X-Share-Secret",
                "auth_token_prefix": "",
                "auth_token": "top-secret-999",
            },
        )
        assert r_patch.status_code == 200
        patched = r_patch.json()
        assert patched["access_mode"] == "header_token"
        assert patched["auth_header_name"] == "X-Share-Secret"
        assert patched["auth_token"] == "top-secret-999"

        # Panel owner cookie still accesses directly
        r_owner = await client.get("/p/share-api/v1/models")
        assert r_owner.status_code == 200

        # Without cookie: missing/wrong header rejected with 401
        client.cookies.clear()
        r_nohdr = await client.get("/p/share-api/v1/models")
        assert r_nohdr.status_code == 401
        r_wrong = await client.get("/p/share-api/v1/models", headers={"X-Share-Secret": "wrong"})
        assert r_wrong.status_code == 401

        # Correct custom header grants access and is stripped before hitting upstream
        r_ok = await client.get(
            "/p/share-api/v1/models",
            headers={"X-Share-Secret": "top-secret-999"},
        )
        assert r_ok.status_code == 200
        assert "x-share-secret" not in r_ok.json()["headers"]

        # Query fallback ?_ch_token=... also works and strips _ch_token from upstream query
        r_qtok = await client.get("/p/share-api/v1/models?foo=1&_ch_token=top-secret-999")
        assert r_qtok.status_code == 200
        assert r_qtok.json()["path"] == "/v1/models?foo=1"

        # Regenerate token with Authorization: Bearer prefix
        for k, v in saved_cookies.items():
            client.cookies.set(k, v)
        r_regen = await client.patch(
            f"/api/v1/forwards/{fwd['id']}",
            json={
                "access_mode": "header_token",
                "auth_header_name": "Authorization",
                "auth_token_prefix": "Bearer ",
                "regenerate_token": True,
            },
        )
        assert r_regen.status_code == 200
        new_tok = r_regen.json()["auth_token"]
        assert new_tok and new_tok.startswith("cf_") and new_tok != "top-secret-999"

        client.cookies.clear()
        r_bearer = await client.get(
            "/p/share-api/v1/chat",
            headers={"Authorization": f"Bearer {new_tok}"},
        )
        assert r_bearer.status_code == 200
        assert "authorization" not in r_bearer.json()["headers"]
    finally:
        for k, v in saved_cookies.items():
            client.cookies.set(k, v)
        await client.delete(f"/api/v1/forwards/{fwd['id']}")
        echo_srv.close()
        await echo_srv.wait_closed()


@pytest.mark.asyncio
async def test_jobs_run_error_codes_colab_assign_formatting_and_nested_upload(client):
    from unittest.mock import AsyncMock, MagicMock, patch

    import requests
    from colab_cli.client import Accelerator, ColabRequestError, PostAssignmentResponse, Shape, Variant
    from pydantic import TypeAdapter

    from app.config import settings
    from app.database import get_session_factory
    from app.services.colab_manager import colab_manager
    from app.services.vm_ops import upload_vm_file

    demo_store.reset()
    await client.post("/api/v1/auth/setup", json={"username": "admin", "password": "AdminPassword123!"})
    await telemetry_poller.poll_once()

    accounts = (await client.get("/api/v1/accounts")).json()
    acc_id = accounts[0]["id"]

    # 1. Missing local template returns 404 (not 502)
    r_missing = await client.post(
        "/api/v1/jobs/run",
        json={
            "source_type": "local_template",
            "source_ref": "nonexistent-template-id",
            "create_session": {"google_account_id": acc_id, "accelerator": "T4"},
        },
    )
    assert r_missing.status_code == 404

    # 2. Upstream Colab assign failure returns 424 with full JSON detail (never 502 so Cloudflare won't overwrite body)
    tpl = (
        await client.post(
            "/api/v1/templates",
            json={"name": "GPU Test", "kind": "shell", "content": "echo hi\n"},
        )
    ).json()
    with patch(
        "app.services.source_fetcher.colab_manager.create_session",
        new=AsyncMock(side_effect=RuntimeError("Colab temporarily out of T4 capacity (HTTP 503) (outcome=5)")),
    ):
        r_dep = await client.post(
            "/api/v1/jobs/run",
            json={
                "source_type": "local_template",
                "source_ref": tpl["id"],
                "create_session": {"google_account_id": acc_id, "accelerator": "T4"},
            },
        )
    assert r_dep.status_code == 424
    assert "out of T4 capacity" in r_dep.json()["detail"]

    # 3. _assign_once_sync surfaces Colab response_body details and ValidationError outcome cleanly
    fake_resp = MagicMock()
    fake_resp.status_code = 503
    fake_client_503 = MagicMock()
    fake_client_503.assign.side_effect = ColabRequestError(
        "Failed to issue request POST /tun/m/assign: Service Unavailable",
        request=MagicMock(),
        response=fake_resp,
        response_body=")]}'\n{\"outcome\": 5}",
    )
    with pytest.raises(RuntimeError) as exc_503:
        colab_manager._assign_once_sync(fake_client_503, Variant.GPU, Accelerator.T4, Shape.STANDARD)
    assert "HTTP 503" in str(exc_503.value)
    assert "outcome=5" in str(exc_503.value)
    assert "DENYLISTED" in str(exc_503.value)

    fake_client_outcome = MagicMock()

    def _raise_val(*_a, **_kw):
        TypeAdapter(PostAssignmentResponse).validate_python({"outcome": 2})

    fake_client_outcome.assign.side_effect = _raise_val
    with pytest.raises(RuntimeError) as exc_val:
        colab_manager._assign_once_sync(fake_client_outcome, Variant.GPU, Accelerator.T4, Shape.STANDARD)
    assert "outcome=2" in str(exc_val.value)
    assert "T4" in str(exc_val.value)

    # 4. upload_vm_file creates missing nested job directories on Jupyter Contents API fallback
    calls: list[tuple[str, str, dict | None]] = []

    def _fake_get(url, **_kw):
        calls.append(("GET", url, None))
        resp = MagicMock(spec=requests.Response)
        resp.status_code = 404
        resp.ok = False
        return resp

    def _fake_put(url, **kw):
        calls.append(("PUT", url, kw.get("json")))
        resp = MagicMock(spec=requests.Response)
        resp.status_code = 201
        resp.ok = True
        return resp

    factory = get_session_factory()
    old_demo = settings.demo_mode
    settings.demo_mode = False
    try:
        async with factory() as db:
            with (
                patch("app.services.vm_ops.ssh_mux.open_sftp", new=AsyncMock(side_effect=RuntimeError("no ssh"))),
                patch(
                    "app.services.vm_ops._get_session_proxy",
                    new=AsyncMock(return_value=(MagicMock(), "https://mock-rt.colab.dev", "secret-proxy-tok")),
                ),
                patch("app.services.vm_ops.requests.get", side_effect=_fake_get),
                patch("app.services.vm_ops.requests.put", side_effect=_fake_put),
            ):
                res = await upload_vm_file(
                    db,
                    "m-s-demo-a100-01",
                    "content/colab_hub_jobs/abcd1234",
                    "Qwen4_部署.sh",
                    b"echo ok\n",
                )
        assert res["ok"] is True
        assert res["via"] == "contents"
        # Must create content/colab_hub_jobs and content/colab_hub_jobs/abcd1234 before uploading file
        put_paths = [(u, (j or {}).get("type")) for m, u, j in calls if m == "PUT"]
        assert put_paths[0] == ("https://mock-rt.colab.dev/api/contents/content/colab_hub_jobs", "directory")
        assert put_paths[1] == ("https://mock-rt.colab.dev/api/contents/content/colab_hub_jobs/abcd1234", "directory")
        assert put_paths[2][1] == "file"
        assert put_paths[2][0].endswith("/content/colab_hub_jobs/abcd1234/Qwen4_%E9%83%A8%E7%BD%B2.sh")
    finally:
        settings.demo_mode = old_demo
