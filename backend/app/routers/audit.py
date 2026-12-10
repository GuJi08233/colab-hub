"""Operation audit log query and export routes."""

from __future__ import annotations

import csv
import io
import json

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import AuditLog
from app.schemas import AuditLogOut
from app.security import AuthPrincipal, get_current_principal

router = APIRouter(prefix="/api/v1/audit", tags=["audit"])


@router.get("")
async def list_audit_logs(
    action: str | None = None,
    actor_type: str | None = None,
    actor_username: str | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    stmt = select(AuditLog)
    count_stmt = select(func.count(AuditLog.id))

    if principal.user.role != "admin":
        stmt = stmt.where(AuditLog.actor_user_id == principal.user.id)
        count_stmt = count_stmt.where(AuditLog.actor_user_id == principal.user.id)

    if action:
        stmt = stmt.where(AuditLog.action.contains(action))
        count_stmt = count_stmt.where(AuditLog.action.contains(action))
    if actor_type:
        stmt = stmt.where(AuditLog.actor_type == actor_type)
        count_stmt = count_stmt.where(AuditLog.actor_type == actor_type)
    if actor_username and principal.user.role == "admin":
        stmt = stmt.where(AuditLog.actor_username.contains(actor_username))
        count_stmt = count_stmt.where(AuditLog.actor_username.contains(actor_username))
    if status_filter:
        stmt = stmt.where(AuditLog.status == status_filter)
        count_stmt = count_stmt.where(AuditLog.status == status_filter)

    total = int((await db.execute(count_stmt)).scalar() or 0)
    rows = (await db.execute(stmt.order_by(desc(AuditLog.id)).limit(limit).offset(offset))).scalars().all()
    return {
        "total": total,
        "items": [AuditLogOut.model_validate(r).model_dump() for r in rows],
    }


@router.get("/export")
async def export_audit_logs(
    fmt: str = Query(default="json", pattern=r"^(json|csv)$"),
    limit: int = Query(default=1000, ge=1, le=10000),
    principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> Response:
    stmt = select(AuditLog)
    if principal.user.role != "admin":
        stmt = stmt.where(AuditLog.actor_user_id == principal.user.id)
    rows = (await db.execute(stmt.order_by(desc(AuditLog.id)).limit(limit))).scalars().all()
    items = [AuditLogOut.model_validate(r).model_dump(mode="json") for r in rows]

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(
            buf,
            fieldnames=[
                "id",
                "timestamp",
                "actor_username",
                "actor_type",
                "action",
                "target_type",
                "target_id",
                "client_ip",
                "status",
                "details",
            ],
        )
        writer.writeheader()
        for item in items:
            row = {k: item.get(k) for k in writer.fieldnames}
            row["details"] = json.dumps(item.get("details") or {}, ensure_ascii=False)
            writer.writerow(row)
        return Response(
            content=buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="colab-hub-audit.csv"'},
        )

    return Response(
        content=json.dumps(items, ensure_ascii=False, indent=2),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="colab-hub-audit.json"'},
    )
