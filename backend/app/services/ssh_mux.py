"""Single-connection multiplexed AsyncSSH manager over Colab's /colab/ssh WebSocket."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import asyncssh
import websockets
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import PortForward, SessionMeta
from app.services.colab_manager import colab_manager

logger = logging.getLogger("colab-hub.ssh")

RESERVED_VM_PORT = 8080


@dataclass
class ActiveForwardHandle:
    forward_id: str
    slug: str | None
    endpoint: str
    remote_port: int
    local_host: str
    local_port: int
    listener: Any  # asyncssh.SSHListener or asyncio.Server (demo)


@dataclass
class ManagedSSHConnection:
    endpoint: str
    conn: asyncssh.SSHClientConnection
    bridge_server: asyncio.AbstractServer
    bridge_tasks: list[asyncio.Task[Any]] = field(default_factory=list)
    ws: Any = None

    def is_alive(self) -> bool:
        try:
            return not self.conn.is_closed()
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

    async def run_command(self, db: AsyncSession, endpoint: str, command: str, timeout: float = 20.0) -> tuple[int, str, str]:
        conn = await self.get_connection(db, endpoint)
        res = await asyncio.wait_for(conn.run(command, check=False), timeout=timeout)
        return int(res.exit_status or 0), str(res.stdout or ""), str(res.stderr or "")

    async def open_pty(
        self,
        db: AsyncSession,
        endpoint: str,
        *,
        cols: int = 120,
        rows: int = 32,
        use_tmux: bool = True,
    ) -> asyncssh.SSHClientProcess:
        conn = await self.get_connection(db, endpoint)
        if use_tmux:
            cmd = (
                "cd /content 2>/dev/null; "
                "if command -v tmux >/dev/null 2>&1; then "
                "exec tmux new-session -A -s colabhub; "
                "else exec ${SHELL:-/bin/bash} -l; fi"
            )
        else:
            cmd = "cd /content 2>/dev/null; exec ${SHELL:-/bin/bash} -l"
        return await conn.create_process(
            cmd,
            term_type="xterm-256color",
            term_size=(cols, rows),
            encoding=None,  # raw bytes for xterm.js
        )

    async def open_sftp(self, db: AsyncSession, endpoint: str) -> asyncssh.SFTPClient:
        conn = await self.get_connection(db, endpoint)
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
        user_id: str | None = None,
    ) -> PortForward:
        if remote_port == RESERVED_VM_PORT:
            raise ValueError("VM port 8080 is reserved by Colab.")
        if not (1 <= remote_port <= 65535):
            raise ValueError("remote_port must be between 1 and 65535")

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
            )
        else:
            conn = await self.get_connection(db, endpoint)
            listener = await conn.forward_local_port(local_host, local_port or 0, "127.0.0.1", remote_port)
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
            )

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
