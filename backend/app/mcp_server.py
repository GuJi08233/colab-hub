"""MCP Server (Streamable HTTP /mcp + stdio) authenticated via Personal API Keys."""

from __future__ import annotations

import json
from contextvars import ContextVar
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import desc, select
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.database import get_session_factory
from app.models import GoogleAccount, PortForward, SessionMeta
from app.routers.sessions import serialize_session
from app.security import (
    AuthPrincipal,
    record_audit,
    resolve_principal_from_token_or_cookie,
)
from app.services.colab_manager import colab_manager
from app.services.runtime_exec import runtime_executor
from app.services.source_fetcher import fetch_source_preview, launch_reuse_job
from app.services.ssh_mux import ssh_mux
from app.services.telemetry import build_analytics_overview, telemetry_poller
from app.services.vm_ops import (
    kill_vm_process,
    list_vm_files,
    list_vm_processes,
    preview_vm_file,
    tail_vm_log,
)

current_mcp_principal: ContextVar[AuthPrincipal | None] = ContextVar("current_mcp_principal", default=None)

mcp_server = MCPServer(
    name="Colab Hub",
    instructions=(
        "Manage multi-account Google Colab GPU/TPU runtimes, check CU balance & spend analytics, "
        "execute Python/Shell code, inspect VM files/logs/processes, manage port forwards and cost guardrails, "
        "and run GitHub/Drive notebooks or scripts on demand."
    ),
)


def _require_write_scope() -> AuthPrincipal | None:
    p = current_mcp_principal.get()
    if p is not None and "write" not in p.scopes and p.user.role != "admin":
        raise ToolError("API key lacks 'write' scope for mutating operations.")
    return p


@mcp_server.tool(name="list_accounts", description="List all configured Google accounts with CU balance, burn rate, and status.")
async def mcp_list_accounts() -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(GoogleAccount).order_by(GoogleAccount.created_at.asc()))).scalars().all()
        return [
            {
                "id": a.id,
                "email": a.email,
                "label": a.label,
                "status": a.status,
                "balance_cu": a.balance_cu,
                "rate_cu_per_hour": a.rate_cu_per_hour,
                "assignments_count": a.assignments_count,
            }
            for a in rows
        ]


@mcp_server.tool(name="get_analytics_overview", description="Get aggregate CU balance, burn rate, runway, today/7d/30d spend, and orphan/idle session counts.")
async def mcp_get_analytics_overview(refresh: bool = False) -> dict[str, Any]:
    if refresh:
        await telemetry_poller.poll_once()
    factory = get_session_factory()
    async with factory() as db:
        return await build_analytics_overview(db)


@mcp_server.tool(name="list_sessions", description="List Colab sessions, optionally filtered by group, tag, or google_account_id.")
async def mcp_list_sessions(
    group: str | None = None,
    tag: str | None = None,
    google_account_id: str | None = None,
    include_stopped: bool = False,
) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        stmt = select(SessionMeta).order_by(desc(SessionMeta.created_at))
        if not include_stopped:
            stmt = stmt.where(SessionMeta.status != "stopped")
        if group:
            stmt = stmt.where(SessionMeta.group_name == group)
        if google_account_id:
            stmt = stmt.where(SessionMeta.google_account_id == google_account_id)
        rows = list((await db.execute(stmt)).scalars().all())
        if tag:
            rows = [r for r in rows if tag in (r.tags or [])]
        acc_map = {a.id: a.email for a in (await db.execute(select(GoogleAccount))).scalars().all()}
        return [serialize_session(r, acc_map.get(r.google_account_id)) for r in rows]


@mcp_server.tool(name="start_session", description="Provision a new Google Colab runtime (CPU/T4/L4/G4/A100/H100/V5E1/V6E1) with optional group, tags, min_vram_gb, and guardrails.")
async def mcp_start_session(
    google_account_id: str,
    accelerator: str = "T4",
    alias: str = "",
    high_mem: bool = False,
    min_vram_gb: int = 0,
    group_name: str = "default",
    tags: list[str] | None = None,
    keep_alive_enabled: bool = False,
    auto_stop_idle_min: int | None = None,
    max_runtime_min: int | None = None,
    spend_cap_cu: float | None = None,
) -> dict[str, Any]:
    p = _require_write_scope()
    factory = get_session_factory()
    async with factory() as db:
        try:
            meta = await colab_manager.create_session(
                db,
                google_account_id=google_account_id,
                alias=alias,
                accelerator=accelerator,
                high_mem=high_mem,
                min_vram_gb=min_vram_gb,
                group_name=group_name,
                tags=tags,
                keep_alive_enabled=keep_alive_enabled,
                auto_stop_idle_min=auto_stop_idle_min,
                max_runtime_min=max_runtime_min,
                spend_cap_cu=spend_cap_cu,
                owner_user_id=p.user.id if p else None,
            )
            await record_audit(
                db,
                action="session.create",
                principal=p,
                actor_type="mcp",
                target_type="session",
                target_id=meta.endpoint,
                details={"accelerator": accelerator, "group": group_name, "tags": tags or []},
            )
            acc = await db.get(GoogleAccount, meta.google_account_id)
            return serialize_session(meta, acc.email if acc else None)
        except Exception as exc:
            raise ToolError(str(exc)) from exc


@mcp_server.tool(name="stop_session", description="Stop and release a Google Colab runtime by endpoint ID.")
async def mcp_stop_session(endpoint: str) -> dict[str, Any]:
    p = _require_write_scope()
    factory = get_session_factory()
    async with factory() as db:
        try:
            meta = await colab_manager.stop_session(db, endpoint)
            await record_audit(
                db,
                action="session.stop",
                principal=p,
                actor_type="mcp",
                target_type="session",
                target_id=endpoint,
            )
            return {"endpoint": meta.endpoint, "status": meta.status}
        except Exception as exc:
            raise ToolError(str(exc)) from exc


@mcp_server.tool(name="update_session_meta", description="Update session alias, group, tags, keep-alive, idle auto-stop, max runtime, or CU spend cap.")
async def mcp_update_session_meta(
    endpoint: str,
    alias: str | None = None,
    group_name: str | None = None,
    tags: list[str] | None = None,
    keep_alive_enabled: bool | None = None,
    auto_stop_idle_min: int | None = None,
    max_runtime_min: int | None = None,
    spend_cap_cu: float | None = None,
) -> dict[str, Any]:
    p = _require_write_scope()
    factory = get_session_factory()
    async with factory() as db:
        res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
        meta = res.scalar_one_or_none()
        if meta is None:
            raise ToolError(f"Session {endpoint} not found")
        if alias is not None:
            meta.alias = alias.strip()
        if group_name is not None:
            meta.group_name = group_name.strip() or "default"
        if tags is not None:
            meta.tags = sorted({t.strip() for t in tags if t.strip()})
        if keep_alive_enabled is not None:
            meta.keep_alive_enabled = keep_alive_enabled
            if keep_alive_enabled:
                meta.auto_stop_idle_min = 0
        if auto_stop_idle_min is not None:
            meta.auto_stop_idle_min = auto_stop_idle_min
            if auto_stop_idle_min > 0:
                meta.keep_alive_enabled = False
        if max_runtime_min is not None:
            meta.max_runtime_min = max_runtime_min
        if spend_cap_cu is not None:
            meta.spend_cap_cu = spend_cap_cu
        await db.commit()
        await db.refresh(meta)
        await record_audit(
            db,
            action="session.update",
            principal=p,
            actor_type="mcp",
            target_type="session",
            target_id=endpoint,
            details={"group": meta.group_name, "tags": meta.tags},
        )
        return serialize_session(meta)


@mcp_server.tool(name="execute_code", description="Execute Python or Shell code on an active Colab session and return outputs.")
async def mcp_execute_code(endpoint: str, code: str, kind: str = "python", timeout_sec: float = 120.0) -> dict[str, Any]:
    p = _require_write_scope()
    factory = get_session_factory()
    async with factory() as db:
        try:
            outputs = await runtime_executor.execute_code(db, endpoint, code, kind=kind, timeout=timeout_sec)
            await record_audit(
                db,
                action="session.exec",
                principal=p,
                actor_type="mcp",
                target_type="session",
                target_id=endpoint,
                details={"kind": kind, "code_preview": code[:120]},
            )
            return {"endpoint": endpoint, "outputs": outputs}
        except Exception as exc:
            raise ToolError(str(exc)) from exc


@mcp_server.tool(name="list_vm_files", description="List files and directories on a Colab VM (default path='content').")
async def mcp_list_vm_files(endpoint: str, path: str = "content") -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        try:
            return await list_vm_files(db, endpoint, path)
        except Exception as exc:
            raise ToolError(str(exc)) from exc


@mcp_server.tool(name="read_vm_file", description="Preview text content of a file on a Colab VM (up to 512 KB).")
async def mcp_read_vm_file(endpoint: str, path: str) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        try:
            return await preview_vm_file(db, endpoint, path)
        except Exception as exc:
            raise ToolError(str(exc)) from exc


@mcp_server.tool(name="tail_vm_log", description="Tail a log file on a Colab VM with automatic tqdm progress, ETA, and ML loss/metric parsing.")
async def mcp_tail_vm_log(endpoint: str, path: str, lines: int = 150) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        try:
            return await tail_vm_log(db, endpoint, path, lines=lines)
        except Exception as exc:
            raise ToolError(str(exc)) from exc


@mcp_server.tool(name="list_vm_processes", description="List top GPU and CPU processes running on a Colab VM.")
async def mcp_list_vm_processes(endpoint: str) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        try:
            return await list_vm_processes(db, endpoint)
        except Exception as exc:
            raise ToolError(str(exc)) from exc


@mcp_server.tool(name="kill_vm_process", description="Send SIGTERM or SIGKILL to a non-protected process PID on a Colab VM.")
async def mcp_kill_vm_process(endpoint: str, pid: int, force: bool = False) -> dict[str, Any]:
    p = _require_write_scope()
    factory = get_session_factory()
    async with factory() as db:
        try:
            res = await kill_vm_process(db, endpoint, pid, force=force)
            await record_audit(
                db,
                action="process.kill",
                principal=p,
                actor_type="mcp",
                target_type="session",
                target_id=endpoint,
                details={"pid": pid, "force": force},
            )
            return res
        except Exception as exc:
            raise ToolError(str(exc)) from exc


@mcp_server.tool(name="manage_port_forward", description="List, create, or delete SSH port forwards on a Colab session. action in {'list', 'create', 'delete'}. Optional slug exposes https://<domain>/p/<slug>/.")
async def mcp_manage_port_forward(
    action: str = "list",
    endpoint: str | None = None,
    remote_port: int | None = None,
    label: str = "",
    slug: str | None = None,
    protocol: str = "http",
    forward_id: str | None = None,
) -> Any:
    factory = get_session_factory()
    async with factory() as db:
        if action == "list":
            stmt = select(PortForward).order_by(desc(PortForward.created_at))
            if endpoint:
                stmt = stmt.where(PortForward.endpoint == endpoint)
            rows = (await db.execute(stmt)).scalars().all()
            return [
                {
                    "id": r.id,
                    "slug": r.slug,
                    "endpoint": r.endpoint,
                    "remote_port": r.remote_port,
                    "local_port": r.local_port,
                    "proxy_url": f"/p/{r.slug or r.id}/" if r.protocol == "http" else None,
                }
                for r in rows
            ]
        p = _require_write_scope()
        if action == "create":
            if not endpoint or not remote_port:
                raise ToolError("endpoint and remote_port are required to create a forward")
            try:
                pf = await ssh_mux.start_port_forward(
                    db,
                    endpoint=endpoint,
                    remote_port=remote_port,
                    label=label,
                    slug=slug,
                    protocol=protocol,
                    user_id=p.user.id if p else None,
                )
                await record_audit(
                    db,
                    action="forward.create",
                    principal=p,
                    actor_type="mcp",
                    target_type="port_forward",
                    target_id=pf.id,
                    details={"endpoint": endpoint, "remote_port": remote_port, "slug": pf.slug},
                )
                return {
                    "id": pf.id,
                    "slug": pf.slug,
                    "endpoint": pf.endpoint,
                    "remote_port": pf.remote_port,
                    "local_port": pf.local_port,
                    "proxy_url": f"/p/{pf.slug or pf.id}/" if pf.protocol == "http" else None,
                }
            except Exception as exc:
                raise ToolError(str(exc)) from exc
        if action == "delete":
            if not forward_id:
                raise ToolError("forward_id is required")
            ok = await ssh_mux.stop_port_forward(db, forward_id)
            if not ok:
                raise ToolError("Forward not found")
            await record_audit(
                db,
                action="forward.delete",
                principal=p,
                actor_type="mcp",
                target_type="port_forward",
                target_id=forward_id,
            )
            return {"ok": True}
        raise ToolError(f"Unsupported action: {action}")


@mcp_server.tool(name="preview_remote_source", description="Preview a GitHub URL, Google Drive URL, or mounted Drive file (notebook/script/setup) on demand without storing a template.")
async def mcp_preview_remote_source(
    source_type: str,
    source_ref: str,
    endpoint: str | None = None,
) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        try:
            return await fetch_source_preview(db, source_type=source_type, source_ref=source_ref, endpoint=endpoint)
        except Exception as exc:
            raise ToolError(str(exc)) from exc


@mcp_server.tool(name="run_remote_source", description="One-click reuse a GitHub or Google Drive notebook/script (with optional setup script & parameters) onto an existing or newly created Colab session.")
async def mcp_run_remote_source(
    source_type: str,
    source_ref: str,
    target_endpoint: str | None = None,
    google_account_id: str | None = None,
    accelerator: str = "T4",
    setup_script_ref: str | None = None,
    parameters_json: str = "{}",
) -> dict[str, Any]:
    p = _require_write_scope()
    factory = get_session_factory()
    try:
        params = json.loads(parameters_json) if parameters_json else {}
    except Exception as exc:
        raise ToolError(f"Invalid parameters_json: {exc}") from exc

    create_cfg = None
    if not target_endpoint:
        if not google_account_id:
            raise ToolError("Provide either target_endpoint or google_account_id to provision a new session")
        create_cfg = {"google_account_id": google_account_id, "accelerator": accelerator}

    async with factory() as db:
        try:
            job = await launch_reuse_job(
                db,
                source_type=source_type,
                source_ref=source_ref,
                source_endpoint=target_endpoint,
                target_endpoint=target_endpoint,
                create_session_payload=create_cfg,
                setup_script_ref=setup_script_ref,
                parameters=params,
                user_id=p.user.id if p else None,
            )
            await record_audit(
                db,
                action="job.reuse_run",
                principal=p,
                actor_type="mcp",
                target_type="job",
                target_id=job.id,
                details={"source_type": source_type, "source_ref": source_ref, "endpoint": job.endpoint},
            )
            return {"job_id": job.id, "endpoint": job.endpoint, "status": job.status}
        except Exception as exc:
            raise ToolError(str(exc)) from exc


class MCPAuthMiddleware:
    """Authenticates remote /mcp Streamable HTTP traffic via Bearer API Key (ch_...) with 'mcp' scope."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
        auth_header = headers.get("authorization")
        factory = get_session_factory()
        async with factory() as db:
            principal = await resolve_principal_from_token_or_cookie(
                db, authorization=auth_header, actor_override="mcp"
            )

        if principal is None or ("mcp" not in principal.scopes and principal.user.role != "admin"):
            resp = JSONResponse(
                {"detail": "Valid Bearer API Key with 'mcp' scope required"},
                status_code=401,
            )
            await resp(scope, receive, send)
            return

        token = current_mcp_principal.set(principal)
        try:
            await self.app(scope, receive, send)
        finally:
            current_mcp_principal.reset(token)


def build_mcp_http_app() -> ASGIApp:
    inner = mcp_server.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return MCPAuthMiddleware(inner)
