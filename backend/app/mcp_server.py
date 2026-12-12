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
from app.models import CodeTemplate, GoogleAccount, PortForward, SessionMeta, SnipeTask
from app.routers.sessions import serialize_session
from app.routers.templates import normalize_template_content, serialize_template
from app.security import (
    AuthPrincipal,
    record_audit,
    resolve_principal_from_token_or_cookie,
)
from app.services.colab_manager import colab_manager
from app.services.colab_notebook import publish_template_to_colab, save_template_to_mounted_drive
from app.services.runtime_exec import runtime_executor
from app.services.snipe_service import ACTIVE_STATUSES, serialize_snipe_task, snipe_manager
from app.services.source_fetcher import fetch_source_preview, launch_reuse_job
from app.services.ssh_mux import ssh_mux
from app.services.telemetry import build_analytics_overview, telemetry_poller
from app.services.vm_ops import (
    kill_vm_process,
    list_vm_files,
    list_vm_listening_ports,
    list_vm_processes,
    preview_vm_file,
    tail_vm_log,
)

current_mcp_principal: ContextVar[AuthPrincipal | None] = ContextVar("current_mcp_principal", default=None)

mcp_server = MCPServer(
    name="Colab Hub",
    instructions=(
        "Manage multi-account Google Colab GPU/TPU runtimes, queue safe background GPU auto-sniping across multiple accounts/accelerators, "
        "check CU balance & spend analytics, execute Python/Shell code, inspect VM files/logs/processes/listening ports, "
        "manage port forwards (including public or header-token sharing) and cost guardrails, create/manage local reusable Notebook/Python/Shell templates, "
        "publish templates directly as real Google Colab notebooks in Google Drive, and run local or GitHub/Drive templates on demand."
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


@mcp_server.tool(name="list_vm_ports", description="Scan active listening TCP ports and running services on a Colab VM (useful before creating port forwards).")
async def mcp_list_vm_ports(endpoint: str) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        try:
            return await list_vm_listening_ports(db, endpoint)
        except Exception as exc:
            raise ToolError(str(exc)) from exc


@mcp_server.tool(
    name="manage_port_forward",
    description=(
        "List, create, update, or delete SSH port forwards on a Colab session. "
        "action in {'list', 'create', 'update', 'delete'}. "
        "access_mode in {'panel', 'public', 'header_token'} controls whether the exposed URL requires panel login, "
        "is publicly shareable, or requires a custom HTTP auth header (auth_header_name + auth_token_prefix + auth_token)."
    ),
)
async def mcp_manage_port_forward(
    action: str = "list",
    endpoint: str | None = None,
    remote_port: int | None = None,
    label: str = "",
    slug: str | None = None,
    protocol: str = "http",
    access_mode: str | None = None,
    auth_header_name: str | None = None,
    auth_token_prefix: str | None = None,
    auth_token: str | None = None,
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
                    "access_mode": r.access_mode or "panel",
                    "auth_header_name": r.auth_header_name,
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
                    access_mode=access_mode or "panel",
                    auth_header_name=auth_header_name,
                    auth_token_prefix=auth_token_prefix,
                    auth_token=auth_token,
                    user_id=p.user.id if p else None,
                )
                await record_audit(
                    db,
                    action="forward.create",
                    principal=p,
                    actor_type="mcp",
                    target_type="port_forward",
                    target_id=pf.id,
                    details={"endpoint": endpoint, "remote_port": remote_port, "slug": pf.slug, "access_mode": pf.access_mode},
                )
                handle = ssh_mux.get_active_forward(pf.id)
                return {
                    "id": pf.id,
                    "slug": pf.slug,
                    "endpoint": pf.endpoint,
                    "remote_port": pf.remote_port,
                    "local_port": pf.local_port,
                    "access_mode": pf.access_mode,
                    "auth_header_name": pf.auth_header_name,
                    "auth_token_prefix": pf.auth_token_prefix,
                    "auth_token": handle.auth_token if handle else None,
                    "proxy_url": f"/p/{pf.slug or pf.id}/" if pf.protocol == "http" else None,
                }
            except Exception as exc:
                raise ToolError(str(exc)) from exc
        if action == "update":
            if not forward_id:
                raise ToolError("forward_id is required to update a forward")
            try:
                pf = await ssh_mux.update_port_forward(
                    db,
                    forward_id,
                    label=label or None,
                    access_mode=access_mode,
                    auth_header_name=auth_header_name,
                    auth_token_prefix=auth_token_prefix,
                    auth_token=auth_token,
                )
                if pf is None:
                    raise ToolError("Forward not found")
                await record_audit(
                    db,
                    action="forward.update",
                    principal=p,
                    actor_type="mcp",
                    target_type="port_forward",
                    target_id=pf.id,
                    details={"access_mode": pf.access_mode, "auth_header_name": pf.auth_header_name},
                )
                handle = ssh_mux.get_active_forward(pf.id)
                return {
                    "id": pf.id,
                    "slug": pf.slug,
                    "access_mode": pf.access_mode,
                    "auth_header_name": pf.auth_header_name,
                    "auth_token_prefix": pf.auth_token_prefix,
                    "auth_token": handle.auth_token if handle else None,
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


@mcp_server.tool(
    name="list_templates",
    description="List locally stored reusable Notebook (.ipynb), Python (.py), and Shell (.sh) templates.",
)
async def mcp_list_templates(
    kind: str | None = None,
    tag: str | None = None,
    query: str | None = None,
) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        stmt = select(CodeTemplate).order_by(desc(CodeTemplate.updated_at))
        if kind:
            stmt = stmt.where(CodeTemplate.kind == kind)
        rows = list((await db.execute(stmt)).scalars().all())
        if tag:
            low = tag.strip().lower()
            rows = [r for r in rows if any(str(t).lower() == low for t in (r.tags or []))]
        if query:
            needle = query.strip().lower()
            rows = [
                r
                for r in rows
                if needle in r.name.lower()
                or needle in (r.description or "").lower()
                or needle in (r.filename or "").lower()
            ]
        return [serialize_template(r, include_content=False) for r in rows]


@mcp_server.tool(
    name="get_template",
    description="Get full content and parsed notebook cells of a saved local template by ID.",
)
async def mcp_get_template(template_id: str) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        tpl = await db.get(CodeTemplate, template_id)
        if tpl is None:
            raise ToolError(f"Template '{template_id}' not found")
        return serialize_template(tpl, include_content=True)


@mcp_server.tool(
    name="create_template",
    description=(
        "Create and store a reusable local template (notebook, python, or shell) so users can one-click fill "
        "or run it later. For notebooks, pass cells_json as a JSON array of {cell_type: 'code'|'markdown', source: '...'} "
        "or raw .ipynb JSON in content."
    ),
)
async def mcp_create_template(
    name: str,
    kind: str = "python",
    content: str = "",
    cells_json: str | None = None,
    description: str = "",
    filename: str = "",
    tags: list[str] | None = None,
    setup_script_ref: str | None = None,
    default_parameters_json: str = "{}",
) -> dict[str, Any]:
    p = _require_write_scope()
    if kind not in ("notebook", "python", "shell"):
        raise ToolError("kind must be one of 'notebook', 'python', 'shell'")
    cells = None
    if cells_json:
        try:
            cells = json.loads(cells_json)
            if not isinstance(cells, list):
                raise ValueError("cells_json must be a JSON array")
        except Exception as exc:
            raise ToolError(f"Invalid cells_json: {exc}") from exc
    try:
        default_params = json.loads(default_parameters_json) if default_parameters_json else {}
    except Exception as exc:
        raise ToolError(f"Invalid default_parameters_json: {exc}") from exc

    norm_content = normalize_template_content(kind=kind, content=content, cells=cells)
    ext = ".ipynb" if kind == "notebook" else (".sh" if kind == "shell" else ".py")
    fname = filename.strip() or ("".join(c if c.isalnum() or c in "-_." else "_" for c in name.strip()).strip("._") or "template") + ext
    if not fname.lower().endswith(ext):
        fname += ext

    factory = get_session_factory()
    async with factory() as db:
        tpl = CodeTemplate(
            name=name.strip()[:128],
            description=description.strip(),
            kind=kind,
            filename=fname[:255],
            content=norm_content,
            tags=sorted({t.strip() for t in (tags or []) if t.strip()}),
            setup_script_ref=setup_script_ref.strip() if setup_script_ref else None,
            default_parameters=default_params if isinstance(default_params, dict) else {},
            source_origin="mcp",
            created_by_user_id=p.user.id if p else None,
        )
        db.add(tpl)
        await db.commit()
        await db.refresh(tpl)
        await record_audit(
            db,
            action="template.create",
            principal=p,
            actor_type="mcp",
            target_type="template",
            target_id=tpl.id,
            details={"name": tpl.name, "kind": tpl.kind, "filename": tpl.filename},
        )
        return serialize_template(tpl, include_content=True)


@mcp_server.tool(
    name="update_template",
    description="Update an existing local template's metadata, code content, or notebook cells.",
)
async def mcp_update_template(
    template_id: str,
    name: str | None = None,
    description: str | None = None,
    kind: str | None = None,
    filename: str | None = None,
    content: str | None = None,
    cells_json: str | None = None,
    tags: list[str] | None = None,
    setup_script_ref: str | None = None,
    default_parameters_json: str | None = None,
) -> dict[str, Any]:
    p = _require_write_scope()
    factory = get_session_factory()
    async with factory() as db:
        tpl = await db.get(CodeTemplate, template_id)
        if tpl is None:
            raise ToolError(f"Template '{template_id}' not found")
        if name is not None:
            tpl.name = name.strip()[:128]
        if description is not None:
            tpl.description = description.strip()
        if kind is not None:
            if kind not in ("notebook", "python", "shell"):
                raise ToolError("kind must be one of 'notebook', 'python', 'shell'")
            tpl.kind = kind
        if filename is not None and filename.strip():
            tpl.filename = filename.strip()[:255]
        if cells_json is not None or content is not None:
            cells = None
            if cells_json is not None:
                try:
                    cells = json.loads(cells_json)
                except Exception as exc:
                    raise ToolError(f"Invalid cells_json: {exc}") from exc
            tpl.content = normalize_template_content(
                kind=tpl.kind,
                content=content if content is not None else tpl.content,
                cells=cells,
            )
        if tags is not None:
            tpl.tags = sorted({t.strip() for t in tags if t.strip()})
        if setup_script_ref is not None:
            tpl.setup_script_ref = setup_script_ref.strip() or None
        if default_parameters_json is not None:
            try:
                tpl.default_parameters = json.loads(default_parameters_json) or {}
            except Exception as exc:
                raise ToolError(f"Invalid default_parameters_json: {exc}") from exc
        await db.commit()
        await db.refresh(tpl)
        await record_audit(
            db,
            action="template.update",
            principal=p,
            actor_type="mcp",
            target_type="template",
            target_id=tpl.id,
            details={"name": tpl.name, "kind": tpl.kind},
        )
        return serialize_template(tpl, include_content=True)


@mcp_server.tool(name="delete_template", description="Delete a saved local template by ID.")
async def mcp_delete_template(template_id: str) -> dict[str, Any]:
    p = _require_write_scope()
    factory = get_session_factory()
    async with factory() as db:
        tpl = await db.get(CodeTemplate, template_id)
        if tpl is None:
            raise ToolError(f"Template '{template_id}' not found")
        name = tpl.name
        await db.delete(tpl)
        await db.commit()
        await record_audit(
            db,
            action="template.delete",
            principal=p,
            actor_type="mcp",
            target_type="template",
            target_id=template_id,
            details={"name": name},
        )
        return {"ok": True, "id": template_id}


@mcp_server.tool(
    name="run_template",
    description="One-click run a saved local template onto an existing or newly provisioned Colab session.",
)
async def mcp_run_template(
    template_id: str,
    target_endpoint: str | None = None,
    google_account_id: str | None = None,
    accelerator: str = "T4",
    setup_script_ref: str | None = None,
    parameters_json: str = "{}",
) -> dict[str, Any]:
    return await mcp_run_remote_source(
        source_type="local_template",
        source_ref=template_id,
        target_endpoint=target_endpoint,
        google_account_id=google_account_id,
        accelerator=accelerator,
        setup_script_ref=setup_script_ref,
        parameters_json=parameters_json,
    )


@mcp_server.tool(
    name="publish_template_to_colab",
    description=(
        "Create or update a real Google Colab Notebook (.ipynb) in a Google account's Google Drive directly from a local template "
        "(converts Python/Shell templates to valid notebooks automatically) and returns the persistent https://colab.research.google.com/drive/<file_id> URL."
    ),
)
async def mcp_publish_template_to_colab(
    template_id: str,
    google_account_id: str,
    folder_name: str = "Colab Hub",
    filename: str | None = None,
    force_new: bool = False,
) -> dict[str, Any]:
    p = _require_write_scope()
    factory = get_session_factory()
    async with factory() as db:
        try:
            res = await publish_template_to_colab(
                db,
                template_id=template_id,
                google_account_id=google_account_id,
                folder_name=folder_name,
                filename=filename,
                force_new=force_new,
            )
            await record_audit(
                db,
                action="template.publish_colab",
                principal=p,
                actor_type="mcp",
                target_type="template",
                target_id=template_id,
                details={
                    "google_account_id": google_account_id,
                    "file_id": res["file_id"],
                    "updated": res["updated"],
                },
            )
            return res
        except Exception as exc:
            raise ToolError(str(exc)) from exc


@mcp_server.tool(
    name="save_template_to_mounted_drive",
    description="Write a local template as a .ipynb Colab notebook into a mounted Google Drive folder (default content/drive/MyDrive/Colab Notebooks) on an active session.",
)
async def mcp_save_template_to_mounted_drive(
    template_id: str,
    endpoint: str,
    dir_path: str = "content/drive/MyDrive/Colab Notebooks",
    filename: str | None = None,
) -> dict[str, Any]:
    p = _require_write_scope()
    factory = get_session_factory()
    async with factory() as db:
        try:
            res = await save_template_to_mounted_drive(
                db,
                template_id=template_id,
                endpoint=endpoint,
                dir_path=dir_path,
                filename=filename,
            )
            await record_audit(
                db,
                action="template.save_mounted_drive",
                principal=p,
                actor_type="mcp",
                target_type="template",
                target_id=template_id,
                details={"endpoint": endpoint, "path": res["path"]},
            )
            return res
        except Exception as exc:
            raise ToolError(str(exc)) from exc


@mcp_server.tool(
    name="list_snipe_tasks",
    description="List active or recent background GPU/TPU auto-sniping queue tasks.",
)
async def mcp_list_snipe_tasks(
    include_finished: bool = True,
    limit: int = 30,
) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        stmt = select(SnipeTask).order_by(desc(SnipeTask.created_at)).limit(max(1, min(limit, 100)))
        if not include_finished:
            stmt = stmt.where(SnipeTask.status.in_(ACTIVE_STATUSES))
        rows = (await db.execute(stmt)).scalars().all()
        acc_map = {a.id: a.email for a in (await db.execute(select(GoogleAccount))).scalars().all()}
        return [serialize_snipe_task(r, acc_map) for r in rows]


@mcp_server.tool(
    name="create_snipe_task",
    description=(
        "Queue a safe background auto-snipe task that rotates across one or more Google accounts and hardware accelerators "
        "(e.g. ['T4', 'L4']) when Colab returns HTTP 503 (outcome=2). Auto-skips restricted/denylisted (outcome=5) accounts, "
        "applies rate-limit backoff, sends Webhook notifications, and optionally runs a local template automatically once acquired."
    ),
)
async def mcp_create_snipe_task(
    account_ids: list[str],
    accelerators: list[str] | None = None,
    name: str = "",
    alias: str = "",
    high_mem: bool = False,
    min_vram_gb: int = 0,
    group_name: str = "default",
    tags: list[str] | None = None,
    keep_alive_enabled: bool = False,
    auto_stop_idle_min: int | None = None,
    max_runtime_min: int | None = None,
    spend_cap_cu: float | None = None,
    interval_sec: int = 45,
    max_attempts: int = 60,
    max_wait_min: int = 120,
    auto_template_id: str | None = None,
    parameters_json: str = "{}",
) -> dict[str, Any]:
    p = _require_write_scope()
    auto_job_cfg = None
    if auto_template_id:
        try:
            params = json.loads(parameters_json) if parameters_json else {}
        except Exception as exc:
            raise ToolError(f"Invalid parameters_json: {exc}") from exc
        auto_job_cfg = {
            "source_type": "local_template",
            "source_ref": auto_template_id,
            "parameters": params if isinstance(params, dict) else {},
        }

    factory = get_session_factory()
    async with factory() as db:
        try:
            task = await snipe_manager.create_task(
                db,
                account_ids=account_ids,
                accelerators=accelerators or ["T4"],
                name=name,
                alias=alias,
                high_mem=high_mem,
                min_vram_gb=min_vram_gb,
                group_name=group_name,
                tags=tags,
                keep_alive_enabled=keep_alive_enabled,
                auto_stop_idle_min=auto_stop_idle_min,
                max_runtime_min=max_runtime_min,
                spend_cap_cu=spend_cap_cu,
                interval_sec=interval_sec,
                max_attempts=max_attempts,
                max_wait_min=max_wait_min,
                auto_job_config=auto_job_cfg,
                owner_user_id=p.user.id if p else None,
            )
            await record_audit(
                db,
                action="snipe.create",
                principal=p,
                actor_type="mcp",
                target_type="snipe_task",
                target_id=task.id,
                details={
                    "account_ids": task.account_ids,
                    "accelerators": task.accelerators,
                    "interval_sec": task.interval_sec,
                },
            )
            acc_map = {a.id: a.email for a in (await db.execute(select(GoogleAccount))).scalars().all()}
            return serialize_snipe_task(task, acc_map)
        except Exception as exc:
            raise ToolError(str(exc)) from exc


@mcp_server.tool(
    name="cancel_snipe_task",
    description="Cancel an active background GPU/TPU auto-snipe task by ID.",
)
async def mcp_cancel_snipe_task(task_id: str) -> dict[str, Any]:
    p = _require_write_scope()
    factory = get_session_factory()
    async with factory() as db:
        try:
            task = await snipe_manager.cancel_task(db, task_id)
            await record_audit(
                db,
                action="snipe.cancel",
                principal=p,
                actor_type="mcp",
                target_type="snipe_task",
                target_id=task_id,
            )
            acc_map = {a.id: a.email for a in (await db.execute(select(GoogleAccount))).scalars().all()}
            return serialize_snipe_task(task, acc_map)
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
