"""Session lifecycle, grouping/tagging, guardrails, and telemetry history routes."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import GoogleAccount, MetricSample, SessionMeta, utcnow
from app.security import (
    AuthPrincipal,
    get_current_principal,
    record_audit,
    require_write,
)
from app.services.colab_manager import build_colab_browser_url, colab_manager
from app.services.telemetry import telemetry_poller

router = APIRouter(prefix="/api/v1/sessions", tags=["sessions"])


class CreateSessionRequest(BaseModel):
    google_account_id: str
    alias: str = Field(default="", max_length=128)
    accelerator: str = Field(default="T4")
    high_mem: bool = False
    min_vram_gb: int = Field(default=0, ge=0, le=128)
    max_attempts: int = Field(default=3, ge=1, le=6)
    group_name: str = Field(default="default", max_length=64)
    tags: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=2000)
    keep_alive_enabled: bool = False
    keep_alive_interval_min: int | None = Field(default=None, ge=1, le=60)
    auto_stop_idle_min: int | None = Field(default=None, ge=0, le=1440)
    max_runtime_min: int | None = Field(default=None, ge=0, le=1440)
    spend_cap_cu: float | None = Field(default=None, ge=0.0)


class UpdateSessionRequest(BaseModel):
    alias: str | None = Field(default=None, max_length=128)
    group_name: str | None = Field(default=None, max_length=64)
    tags: list[str] | None = None
    notes: str | None = Field(default=None, max_length=2000)
    keep_alive_enabled: bool | None = None
    keep_alive_interval_min: int | None = Field(default=None, ge=1, le=60)
    auto_stop_idle_min: int | None = Field(default=None, ge=0, le=1440)
    max_runtime_min: int | None = Field(default=None, ge=0, le=1440)
    spend_cap_cu: float | None = Field(default=None, ge=0.0)
    pinned_logs: list[str] | None = None


class BulkStopRequest(BaseModel):
    endpoints: list[str] = Field(..., min_length=1)


def _uptime_seconds(meta: SessionMeta) -> int:
    start = meta.started_at or meta.created_at
    if start is None:
        return 0
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    end = meta.stopped_at if meta.status == "stopped" and meta.stopped_at else utcnow()
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return max(0, int((end - start).total_seconds()))


def _iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _serialize_metric_row(s: MetricSample) -> dict:
    return {
        "sampled_at": _iso_utc(s.sampled_at),
        "ram_used_gib": s.ram_used_gib,
        "ram_total_gib": s.ram_total_gib,
        "vram_used_gib": s.vram_used_gib,
        "vram_total_gib": s.vram_total_gib,
        "gpu_util_pct": s.gpu_util_pct,
        "disk_used_gib": s.disk_used_gib,
        "disk_total_gib": s.disk_total_gib,
        "proxy_latency_ms": s.proxy_latency_ms,
        "kernel_busy": s.kernel_busy,
    }


def serialize_session(
    meta: SessionMeta,
    account_email: str | None = None,
    *,
    latest_metric_fallback: dict | None = None,
) -> dict:
    latest = telemetry_poller.get_latest_metric(meta.endpoint) or latest_metric_fallback
    return {
        "id": meta.id,
        "endpoint": meta.endpoint,
        "google_account_id": meta.google_account_id,
        "account_email": account_email,
        "alias": meta.alias,
        "group_name": meta.group_name,
        "tags": list(meta.tags or []),
        "notes": meta.notes,
        "accelerator": meta.accelerator,
        "variant": meta.variant,
        "machine_shape": meta.machine_shape,
        "gpu_name": meta.gpu_name,
        "vram_mib": meta.vram_mib,
        "status": meta.status,
        "managed": meta.managed,
        "uptime_sec": _uptime_seconds(meta),
        "idle_sec": telemetry_poller.get_idle_seconds(meta.endpoint) if meta.status in ("running", "idle", "orphan") else 0,
        "estimated_rate_cu_h": meta.estimated_rate_cu_h,
        "spend_accrued_cu": round(meta.spend_accrued_cu or 0.0, 4),
        "keep_alive_enabled": meta.keep_alive_enabled,
        "keep_alive_interval_min": meta.keep_alive_interval_min,
        "auto_stop_idle_min": meta.auto_stop_idle_min,
        "max_runtime_min": meta.max_runtime_min,
        "spend_cap_cu": meta.spend_cap_cu,
        "watchdog_armed": meta.watchdog_armed,
        "watchdog_deadline_at": _iso_utc(meta.watchdog_deadline_at),
        "pinned_logs": list(meta.pinned_logs or []),
        "colab_url": build_colab_browser_url(meta.endpoint),
        "latest_metrics": latest,
        "telemetry_error": telemetry_poller.get_last_error(meta.endpoint),
        "created_at": _iso_utc(meta.created_at),
        "started_at": _iso_utc(meta.started_at),
        "stopped_at": _iso_utc(meta.stopped_at),
    }


@router.get("")
async def list_sessions(
    group: str | None = None,
    tag: str | None = None,
    account_id: str | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    include_stopped: bool = False,
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    stmt = select(SessionMeta).order_by(desc(SessionMeta.created_at))
    if not include_stopped and not status_filter:
        stmt = stmt.where(SessionMeta.status != "stopped")
    if group:
        stmt = stmt.where(SessionMeta.group_name == group)
    if account_id:
        stmt = stmt.where(SessionMeta.google_account_id == account_id)
    if status_filter:
        stmt = stmt.where(SessionMeta.status == status_filter)

    rows = list((await db.execute(stmt)).scalars().all())
    if tag:
        rows = [r for r in rows if tag in (r.tags or [])]

    acc_map = {
        a.id: a.email
        for a in (await db.execute(select(GoogleAccount))).scalars().all()
    }
    missing_eps = [r.endpoint for r in rows if telemetry_poller.get_latest_metric(r.endpoint) is None]
    fallback_metrics: dict[str, dict] = {}
    if missing_eps:
        latest_ids_subq = (
            select(func.max(MetricSample.id).label("max_id"))
            .where(MetricSample.endpoint.in_(missing_eps))
            .group_by(MetricSample.endpoint)
            .subquery()
        )
        m_rows = (
            await db.execute(
                select(MetricSample).where(MetricSample.id.in_(select(latest_ids_subq.c.max_id)))
            )
        ).scalars().all()
        for mr in m_rows:
            fallback_metrics[mr.endpoint] = _serialize_metric_row(mr)

    return [
        serialize_session(
            r,
            acc_map.get(r.google_account_id),
            latest_metric_fallback=fallback_metrics.get(r.endpoint),
        )
        for r in rows
    ]


@router.get("/taxonomy")
async def get_groups_and_tags(
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    rows = (await db.execute(select(SessionMeta))).scalars().all()
    groups: dict[str, int] = {}
    tags: dict[str, int] = {}
    for r in rows:
        if r.status == "stopped":
            continue
        g = r.group_name or "default"
        groups[g] = groups.get(g, 0) + 1
        for t in r.tags or []:
            tags[t] = tags.get(t, 0) + 1
    return {
        "groups": [{"name": k, "count": v} for k, v in sorted(groups.items())],
        "tags": [{"name": k, "count": v} for k, v in sorted(tags.items())],
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_session(
    payload: CreateSessionRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        meta = await colab_manager.create_session(
            db,
            google_account_id=payload.google_account_id,
            alias=payload.alias,
            accelerator=payload.accelerator,
            high_mem=payload.high_mem,
            min_vram_gb=payload.min_vram_gb,
            max_attempts=payload.max_attempts,
            group_name=payload.group_name,
            tags=payload.tags,
            notes=payload.notes,
            keep_alive_enabled=payload.keep_alive_enabled,
            keep_alive_interval_min=payload.keep_alive_interval_min,
            auto_stop_idle_min=payload.auto_stop_idle_min,
            max_runtime_min=payload.max_runtime_min,
            spend_cap_cu=payload.spend_cap_cu,
            owner_user_id=principal.user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail=str(exc)) from exc

    acc = await db.get(GoogleAccount, meta.google_account_id)
    await record_audit(
        db,
        action="session.create",
        principal=principal,
        target_type="session",
        target_id=meta.endpoint,
        request=request,
        details={
            "alias": meta.alias,
            "accelerator": meta.accelerator,
            "shape": meta.machine_shape,
            "group": meta.group_name,
            "tags": meta.tags,
        },
    )
    try:
        await telemetry_poller.poll_once()
        await db.refresh(meta)
    except Exception:
        pass
    return serialize_session(meta, acc.email if acc else None)


@router.get("/{endpoint}")
async def get_session(
    endpoint: str,
    metric_limit: int = Query(default=120, ge=10, le=720),
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
    meta = res.scalar_one_or_none()
    if meta is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    acc = await db.get(GoogleAccount, meta.google_account_id)

    m_res = await db.execute(
        select(MetricSample)
        .where(MetricSample.endpoint == endpoint)
        .order_by(desc(MetricSample.sampled_at))
        .limit(metric_limit)
    )
    samples = list(reversed(list(m_res.scalars().all())))
    history = [_serialize_metric_row(s) for s in samples]
    data = serialize_session(
        meta,
        acc.email if acc else None,
        latest_metric_fallback=history[-1] if history else None,
    )
    data["metrics_history"] = history
    return data


@router.post("/{endpoint}/telemetry/refresh")
async def refresh_session_telemetry(
    endpoint: str,
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
    meta = res.scalar_one_or_none()
    if meta is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    if meta.status == "stopped":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Session is stopped")

    sample = await telemetry_poller.collect_session_metrics(
        db, meta, allow_kernel_fallback=True, force=True
    )
    await db.commit()
    return {
        "ok": sample is not None,
        "endpoint": endpoint,
        "latest_metrics": sample,
        "telemetry_error": telemetry_poller.get_last_error(endpoint),
    }


@router.patch("/{endpoint}")
async def update_session(
    endpoint: str,
    payload: UpdateSessionRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
    meta = res.scalar_one_or_none()
    if meta is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    changes: dict[str, object] = {}
    if payload.alias is not None:
        meta.alias = payload.alias.strip()
        changes["alias"] = meta.alias
    if payload.group_name is not None:
        meta.group_name = payload.group_name.strip() or "default"
        changes["group_name"] = meta.group_name
    if payload.tags is not None:
        meta.tags = sorted({t.strip() for t in payload.tags if t.strip()})
        changes["tags"] = meta.tags
    if payload.notes is not None:
        meta.notes = payload.notes
        changes["notes"] = True
    if payload.keep_alive_enabled is not None:
        meta.keep_alive_enabled = payload.keep_alive_enabled
        if payload.keep_alive_enabled:
            meta.auto_stop_idle_min = 0
        changes["keep_alive_enabled"] = meta.keep_alive_enabled
    if payload.keep_alive_interval_min is not None:
        meta.keep_alive_interval_min = payload.keep_alive_interval_min
        changes["keep_alive_interval_min"] = meta.keep_alive_interval_min
    if payload.auto_stop_idle_min is not None:
        meta.auto_stop_idle_min = payload.auto_stop_idle_min
        if payload.auto_stop_idle_min > 0:
            meta.keep_alive_enabled = False
        changes["auto_stop_idle_min"] = meta.auto_stop_idle_min
    if payload.max_runtime_min is not None:
        meta.max_runtime_min = payload.max_runtime_min
        changes["max_runtime_min"] = meta.max_runtime_min
    if payload.spend_cap_cu is not None:
        meta.spend_cap_cu = payload.spend_cap_cu
        changes["spend_cap_cu"] = meta.spend_cap_cu
    if payload.pinned_logs is not None:
        meta.pinned_logs = [p.strip() for p in payload.pinned_logs if p.strip()]
        changes["pinned_logs"] = meta.pinned_logs

    await db.commit()
    await db.refresh(meta)
    acc = await db.get(GoogleAccount, meta.google_account_id)
    await record_audit(
        db,
        action="session.update",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
        details=changes,
    )
    return serialize_session(meta, acc.email if acc else None)


@router.post("/{endpoint}/stop")
async def stop_session(
    endpoint: str,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        meta = await colab_manager.stop_session(db, endpoint)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail=str(exc)) from exc

    acc = await db.get(GoogleAccount, meta.google_account_id)
    await record_audit(
        db,
        action="session.stop",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
        details={"alias": meta.alias},
    )
    return serialize_session(meta, acc.email if acc else None)


@router.post("/bulk-stop")
async def bulk_stop_sessions(
    payload: BulkStopRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    stopped: list[str] = []
    errors: dict[str, str] = {}
    for ep in payload.endpoints:
        try:
            await colab_manager.stop_session(db, ep)
            stopped.append(ep)
        except Exception as exc:
            errors[ep] = str(exc)
    await record_audit(
        db,
        action="session.bulk_stop",
        principal=principal,
        target_type="session",
        request=request,
        details={"stopped": stopped, "errors": errors},
    )
    return {"stopped": stopped, "errors": errors}


@router.post("/{endpoint}/restart-kernel")
async def restart_kernel(
    endpoint: str,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        res = await colab_manager.restart_kernel(db, endpoint)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail=str(exc)) from exc

    await record_audit(
        db,
        action="session.restart_kernel",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
        details=res,
    )
    return res
