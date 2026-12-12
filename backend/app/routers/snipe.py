"""Background GPU/TPU auto-snipe queue routes."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import GoogleAccount, SnipeTask
from app.security import AuthPrincipal, get_current_principal, record_audit, require_write
from app.services.snipe_service import ACTIVE_STATUSES, serialize_snipe_task, snipe_manager

router = APIRouter(prefix="/api/v1/snipe-tasks", tags=["snipe"])


class SnipeAutoJobConfig(BaseModel):
    source_type: Literal["local_template", "github", "drive_url", "drive_mount"]
    source_ref: str = Field(..., min_length=1)
    source_endpoint: str | None = None
    setup_script_type: Literal["local_template", "github", "drive_url", "drive_mount"] | None = None
    setup_script_ref: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)


class CreateSnipeTaskRequest(BaseModel):
    name: str = Field(default="", max_length=128)
    account_ids: list[str] = Field(..., min_length=1)
    accelerators: list[str] = Field(default_factory=lambda: ["T4"], min_length=1)
    alias: str = Field(default="", max_length=128)
    high_mem: bool = False
    min_vram_gb: int = Field(default=0, ge=0, le=128)
    group_name: str = Field(default="default", max_length=64)
    tags: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=2000)
    keep_alive_enabled: bool = False
    keep_alive_interval_min: int | None = Field(default=None, ge=1, le=60)
    auto_stop_idle_min: int | None = Field(default=None, ge=0, le=1440)
    max_runtime_min: int | None = Field(default=None, ge=0, le=1440)
    spend_cap_cu: float | None = Field(default=None, ge=0.0)
    interval_sec: int = Field(default=45, ge=1, le=3600)
    max_attempts: int = Field(default=60, ge=1, le=500)
    max_wait_min: int = Field(default=120, ge=1, le=1440)
    auto_job: SnipeAutoJobConfig | None = None


async def _account_email_map(db: AsyncSession) -> dict[str, str]:
    rows = (await db.execute(select(GoogleAccount))).scalars().all()
    return {a.id: a.email for a in rows}


@router.get("")
async def list_snipe_tasks(
    include_finished: bool = Query(default=True),
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = select(SnipeTask).order_by(desc(SnipeTask.created_at)).limit(limit)
    if status_filter:
        stmt = stmt.where(SnipeTask.status == status_filter)
    elif not include_finished:
        stmt = stmt.where(SnipeTask.status.in_(ACTIVE_STATUSES))
    rows = (await db.execute(stmt)).scalars().all()
    acc_map = await _account_email_map(db)
    return [serialize_snipe_task(r, acc_map) for r in rows]


@router.get("/{task_id}")
async def get_snipe_task(
    task_id: str,
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    task = await db.get(SnipeTask, task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Snipe task not found")
    acc_map = await _account_email_map(db)
    return serialize_snipe_task(task, acc_map)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_snipe_task(
    payload: CreateSnipeTaskRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        task = await snipe_manager.create_task(
            db,
            account_ids=payload.account_ids,
            accelerators=payload.accelerators,
            name=payload.name,
            alias=payload.alias,
            high_mem=payload.high_mem,
            min_vram_gb=payload.min_vram_gb,
            group_name=payload.group_name,
            tags=payload.tags,
            notes=payload.notes,
            keep_alive_enabled=payload.keep_alive_enabled,
            keep_alive_interval_min=payload.keep_alive_interval_min,
            auto_stop_idle_min=payload.auto_stop_idle_min,
            max_runtime_min=payload.max_runtime_min,
            spend_cap_cu=payload.spend_cap_cu,
            interval_sec=payload.interval_sec,
            max_attempts=payload.max_attempts,
            max_wait_min=payload.max_wait_min,
            auto_job_config=payload.auto_job.model_dump() if payload.auto_job else None,
            owner_user_id=principal.user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    await record_audit(
        db,
        action="snipe.create",
        principal=principal,
        target_type="snipe_task",
        target_id=task.id,
        request=request,
        details={
            "name": task.name,
            "account_ids": task.account_ids,
            "accelerators": task.accelerators,
            "interval_sec": task.interval_sec,
            "max_attempts": task.max_attempts,
            "has_auto_job": bool(task.auto_job_config),
        },
    )
    acc_map = await _account_email_map(db)
    return serialize_snipe_task(task, acc_map)


@router.post("/{task_id}/cancel")
async def cancel_snipe_task(
    task_id: str,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        task = await snipe_manager.cancel_task(db, task_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    await record_audit(
        db,
        action="snipe.cancel",
        principal=principal,
        target_type="snipe_task",
        target_id=task_id,
        request=request,
        details={"status": task.status, "attempts_made": task.attempts_made},
    )
    acc_map = await _account_email_map(db)
    return serialize_snipe_task(task, acc_map)


@router.delete("/{task_id}")
async def delete_snipe_task(
    task_id: str,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    deleted = await snipe_manager.delete_task(db, task_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Snipe task not found")
    await record_audit(
        db,
        action="snipe.delete",
        principal=principal,
        target_type="snipe_task",
        target_id=task_id,
        request=request,
    )
    return {"ok": True, "id": task_id}
