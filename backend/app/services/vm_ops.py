"""Remote VM file manager, log tailer, and process manager (SSH/SFTP with Jupyter fallback)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import posixpath
import re
import shlex
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import requests
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import PortForward, SessionMeta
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


_TOKEN_QUERY_RE = re.compile(r"(colab-runtime-proxy-token=)[^&\s\"']+", re.IGNORECASE)


def _redact_proxy_tokens(text: str) -> str:
    return _TOKEN_QUERY_RE.sub(r"\1[REDACTED]", text)


def _raise_for_contents_status(resp: requests.Response, action: str) -> None:
    if resp.ok:
        return
    detail = ""
    try:
        data = resp.json()
        if isinstance(data, dict):
            detail = str(data.get("message") or data.get("reason") or "")
    except Exception:
        detail = (resp.text or "").strip()[:200]
    msg = f"Jupyter Contents API {action} failed (HTTP {resp.status_code})"
    if detail:
        msg += f": {_redact_proxy_tokens(detail)}"
    raise RuntimeError(msg)


def _ensure_contents_dirs_sync(
    url: str,
    headers: dict[str, str],
    params: dict[str, str],
    clean_dir: str,
) -> None:
    """Ensure every parent directory segment exists via Jupyter Contents API."""
    parts = [p for p in clean_dir.split("/") if p]
    if not parts:
        return
    base = url.rstrip("/")
    cur = ""
    for part in parts:
        cur = f"{cur}/{part}" if cur else part
        # /content always exists on Colab; skip redundant GET/PUT on root content dir
        if cur == "content":
            continue
        api_url = f"{base}/api/contents/{quote(cur, safe='/')}"
        chk = requests.get(api_url, headers=headers, params={**params, "content": "0"}, timeout=15)
        if chk.ok:
            continue
        if chk.status_code != 404:
            _raise_for_contents_status(chk, f"stat dir /{cur}")
        mk = requests.put(api_url, headers=headers, params=params, json={"type": "directory"}, timeout=20)
        if mk.ok or mk.status_code == 409:
            continue
        _raise_for_contents_status(mk, f"mkdir /{cur}")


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

_OCTAL_MODE_RE = re.compile(r"^[0-7]{3,4}$")

_LIST_DIR_PY = r'''
import json, os, pwd, grp, stat, sys
from datetime import datetime, timezone

target = sys.argv[1]
if not os.path.exists(target):
    print("__CH_ERR__NOT_FOUND")
    sys.exit(2)

entries = []
if os.path.isdir(target):
    names = os.listdir(target)
    base = target
else:
    names = [os.path.basename(target)]
    base = os.path.dirname(target) or "/"

for name in names:
    full = os.path.join(base, name)
    try:
        st = os.lstat(full)
        is_link = stat.S_ISLNK(st.st_mode)
        link_target = None
        if is_link:
            try:
                link_target = os.readlink(full)
                st_follow = os.stat(full)
                is_dir = stat.S_ISDIR(st_follow.st_mode)
                size = st_follow.st_size
            except OSError:
                is_dir = False
                size = st.st_size
        else:
            is_dir = stat.S_ISDIR(st.st_mode)
            size = 0 if is_dir else st.st_size
        try:
            owner = pwd.getpwuid(st.st_uid).pw_name
        except KeyError:
            owner = str(st.st_uid)
        try:
            group = grp.getgrgid(st.st_gid).gr_name
        except KeyError:
            group = str(st.st_gid)
        rel_path = full.lstrip("/")
        entries.append({
            "name": name,
            "path": rel_path,
            "type": "directory" if is_dir else "file",
            "is_symlink": is_link,
            "symlink_target": link_target,
            "size": int(size),
            "mode": f"{stat.S_IMODE(st.st_mode):04o}",
            "perms": stat.filemode(st.st_mode),
            "owner": owner,
            "group": group,
            "last_modified": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
        })
    except OSError:
        continue

entries.sort(key=lambda x: (x["type"] != "directory", x["name"].lower()))
print("__CH_FILES__" + json.dumps(entries))
'''


async def list_vm_files(db: AsyncSession, endpoint: str, path: str = "content") -> dict[str, Any]:
    clean = _clean_rel_path(path)
    if settings.demo_mode:
        items = demo_store.list_files(endpoint, clean)
        return {"endpoint": endpoint, "path": clean, "items": items, "detailed": True}

    # Prefer rich SSH stat listing (permissions, owner, group, symlinks, exact mtime)
    try:
        b64 = base64.b64encode(_LIST_DIR_PY.encode("utf-8")).decode("ascii")
        abs_target = "/" + clean if clean else "/"
        rc, out, _ = await ssh_mux.run_command(
            db,
            endpoint,
            f"python3 -c \"import base64, sys; exec(base64.b64decode('{b64}').decode())\" {shlex.quote(abs_target)}",
            timeout=15.0,
        )
        if "__CH_ERR__NOT_FOUND" in out:
            raise FileNotFoundError(f"Path /{clean} not found")
        if rc == 0:
            for line in out.splitlines():
                if line.startswith("__CH_FILES__"):
                    items = json.loads(line[len("__CH_FILES__") :])
                    return {"endpoint": endpoint, "path": clean, "items": items, "detailed": True}
    except FileNotFoundError:
        raise
    except Exception:
        pass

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
            is_dir = entry.get("type") == "directory"
            items.append(
                {
                    "name": entry.get("name", ""),
                    "path": (entry.get("path") or "").lstrip("/"),
                    "type": "directory" if is_dir else "file",
                    "size": int(entry.get("size") or 0),
                    "mode": None,
                    "perms": None,
                    "owner": None,
                    "group": None,
                    "last_modified": entry.get("last_modified"),
                }
            )
        items.sort(key=lambda x: (x["type"] != "directory", x["name"].lower()))
        return {"endpoint": endpoint, "path": clean, "items": items, "detailed": False}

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
            if clean_dir:
                await sftp.makedirs("/" + clean_dir, exist_ok=True)
            async with sftp.open("/" + target, "wb") as f:
                await f.write(raw_bytes)
        return {"ok": True, "path": target, "size": len(raw_bytes), "via": "sftp"}
    except Exception:
        pass

    _, url, token = await _get_session_proxy(db, endpoint)
    headers, params = _contents_headers_params(token)

    def _put() -> None:
        if clean_dir:
            _ensure_contents_dirs_sync(url, headers, params, clean_dir)
        api_url = f"{url.rstrip('/')}/api/contents/{quote(target, safe='/')}"
        payload = {
            "name": safe_name,
            "path": target,
            "type": "file",
            "format": "base64",
            "content": base64.b64encode(raw_bytes).decode("ascii"),
        }
        r = requests.put(api_url, headers=headers, params=params, json=payload, timeout=120)
        _raise_for_contents_status(r, f"upload /{target}")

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

    try:
        async with await ssh_mux.open_sftp(db, endpoint) as sftp:
            await sftp.makedirs("/" + target, exist_ok=True)
        return {"ok": True, "path": target, "via": "sftp"}
    except Exception:
        pass

    _, url, token = await _get_session_proxy(db, endpoint)
    headers, params = _contents_headers_params(token)

    def _mk() -> None:
        if clean_dir:
            _ensure_contents_dirs_sync(url, headers, params, clean_dir)
        api_url = f"{url.rstrip('/')}/api/contents/{quote(target, safe='/')}"
        r = requests.put(api_url, headers=headers, params=params, json={"type": "directory"}, timeout=20)
        if not (r.ok or r.status_code == 409):
            _raise_for_contents_status(r, f"mkdir /{target}")

    await asyncio.to_thread(_mk)
    return {"ok": True, "path": target, "via": "contents"}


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


async def rename_vm_path(
    db: AsyncSession,
    endpoint: str,
    path: str,
    *,
    new_name: str | None = None,
    new_path: str | None = None,
) -> dict[str, Any]:
    clean = _clean_rel_path(path)
    if clean in PROTECTED_PATHS:
        raise ValueError(f"Refusing to rename protected path /{clean}")

    if new_path and new_path.strip():
        target = _clean_rel_path(new_path)
    elif new_name and new_name.strip():
        safe = posixpath.basename(new_name.strip())
        if not safe or safe in (".", ".."):
            raise ValueError("Invalid target filename")
        parent = posixpath.dirname(clean)
        target = f"{parent}/{safe}" if parent else safe
    else:
        raise ValueError("Either new_name or new_path must be provided")

    if target in PROTECTED_PATHS:
        raise ValueError(f"Refusing to overwrite protected path /{target}")
    if target == clean:
        return {"ok": True, "old_path": clean, "new_path": target}

    if settings.demo_mode:
        demo_store.rename_file(endpoint, clean, target)
        return {"ok": True, "old_path": clean, "new_path": target}

    # Prefer SFTP rename / SSH mv
    try:
        rc, _, err = await ssh_mux.run_command(
            db,
            endpoint,
            f"mv -- {shlex.quote('/' + clean)} {shlex.quote('/' + target)}",
            timeout=15.0,
        )
        if rc == 0:
            return {"ok": True, "old_path": clean, "new_path": target, "via": "ssh"}
        if "No such file" in err:
            raise FileNotFoundError(f"/{clean} not found")
        raise RuntimeError(err.strip() or f"mv exited {rc}")
    except FileNotFoundError:
        raise
    except Exception:
        pass

    # Fallback: Jupyter Contents API PATCH
    _, url, token = await _get_session_proxy(db, endpoint)
    headers, params = _contents_headers_params(token)

    def _patch() -> None:
        api_url = f"{url.rstrip('/')}/api/contents/{quote(clean, safe='/')}"
        r = requests.patch(api_url, headers=headers, params=params, json={"path": target}, timeout=20)
        if r.status_code == 404:
            raise FileNotFoundError(f"/{clean} not found")
        r.raise_for_status()

    await asyncio.to_thread(_patch)
    return {"ok": True, "old_path": clean, "new_path": target, "via": "contents"}


async def chmod_vm_paths(
    db: AsyncSession,
    endpoint: str,
    paths: list[str],
    mode: str,
    *,
    recursive: bool = False,
) -> dict[str, Any]:
    clean_mode = (mode or "").strip()
    if not _OCTAL_MODE_RE.fullmatch(clean_mode):
        raise ValueError("Mode must be a 3 or 4 digit octal string (e.g. '755' or '0644')")
    cleaned_paths = [_clean_rel_path(p) for p in paths if (p or "").strip()]
    if not cleaned_paths:
        raise ValueError("At least one path is required")
    for p in cleaned_paths:
        if p in ("", "root", "etc", "usr", "bin"):
            raise ValueError(f"Refusing to chmod protected system path /{p}")

    if settings.demo_mode:
        for p in cleaned_paths:
            demo_store.chmod_file(endpoint, p, clean_mode, recursive=recursive)
        return {"ok": True, "mode": clean_mode.zfill(4), "paths": cleaned_paths, "recursive": recursive}

    flag = "-R " if recursive else ""
    quoted = " ".join(shlex.quote("/" + p) for p in cleaned_paths)
    cmd = f"chmod {flag}{shlex.quote(clean_mode)} -- {quoted}"
    try:
        rc, _, err = await ssh_mux.run_command(db, endpoint, cmd, timeout=20.0)
        if rc != 0:
            raise RuntimeError(err.strip() or f"chmod exited {rc}")
        return {"ok": True, "mode": clean_mode.zfill(4), "paths": cleaned_paths, "recursive": recursive, "via": "ssh"}
    except Exception:
        await runtime_executor.execute_code(db, endpoint, cmd, kind="shell", timeout=20.0)
        return {"ok": True, "mode": clean_mode.zfill(4), "paths": cleaned_paths, "recursive": recursive, "via": "kernel"}


async def batch_delete_vm_paths(
    db: AsyncSession,
    endpoint: str,
    paths: list[str],
) -> dict[str, Any]:
    deleted: list[str] = []
    errors: list[dict[str, str]] = []
    for raw in paths:
        try:
            res = await delete_vm_path(db, endpoint, raw)
            deleted.append(res["path"])
        except Exception as exc:
            errors.append({"path": raw, "error": str(exc)})
    return {"ok": len(errors) == 0, "deleted": deleted, "errors": errors}


async def save_vm_file_content(
    db: AsyncSession,
    endpoint: str,
    path: str,
    content: str,
) -> dict[str, Any]:
    clean = _clean_rel_path(path)
    if clean in PROTECTED_PATHS:
        raise ValueError(f"Refusing to overwrite protected path /{clean}")
    parent = posixpath.dirname(clean)
    fname = posixpath.basename(clean)
    if not fname:
        raise ValueError("Invalid file path")
    return await upload_vm_file(db, endpoint, parent, fname, content.encode("utf-8"))


# ---- Listening TCP Port Scanner ----

_SCAN_PORTS_PY = r'''
import json, os, re, subprocess

def _suggest(port, proc, cmd):
    low = (proc + " " + cmd).lower()
    if "comfy" in low or port == 8188:
        return "ComfyUI", "comfyui"
    if "gradio" in low or port == 7860:
        return "Gradio UI", "gradio"
    if "vllm" in low:
        return "vLLM API", "vllm"
    if "ollama" in low or port == 11434:
        return "Ollama", "ollama"
    if "tensorboard" in low or port == 6006:
        return "TensorBoard", "tensorboard"
    if "astrbot" in low or port == 6185:
        return "AstrBot", "astrbot"
    if "streamlit" in low or port == 8501:
        return "Streamlit", "streamlit"
    if "open-webui" in low or "open_webui" in low:
        return "Open WebUI", "openwebui"
    if "code-server" in low:
        return "Code Server", "vscode"
    if "uvicorn" in low or "fastapi" in low:
        return "FastAPI", f"api-{port}"
    if "node" in low or "vite" in low:
        return "Web App", f"web-{port}"
    if port == 8080:
        return "Colab Reserved", "colab"
    return (proc or f"port-{port}"), f"p{port}"

def _read_cmdline(pid):
    try:
        raw = open(f"/proc/{pid}/cmdline", "rb").read()
        return " ".join(p.decode("utf-8", "replace") for p in raw.split(b"\x00") if p)[:220]
    except Exception:
        return ""

ports_map = {}
try:
    out = subprocess.check_output(["ss", "-tlnpH"], text=True, stderr=subprocess.DEVNULL, timeout=5)
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        local = parts[3]
        m_port = re.search(r":(\d+)$", local)
        if not m_port:
            continue
        port = int(m_port.group(1))
        bind = local[: m_port.start()].strip("[]") or "0.0.0.0"
        pid = None
        proc = ""
        rest = " ".join(parts[5:]) if len(parts) > 5 else ""
        m_proc = re.search(r'"([^"]+)",pid=(\d+)', rest)
        if m_proc:
            proc = m_proc.group(1)
            pid = int(m_proc.group(2))
        cmd = _read_cmdline(pid) if pid else ""
        if port not in ports_map or (not ports_map[port]["pid"] and pid):
            label, slug = _suggest(port, proc, cmd)
            ports_map[port] = {
                "port": port,
                "bind_addr": bind,
                "pid": pid,
                "process": proc or "unknown",
                "cmd": cmd,
                "suggested_label": label,
                "suggested_slug": slug,
                "is_reserved": port == 8080,
            }
except Exception:
    # Fallback: parse /proc/net/tcp & /proc/net/tcp6
    for proto_file in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(proto_file, "r", encoding="utf-8") as f:
                for line in f.readlines()[1:]:
                    cols = line.split()
                    if len(cols) < 4 or cols[3] != "0A":  # LISTEN
                        continue
                    port = int(cols[1].split(":")[1], 16)
                    if port not in ports_map:
                        label, slug = _suggest(port, "", "")
                        ports_map[port] = {
                            "port": port,
                            "bind_addr": "0.0.0.0",
                            "pid": None,
                            "process": "listening",
                            "cmd": "",
                            "suggested_label": label,
                            "suggested_slug": slug,
                            "is_reserved": port == 8080,
                        }
        except Exception:
            pass

items = sorted(ports_map.values(), key=lambda x: (x["is_reserved"], x["port"]))
print("__CH_PORTS__" + json.dumps(items))
'''


async def list_vm_listening_ports(db: AsyncSession, endpoint: str) -> dict[str, Any]:
    existing_fwds = (
        await db.execute(select(PortForward).where(PortForward.endpoint == endpoint))
    ).scalars().all()
    forwarded_ports = {f.remote_port for f in existing_fwds if ssh_mux.get_active_forward(f.id) is not None}

    if settings.demo_mode:
        ports = demo_store.list_listening_ports(endpoint)
        enriched = [{**p, "already_forwarded": p["port"] in forwarded_ports} for p in ports]
        return {"endpoint": endpoint, "method": "demo", "ports": enriched}

    b64 = base64.b64encode(_SCAN_PORTS_PY.encode("utf-8")).decode("ascii")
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
        outputs = await runtime_executor.execute_code(db, endpoint, _SCAN_PORTS_PY, timeout=20.0)
        raw_out = "\n".join(o.get("text") or "" for o in outputs)

    ports: list[dict[str, Any]] = []
    for line in raw_out.splitlines():
        if line.startswith("__CH_PORTS__"):
            ports = json.loads(line[len("__CH_PORTS__") :])
            break
    for p in ports:
        p["already_forwarded"] = p.get("port") in forwarded_ports
    return {"endpoint": endpoint, "method": method, "ports": ports}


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
