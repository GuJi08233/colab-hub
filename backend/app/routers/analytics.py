"""Analytics overview, usage history charts, and real-time Event WebSocket."""

from __future__ import annotations

from datetime import timedelta, timezone

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db, get_session_factory
from app.models import GoogleAccount, UsageSample, utcnow
from app.security import (
    AuthPrincipal,
    get_current_principal,
    resolve_principal_from_token_or_cookie,
)
from app.services.telemetry import build_analytics_overview
from app.services.ws_hub import event_hub

router = APIRouter(tags=["analytics"])


@router.get("/api/v1/analytics/overview")
async def get_overview(
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await build_analytics_overview(db)


@router.get("/api/v1/analytics/usage-history")
async def get_usage_history(
    account_id: str | None = None,
    hours: int = Query(default=24, ge=1, le=720),
    max_points: int = Query(default=200, ge=10, le=500),
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    since = utcnow() - timedelta(hours=hours)
    stmt = select(UsageSample).where(UsageSample.sampled_at >= since).order_by(UsageSample.sampled_at.asc())
    if account_id:
        stmt = stmt.where(UsageSample.google_account_id == account_id)

    rows = list((await db.execute(stmt)).scalars().all())
    acc_map = {a.id: a.email for a in (await db.execute(select(GoogleAccount))).scalars().all()}

    grouped: dict[str, list[dict]] = {}
    for r in rows:
        ts = r.sampled_at.replace(tzinfo=timezone.utc) if r.sampled_at.tzinfo is None else r.sampled_at
        grouped.setdefault(r.google_account_id, []).append(
            {
                "t": ts.isoformat(),
                "balance_cu": round(r.balance_cu, 3),
                "rate_cu_per_hour": round(r.rate_cu_per_hour, 3),
                "assignments_count": r.assignments_count,
            }
        )

    series = []
    for aid, pts in grouped.items():
        if len(pts) > max_points:
            step = max(1, len(pts) // max_points)
            pts = pts[::step] + ([pts[-1]] if pts[-1] != pts[::step][-1] else [])
        series.append({"account_id": aid, "email": acc_map.get(aid, aid), "points": pts})
    return {"hours": hours, "series": series}


@router.websocket("/ws/events")
async def events_ws(ws: WebSocket) -> None:
    factory = get_session_factory()
    async with factory() as db:
        principal = await resolve_principal_from_token_or_cookie(
            db,
            authorization=ws.headers.get("authorization"),
            cookie_token=ws.cookies.get(settings.cookie_name),
        )
    if principal is None:
        await ws.close(code=4401)
        return

    await event_hub.connect(ws)
    try:
        while True:
            msg = await ws.receive_text()
            if msg == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        await event_hub.disconnect(ws)
