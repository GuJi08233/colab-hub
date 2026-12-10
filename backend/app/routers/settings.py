"""Global settings routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.schemas import GuardrailDefaults
from app.security import (
    AuthPrincipal,
    get_current_principal,
    record_audit,
    require_admin,
)
from app.services.settings_service import get_all_settings, update_settings

router = APIRouter(prefix="/api/v1/settings", tags=["settings"])


@router.get("", response_model=GuardrailDefaults)
async def read_settings(
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await get_all_settings(db, include_secrets=False)


@router.put("", response_model=GuardrailDefaults)
async def write_settings(
    payload: GuardrailDefaults,
    request: Request,
    admin: AuthPrincipal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    data = payload.model_dump()
    updated = await update_settings(db, data)
    await record_audit(
        db,
        action="settings.update",
        principal=admin,
        target_type="settings",
        request=request,
        details=data,
    )
    return updated
