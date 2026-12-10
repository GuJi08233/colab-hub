"""Web Terminal (xterm.js WS), online code execution (JSON & SSE), SSH reset, and DriveMount."""

from __future__ import annotations

import asyncio
import json
from typing import Literal

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db, get_session_factory
from app.security import (
    AuthPrincipal,
    get_current_principal,
    record_audit,
    require_write,
    resolve_principal_from_token_or_cookie,
)
from app.services.demo_backend import demo_store
from app.services.runtime_exec import runtime_executor
from app.services.ssh_mux import ssh_mux

router = APIRouter(tags=["terminal-exec"])


class ExecCodeRequest(BaseModel):
    code: str = Field(..., min_length=1)
    kind: Literal["python", "shell"] = "python"
    timeout_sec: float | None = Field(default=120.0, ge=0.0, le=3600.0)


class DriveMountRequest(BaseModel):
    mount_path: str = Field(default="/content/drive", min_length=1, max_length=256)


class DriveConfirmRequest(BaseModel):
    cancel: bool = False


@router.post("/api/v1/sessions/{endpoint}/exec")
async def exec_code(
    endpoint: str,
    payload: ExecCodeRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        outputs = await runtime_executor.execute_code(
            db,
            endpoint,
            payload.code,
            kind=payload.kind,
            timeout=payload.timeout_sec or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        await record_audit(
            db,
            action="session.exec",
            principal=principal,
            target_type="session",
            target_id=endpoint,
            request=request,
            status_str="failure",
            details={"kind": payload.kind, "error": str(exc)[:300]},
        )
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    await record_audit(
        db,
        action="session.exec",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
        details={"kind": payload.kind, "code_preview": payload.code[:160]},
    )
    return {"endpoint": endpoint, "kind": payload.kind, "outputs": outputs}


@router.post("/api/v1/sessions/{endpoint}/exec/stream")
async def exec_code_stream(
    endpoint: str,
    payload: ExecCodeRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    await record_audit(
        db,
        action="session.exec_stream",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
        details={"kind": payload.kind, "code_preview": payload.code[:160]},
    )

    queue: asyncio.Queue[dict | None] = asyncio.Queue()

    async def _runner() -> None:
        factory = get_session_factory()
        async with factory() as sdb:
            try:
                await runtime_executor.execute_code(
                    sdb,
                    endpoint,
                    payload.code,
                    kind=payload.kind,
                    timeout=payload.timeout_sec or None,
                    output_queue=queue,
                )
            except Exception as exc:
                await queue.put({"output_type": "error", "ename": type(exc).__name__, "evalue": str(exc)})
                await queue.put(None)

    task = asyncio.create_task(_runner())

    async def _gen():
        try:
            while True:
                item = await queue.get()
                if item is None:
                    yield "event: done\ndata: {}\n\n"
                    break
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(_gen(), media_type="text/event-stream")


@router.post("/api/v1/sessions/{endpoint}/ssh/reset")
async def reset_stale_ssh(
    endpoint: str,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    await ssh_mux.close_endpoint(endpoint)
    try:
        res = await runtime_executor.kill_stale_sshd(db, endpoint)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    await record_audit(
        db,
        action="session.ssh_reset",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
    )
    return res


@router.post("/api/v1/sessions/{endpoint}/drivemount")
async def start_drivemount(
    endpoint: str,
    payload: DriveMountRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        res = await runtime_executor.start_drivemount(db, endpoint, mount_path=payload.mount_path)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    await record_audit(
        db,
        action="session.drivemount",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
        details={"mount_path": payload.mount_path},
    )
    return res


@router.get("/api/v1/sessions/{endpoint}/drivemount/{mount_id}")
async def get_drivemount_status(
    endpoint: str,
    mount_id: str,
    _principal: AuthPrincipal = Depends(get_current_principal),
) -> dict:
    st = runtime_executor.get_drivemount(mount_id)
    if st is None or st["endpoint"] != endpoint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Drive mount task not found")
    return st


@router.post("/api/v1/sessions/{endpoint}/drivemount/{mount_id}/confirm")
async def confirm_drivemount(
    endpoint: str,
    mount_id: str,
    payload: DriveConfirmRequest,
    _principal: AuthPrincipal = Depends(require_write),
) -> dict:
    st = runtime_executor.get_drivemount(mount_id)
    if st is None or st["endpoint"] != endpoint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Drive mount task not found")
    return runtime_executor.confirm_drivemount(mount_id, cancel=payload.cancel)


async def _run_demo_terminal(ws: WebSocket, endpoint: str) -> None:
    rt = demo_store.runtimes.get(endpoint)
    if rt is None:
        await ws.send_json({"type": "error", "message": f"Demo runtime {endpoint} is not active"})
        await ws.close()
        return

    prompt = f"\r\n\x1b[1;32mroot@{endpoint}\x1b[0m:\x1b[1;34m/content\x1b[0m# "
    await ws.send_json(
        {
            "type": "output",
            "data": (
                f"\x1b[1;36mColab Hub Demo Web Terminal\x1b[0m (connected to {endpoint}, {rt.gpu_name or 'CPU'})\r\n"
                "Type 'help', 'ls', 'nvidia-smi', 'ps', 'pwd', or 'exit'.\r\n"
                + prompt
            ),
        }
    )
    buf = ""
    while True:
        raw = await ws.receive_text()
        msg = json.loads(raw)
        if msg.get("type") == "resize":
            continue
        if msg.get("type") != "input":
            continue
        data = str(msg.get("data") or "")
        for ch in data:
            if ch in ("\r", "\n"):
                cmd = buf.strip()
                buf = ""
                out = "\r\n"
                if cmd == "help":
                    out += "Available demo commands: ls, pwd, nvidia-smi, ps, cat <file>, echo <text>, clear, exit\r\n"
                elif cmd == "pwd":
                    out += "/content\r\n"
                elif cmd == "ls":
                    items = demo_store.list_files(endpoint, "content")
                    out += "  ".join(i["name"] + ("/" if i["type"] == "directory" else "") for i in items) + "\r\n"
                elif cmd == "nvidia-smi":
                    out += f"| GPU 0: {rt.gpu_name or 'N/A'} | VRAM: {rt.vram_mib} MiB | Status: Active |\r\n"
                elif cmd == "ps":
                    for p in rt.processes:
                        out += f"{p['pid']:>6}  {p['cpu_pct']:>5.1f}%  {p['rss_mib']:>7.1f}MiB  {p['cmd']}\r\n"
                elif cmd.startswith("cat "):
                    target = cmd[4:].strip().lstrip("/")
                    if not target.startswith("content/"):
                        target = f"content/{target}"
                    try:
                        out += demo_store.read_file(endpoint, target).decode("utf-8", errors="replace").replace("\n", "\r\n") + "\r\n"
                    except FileNotFoundError:
                        out += f"cat: {target}: No such file\r\n"
                elif cmd.startswith("echo "):
                    out += cmd[5:] + "\r\n"
                elif cmd == "clear":
                    out = "\x1b[2J\x1b[H"
                elif cmd == "exit":
                    await ws.send_json({"type": "output", "data": "\r\nlogout\r\n"})
                    await ws.close()
                    return
                elif cmd:
                    out += f"[demo] ran: {cmd}\r\n"
                await ws.send_json({"type": "output", "data": out + prompt})
            elif ch in ("\x7f", "\b"):
                if buf:
                    buf = buf[:-1]
                    await ws.send_json({"type": "output", "data": "\b \b"})
            elif ch == "\x03":
                buf = ""
                await ws.send_json({"type": "output", "data": "^C" + prompt})
            else:
                buf += ch
                await ws.send_json({"type": "output", "data": ch})


@router.websocket("/ws/terminal/{endpoint}")
async def terminal_ws(
    ws: WebSocket,
    endpoint: str,
    cols: int = Query(default=120, ge=20, le=500),
    rows: int = Query(default=32, ge=8, le=200),
    tmux: bool = Query(default=True),
) -> None:
    factory = get_session_factory()
    async with factory() as db:
        principal = await resolve_principal_from_token_or_cookie(
            db,
            authorization=ws.headers.get("authorization"),
            cookie_token=ws.cookies.get(settings.cookie_name),
        )
        if principal is None or ("write" not in principal.scopes and principal.user.role != "admin"):
            await ws.close(code=4401)
            return
        await record_audit(
            db,
            action="terminal.connect",
            principal=principal,
            target_type="session",
            target_id=endpoint,
            details={"tmux": tmux},
        )

    await ws.accept()

    if settings.demo_mode:
        try:
            await _run_demo_terminal(ws, endpoint)
        except WebSocketDisconnect:
            pass
        return

    proc = None
    try:
        async with factory() as db:
            proc = await ssh_mux.open_pty(db, endpoint, cols=cols, rows=rows, use_tmux=tmux)

        async def _ssh_to_ws() -> None:
            assert proc is not None
            try:
                while True:
                    chunk = await proc.stdout.read(8192)
                    if not chunk:
                        break
                    text = chunk.decode("utf-8", errors="replace") if isinstance(chunk, bytes) else str(chunk)
                    await ws.send_json({"type": "output", "data": text})
            except Exception:
                pass
            finally:
                try:
                    await ws.send_json({"type": "exit", "code": proc.exit_status})
                except Exception:
                    pass

        async def _ws_to_ssh() -> None:
            assert proc is not None
            while True:
                raw = await ws.receive_text()
                msg = json.loads(raw)
                mtype = msg.get("type")
                if mtype == "input":
                    data = msg.get("data") or ""
                    proc.stdin.write(data.encode("utf-8"))
                elif mtype == "resize":
                    c = max(20, min(500, int(msg.get("cols") or 120)))
                    r = max(8, min(200, int(msg.get("rows") or 32)))
                    proc.change_terminal_size(c, r)

        t1 = asyncio.create_task(_ssh_to_ws())
        t2 = asyncio.create_task(_ws_to_ssh())
        _, pending = await asyncio.wait([t1, t2], return_when=asyncio.FIRST_COMPLETED)
        for p in pending:
            p.cancel()
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        try:
            await ws.send_json({"type": "error", "message": str(exc)})
        except Exception:
            pass
    finally:
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            await ws.close()
        except Exception:
            pass
