"""Single-connection multiplexed AsyncSSH manager over Colab's /colab/ssh WebSocket."""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import shlex
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import asyncssh
import websockets
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import PortForward, SessionMeta
from app.security import decrypt_secret, encrypt_secret
from app.services.colab_manager import colab_manager

logger = logging.getLogger("colab-hub.ssh")

RESERVED_VM_PORT = 8080
_TMUX_SESSION_INVALID_RE = re.compile(r"[^A-Za-z0-9_-]+")
_HTTP_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")


def normalize_forward_access(
    access_mode: str = "panel",
    auth_header_name: str | None = None,
    auth_token_prefix: str | None = None,
    auth_token: str | None = None,
    existing_token: str | None = None,
    regenerate_token: bool = False,
) -> tuple[str, str | None, str | None, str | None]:
    """Validate and normalize port-forward access control fields."""
    mode = (access_mode or "panel").strip().lower()
    if mode not in ("panel", "public", "header_token"):
        raise ValueError("access_mode must be one of 'panel', 'public', 'header_token'")
    if mode != "header_token":
        return mode, None, None, None

    header = (auth_header_name or "X-API-Key").strip()
    if not header or len(header) > 64 or not _HTTP_HEADER_NAME_RE.fullmatch(header):
        raise ValueError("auth_header_name must contain only letters, digits, and hyphens (e.g. X-API-Key or Authorization)")

    prefix = auth_token_prefix
    if prefix is None:
        prefix = "Bearer " if header.lower() == "authorization" else ""
    else:
        prefix = prefix[:32]

    token = (auth_token or "").strip()
    if regenerate_token or (not token and not existing_token):
        token = f"cf_{secrets.token_urlsafe(24)}"
    elif not token:
        token = existing_token or f"cf_{secrets.token_urlsafe(24)}"
    return mode, header, prefix, token


def sanitize_tmux_session(name: str | None) -> str:
    """Normalize a tmux session name to a safe identifier."""
    cleaned = _TMUX_SESSION_INVALID_RE.sub("-", (name or "").strip())
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    return (cleaned[:32] or "colabhub")


def build_pty_command(
    *,
    cols: int = 120,
    rows: int = 32,
    use_tmux: bool = True,
    tmux_session: str = "colabhub",
    tmux_mouse: bool = True,
) -> str:
    """Build remote shell command for SSH PTY with optional tmux scroll/clipboard config."""
    safe_cols = max(20, min(500, int(cols)))
    safe_rows = max(8, min(200, int(rows)))
    env_prefix = 'cd /content 2>/dev/null; export COLORTERM=truecolor; export LANG="${LANG:-C.UTF-8}"; '
    if not use_tmux:
        return f"{env_prefix}exec ${{SHELL:-/bin/bash}} -l"

    sess = shlex.quote(sanitize_tmux_session(tmux_session))
    mouse_val = "on" if tmux_mouse else "off"
    return (
        f"{env_prefix}"
        "if command -v tmux >/dev/null 2>&1; then "
        f"if ! tmux has-session -t {sess} 2>/dev/null; then "
        f"tmux set-option -g history-limit 20000 \\; new-session -d -s {sess} -x {safe_cols} -y {safe_rows} 2>/dev/null "
        f"|| tmux new-session -d -s {sess}; "
        "fi; "
        f"tmux set-option -t {sess} mouse {mouse_val} 2>/dev/null || true; "
        f"tmux set-option -t {sess} history-limit 20000 2>/dev/null || true; "
        f"tmux set-option -t {sess} window-size latest 2>/dev/null || true; "
        "tmux set-option -g set-clipboard on 2>/dev/null || true; "
        "tmux set-option -g allow-passthrough on 2>/dev/null || true; "
        "tmux set-option -s escape-time 10 2>/dev/null || true; "
        "tmux set-option -as terminal-features ',xterm*:clipboard' 2>/dev/null || true; "
        f"tmux set-window-option -t {sess} aggressive-resize on 2>/dev/null || true; "
        f"exec tmux attach-session -t {sess}; "
        "else exec ${SHELL:-/bin/bash} -l; fi"
    )


@dataclass
class ActiveForwardHandle:
    forward_id: str
    slug: str | None
    endpoint: str
    remote_port: int
    local_host: str
    local_port: int
    listener: Any  # asyncssh.SSHListener or asyncio.Server (demo)
    access_mode: str = "panel"
    auth_header_name: str | None = None
    auth_token_prefix: str | None = None
    auth_token: str | None = None


@dataclass
class ManagedSSHConnection:
    endpoint: str
    conn: asyncssh.SSHClientConnection
    bridge_server: asyncio.AbstractServer
    bridge_tasks: list[asyncio.Task[Any]] = field(default_factory=list)
    ws: Any = None

    def is_alive(self) -> bool:
        try:
            if self.conn.is_closed():
                return False
            if self.bridge_tasks and any(t.done() for t in self.bridge_tasks):
                return False
            return True
        except Exception:
            return False

    async def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:
                pass
        for t in self.bridge_tasks:
            t.cancel()
        try:
            self.bridge_server.close()
        except Exception:
            pass


class SSHMuxManager:
    """Maintains ONE multiplexed AsyncSSH connection per Colab runtime (avoids HTTP 429)."""

    def __init__(self) -> None:
        self._key = asyncssh.generate_private_key("ssh-ed25519")
        self._pubkey_str = self._key.export_public_key().decode("ascii").strip()
        self._conns: dict[str, ManagedSSHConnection] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._forwards: dict[str, ActiveForwardHandle] = {}

    def _lock_for(self, endpoint: str) -> asyncio.Lock:
        lock = self._locks.get(endpoint)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[endpoint] = lock
        return lock

    async def get_connection_with_proxy(
        self, endpoint: str, runtime_url: str, proxy_token: str
    ) -> asyncssh.SSHClientConnection:
        async with self._lock_for(endpoint):
            existing = self._conns.get(endpoint)
            if existing is not None and existing.is_alive():
                return existing.conn
            if existing is not None:
                await existing.close()
                self._conns.pop(endpoint, None)

            managed = await self._connect_ws_ssh(endpoint, runtime_url, proxy_token)
            self._conns[endpoint] = managed
            return managed.conn

    async def get_connection(self, db: AsyncSession, endpoint: str) -> asyncssh.SSHClientConnection:
        async with self._lock_for(endpoint):
            existing = self._conns.get(endpoint)
            if existing is not None and existing.is_alive():
                return existing.conn
            if existing is not None:
                await existing.close()
                self._conns.pop(endpoint, None)

            res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
            meta = res.scalar_one_or_none()
            if meta is None:
                raise ValueError(f"Session {endpoint} not found")

            url, token = await colab_manager.ensure_fresh_proxy(db, meta)
            managed = await self._connect_ws_ssh(endpoint, url, token)
            self._conns[endpoint] = managed
            return managed.conn

    async def _connect_ws_ssh(
        self, endpoint: str, runtime_url: str, proxy_token: str
    ) -> ManagedSSHConnection:
        parsed = urlparse(runtime_url)
        scheme = "wss" if parsed.scheme == "https" else "ws"
        ws_url = (
            f"{scheme}://{parsed.netloc}/colab/ssh"
            f"?colab-runtime-proxy-token={proxy_token}"
            "&colab-client-agent=colab-cli&colab-client-agent=ssh-mode-proxy"
        )
        headers = {
            "X-Colab-Ssh-Pubkey": self._pubkey_str,
            "X-Colab-Client-Agent": "colab-cli",
        }
        # CRITICAL: origin=None suppresses Origin header (Colab returns 403 if Origin is present)
        ws = await websockets.connect(
            ws_url,
            additional_headers=headers,
            origin=None,
            ping_interval=20,
            ping_timeout=10,
            max_size=None,
        )

        bridge_tasks: list[asyncio.Task[Any]] = []
        accepted = asyncio.Event()

        async def handle_local_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            if accepted.is_set():
                writer.close()
                return
            accepted.set()

            async def tcp_to_ws() -> None:
                try:
                    while True:
                        data = await reader.read(32768)
                        if not data:
                            break
                        await ws.send(data)
                except Exception:
                    pass
                finally:
                    try:
                        await ws.close()
                    except Exception:
                        pass

            async def ws_to_tcp() -> None:
                try:
                    async for msg in ws:
                        chunk = msg.encode("utf-8") if isinstance(msg, str) else bytes(msg)
                        writer.write(chunk)
                        await writer.drain()
                except Exception:
                    pass
                finally:
                    try:
                        writer.close()
                    except Exception:
                        pass

            t1 = asyncio.create_task(tcp_to_ws())
            t2 = asyncio.create_task(ws_to_tcp())
            bridge_tasks.extend([t1, t2])
            await asyncio.wait([t1, t2], return_when=asyncio.FIRST_COMPLETED)
            for t in (t1, t2):
                t.cancel()

        server = await asyncio.start_server(handle_local_client, "127.0.0.1", 0)
        sock = server.sockets[0]
        local_port = sock.getsockname()[1]

        try:
            conn = await asyncssh.connect(
                "127.0.0.1",
                port=local_port,
                username="root",
                client_keys=[self._key],
                known_hosts=None,
                keepalive_interval=20,
                keepalive_count_max=3,
                connect_timeout=25,
            )
        except Exception:
            await ws.close()
            server.close()
            raise

        return ManagedSSHConnection(
            endpoint=endpoint,
            conn=conn,
            bridge_server=server,
            bridge_tasks=bridge_tasks,
            ws=ws,
        )

    async def _rebind_forwards_for_endpoint(
        self, endpoint: str, conn: asyncssh.SSHClientConnection
    ) -> None:
        """Re-attach active port forwards onto a newly recycled SSH connection."""
        handles = [h for h in self._forwards.values() if h.endpoint == endpoint]
        for h in handles:
            try:
                h.listener.close()
            except Exception:
                pass
            try:
                listener = await conn.forward_local_port(
                    h.local_host, h.local_port, "127.0.0.1", h.remote_port
                )
            except OSError:
                # If the previous local_port is momentarily unavailable, bind an ephemeral port
                listener = await conn.forward_local_port(
                    h.local_host, 0, "127.0.0.1", h.remote_port
                )
            h.listener = listener
            h.local_port = listener.get_port()

    async def recycle_connection_with_proxy(
        self, endpoint: str, runtime_url: str, proxy_token: str
    ) -> asyncssh.SSHClientConnection:
        """Force-close a stale/exhausted SSH connection and reconnect using a known proxy URL/token."""
        async with self._lock_for(endpoint):
            handles = [h for h in self._forwards.values() if h.endpoint == endpoint]
            for h in handles:
                try:
                    h.listener.close()
                except Exception:
                    pass

            existing = self._conns.pop(endpoint, None)
            if existing is not None:
                await existing.close()

            managed = await self._connect_ws_ssh(endpoint, runtime_url, proxy_token)
            self._conns[endpoint] = managed
            if handles:
                await self._rebind_forwards_for_endpoint(endpoint, managed.conn)
            return managed.conn

    async def recycle_connection(
        self, db: AsyncSession, endpoint: str
    ) -> asyncssh.SSHClientConnection:
        """Force-close a stale/exhausted SSH connection and reconnect, re-binding active port forwards."""
        async with self._lock_for(endpoint):
            # Close old forward listeners first so their local ports can be rebound cleanly
            handles = [h for h in self._forwards.values() if h.endpoint == endpoint]
            for h in handles:
                try:
                    h.listener.close()
                except Exception:
                    pass

            existing = self._conns.pop(endpoint, None)
            if existing is not None:
                await existing.close()

            res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
            meta = res.scalar_one_or_none()
            if meta is None:
                raise ValueError(f"Session {endpoint} not found")

            url, token = await colab_manager.ensure_fresh_proxy(db, meta)
            managed = await self._connect_ws_ssh(endpoint, url, token)
            self._conns[endpoint] = managed
            if handles:
                await self._rebind_forwards_for_endpoint(endpoint, managed.conn)
            return managed.conn

    async def _exec_on_conn(
        self, conn: asyncssh.SSHClientConnection, command: str, timeout: float
    ) -> tuple[int, str, str]:
        """Run a command and always close the SSH channel cleanly (even on timeout)."""
        proc = await conn.create_process(command)
        try:
            stdout_data, stderr_data = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return int(proc.exit_status or 0), str(stdout_data or ""), str(stderr_data or "")
        finally:
            try:
                proc.close()
                await asyncio.wait_for(proc.wait_closed(), timeout=2.0)
            except Exception:
                pass

    async def run_command_with_proxy(
        self,
        endpoint: str,
        runtime_url: str,
        proxy_token: str,
        command: str,
        timeout: float = 12.0,
    ) -> tuple[int, str, str]:
        conn = await self.get_connection_with_proxy(endpoint, runtime_url, proxy_token)
        try:
            return await self._exec_on_conn(conn, command, timeout)
        except (asyncssh.ChannelOpenError, asyncssh.ConnectionLost, asyncssh.DisconnectError) as exc:
            logger.warning("SSH run_command_with_proxy failed on %s (%s); recycling connection once", endpoint, exc)
            conn = await self.recycle_connection_with_proxy(endpoint, runtime_url, proxy_token)
            return await self._exec_on_conn(conn, command, timeout)

    async def run_command(
        self, db: AsyncSession, endpoint: str, command: str, timeout: float = 20.0
    ) -> tuple[int, str, str]:
        conn = await self.get_connection(db, endpoint)
        try:
            return await self._exec_on_conn(conn, command, timeout)
        except (asyncssh.ChannelOpenError, asyncssh.ConnectionLost, asyncssh.DisconnectError) as exc:
            logger.warning("SSH run_command failed on %s (%s); recycling connection once", endpoint, exc)
            conn = await self.recycle_connection(db, endpoint)
            return await self._exec_on_conn(conn, command, timeout)

    async def open_pty(
        self,
        db: AsyncSession,
        endpoint: str,
        *,
        cols: int = 120,
        rows: int = 32,
        use_tmux: bool = True,
        tmux_session: str = "colabhub",
        tmux_mouse: bool = True,
    ) -> asyncssh.SSHClientProcess:
        cmd = build_pty_command(
            cols=cols,
            rows=rows,
            use_tmux=use_tmux,
            tmux_session=tmux_session,
            tmux_mouse=tmux_mouse,
        )
        conn = await self.get_connection(db, endpoint)
        try:
            return await conn.create_process(
                cmd,
                term_type="xterm-256color",
                term_size=(cols, rows),
                stderr=asyncssh.STDOUT,
                encoding=None,  # raw bytes for xterm.js
            )
        except (asyncssh.ChannelOpenError, asyncssh.ConnectionLost, asyncssh.DisconnectError) as exc:
            logger.warning("SSH open_pty failed on %s (%s); recycling connection once", endpoint, exc)
            conn = await self.recycle_connection(db, endpoint)
            return await conn.create_process(
                cmd,
                term_type="xterm-256color",
                term_size=(cols, rows),
                stderr=asyncssh.STDOUT,
                encoding=None,  # raw bytes for xterm.js
            )

    async def set_tmux_mouse(
        self, db: AsyncSession, endpoint: str, session_name: str, enabled: bool
    ) -> bool:
        """Toggle tmux mouse mode live on an active session without reconnecting."""
        sess = shlex.quote(sanitize_tmux_session(session_name))
        val = "on" if enabled else "off"
        try:
            code, _, _ = await self.run_command(
                db,
                endpoint,
                f"command -v tmux >/dev/null 2>&1 && tmux set-option -t {sess} mouse {val}",
                timeout=5.0,
            )
            return code == 0
        except Exception:
            return False

    async def clear_tmux_history(
        self, db: AsyncSession, endpoint: str, session_name: str
    ) -> bool:
        """Clear scrollback history of a tmux session."""
        sess = shlex.quote(sanitize_tmux_session(session_name))
        try:
            code, _, _ = await self.run_command(
                db,
                endpoint,
                f"command -v tmux >/dev/null 2>&1 && tmux clear-history -t {sess}",
                timeout=5.0,
            )
            return code == 0
        except Exception:
            return False

    async def open_sftp(self, db: AsyncSession, endpoint: str) -> asyncssh.SFTPClient:
        conn = await self.get_connection(db, endpoint)
        try:
            return await conn.start_sftp_client()
        except (asyncssh.ChannelOpenError, asyncssh.ConnectionLost, asyncssh.DisconnectError) as exc:
            logger.warning("SSH open_sftp failed on %s (%s); recycling connection once", endpoint, exc)
            conn = await self.recycle_connection(db, endpoint)
            return await conn.start_sftp_client()

    async def start_port_forward(
        self,
        db: AsyncSession,
        *,
        endpoint: str,
        remote_port: int,
        label: str = "",
        slug: str | None = None,
        local_host: str = "127.0.0.1",
        local_port: int = 0,
        protocol: str = "http",
        access_mode: str = "panel",
        auth_header_name: str | None = None,
        auth_token_prefix: str | None = None,
        auth_token: str | None = None,
        user_id: str | None = None,
    ) -> PortForward:
        if remote_port == RESERVED_VM_PORT:
            raise ValueError("VM port 8080 is reserved by Colab.")
        if not (1 <= remote_port <= 65535):
            raise ValueError("remote_port must be between 1 and 65535")

        norm_mode, norm_header, norm_prefix, norm_token = normalize_forward_access(
            access_mode=access_mode,
            auth_header_name=auth_header_name,
            auth_token_prefix=auth_token_prefix,
            auth_token=auth_token,
        )

        clean_slug = (slug or "").strip().lower() or None
        if clean_slug:
            existing_slug = (
                await db.execute(select(PortForward).where(PortForward.slug == clean_slug))
            ).scalar_one_or_none()
            if existing_slug is not None:
                raise ValueError(f"Proxy path slug '{clean_slug}' is already in use.")

        res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
        meta = res.scalar_one_or_none()
        if meta is None or meta.status == "stopped":
            raise ValueError(f"Active session {endpoint} not found")

        pf = PortForward(
            slug=clean_slug,
            endpoint=endpoint,
            label=label.strip() or f"port-{remote_port}",
            remote_port=remote_port,
            local_host=local_host,
            local_port=local_port or None,
            protocol=protocol,
            access_mode=norm_mode,
            auth_header_name=norm_header,
            auth_token_prefix=norm_prefix,
            encrypted_auth_token=encrypt_secret(norm_token) if norm_token else None,
            status="active",
            created_by_user_id=user_id,
        )
        db.add(pf)
        await db.flush()

        if settings.demo_mode:
            # Start a tiny demo local HTTP server so proxy preview works end-to-end
            async def _demo_http_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    req_line = await asyncio.wait_for(reader.readline(), timeout=2.0)
                    body = (
                        f"<html><body style='font-family:sans-serif;padding:24px'>"
                        f"<h2>Colab Hub Demo Forwarded Service</h2>"
                        f"<p>Endpoint: <code>{endpoint}</code> | VM Port: <code>{remote_port}</code></p>"
                        f"<p>Request: <code>{req_line.decode(errors='replace').strip()}</code></p>"
                        f"</body></html>"
                    ).encode("utf-8")
                    headers = (
                        "HTTP/1.1 200 OK\r\n"
                        "Content-Type: text/html; charset=utf-8\r\n"
                        f"Content-Length: {len(body)}\r\n"
                        "Connection: close\r\n\r\n"
                    ).encode("ascii")
                    writer.write(headers + body)
                    await writer.drain()
                except Exception:
                    pass
                finally:
                    writer.close()

            srv = await asyncio.start_server(_demo_http_handler, local_host, local_port or 0)
            bound_port = srv.sockets[0].getsockname()[1]
            pf.local_port = bound_port
            self._forwards[pf.id] = ActiveForwardHandle(
                forward_id=pf.id,
                slug=clean_slug,
                endpoint=endpoint,
                remote_port=remote_port,
                local_host=local_host,
                local_port=bound_port,
                listener=srv,
                access_mode=norm_mode,
                auth_header_name=norm_header,
                auth_token_prefix=norm_prefix,
                auth_token=norm_token,
            )
        else:
            conn = await self.get_connection(db, endpoint)
            try:
                listener = await conn.forward_local_port(
                    local_host, local_port or 0, "127.0.0.1", remote_port
                )
            except (asyncssh.ChannelOpenError, asyncssh.ConnectionLost, asyncssh.DisconnectError) as exc:
                logger.warning("SSH forward_local_port failed on %s (%s); recycling connection once", endpoint, exc)
                conn = await self.recycle_connection(db, endpoint)
                listener = await conn.forward_local_port(
                    local_host, local_port or 0, "127.0.0.1", remote_port
                )
            bound_port = listener.get_port()
            pf.local_port = bound_port
            self._forwards[pf.id] = ActiveForwardHandle(
                forward_id=pf.id,
                slug=clean_slug,
                endpoint=endpoint,
                remote_port=remote_port,
                local_host=local_host,
                local_port=bound_port,
                listener=listener,
                access_mode=norm_mode,
                auth_header_name=norm_header,
                auth_token_prefix=norm_prefix,
                auth_token=norm_token,
            )

        await db.commit()
        await db.refresh(pf)
        return pf

    async def update_port_forward(
        self,
        db: AsyncSession,
        forward_id: str,
        *,
        label: str | None = None,
        access_mode: str | None = None,
        auth_header_name: str | None = None,
        auth_token_prefix: str | None = None,
        auth_token: str | None = None,
        regenerate_token: bool = False,
    ) -> PortForward | None:
        pf = await db.get(PortForward, forward_id)
        if pf is None:
            return None

        if label is not None:
            pf.label = label.strip() or pf.label

        existing_token: str | None = None
        if pf.encrypted_auth_token:
            try:
                existing_token = decrypt_secret(pf.encrypted_auth_token)
            except Exception:
                existing_token = None

        target_mode = access_mode if access_mode is not None else (pf.access_mode or "panel")
        target_header = auth_header_name if auth_header_name is not None else pf.auth_header_name
        target_prefix = auth_token_prefix if auth_token_prefix is not None else pf.auth_token_prefix
        norm_mode, norm_header, norm_prefix, norm_token = normalize_forward_access(
            access_mode=target_mode,
            auth_header_name=target_header,
            auth_token_prefix=target_prefix,
            auth_token=auth_token,
            existing_token=existing_token,
            regenerate_token=regenerate_token,
        )

        pf.access_mode = norm_mode
        pf.auth_header_name = norm_header
        pf.auth_token_prefix = norm_prefix
        pf.encrypted_auth_token = encrypt_secret(norm_token) if norm_token else None

        handle = self._forwards.get(forward_id)
        if handle is not None:
            handle.access_mode = norm_mode
            handle.auth_header_name = norm_header
            handle.auth_token_prefix = norm_prefix
            handle.auth_token = norm_token

        await db.commit()
        await db.refresh(pf)
        return pf

    def get_active_forward(self, key: str) -> ActiveForwardHandle | None:
        direct = self._forwards.get(key)
        if direct is not None:
            return direct
        low = key.strip().lower()
        for handle in self._forwards.values():
            if handle.slug and handle.slug == low:
                return handle
        return None

    async def stop_port_forward(self, db: AsyncSession, forward_id: str) -> bool:
        handle = self._forwards.pop(forward_id, None)
        if handle is not None:
            try:
                handle.listener.close()
            except Exception:
                pass
        pf = await db.get(PortForward, forward_id)
        if pf is None:
            return False
        await db.delete(pf)
        await db.commit()
        return True

    async def close_endpoint(self, endpoint: str) -> None:
        # Close all forwards for this endpoint
        for fid in [k for k, v in self._forwards.items() if v.endpoint == endpoint]:
            handle = self._forwards.pop(fid, None)
            if handle is not None:
                try:
                    handle.listener.close()
                except Exception:
                    pass
        managed = self._conns.pop(endpoint, None)
        if managed is not None:
            await managed.close()

    async def close_all(self) -> None:
        for ep in list(self._conns.keys()):
            await self.close_endpoint(ep)
        for fid in list(self._forwards.keys()):
            handle = self._forwards.pop(fid, None)
            if handle is not None:
                try:
                    handle.listener.close()
                except Exception:
                    pass


ssh_mux = SSHMuxManager()
colab_manager.register_pre_stop_hook(ssh_mux.close_endpoint)
