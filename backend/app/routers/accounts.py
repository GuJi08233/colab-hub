"""Multi-Google-Account OAuth management routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import GoogleAccount
from app.security import (
    AuthPrincipal,
    get_current_principal,
    record_audit,
    require_write,
)
from app.services.colab_manager import colab_manager
from app.services.telemetry import telemetry_poller

router = APIRouter(prefix="/api/v1/accounts", tags=["google-accounts"])


class OAuthExchangeRequest(BaseModel):
    flow_id: str
    code: str = Field(..., min_length=1)
    label: str = Field(default="", max_length=128)


class UpdateAccountRequest(BaseModel):
    label: str | None = Field(default=None, max_length=128)
    low_balance_threshold_cu: float | None = Field(default=None, ge=0.0)
    balance_floor_cu: float | None = Field(default=None, ge=0.0)
    use_public_api: bool | None = None


def _serialize_account(acc: GoogleAccount) -> dict:
    runway = (
        round(acc.balance_cu / acc.rate_cu_per_hour, 2)
        if acc.balance_cu is not None and acc.rate_cu_per_hour and acc.rate_cu_per_hour > 0
        else None
    )
    return {
        "id": acc.id,
        "email": acc.email,
        "label": acc.label,
        "status": acc.status,
        "last_error": acc.last_error,
        "balance_cu": acc.balance_cu,
        "rate_cu_per_hour": acc.rate_cu_per_hour,
        "assignments_count": acc.assignments_count,
        "runway_hours": runway,
        "low_balance_threshold_cu": acc.low_balance_threshold_cu,
        "balance_floor_cu": acc.balance_floor_cu,
        "use_public_api": acc.use_public_api,
        "last_polled_at": acc.last_polled_at.isoformat() if acc.last_polled_at else None,
        "created_at": acc.created_at.isoformat() if acc.created_at else None,
    }


@router.get("")
async def list_accounts(
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    rows = (await db.execute(select(GoogleAccount).order_by(GoogleAccount.created_at.asc()))).scalars().all()
    return [_serialize_account(r) for r in rows]


@router.post("/oauth/start")
async def oauth_start(
    principal: AuthPrincipal = Depends(require_write),
) -> dict:
    return colab_manager.start_oauth_flow()


@router.post("/oauth/exchange", status_code=status.HTTP_201_CREATED)
async def oauth_exchange(
    payload: OAuthExchangeRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        acc = await colab_manager.finish_oauth_flow(
            db,
            flow_id=payload.flow_id,
            code=payload.code,
            label=payload.label,
            user_id=principal.user.id,
        )
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await record_audit(
        db,
        action="google_account.add",
        principal=principal,
        target_type="google_account",
        target_id=acc.id,
        request=request,
        details={"email": acc.email, "label": acc.label},
    )
    try:
        await telemetry_poller.poll_once()
        await db.refresh(acc)
    except Exception:
        pass
    return _serialize_account(acc)


@router.patch("/{account_id}")
async def update_account(
    account_id: str,
    payload: UpdateAccountRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    acc = await db.get(GoogleAccount, account_id)
    if acc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")

    changes: dict[str, object] = {}
    if payload.label is not None:
        acc.label = payload.label.strip()
        changes["label"] = acc.label
    if payload.low_balance_threshold_cu is not None:
        acc.low_balance_threshold_cu = payload.low_balance_threshold_cu
        changes["low_balance_threshold_cu"] = acc.low_balance_threshold_cu
    if payload.balance_floor_cu is not None:
        acc.balance_floor_cu = payload.balance_floor_cu
        changes["balance_floor_cu"] = acc.balance_floor_cu
    if payload.use_public_api is not None:
        acc.use_public_api = payload.use_public_api
        changes["use_public_api"] = acc.use_public_api

    await db.commit()
    await db.refresh(acc)
    await record_audit(
        db,
        action="google_account.update",
        principal=principal,
        target_type="google_account",
        target_id=acc.id,
        request=request,
        details=changes,
    )
    return _serialize_account(acc)


@router.post("/refresh")
async def refresh_accounts(
    _principal: AuthPrincipal = Depends(get_current_principal),
) -> dict:
    return await telemetry_poller.poll_once()


@router.delete("/{account_id}")
async def delete_account(
    account_id: str,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    acc = await db.get(GoogleAccount, account_id)
    if acc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
    email = acc.email
    await db.delete(acc)
    await db.commit()
    await record_audit(
        db,
        action="google_account.delete",
        principal=principal,
        target_type="google_account",
        target_id=account_id,
        request=request,
        details={"email": email},
    )
    return {"ok": True}
