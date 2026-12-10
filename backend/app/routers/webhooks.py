"""Webhook notification configuration, testing, and delivery history routes."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import WebhookDelivery, WebhookEndpoint
from app.security import (
    AuthPrincipal,
    encrypt_secret,
    get_current_principal,
    record_audit,
    require_write,
)
from app.services.webhook_service import SUPPORTED_EVENTS, send_test_webhook

router = APIRouter(prefix="/api/v1/webhooks", tags=["webhooks"])


class CreateWebhookRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    provider: Literal["generic", "feishu", "dingtalk", "slack", "discord", "telegram"] = "generic"
    url: str = Field(..., min_length=8)
    secret: str | None = None
    events: list[str] = Field(
        default_factory=lambda: ["job.completed", "job.failed", "account.low_balance", "session.anomaly", "session.guard_stop"]
    )
    is_active: bool = True
    cooldown_sec: int = Field(default=300, ge=0, le=86400)


class UpdateWebhookRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    provider: Literal["generic", "feishu", "dingtalk", "slack", "discord", "telegram"] | None = None
    url: str | None = Field(default=None, min_length=8)
    secret: str | None = None
    events: list[str] | None = None
    is_active: bool | None = None
    cooldown_sec: int | None = Field(default=None, ge=0, le=86400)


def _serialize_webhook(ep: WebhookEndpoint) -> dict:
    return {
        "id": ep.id,
        "name": ep.name,
        "provider": ep.provider,
        "url": ep.url,
        "has_secret": bool(ep.encrypted_secret),
        "events": ep.events or [],
        "is_active": ep.is_active,
        "cooldown_sec": ep.cooldown_sec,
        "created_at": ep.created_at.isoformat() if ep.created_at else None,
    }


def _serialize_delivery(d: WebhookDelivery) -> dict:
    return {
        "id": d.id,
        "webhook_id": d.webhook_id,
        "event_type": d.event_type,
        "status_code": d.status_code,
        "success": d.success,
        "error_message": d.error_message,
        "payload_preview": d.payload_preview,
        "created_at": d.created_at.isoformat() if d.created_at else None,
    }


@router.get("")
async def list_webhooks(
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    rows = (await db.execute(select(WebhookEndpoint).order_by(desc(WebhookEndpoint.created_at)))).scalars().all()
    return {
        "supported_events": SUPPORTED_EVENTS,
        "items": [_serialize_webhook(r) for r in rows],
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_webhook(
    payload: CreateWebhookRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    ep = WebhookEndpoint(
        name=payload.name.strip(),
        provider=payload.provider,
        url=payload.url.strip(),
        encrypted_secret=encrypt_secret(payload.secret) if payload.secret else None,
        events=list(payload.events),
        is_active=payload.is_active,
        cooldown_sec=payload.cooldown_sec,
        created_by_user_id=principal.user.id,
    )
    db.add(ep)
    await db.commit()
    await db.refresh(ep)
    await record_audit(
        db,
        action="webhook.create",
        principal=principal,
        target_type="webhook",
        target_id=ep.id,
        request=request,
        details={"name": ep.name, "provider": ep.provider, "events": ep.events},
    )
    return _serialize_webhook(ep)


@router.patch("/{webhook_id}")
async def update_webhook(
    webhook_id: str,
    payload: UpdateWebhookRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    ep = await db.get(WebhookEndpoint, webhook_id)
    if ep is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found")

    if payload.name is not None:
        ep.name = payload.name.strip()
    if payload.provider is not None:
        ep.provider = payload.provider
    if payload.url is not None:
        ep.url = payload.url.strip()
    if payload.secret is not None:
        ep.encrypted_secret = encrypt_secret(payload.secret) if payload.secret else None
    if payload.events is not None:
        ep.events = list(payload.events)
    if payload.is_active is not None:
        ep.is_active = payload.is_active
    if payload.cooldown_sec is not None:
        ep.cooldown_sec = payload.cooldown_sec

    await db.commit()
    await db.refresh(ep)
    await record_audit(
        db,
        action="webhook.update",
        principal=principal,
        target_type="webhook",
        target_id=ep.id,
        request=request,
        details={"name": ep.name, "is_active": ep.is_active},
    )
    return _serialize_webhook(ep)


@router.delete("/{webhook_id}")
async def delete_webhook(
    webhook_id: str,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    ep = await db.get(WebhookEndpoint, webhook_id)
    if ep is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found")
    name = ep.name
    await db.delete(ep)
    await db.commit()
    await record_audit(
        db,
        action="webhook.delete",
        principal=principal,
        target_type="webhook",
        target_id=webhook_id,
        request=request,
        details={"name": name},
    )
    return {"ok": True}


@router.post("/{webhook_id}/test")
async def test_webhook(
    webhook_id: str,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        delivery = await send_test_webhook(db, webhook_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    await record_audit(
        db,
        action="webhook.test",
        principal=principal,
        target_type="webhook",
        target_id=webhook_id,
        request=request,
        status_str="success" if delivery.success else "failure",
        details={"status_code": delivery.status_code},
    )
    return _serialize_delivery(delivery)


@router.get("/{webhook_id}/deliveries")
async def list_deliveries(
    webhook_id: str,
    limit: int = Query(default=30, ge=1, le=200),
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    rows = (
        await db.execute(
            select(WebhookDelivery)
            .where(WebhookDelivery.webhook_id == webhook_id)
            .order_by(desc(WebhookDelivery.created_at))
            .limit(limit)
        )
    ).scalars().all()
    return [_serialize_delivery(r) for r in rows]
