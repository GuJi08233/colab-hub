"""Automated cost guardrails, idle auto-stop, VM watchdog arming, and keep-alive heartbeats."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_session_factory
from app.models import GoogleAccount, SessionMeta, utcnow
from app.security import record_audit
from app.services.colab_manager import colab_manager
from app.services.runtime_exec import runtime_executor
from app.services.settings_service import get_setting
from app.services.telemetry import telemetry_poller
from app.services.webhook_service import dispatch_webhook_event

logger = logging.getLogger("colab-hub.guardrails")


class GuardrailEngine:
    def __init__(self) -> None:
        self._last_keep_alive: dict[str, datetime] = {}

    async def _arm_watchdog_background(self, endpoint: str) -> None:
        factory = get_session_factory()
        async with factory() as sdb:
            try:
                await runtime_executor.arm_vm_watchdog(sdb, endpoint)
            except Exception as exc:
                logger.warning("Background VM watchdog arm failed on %s: %s", endpoint, exc)

    async def on_session_created(self, meta: SessionMeta, db: AsyncSession) -> None:
        inject = bool(await get_setting(db, "inject_vm_watchdog", True))
        if inject and ((meta.max_runtime_min or 0) > 0 or ((meta.auto_stop_idle_min or 0) > 0 and not meta.keep_alive_enabled)):
            if settings.demo_mode:
                try:
                    await runtime_executor.arm_vm_watchdog(db, meta.endpoint)
                except Exception as exc:
                    logger.warning("Failed to arm VM watchdog on %s: %s", meta.endpoint, exc)
            else:
                # Run watchdog injection asynchronously so cold Jupyter kernel boot does not
                # push session-creation / job-run HTTP requests over reverse-proxy / Cloudflare timeouts.
                asyncio.create_task(
                    self._arm_watchdog_background(meta.endpoint),
                    name=f"watchdog-arm-{meta.endpoint[-8:]}",
                )

        acc = await db.get(GoogleAccount, meta.google_account_id)
        await dispatch_webhook_event(
            db,
            event_type="session.started",
            title=f"会话已启动：{meta.alias}",
            message=f"已在账号 {acc.email if acc else '-'} 分配 {meta.accelerator} ({meta.machine_shape})。",
            details={"endpoint": meta.endpoint, "group": meta.group_name, "tags": meta.tags},
            dedup_key=f"start:{meta.endpoint}",
        )

    async def evaluate_tick(self, db: AsyncSession, summary: dict[str, Any]) -> None:
        now = utcnow()

        # 1. Dispatch anomaly alerts detected during polling
        for anom in summary.get("anomalies") or []:
            kind = anom.get("kind", "anomaly")
            ep = anom.get("endpoint", "")
            await dispatch_webhook_event(
                db,
                event_type="session.anomaly",
                title=f"会话异常：{kind}",
                message=f"检测到异常状态 ({kind})，端点 {ep}，请及时检查避免持续计费。",
                details=anom,
                dedup_key=f"anomaly:{kind}:{ep}",
            )

        # 2. Check account balances (low-balance alerts & balance-floor auto-stop)
        accounts = list((await db.execute(select(GoogleAccount))).scalars().all())
        acc_by_id = {a.id: a for a in accounts}
        for acc in accounts:
            if acc.balance_cu is None:
                continue
            if acc.low_balance_threshold_cu is not None and acc.balance_cu <= acc.low_balance_threshold_cu:
                await dispatch_webhook_event(
                    db,
                    event_type="account.low_balance",
                    title=f"算力余额不足：{acc.email}",
                    message=f"当前剩余 {acc.balance_cu:.2f} CU，已低于告警阈值 {acc.low_balance_threshold_cu:.2f} CU。",
                    details={
                        "account_email": acc.email,
                        "balance_cu": acc.balance_cu,
                        "rate_cu_per_hour": acc.rate_cu_per_hour,
                    },
                    dedup_key=f"low_balance:{acc.id}",
                )

            if acc.balance_floor_cu is not None and acc.balance_floor_cu > 0 and acc.balance_cu <= acc.balance_floor_cu:
                active_res = await db.execute(
                    select(SessionMeta).where(
                        SessionMeta.google_account_id == acc.id,
                        SessionMeta.status.in_(("running", "idle")),
                    )
                )
                for meta in active_res.scalars().all():
                    await self._guard_stop(
                        db,
                        meta,
                        reason="balance_floor",
                        detail=f"账号 {acc.email} 余额 {acc.balance_cu:.2f} CU <= 下限 {acc.balance_floor_cu:.2f} CU",
                    )

        # 3. Evaluate per-session keep-alive, idle auto-stop, max-runtime, and spend cap
        sess_res = await db.execute(
            select(SessionMeta).where(SessionMeta.status.in_(("running", "idle")))
        )
        for meta in sess_res.scalars().all():
            # Keep-alive heartbeat
            if meta.keep_alive_enabled:
                interval_s = max(60, int((meta.keep_alive_interval_min or 5) * 60))
                last_ka = self._last_keep_alive.get(meta.endpoint)
                if last_ka is None or (now - last_ka).total_seconds() >= interval_s:
                    ok = await runtime_executor.send_keep_alive_heartbeat(db, meta)
                    if ok:
                        self._last_keep_alive[meta.endpoint] = now

            # Spend cap check
            if meta.spend_cap_cu is not None and meta.spend_cap_cu > 0 and (meta.spend_accrued_cu or 0.0) >= meta.spend_cap_cu:
                await self._guard_stop(
                    db,
                    meta,
                    reason="spend_cap",
                    detail=f"会话累计估算消耗 {meta.spend_accrued_cu:.2f} CU 已达上限 {meta.spend_cap_cu:.2f} CU",
                )
                continue

            # Max runtime check
            start = meta.started_at or meta.created_at
            if start is not None:
                if start.tzinfo is None:
                    start = start.replace(tzinfo=timezone.utc)
                uptime_min = (now - start).total_seconds() / 60.0
                if meta.max_runtime_min and meta.max_runtime_min > 0 and uptime_min >= meta.max_runtime_min:
                    await self._guard_stop(
                        db,
                        meta,
                        reason="max_runtime",
                        detail=f"运行时长 {uptime_min:.1f} 分钟已达上限 {meta.max_runtime_min} 分钟",
                    )
                    continue

            # Idle auto-stop check (skipped when keep-alive is enabled)
            if not meta.keep_alive_enabled and meta.auto_stop_idle_min and meta.auto_stop_idle_min > 0:
                idle_min = telemetry_poller.get_idle_seconds(meta.endpoint) / 60.0
                if idle_min >= meta.auto_stop_idle_min:
                    await self._guard_stop(
                        db,
                        meta,
                        reason="idle_timeout",
                        detail=f"会话持续闲置 {idle_min:.1f} 分钟（阈值 {meta.auto_stop_idle_min} 分钟）",
                    )
                    continue

            # High RAM / VRAM anomaly notice
            m = telemetry_poller.get_latest_metric(meta.endpoint)
            if m:
                ram_pct = (m["ram_used_gib"] / m["ram_total_gib"] * 100.0) if m.get("ram_total_gib") else 0.0
                vram_pct = (m["vram_used_gib"] / m["vram_total_gib"] * 100.0) if m.get("vram_total_gib") else 0.0
                if ram_pct >= 92.0 or vram_pct >= 96.0:
                    acc = acc_by_id.get(meta.google_account_id)
                    await dispatch_webhook_event(
                        db,
                        event_type="session.anomaly",
                        title=f"高资源占用告警：{meta.alias}",
                        message=f"RAM {ram_pct:.1f}% / VRAM {vram_pct:.1f}%，存在 OOM 风险。",
                        details={
                            "endpoint": meta.endpoint,
                            "account_email": acc.email if acc else None,
                            "ram_pct": round(ram_pct, 1),
                            "vram_pct": round(vram_pct, 1),
                        },
                        dedup_key=f"high_mem:{meta.endpoint}",
                    )

    async def _guard_stop(self, db: AsyncSession, meta: SessionMeta, *, reason: str, detail: str) -> None:
        logger.warning("Guardrail stopping %s (%s): %s", meta.endpoint, reason, detail)
        try:
            await colab_manager.stop_session(db, meta.endpoint)
        except Exception as exc:
            logger.error("Guardrail stop failed for %s: %s", meta.endpoint, exc)
            return
        await record_audit(
            db,
            action=f"guardrail.auto_stop.{reason}",
            actor_username="guardrail",
            actor_type="guardrail",
            target_type="session",
            target_id=meta.endpoint,
            details={"alias": meta.alias, "reason": reason, "detail": detail},
        )
        await dispatch_webhook_event(
            db,
            event_type="session.guard_stop",
            title=f"护栏自动停机：{meta.alias}",
            message=detail,
            details={"endpoint": meta.endpoint, "reason": reason},
            dedup_key=f"guard_stop:{meta.endpoint}:{reason}",
        )


guardrail_engine = GuardrailEngine()
colab_manager.register_post_create_hook(guardrail_engine.on_session_created)
telemetry_poller.register_guardrail_hook(guardrail_engine.evaluate_tick)
