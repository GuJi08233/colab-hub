"""Background multi-account telemetry poller, cost attribution, orphan detection, and guardrails."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

import requests
from sqlalchemy import delete, desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_session_factory
from app.models import GoogleAccount, MetricSample, SessionMeta, UsageSample, utcnow
from app.security import encrypt_secret
from app.services.colab_manager import PUBLISHED_RATES_CU_H, colab_manager
from app.services.demo_backend import demo_store
from app.services.settings_service import get_setting
from app.services.ws_hub import event_hub

logger = logging.getLogger("colab-hub.telemetry")

GIB = 1024 ** 3
STOPPING_GRACE_SEC = 600  # 10 min before a still-running stopped VM is flagged orphan
RETENTION_USAGE_DAYS = 30
RETENTION_METRICS_HOURS = 24


def compute_spend_since(samples: list[tuple[datetime, float]], since: datetime) -> float | None:
    """Sum balance decreases since `since`, ignoring top-ups (balance increases)."""
    ordered = sorted(samples, key=lambda x: x[0])
    if len(ordered) < 2:
        return None
    before = [s for s in ordered if s[0] < since]
    in_win = [s for s in ordered if s[0] >= since]
    if before and (since - before[-1][0]).total_seconds() <= 3600:
        in_win = [before[-1], *in_win]
    if len(in_win) < 2:
        return 0.0
    total = 0.0
    for (_, b1), (_, b2) in zip(in_win, in_win[1:]):
        if b1 > b2:
            total += b1 - b2
    return round(total, 4)


def estimate_session_rates(
    account_rate: float | None,
    active_sessions: list[SessionMeta],
) -> dict[str, float]:
    """Attribute account hourly rate across active sessions cleanly."""
    if not active_sessions:
        return {}
    if len(active_sessions) == 1 and account_rate is not None and account_rate > 0:
        return {active_sessions[0].endpoint: round(account_rate, 3)}

    pub_weights = [
        PUBLISHED_RATES_CU_H.get((s.accelerator, s.machine_shape), 1.0)
        for s in active_sessions
    ]
    total_w = sum(pub_weights)
    if account_rate is not None and account_rate > 0 and total_w > 0:
        return {
            s.endpoint: round(account_rate * (w / total_w), 3)
            for s, w in zip(active_sessions, pub_weights)
        }
    return {
        s.endpoint: round(w, 3)
        for s, w in zip(active_sessions, pub_weights)
    }


def _fetch_runtime_metrics_sync(url: str, token: str) -> dict[str, Any]:
    headers = {
        "X-Colab-Runtime-Proxy-Token": token,
        "X-Colab-Client-Agent": "colab-cli",
    }
    params = {"authuser": "0", "colab-runtime-proxy-token": token}
    base = url.rstrip("/")

    t0 = time.perf_counter()
    res_r = requests.get(f"{base}/api/colab/resources", headers=headers, params=params, timeout=6.0)
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    res_r.raise_for_status()
    res_data = res_r.json() or {}

    mem = res_data.get("memory") or {}
    ram_total = round(float(mem.get("totalBytes") or 0) / GIB, 2)
    ram_free = round(float(mem.get("freeBytes") or 0) / GIB, 2)
    ram_used = max(0.0, round(ram_total - ram_free, 2))

    gpus = res_data.get("gpus") or []
    vram_used = 0.0
    vram_total = 0.0
    gpu_util: float | None = None
    if gpus:
        vram_used = round(sum(float(g.get("memoryUsedBytes") or 0) for g in gpus) / GIB, 2)
        vram_total = round(sum(float(g.get("memoryTotalBytes") or 0) for g in gpus) / GIB, 2)
        utils = [g.get("gpuUtilization") for g in gpus if g.get("gpuUtilization") is not None]
        if utils:
            gpu_util = round(sum(float(u) for u in utils) / len(utils), 1)

    disks = res_data.get("disks") or []
    disk_used = 0.0
    disk_total = 0.0
    if disks:
        d = disks[0]
        fs = d.get("filesystem") or d
        disk_used = round(float(fs.get("usedBytes") or 0) / GIB, 2)
        disk_total = round(float(fs.get("totalBytes") or 0) / GIB, 2)

    kernel_busy = False
    try:
        sess_r = requests.get(f"{base}/api/sessions", headers=headers, params=params, timeout=5.0)
        if sess_r.ok:
            for item in sess_r.json() or []:
                k = item.get("kernel") or {}
                if k.get("execution_state") == "busy":
                    kernel_busy = True
                    break
    except Exception:
        pass

    return {
        "ram_used_gib": ram_used,
        "ram_total_gib": ram_total,
        "vram_used_gib": vram_used,
        "vram_total_gib": vram_total,
        "gpu_util_pct": gpu_util,
        "disk_used_gib": disk_used,
        "disk_total_gib": disk_total,
        "proxy_latency_ms": latency_ms,
        "kernel_busy": kernel_busy,
    }


class TelemetryPoller:
    """Periodic poller for multi-account usage, runtime hardware metrics, and guardrails."""

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._latest_metrics: dict[str, dict[str, Any]] = {}
        self._idle_since: dict[str, datetime] = {}
        self._last_poll_at: datetime | None = None
        self._guardrail_hooks: list[Callable[[AsyncSession, dict[str, Any]], Awaitable[None]]] = []
        self._prune_counter = 0

    def register_guardrail_hook(
        self, hook: Callable[[AsyncSession, dict[str, Any]], Awaitable[None]]
    ) -> None:
        self._guardrail_hooks.append(hook)

    def get_latest_metric(self, endpoint: str) -> dict[str, Any] | None:
        return self._latest_metrics.get(endpoint)

    def get_idle_seconds(self, endpoint: str) -> int:
        since = self._idle_since.get(endpoint)
        if since is None:
            return 0
        return max(0, int((utcnow() - since).total_seconds()))

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="colab-hub-telemetry")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            interval = settings.poll_interval_active_sec
            try:
                summary = await self.poll_once()
                factory = get_session_factory()
                async with factory() as db:
                    active_count = summary.get("active_sessions", 0)
                    key = "poll_interval_active_sec" if active_count > 0 else "poll_interval_idle_sec"
                    interval = float(await get_setting(db, key, interval))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Telemetry poll loop error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=max(5.0, interval))
            except asyncio.TimeoutError:
                pass

    async def poll_once(self) -> dict[str, Any]:
        factory = get_session_factory()
        now = utcnow()
        dt_hours = (
            min(0.25, max(0.0, (now - self._last_poll_at).total_seconds() / 3600.0))
            if self._last_poll_at
            else 0.0
        )
        self._last_poll_at = now

        async with factory() as db:
            if settings.demo_mode:
                await colab_manager.seed_demo_accounts(db)

            acc_res = await db.execute(select(GoogleAccount))
            accounts = list(acc_res.scalars().all())
            active_total = 0
            anomalies: list[dict[str, Any]] = []

            for account in accounts:
                try:
                    usage = await colab_manager.fetch_usage(db, account)
                    assignments = await colab_manager.fetch_assignments(db, account)
                except Exception as exc:
                    account.status = "error"
                    account.last_error = str(exc)
                    account.last_polled_at = now
                    await db.commit()
                    continue

                account.status = "active"
                account.last_error = None
                account.balance_cu = usage["paid_compute_units_balance"]
                account.rate_cu_per_hour = usage["consumption_rate_hourly"]
                account.assignments_count = len(assignments)
                account.last_polled_at = now

                db.add(
                    UsageSample(
                        google_account_id=account.id,
                        sampled_at=now,
                        balance_cu=account.balance_cu,
                        rate_cu_per_hour=account.rate_cu_per_hour,
                        assignments_count=account.assignments_count,
                    )
                )

                # Reconcile sessions for this account
                sess_res = await db.execute(
                    select(SessionMeta).where(SessionMeta.google_account_id == account.id)
                )
                existing_map = {s.endpoint: s for s in sess_res.scalars().all()}
                live_endpoints: set[str] = set()
                live_metas: list[SessionMeta] = []

                for item in assignments:
                    ep = item["endpoint"]
                    live_endpoints.add(ep)
                    meta = existing_map.get(ep)
                    if meta is None:
                        # Untracked / browser-opened runtime -> orphan
                        meta = SessionMeta(
                            endpoint=ep,
                            google_account_id=account.id,
                            alias=f"orphan-{ep[-6:]}",
                            group_name="unmanaged",
                            tags=["external"],
                            accelerator=item["accelerator"],
                            variant=item["variant"],
                            machine_shape=item["machine_shape"],
                            gpu_name=item.get("gpu_name"),
                            vram_mib=item.get("vram_mib"),
                            runtime_url=item["url"],
                            encrypted_proxy_token=encrypt_secret(item["token"]),
                            token_expires_at=item["token_expires_at"],
                            status="orphan",
                            managed=False,
                            created_at=item.get("started_at") or now,
                            started_at=item.get("started_at") or now,
                            last_seen_at=now,
                            last_activity_at=now,
                        )
                        db.add(meta)
                        anomalies.append(
                            {
                                "kind": "orphan_detected",
                                "account_email": account.email,
                                "endpoint": ep,
                                "accelerator": item["accelerator"],
                            }
                        )
                    else:
                        meta.runtime_url = item["url"]
                        meta.encrypted_proxy_token = encrypt_secret(item["token"])
                        meta.token_expires_at = item["token_expires_at"]
                        meta.last_seen_at = now
                        if item.get("gpu_name") and not meta.gpu_name:
                            meta.gpu_name = item["gpu_name"]
                        if item.get("vram_mib") and not meta.vram_mib:
                            meta.vram_mib = item["vram_mib"]
                        if meta.status == "stopping":
                            stopped_at = meta.stopped_at
                            if stopped_at and stopped_at.tzinfo is None:
                                stopped_at = stopped_at.replace(tzinfo=timezone.utc)
                            if stopped_at and (now - stopped_at).total_seconds() > STOPPING_GRACE_SEC:
                                meta.status = "orphan"
                                anomalies.append(
                                    {
                                        "kind": "stop_failed_orphan",
                                        "account_email": account.email,
                                        "endpoint": ep,
                                        "accelerator": meta.accelerator,
                                    }
                                )
                        elif meta.status == "stopped":
                            meta.status = "running" if meta.managed else "orphan"
                    live_metas.append(meta)

                # Mark disappeared sessions as stopped
                for ep, meta in existing_map.items():
                    if ep not in live_endpoints and meta.status not in ("stopped",):
                        was_unexpected = meta.status in ("running", "idle")
                        meta.status = "stopped"
                        meta.stopped_at = meta.stopped_at or now
                        meta.keep_alive_enabled = False
                        meta.watchdog_armed = False
                        self._idle_since.pop(ep, None)
                        self._latest_metrics.pop(ep, None)
                        if was_unexpected:
                            anomalies.append(
                                {
                                    "kind": "unexpected_reclaim",
                                    "account_email": account.email,
                                    "endpoint": ep,
                                    "alias": meta.alias,
                                }
                            )

                # Estimate rates & accrue spend
                rates = estimate_session_rates(account.rate_cu_per_hour, live_metas)
                for meta in live_metas:
                    est_rate = rates.get(meta.endpoint)
                    meta.estimated_rate_cu_h = est_rate
                    if est_rate and dt_hours > 0:
                        meta.spend_accrued_cu = round((meta.spend_accrued_cu or 0.0) + est_rate * dt_hours, 4)

                    # Poll live hardware metrics
                    try:
                        if settings.demo_mode:
                            m = demo_store.get_metrics(meta.endpoint)
                        else:
                            url, tok = await colab_manager.ensure_fresh_proxy(db, meta)
                            m = await asyncio.to_thread(_fetch_runtime_metrics_sync, url, tok)
                    except Exception as exc:
                        logger.debug("Metrics fetch failed for %s: %s", meta.endpoint, exc)
                        m = None

                    if m is not None:
                        self._latest_metrics[meta.endpoint] = {**m, "sampled_at": now.isoformat()}
                        db.add(
                            MetricSample(
                                endpoint=meta.endpoint,
                                sampled_at=now,
                                ram_used_gib=m["ram_used_gib"],
                                ram_total_gib=m["ram_total_gib"],
                                vram_used_gib=m["vram_used_gib"],
                                vram_total_gib=m["vram_total_gib"],
                                gpu_util_pct=m.get("gpu_util_pct"),
                                disk_used_gib=m["disk_used_gib"],
                                disk_total_gib=m["disk_total_gib"],
                                proxy_latency_ms=m.get("proxy_latency_ms"),
                                kernel_busy=bool(m.get("kernel_busy")),
                            )
                        )
                        is_busy = bool(m.get("kernel_busy")) or (
                            m.get("gpu_util_pct") is not None and float(m["gpu_util_pct"]) >= 5.0
                        )
                        if is_busy:
                            self._idle_since.pop(meta.endpoint, None)
                            meta.last_activity_at = now
                            if meta.status == "idle":
                                meta.status = "running"
                        else:
                            self._idle_since.setdefault(meta.endpoint, now)
                            if meta.status == "running" and self.get_idle_seconds(meta.endpoint) >= 120:
                                meta.status = "idle"

                active_total += len(live_metas)

            await db.commit()

            # Periodic pruning
            self._prune_counter += 1
            if self._prune_counter % 20 == 0:
                usage_cutoff = now - timedelta(days=RETENTION_USAGE_DAYS)
                metric_cutoff = now - timedelta(hours=RETENTION_METRICS_HOURS)
                await db.execute(delete(UsageSample).where(UsageSample.sampled_at < usage_cutoff))
                await db.execute(delete(MetricSample).where(MetricSample.sampled_at < metric_cutoff))
                await db.commit()

            summary = {
                "timestamp": now.isoformat(),
                "accounts_count": len(accounts),
                "active_sessions": active_total,
                "anomalies": anomalies,
            }

            for hook in self._guardrail_hooks:
                try:
                    await hook(db, summary)
                except Exception as exc:
                    logger.warning("Guardrail hook error: %s", exc)

        await event_hub.broadcast("telemetry.update", summary)
        return summary


async def build_analytics_overview(db: AsyncSession) -> dict[str, Any]:
    now = utcnow()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    d7_start = now - timedelta(days=7)
    d30_start = now - timedelta(days=30)

    accounts = list((await db.execute(select(GoogleAccount).order_by(GoogleAccount.created_at.asc()))).scalars().all())
    sessions = list((await db.execute(select(SessionMeta).order_by(desc(SessionMeta.created_at)))).scalars().all())

    samples_res = await db.execute(
        select(UsageSample).where(UsageSample.sampled_at >= d30_start - timedelta(hours=1))
    )
    by_acc: dict[str, list[tuple[datetime, float]]] = {}
    for row in samples_res.scalars().all():
        ts = row.sampled_at
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        by_acc.setdefault(row.google_account_id, []).append((ts, row.balance_cu))

    total_balance = 0.0
    total_rate = 0.0
    spend_today = 0.0
    spend_7d = 0.0
    spend_30d = 0.0
    account_cards: list[dict[str, Any]] = []

    for acc in accounts:
        bal = float(acc.balance_cu or 0.0)
        rate = float(acc.rate_cu_per_hour or 0.0)
        total_balance += bal
        total_rate += rate
        acc_samples = by_acc.get(acc.id, [])
        st = compute_spend_since(acc_samples, today_start) or 0.0
        s7 = compute_spend_since(acc_samples, d7_start) or 0.0
        s30 = compute_spend_since(acc_samples, d30_start) or 0.0
        spend_today += st
        spend_7d += s7
        spend_30d += s30
        runway_hours = round(bal / rate, 2) if rate > 0 else None
        low_alert = (
            acc.low_balance_threshold_cu is not None
            and acc.balance_cu is not None
            and acc.balance_cu <= acc.low_balance_threshold_cu
        )
        account_cards.append(
            {
                "id": acc.id,
                "email": acc.email,
                "label": acc.label,
                "status": acc.status,
                "balance_cu": acc.balance_cu,
                "rate_cu_per_hour": acc.rate_cu_per_hour,
                "assignments_count": acc.assignments_count,
                "runway_hours": runway_hours,
                "low_balance_alert": low_alert,
                "spend_today_cu": round(st, 3),
                "spend_7d_cu": round(s7, 3),
                "spend_30d_cu": round(s30, 3),
            }
        )

    active_sessions = [s for s in sessions if s.status in ("running", "idle", "orphan", "stopping")]
    orphan_sessions = [s for s in active_sessions if s.status == "orphan"]
    idle_sessions = [s for s in active_sessions if s.status == "idle"]

    return {
        "timestamp": now.isoformat(),
        "total_balance_cu": round(total_balance, 2),
        "total_rate_cu_per_hour": round(total_rate, 2),
        "total_runway_hours": round(total_balance / total_rate, 2) if total_rate > 0 else None,
        "spend_today_cu": round(spend_today, 3),
        "spend_7d_cu": round(spend_7d, 3),
        "spend_30d_cu": round(spend_30d, 3),
        "active_sessions_count": len(active_sessions),
        "orphan_sessions_count": len(orphan_sessions),
        "idle_sessions_count": len(idle_sessions),
        "accounts": account_cards,
    }


telemetry_poller = TelemetryPoller()
