"""Remote VM file manager, log tailer, and process manager (SSH/SFTP with Jupyter fallback)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import posixpath
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import requests
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import SessionMeta
from app.services.colab_manager import colab_manager
from app.services.demo_backend import demo_store
from app.services.log_parser import parse_log_analysis
from app.services.runtime_exec import runtime_executor
from app.services.ssh_mux import ssh_mux

logger = logging.getLogger("colab-hub.vmops")

MAX_PREVIEW_BYTES = 512 * 1024
MAX_TAIL_BYTES = 4 * 1024 * 1024
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 150 * 1024 * 1024

PROTECTED_PATHS = frozenset({"", "content", "content/drive", "content/drive/MyDrive", "root", "etc", "usr", "bin"})
PROTECTED_PROCESS_MARKERS = (
    "jupyter-server",
    "colab-fileshim",
    "/opt/google/drive/drive",
    "/tools/node/bin/node /datalab",
    "/sbin/init",
    "sshd",
    "/root/.colab-hub/watchdog.py",
)


def _clean_rel_path(path: str) -> str:
    norm = posixpath.normpath("/" + (path or "content")).lstrip("/")
    if norm == ".":
        return ""
    return norm


def _is_protected_process(cmd: str) -> bool:
    low = cmd.lower()
    return any(m.lower() in low for m in PROTECTED_PROCESS_MARKERS)


async def _get_session_proxy(db: AsyncSession, endpoint: str) -> tuple[SessionMeta, str, str]:
    res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
    meta = res.scalar_one_or_none()
    if meta is None or meta.status == "stopped":
        raise FileNotFoundError(f"Active session {endpoint} not found")
    url, token = await colab_manager.ensure_fresh_proxy(db, meta)
    return meta, url, token


def _contents_headers_params(token: str) -> tuple[dict[str, str], dict[str, str]]:
    headers = {
        "X-Colab-Runtime-Proxy-Token": token,
        "X-Colab-Client-Agent": "colab-cli",
    }
    params = {"authuser": "0", "colab-runtime-proxy-token": token}
    return headers, params


# ---- Files ----

async def list_vm_files(db: AsyncSession, endpoint: str, path: str = "content") -> dict[str, Any]:
    clean = _clean_rel_path(path)
    if settings.demo_mode:
        items = demo_store.list_files(endpoint, clean)
        return {"endpoint": endpoint, "path": clean, "items": items}

    _, url, token = await _get_session_proxy(db, endpoint)
    headers, params = _contents_headers_params(token)

    def _fetch() -> dict[str, Any]:
        api_url = f"{url.rstrip('/')}/api/contents/{quote(clean, safe='/')}"
        r = requests.get(api_url, headers=headers, params=params, timeout=15)
        if r.status_code == 404:
            raise FileNotFoundError(f"Path /{clean} not found")
        r.raise_for_status()
        data = r.json()
        raw_items = data.get("content") if data.get("type") == "directory" else [data]
        items = []
        for entry in raw_items or []:
            items.append(
                {
                    "name": entry.get("name", ""),
                    "path": (entry.get("path") or "").lstrip("/"),
                    "type": "directory" if entry.get("type") == "directory" else "file",
                    "size": int(entry.get("size") or 0),
                    "last_modified": entry.get("last_modified"),
                }
            )
        items.sort(key=lambda x: (x["type"] != "directory", x["name"].lower()))
        return {"endpoint": endpoint, "path": clean, "items": items}

    return await asyncio.to_thread(_fetch)


async def read_vm_file_bytes(
    db: AsyncSession, endpoint: str, path: str, *, max_bytes: int = MAX_DOWNLOAD_BYTES
) -> tuple[str, str, bytes]:
    clean = _clean_rel_path(path)
    filename = posixpath.basename(clean) or "download.bin"
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"

    if settings.demo_mode:
        raw = demo_store.read_file(endpoint, clean)
        if len(raw) > max_bytes:
            raw = raw[-max_bytes:]
        return filename, mime, raw

    # Prefer SFTP over multiplexed SSH for clean raw byte streaming
    try:
        async with await ssh_mux.open_sftp(db, endpoint) as sftp:
            abs_path = "/" + clean
            attrs = await sftp.stat(abs_path)
            if attrs.size and attrs.size > max_bytes:
                raise ValueError(f"File size ({attrs.size} bytes) exceeds limit ({max_bytes} bytes)")
            async with sftp.open(abs_path, "rb") as f:
                data = await f.read()
            return filename, mime, bytes(data)
    except FileNotFoundError:
        raise
    except ValueError:
        raise
    except Exception:
        pass

    # Fallback: Jupyter Contents API
    _, url, token = await _get_session_proxy(db, endpoint)
    headers, params = _contents_headers_params(token)
    params["content"] = "1"

    def _fetch() -> bytes:
        api_url = f"{url.rstrip('/')}/api/contents/{quote(clean, safe='/')}"
        r = requests.get(api_url, headers=headers, params=params, timeout=60)
        if r.status_code == 404:
            raise FileNotFoundError(f"File /{clean} not found")
        r.raise_for_status()
        data = r.json()
        if data.get("type") == "directory":
            raise IsADirectoryError(f"/{clean} is a directory")
        fmt = data.get("format")
        content = data.get("content")
        if fmt == "base64" and isinstance(content, str):
            return base64.b64decode(content)
        if fmt == "json":
            return json.dumps(content, indent=2, ensure_ascii=False).encode("utf-8")
        return str(content or "").encode("utf-8")

    raw = await asyncio.to_thread(_fetch)
    if len(raw) > max_bytes:
        raise ValueError(f"File exceeds {max_bytes} bytes limit")
    return filename, mime, raw


async def preview_vm_file(db: AsyncSession, endpoint: str, path: str) -> dict[str, Any]:
    name, mime, raw = await read_vm_file_bytes(db, endpoint, path, max_bytes=MAX_PREVIEW_BYTES)
    truncated = len(raw) >= MAX_PREVIEW_BYTES
    try:
        text = raw.decode("utf-8")
        is_binary = False
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
        is_binary = True
    return {
        "endpoint": endpoint,
        "path": _clean_rel_path(path),
        "name": name,
        "mime": mime,
        "size": len(raw),
        "truncated": truncated,
        "is_binary": is_binary,
        "content": text,
    }


async def upload_vm_file(
    db: AsyncSession, endpoint: str, dir_path: str, filename: str, raw_bytes: bytes
) -> dict[str, Any]:
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError(f"Upload exceeds {MAX_UPLOAD_BYTES // (1024*1024)} MB limit")
    safe_name = posixpath.basename(filename.strip())
    if not safe_name or safe_name in (".", ".."):
        raise ValueError("Invalid filename")
    clean_dir = _clean_rel_path(dir_path)
    target = f"{clean_dir}/{safe_name}" if clean_dir else safe_name

    if settings.demo_mode:
        demo_store.write_file(endpoint, target, raw_bytes)
        return {"ok": True, "path": target, "size": len(raw_bytes)}

    # Prefer SFTP for speed and large uploads
    try:
        async with await ssh_mux.open_sftp(db, endpoint) as sftp:
            async with sftp.open("/" + target, "wb") as f:
                await f.write(raw_bytes)
        return {"ok": True, "path": target, "size": len(raw_bytes), "via": "sftp"}
    except Exception:
        pass

    _, url, token = await _get_session_proxy(db, endpoint)
    headers, params = _contents_headers_params(token)

    def _put() -> None:
        api_url = f"{url.rstrip('/')}/api/contents/{quote(target, safe='/')}"
        payload = {
            "name": safe_name,
            "path": target,
            "type": "file",
            "format": "base64",
            "content": base64.b64encode(raw_bytes).decode("ascii"),
        }
        r = requests.put(api_url, headers=headers, params=params, json=payload, timeout=120)
        r.raise_for_status()

    await asyncio.to_thread(_put)
    return {"ok": True, "path": target, "size": len(raw_bytes), "via": "contents"}


async def mkdir_vm_path(db: AsyncSession, endpoint: str, dir_path: str, folder_name: str) -> dict[str, Any]:
    safe = posixpath.basename(folder_name.strip())
    if not safe or safe in (".", ".."):
        raise ValueError("Invalid folder name")
    clean_dir = _clean_rel_path(dir_path)
    target = f"{clean_dir}/{safe}" if clean_dir else safe

    if settings.demo_mode:
        demo_store.write_file(endpoint, f"{target}/.keep", b"")
        return {"ok": True, "path": target}

    _, url, token = await _get_session_proxy(db, endpoint)
    headers, params = _contents_headers_params(token)

    def _mk() -> None:
        api_url = f"{url.rstrip('/')}/api/contents/{quote(target, safe='/')}"
        r = requests.put(api_url, headers=headers, params=params, json={"type": "directory"}, timeout=20)
        r.raise_for_status()

    await asyncio.to_thread(_mk)
    return {"ok": True, "path": target}


async def delete_vm_path(db: AsyncSession, endpoint: str, path: str) -> dict[str, Any]:
    clean = _clean_rel_path(path)
    if clean in PROTECTED_PATHS:
        raise ValueError(f"Refusing to delete protected path /{clean}")

    if settings.demo_mode:
        demo_store.delete_file(endpoint, clean)
        return {"ok": True, "path": clean}

    _, url, token = await _get_session_proxy(db, endpoint)
    headers, params = _contents_headers_params(token)

    def _del() -> None:
        api_url = f"{url.rstrip('/')}/api/contents/{quote(clean, safe='/')}"
        r = requests.delete(api_url, headers=headers, params=params, timeout=30)
        if r.status_code == 404:
            raise FileNotFoundError(f"/{clean} not found")
        r.raise_for_status()

    await asyncio.to_thread(_del)
    return {"ok": True, "path": clean}


# ---- Log Tail ----

async def tail_vm_log(db: AsyncSession, endpoint: str, path: str, lines: int = 200) -> dict[str, Any]:
    clean = _clean_rel_path(path)
    lines = max(10, min(int(lines), 1000))

    raw_text = ""
    if settings.demo_mode:
        raw = demo_store.read_file(endpoint, clean)
        raw_text = raw[-MAX_TAIL_BYTES:].decode("utf-8", errors="replace")
    else:
        # Fast SSH tail first, fallback to reading file via Contents API
        try:
            rc, out, _ = await ssh_mux.run_command(
                db,
                endpoint,
                f"tail -c {MAX_TAIL_BYTES} -- /{clean}",
                timeout=15.0,
            )
            if rc == 0:
                raw_text = out
            else:
                raise RuntimeError("ssh tail non-zero")
        except Exception:
            _, _, raw = await read_vm_file_bytes(db, endpoint, clean, max_bytes=MAX_TAIL_BYTES)
            raw_text = raw.decode("utf-8", errors="replace")

    analysis = parse_log_analysis(raw_text, max_lines=lines)
    return {
        "endpoint": endpoint,
        "path": clean,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        **analysis,
    }


# ---- Processes ----

_SCAN_PROCS_PY = r'''
import json, subprocess
gpu_mem = {}
try:
    out = subprocess.check_output(
        ['nvidia-smi', '--query-compute-apps=pid,used_memory', '--format=csv,noheader,nounits'],
        text=True, stderr=subprocess.DEVNULL, timeout=5
    )
    for line in out.splitlines():
        parts = [x.strip() for x in line.split(',')]
        if len(parts) >= 2 and parts[0].isdigit():
            gpu_mem[int(parts[0])] = int(float(parts[1]))
except Exception:
    pass

rows = []
p_out = subprocess.check_output(
    ['ps', '-eo', 'pid,user,pcpu,pmem,rss,args', '--sort=-rss'],
    text=True, timeout=5
)
for line in p_out.splitlines()[1:45]:
    parts = line.strip().split(None, 5)
    if len(parts) < 6 or not parts[0].isdigit():
        continue
    pid = int(parts[0])
    rows.append({
        'pid': pid,
        'user': parts[1],
        'cpu_pct': float(parts[2]),
        'mem_pct': float(parts[3]),
        'rss_mib': round(int(parts[4]) / 1024.0, 1),
        'vram_mib': gpu_mem.get(pid, 0),
        'cmd': parts[5][:300],
    })
rows.sort(key=lambda r: (r['vram_mib'] == 0, -r['vram_mib'], -r['rss_mib']))
print('__CH_PROCS__' + json.dumps(rows))
'''


async def list_vm_processes(db: AsyncSession, endpoint: str) -> dict[str, Any]:
    if settings.demo_mode:
        return {"endpoint": endpoint, "method": "demo", "processes": demo_store.list_processes(endpoint)}

    b64 = base64.b64encode(_SCAN_PROCS_PY.encode("utf-8")).decode("ascii")
    raw_out = ""
    method = "ssh"
    try:
        rc, out, err = await ssh_mux.run_command(
            db,
            endpoint,
            f"python3 -c \"import base64; exec(base64.b64decode('{b64}').decode())\"",
            timeout=15.0,
        )
        if rc != 0:
            raise RuntimeError(err or f"exit {rc}")
        raw_out = out
    except Exception:
        method = "kernel"
        outputs = await runtime_executor.execute_code(db, endpoint, _SCAN_PROCS_PY, timeout=20.0)
        raw_out = "\n".join(o.get("text") or "" for o in outputs)

    procs: list[dict[str, Any]] = []
    for line in raw_out.splitlines():
        if line.startswith("__CH_PROCS__"):
            procs = json.loads(line[len("__CH_PROCS__") :])
            break
    for p in procs:
        p["protected"] = _is_protected_process(p.get("cmd", ""))
    return {"endpoint": endpoint, "method": method, "processes": procs}


async def kill_vm_process(db: AsyncSession, endpoint: str, pid: int, *, force: bool = False) -> dict[str, Any]:
    if pid <= 1:
        raise ValueError("Refusing to kill PID <= 1")
    if settings.demo_mode:
        return demo_store.kill_process(endpoint, pid, force=force)

    # Verify not protected before killing
    scanned = await list_vm_processes(db, endpoint)
    match = next((p for p in scanned["processes"] if p["pid"] == pid), None)
    if match is not None and match.get("protected"):
        raise ValueError(f"Process {pid} ({match.get('cmd', '')[:60]}) is a protected system process")

    sig = "KILL" if force else "TERM"
    kill_py = f"import os, signal; os.kill({pid}, signal.SIG{sig}); print('KILLED')"
    try:
        rc, _, err = await ssh_mux.run_command(db, endpoint, f"kill -{sig} {pid}", timeout=10.0)
        if rc != 0:
            raise RuntimeError(err or f"kill exited {rc}")
    except Exception:
        await runtime_executor.execute_code(db, endpoint, kill_py, timeout=15.0)
    return {"ok": True, "pid": pid, "signal": f"SIG{sig}"}
