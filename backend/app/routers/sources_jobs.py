"""GitHub & Google Drive on-demand template viewer, one-click job reuse, and VM watchdog routes."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import JobRun
from app.security import (
    AuthPrincipal,
    get_current_principal,
    record_audit,
    require_write,
)
from app.services.runtime_exec import runtime_executor
from app.services.source_fetcher import (
    browse_drive_mounted,
    browse_github_repo,
    fetch_source_preview,
    launch_reuse_job,
)

router = APIRouter(tags=["sources-jobs-watchdog"])


class PreviewSourceRequest(BaseModel):
    source_type: Literal["local_template", "github", "drive_url", "drive_mount"] = "github"
    source_ref: str = Field(..., min_length=1)
    endpoint: str | None = None


class NewSessionConfig(BaseModel):
    google_account_id: str
    alias: str = ""
    accelerator: str = "T4"
    high_mem: bool = False
    min_vram_gb: int = 0
    group_name: str = "jobs"
    tags: list[str] = Field(default_factory=lambda: ["reuse"])


class RunReuseJobRequest(BaseModel):
    source_type: Literal["local_template", "github", "drive_url", "drive_mount"]
    source_ref: str = Field(..., min_length=1)
    source_endpoint: str | None = None
    target_endpoint: str | None = None
    create_session: NewSessionConfig | None = None
    setup_script_type: Literal["local_template", "github", "drive_url", "drive_mount"] | None = None
    setup_script_ref: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)


class ArmWatchdogRequest(BaseModel):
    max_runtime_min: int | None = Field(default=None, ge=0, le=1440)
    auto_stop_idle_min: int | None = Field(default=None, ge=0, le=1440)


def _serialize_job(job: JobRun) -> dict:
    return {
        "id": job.id,
        "endpoint": job.endpoint,
        "google_account_id": job.google_account_id,
        "source_type": job.source_type,
        "source_ref": job.source_ref,
        "kind": job.kind,
        "setup_script_ref": job.setup_script_ref,
        "parameters": job.parameters or {},
        "status": job.status,
        "remote_log_path": job.remote_log_path,
        "output_files": job.output_files or [],
        "progress_pct": job.progress_pct,
        "latest_metrics": job.latest_metrics or {},
        "error_message": job.error_message,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


@router.get("/api/v1/sources/github/browse")
async def github_browse(
    repo: str = Query(..., min_length=3),
    path: str = Query(default=""),
    ref: str | None = None,
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        return await browse_github_repo(db, repo_or_url=repo, path=path, ref=ref)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail=str(exc)) from exc


@router.get("/api/v1/sources/drive/browse")
async def drive_browse(
    endpoint: str = Query(..., min_length=1),
    path: str = Query(default="content/drive/MyDrive"),
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        return await browse_drive_mounted(db, endpoint, path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail=str(exc)) from exc


@router.post("/api/v1/sources/preview")
async def preview_source(
    payload: PreviewSourceRequest,
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        return await fetch_source_preview(
            db,
            source_type=payload.source_type,
            source_ref=payload.source_ref,
            endpoint=payload.endpoint,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail=str(exc)) from exc


@router.post("/api/v1/jobs/run", status_code=status.HTTP_201_CREATED)
async def run_reuse_job(
    payload: RunReuseJobRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        job = await launch_reuse_job(
            db,
            source_type=payload.source_type,
            source_ref=payload.source_ref,
            source_endpoint=payload.source_endpoint,
            target_endpoint=payload.target_endpoint,
            create_session_payload=payload.create_session.model_dump() if payload.create_session else None,
            setup_script_type=payload.setup_script_type,
            setup_script_ref=payload.setup_script_ref,
            parameters=payload.parameters,
            user_id=principal.user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail=str(exc)) from exc

    await record_audit(
        db,
        action="job.reuse_run",
        principal=principal,
        target_type="job",
        target_id=job.id,
        request=request,
        details={
            "endpoint": job.endpoint,
            "source_type": job.source_type,
            "source_ref": job.source_ref,
            "kind": job.kind,
        },
    )
    return _serialize_job(job)


@router.get("/api/v1/jobs")
async def list_jobs(
    endpoint: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    stmt = select(JobRun).order_by(desc(JobRun.created_at)).limit(limit)
    if endpoint:
        stmt = stmt.where(JobRun.endpoint == endpoint)
    rows = (await db.execute(stmt)).scalars().all()
    return [_serialize_job(r) for r in rows]


@router.get("/api/v1/jobs/{job_id}")
async def get_job(
    job_id: str,
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    job = await db.get(JobRun, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return _serialize_job(job)


@router.post("/api/v1/sessions/{endpoint}/watchdog/arm")
async def arm_watchdog(
    endpoint: str,
    payload: ArmWatchdogRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        res = await runtime_executor.arm_vm_watchdog(
            db,
            endpoint,
            max_runtime_min=payload.max_runtime_min,
            auto_stop_idle_min=payload.auto_stop_idle_min,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    await record_audit(
        db,
        action="watchdog.arm",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
        details=res,
    )
    return res


@router.post("/api/v1/sessions/{endpoint}/watchdog/cancel")
async def cancel_watchdog(
    endpoint: str,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        res = await runtime_executor.cancel_vm_watchdog(db, endpoint)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    await record_audit(
        db,
        action="watchdog.cancel",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
    )
    return res
