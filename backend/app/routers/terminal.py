"""Web Terminal (xterm.js WS), online code execution (JSON & SSE), SSH reset, and DriveMount."""

from __future__ import annotations

import asyncio
import codecs
import json
import time
from typing import Literal

import asyncssh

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
from app.services.ssh_mux import sanitize_tmux_session, ssh_mux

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
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail=str(exc)) from exc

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
                await queue.put(
                    {
                        "output_type": "error",
                        "ename": type(exc).__name__,
                        "evalue": str(exc),
                        "traceback": [],
                    }
                )
            finally:
                await queue.put(None)

    task = asyncio.create_task(_runner())

    async def _gen():
        yield ": connected\n\n"
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    yield "event: done\ndata: {}\n\n"
                    break
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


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
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail=str(exc)) from exc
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


_DEMO_COMMANDS = [
    "help",
    "ls",
    "pwd",
    "nvidia-smi",
    "ps",
    "cat",
    "echo",
    "logs",
    "seq",
    "history",
    "whoami",
    "uname",
    "date",
    "clear",
    "exit",
]


def _render_demo_logs(count: int) -> str:
    n = max(1, min(500, count))
    lines: list[str] = []
    for i in range(1, n + 1):
        pct = int(i * 100 / n)
        filled = max(0, min(20, pct // 5))
        bar = "█" * filled + "░" * (20 - filled)
        loss = 1.65 / ((i + 4) ** 0.28)
        if i % 25 == 0:
            lines.append(
                f"\x1b[33m[WARN]\x1b[0m step {i:>3}/{n} 验证集抖动 (val_loss={loss + 0.08:.4f}) |{bar}| {pct:>3}%"
            )
        else:
            lines.append(
                f"\x1b[90m2026-12-11 03:00:{i % 60:02d}\x1b[0m "
                f"\x1b[36mstep {i:>3}/{n}\x1b[0m loss=\x1b[32m{loss:.4f}\x1b[0m |{bar}| {pct:>3}%"
            )
    return "\r\n".join(lines) + "\r\n"


async def _run_demo_terminal(
    ws: WebSocket,
    endpoint: str,
    *,
    session: str = "colabhub",
    tmux: bool = True,
    tmux_mouse: bool = True,
    binary: bool = False,
) -> None:
    rt = demo_store.runtimes.get(endpoint)
    if rt is None:
        await ws.send_json({"type": "error", "message": f"Demo runtime {endpoint} is not active"})
        await ws.close()
        return

    async def _send_out(text: str) -> None:
        if not text:
            return
        if binary:
            await ws.send_bytes(text.encode("utf-8"))
        else:
            await ws.send_json({"type": "output", "data": text})

    prompt = f"\x1b[1;32mroot@{endpoint}\x1b[0m:\x1b[1;34m/content\x1b[0m# "
    mode_desc = f"tmux:{session}" if tmux else "direct-bash"
    await _send_out(
        f"\x1b[1;36mColab Hub Demo Web Terminal\x1b[0m (connected to {endpoint}, {rt.gpu_name or 'CPU'}, {mode_desc})\r\n"
        "Type 'help', 'ls', 'nvidia-smi', 'ps', 'logs', 'pwd', or 'exit'.\r\n\r\n"
        + prompt
    )

    buf = ""
    history: list[str] = []
    hist_idx = 0
    mouse_enabled = tmux_mouse

    def _replace_line(old_text: str, new_text: str) -> str:
        # Move back to start of line, clear line, redraw prompt + new_text
        return f"\r\x1b[2K{prompt}{new_text}"

    while True:
        raw = await ws.receive_text()
        try:
            msg = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(msg, dict):
            continue

        mtype = msg.get("type")
        if mtype == "ping":
            await ws.send_json({"type": "pong", "ts": msg.get("ts")})
            continue
        if mtype == "resize":
            continue
        if mtype == "tmux_mouse":
            mouse_enabled = bool(msg.get("enabled", True))
            await ws.send_json({"type": "tmux_state", "mouse": mouse_enabled, "session": session})
            continue
        if mtype == "clear_history":
            await _send_out("\x1b[3J\x1b[2J\x1b[H" + prompt + buf)
            continue
        if mtype != "input":
            continue

        data = str(msg.get("data") or "")
        out_batch: list[str] = []
        i = 0
        n = len(data)

        while i < n:
            ch = data[i]
            # Handle ANSI escape sequences (arrows, home/end, SGR mouse, bracketed paste)
            if ch == "\x1b":
                if i + 1 < n and data[i + 1] == "[":
                    j = i + 2
                    while j < n and not ("@" <= data[j] <= "~"):
                        j += 1
                    seq = data[i : j + 1] if j < n else data[i:]
                    i = j + 1 if j < n else n
                    if seq == "\x1b[A":  # Up arrow
                        if history and hist_idx > 0:
                            hist_idx -= 1
                            old = buf
                            buf = history[hist_idx]
                            out_batch.append(_replace_line(old, buf))
                    elif seq == "\x1b[B":  # Down arrow
                        if hist_idx < len(history):
                            hist_idx += 1
                            old = buf
                            buf = history[hist_idx] if hist_idx < len(history) else ""
                            out_batch.append(_replace_line(old, buf))
                    # Ignore other CSI sequences (left/right/mouse/paste markers)
                    continue
                i += 1
                continue

            i += 1
            if ch in ("\r", "\n"):
                cmd = buf.strip()
                if cmd and (not history or history[-1] != cmd):
                    history.append(cmd)
                hist_idx = len(history)
                buf = ""
                out = "\r\n"
                if cmd == "help":
                    out += (
                        "Available demo commands:\r\n"
                        "  ls, pwd, nvidia-smi, ps, cat <file>, echo <text>,\r\n"
                        "  logs [n], seq [n], history, whoami, uname, date, clear, exit\r\n"
                    )
                elif cmd == "pwd":
                    out += "/content\r\n"
                elif cmd == "whoami":
                    out += "root\r\n"
                elif cmd == "uname" or cmd.startswith("uname "):
                    out += "Linux colab-demo 6.1.85+ #1 SMP x86_64 GNU/Linux\r\n"
                elif cmd == "date":
                    out += time.strftime("%a %b %d %H:%M:%S UTC %Y", time.gmtime()) + "\r\n"
                elif cmd == "history":
                    for idx, hcmd in enumerate(history, start=1):
                        out += f"  {idx:>3}  {hcmd}\r\n"
                elif cmd == "ls":
                    items = demo_store.list_files(endpoint, "content")
                    out += "  ".join(
                        (f"\x1b[1;34m{it['name']}/\x1b[0m" if it["type"] == "directory" else it["name"])
                        for it in items
                    ) + "\r\n"
                elif cmd == "nvidia-smi":
                    out += f"| GPU 0: {rt.gpu_name or 'N/A'} | VRAM: {rt.vram_mib} MiB | Status: Active |\r\n"
                elif cmd == "ps":
                    for p in rt.processes:
                        out += f"{p['pid']:>6}  {p['cpu_pct']:>5.1f}%  {p['rss_mib']:>7.1f}MiB  {p['cmd']}\r\n"
                elif cmd == "logs" or cmd.startswith("logs ") or cmd == "seq" or cmd.startswith("seq "):
                    parts = cmd.split()
                    cnt = 80
                    if len(parts) >= 2 and parts[1].isdigit():
                        cnt = int(parts[1])
                    out += _render_demo_logs(cnt)
                elif cmd.startswith("cat "):
                    target = cmd[4:].strip().lstrip("/")
                    if not target.startswith("content/"):
                        target = f"content/{target}"
                    try:
                        out += (
                            demo_store.read_file(endpoint, target)
                            .decode("utf-8", errors="replace")
                            .replace("\n", "\r\n")
                            + "\r\n"
                        )
                    except FileNotFoundError:
                        out += f"cat: {target}: No such file\r\n"
                elif cmd.startswith("echo "):
                    out += cmd[5:] + "\r\n"
                elif cmd == "clear":
                    out = "\x1b[2J\x1b[H"
                elif cmd == "exit":
                    out_batch.append("\r\nlogout\r\n")
                    await _send_out("".join(out_batch))
                    await ws.send_json({"type": "exit", "code": 0})
                    await ws.close()
                    return
                elif cmd:
                    out += f"[demo] ran: {cmd}\r\n"
                out_batch.append(out + prompt)
            elif ch in ("\x7f", "\b"):
                if buf:
                    buf = buf[:-1]
                    out_batch.append(_replace_line("", buf))
            elif ch == "\x03":  # Ctrl+C
                buf = ""
                hist_idx = len(history)
                out_batch.append("^C\r\n" + prompt)
            elif ch == "\x0c":  # Ctrl+L
                out_batch.append("\x1b[2J\x1b[H" + prompt + buf)
            elif ch == "\x15":  # Ctrl+U
                buf = ""
                out_batch.append(_replace_line("", ""))
            elif ch == "\t":  # Tab completion
                prefix = buf.strip()
                if prefix and " " not in prefix:
                    matches = [c for c in _DEMO_COMMANDS if c.startswith(prefix)]
                    if len(matches) == 1:
                        buf = matches[0] + " "
                        out_batch.append(_replace_line("", buf))
                    elif len(matches) > 1:
                        out_batch.append("\r\n" + "  ".join(matches) + "\r\n" + prompt + buf)
            elif ord(ch) >= 32:
                buf += ch
                out_batch.append(ch)

        if out_batch:
            await _send_out("".join(out_batch))


@router.websocket("/ws/terminal/{endpoint}")
async def terminal_ws(
    ws: WebSocket,
    endpoint: str,
    cols: int = Query(default=120, ge=20, le=500),
    rows: int = Query(default=32, ge=8, le=200),
    tmux: bool = Query(default=True),
    session: str = Query(default="colabhub", max_length=64),
    tmux_mouse: bool = Query(default=True),
    binary: bool = Query(default=False),
) -> None:
    safe_session = sanitize_tmux_session(session)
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
            details={"tmux": tmux, "session": safe_session, "tmux_mouse": tmux_mouse},
        )

    await ws.accept()

    if settings.demo_mode:
        try:
            await _run_demo_terminal(
                ws,
                endpoint,
                session=safe_session,
                tmux=tmux,
                tmux_mouse=tmux_mouse,
                binary=binary,
            )
        except WebSocketDisconnect:
            pass
        return

    proc = None
    try:
        async with factory() as db:
            proc = await ssh_mux.open_pty(
                db,
                endpoint,
                cols=cols,
                rows=rows,
                use_tmux=tmux,
                tmux_session=safe_session,
                tmux_mouse=tmux_mouse,
            )

        ws_send_lock = asyncio.Lock()
        bg_tasks: set[asyncio.Task] = set()

        async def _send_json(payload: dict) -> None:
            async with ws_send_lock:
                await ws.send_json(payload)

        async def _send_bytes(payload: bytes) -> None:
            async with ws_send_lock:
                await ws.send_bytes(payload)

        def _spawn_bg(coro) -> None:
            task = asyncio.create_task(coro)
            bg_tasks.add(task)
            task.add_done_callback(bg_tasks.discard)

        async def _ssh_to_ws() -> None:
            assert proc is not None
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            try:
                while True:
                    chunk = await proc.stdout.read(8192)
                    if not chunk:
                        break
                    if binary:
                        payload = chunk if isinstance(chunk, bytes) else str(chunk).encode("utf-8")
                        await _send_bytes(payload)
                    else:
                        if isinstance(chunk, bytes):
                            text = decoder.decode(chunk, final=False)
                        else:
                            text = str(chunk)
                        if text:
                            await _send_json({"type": "output", "data": text})
                if not binary:
                    tail = decoder.decode(b"", final=True)
                    if tail:
                        await _send_json({"type": "output", "data": tail})
            except Exception:
                pass
            finally:
                try:
                    await _send_json({"type": "exit", "code": proc.exit_status})
                except Exception:
                    pass

        async def _apply_tmux_mouse(enabled: bool) -> None:
            async with factory() as db:
                ok = await ssh_mux.set_tmux_mouse(db, endpoint, safe_session, enabled)
            try:
                await _send_json({"type": "tmux_state", "mouse": enabled, "ok": ok, "session": safe_session})
            except Exception:
                pass

        async def _apply_clear_history() -> None:
            async with factory() as db:
                await ssh_mux.clear_tmux_history(db, endpoint, safe_session)

        async def _ws_to_ssh() -> None:
            assert proc is not None
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    continue
                if not isinstance(msg, dict):
                    continue
                mtype = msg.get("type")
                if mtype == "ping":
                    await _send_json({"type": "pong", "ts": msg.get("ts")})
                elif mtype == "input":
                    data = msg.get("data") or ""
                    if data:
                        proc.stdin.write(data.encode("utf-8"))
                        try:
                            await proc.stdin.drain()
                        except Exception:
                            pass
                elif mtype == "resize":
                    c = max(20, min(500, int(msg.get("cols") or 120)))
                    r = max(8, min(200, int(msg.get("rows") or 32)))
                    proc.change_terminal_size(c, r)
                elif mtype == "tmux_mouse" and tmux:
                    enabled = bool(msg.get("enabled", True))
                    _spawn_bg(_apply_tmux_mouse(enabled))
                elif mtype == "clear_history" and tmux:
                    _spawn_bg(_apply_clear_history())

        t1 = asyncio.create_task(_ssh_to_ws())
        t2 = asyncio.create_task(_ws_to_ssh())
        _, pending = await asyncio.wait([t1, t2], return_when=asyncio.FIRST_COMPLETED)
        for p in pending:
            p.cancel()
        for bt in list(bg_tasks):
            bt.cancel()
    except WebSocketDisconnect:
        pass
    except asyncssh.ChannelOpenError as exc:
        try:
            await ws.send_json(
                {
                    "type": "error",
                    "message": f"SSH channel open failed ({exc}). Click 'Reset SSH' if remote MaxSessions is exhausted.",
                }
            )
        except Exception:
            pass
    except Exception as exc:
        try:
            await ws.send_json({"type": "error", "message": str(exc)})
        except Exception:
            pass
    finally:
        if proc is not None:
            if not tmux:
                try:
                    proc.terminate()
                except Exception:
                    pass
            try:
                proc.close()
            except Exception:
                pass
            try:
                await asyncio.wait_for(proc.wait_closed(), timeout=2.0)
            except Exception:
                pass
        try:
            await ws.close()
        except Exception:
            pass
