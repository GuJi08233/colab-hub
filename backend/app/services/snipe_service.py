"""Safe background GPU/TPU auto-sniping queue with multi-account rotation, anti-ban pacing, and auto-job execution."""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_session_factory
from app.models import GoogleAccount, SnipeTask, utcnow
from app.services.colab_manager import build_colab_browser_url, colab_manager, resolve_hardware
from app.services.source_fetcher import launch_reuse_job
from app.services.telemetry import telemetry_poller
from app.services.webhook_service import dispatch_webhook_event
from app.services.ws_hub import event_hub

logger = logging.getLogger("colab-hub.snipe")

MAX_ACTIVE_SNIPE_TASKS = 20
MIN_PROD_INTERVAL_SEC = 15
ACTIVE_STATUSES = ("queued", "running")


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def classify_assign_error(err_text: str) -> tuple[str, str]:
    """Classify a Colab assign error into ('skip_account' | 'skip_pair' | 'backoff' | 'retry', reason)."""
    low = (err_text or "").lower()

    # Account-level circuit breakers (never hammer restricted/expired/full accounts)
    if "outcome=5" in low or "denylisted" in low or "账号受限" in low:
        return "skip_account", "账号触发风控受限 (outcome=5 / DENYLISTED)，已自动熔断跳过"
    if (
        "invalid or missing refresh_token" in low
        or "please re-authorize" in low
        or "http 401" in low
        or "http 403" in low
        or "invalid_grant" in low
    ):
        return "skip_account", "账号 OAuth 凭据已失效或被拒绝，已跳过"
    if "google account not found" in low:
        return "skip_account", "账号不存在，已跳过"
    if "max concurrent sessions limit" in low or "http 412" in low or "too many concurrent" in low:
        return "skip_account", "账号并发会话数已满 (HTTP 412)，已跳过"

    # (Account, Accelerator) combo-level circuit breakers
    if "not entitled to" in low or "http 400" in low or "unsupported accelerator" in low:
        return "skip_pair", "该账号无权使用此硬件规格 (HTTP 400)，已跳过此组合"
    if "compute units required" in low or "http 402" in low:
        return "skip_pair", "该账号算力余额不足以申请此硬件 (HTTP 402)，已跳过此组合"

    # Rate limit -> slow down next round
    if "http 429" in low or "rate limit" in low:
        return "backoff", "触发 Colab 频率限制 (HTTP 429)，已自动降速退避"

    # Retryable capacity / cooldown / transient network errors (including HTTP 503 outcome=2)
    return "retry", (err_text or "容量暂不可用")[:300]


def serialize_snipe_task(
    task: SnipeTask,
    account_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    acc_map = account_map or {}
    return {
        "id": task.id,
        "name": task.name,
        "account_ids": list(task.account_ids or []),
        "account_emails": [acc_map.get(aid, aid) for aid in (task.account_ids or [])],
        "accelerators": list(task.accelerators or []),
        "skipped_account_ids": list(task.skipped_account_ids or []),
        "skipped_reasons": dict(task.skipped_reasons or {}),
        "alias": task.alias,
        "high_mem": task.high_mem,
        "min_vram_gb": task.min_vram_gb,
        "group_name": task.group_name,
        "tags": list(task.tags or []),
        "notes": task.notes,
        "keep_alive_enabled": task.keep_alive_enabled,
        "keep_alive_interval_min": task.keep_alive_interval_min,
        "auto_stop_idle_min": task.auto_stop_idle_min,
        "max_runtime_min": task.max_runtime_min,
        "spend_cap_cu": task.spend_cap_cu,
        "interval_sec": task.interval_sec,
        "max_attempts": task.max_attempts,
        "max_wait_min": task.max_wait_min,
        "auto_job_config": task.auto_job_config,
        "status": task.status,
        "attempts_made": task.attempts_made,
        "next_attempt_at": _ensure_utc(task.next_attempt_at).isoformat() if task.next_attempt_at else None,
        "last_attempt_at": _ensure_utc(task.last_attempt_at).isoformat() if task.last_attempt_at else None,
        "last_error": task.last_error,
        "last_tried_account_id": task.last_tried_account_id,
        "last_tried_account_email": acc_map.get(task.last_tried_account_id) if task.last_tried_account_id else None,
        "last_tried_accelerator": task.last_tried_accelerator,
        "acquired_endpoint": task.acquired_endpoint,
        "acquired_account_id": task.acquired_account_id,
        "acquired_account_email": acc_map.get(task.acquired_account_id) if task.acquired_account_id else None,
        "acquired_accelerator": task.acquired_accelerator,
        "acquired_colab_url": build_colab_browser_url(task.acquired_endpoint) if task.acquired_endpoint else None,
        "triggered_job_id": task.triggered_job_id,
        "created_at": _ensure_utc(task.created_at).isoformat() if task.created_at else None,
        "started_at": _ensure_utc(task.started_at).isoformat() if task.started_at else None,
        "finished_at": _ensure_utc(task.finished_at).isoformat() if task.finished_at else None,
        "expires_at": _ensure_utc(task.expires_at).isoformat() if task.expires_at else None,
    }


class SnipeManager:
    """Manages persistent background auto-snipe tasks across server restarts."""

    def __init__(self) -> None:
        self._runners: dict[str, asyncio.Task] = {}
        self._started = False
        # Optional test hook to speed up sleep intervals in automated tests
        self.sleep_cap_sec: float | None = None

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        factory = get_session_factory()
        async with factory() as db:
            rows = (
                await db.execute(
                    select(SnipeTask).where(SnipeTask.status.in_(ACTIVE_STATUSES)).order_by(SnipeTask.created_at.asc())
                )
            ).scalars().all()
            now = utcnow()
            for task in rows:
                exp = _ensure_utc(task.expires_at)
                if exp is not None and now >= exp:
                    task.status = "expired"
                    task.finished_at = now
                    task.next_attempt_at = None
                    task.last_error = task.last_error or "等待超时，自动抢卡已结束"
                else:
                    self._spawn_runner(task.id)
            await db.commit()

    async def stop(self) -> None:
        self._started = False
        tasks = list(self._runners.values())
        self._runners.clear()
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _spawn_runner(self, task_id: str) -> None:
        existing = self._runners.get(task_id)
        if existing is not None and not existing.done():
            return
        runner = asyncio.create_task(self._run_loop(task_id), name=f"snipe-{task_id[:8]}")
        self._runners[task_id] = runner
        runner.add_done_callback(lambda _t, tid=task_id: self._runners.pop(tid, None))

    async def create_task(
        self,
        db: AsyncSession,
        *,
        account_ids: list[str],
        accelerators: list[str],
        name: str = "",
        alias: str = "",
        high_mem: bool = False,
        min_vram_gb: int = 0,
        group_name: str = "default",
        tags: list[str] | None = None,
        notes: str = "",
        keep_alive_enabled: bool = False,
        keep_alive_interval_min: int | None = None,
        auto_stop_idle_min: int | None = None,
        max_runtime_min: int | None = None,
        spend_cap_cu: float | None = None,
        interval_sec: int = 45,
        max_attempts: int = 60,
        max_wait_min: int = 120,
        auto_job_config: dict[str, Any] | None = None,
        owner_user_id: str | None = None,
    ) -> SnipeTask:
        # 1. Deduplicate and validate accounts
        clean_accounts: list[str] = []
        for aid in account_ids:
            s = (aid or "").strip()
            if s and s not in clean_accounts:
                clean_accounts.append(s)
        if not clean_accounts:
            raise ValueError("请至少选择一个候选 Google 账号")

        acc_rows = (
            await db.execute(select(GoogleAccount).where(GoogleAccount.id.in_(clean_accounts)))
        ).scalars().all()
        found_ids = {a.id for a in acc_rows}
        missing = [aid for aid in clean_accounts if aid not in found_ids]
        if missing:
            raise ValueError(f"候选 Google 账号不存在: {', '.join(missing)}")

        # 2. Deduplicate and validate hardware accelerators
        clean_accels: list[str] = []
        for acc in accelerators:
            norm = (acc or "").strip().upper()
            if norm == "CPU":
                norm = "NONE"
            if norm and norm not in clean_accels:
                resolve_hardware(norm, high_mem=high_mem)  # raises ValueError on invalid accelerator
                clean_accels.append(norm)
        if not clean_accels:
            raise ValueError("请至少选择一个候选硬件加速器")

        if min_vram_gb > 0 and any(a in ("NONE", "V5E1", "V6E1") for a in clean_accels):
            raise ValueError("设置 min_vram_gb 时，候选硬件只能包含 GPU 型号")

        # 3. Anti-ban pacing validation
        if not settings.demo_mode and interval_sec < MIN_PROD_INTERVAL_SEC:
            raise ValueError(f"为避免触发 Google 风控，真实模式下重试间隔不能低于 {MIN_PROD_INTERVAL_SEC} 秒")
        if interval_sec < 1 or interval_sec > 3600:
            raise ValueError("interval_sec 必须在 1 到 3600 秒之间")
        if max_attempts < 1 or max_attempts > 500:
            raise ValueError("max_attempts 必须在 1 到 500 之间")
        if max_wait_min < 1 or max_wait_min > 1440:
            raise ValueError("max_wait_min 必须在 1 到 1440 分钟之间")

        # 4. Enforce global active snipe queue cap
        active_rows = (
            await db.execute(select(SnipeTask).where(SnipeTask.status.in_(ACTIVE_STATUSES)))
        ).scalars().all()
        if len(active_rows) >= MAX_ACTIVE_SNIPE_TASKS:
            raise RuntimeError(f"当前运行中的抢卡任务已达上限 ({MAX_ACTIVE_SNIPE_TASKS})，请先取消部分任务。")

        now = utcnow()
        clean_tags = sorted({t.strip() for t in (tags or []) if t.strip()})
        task_name = name.strip() or alias.strip() or f"抢卡 {'/'.join(clean_accels)}"
        task = SnipeTask(
            name=task_name[:128],
            account_ids=clean_accounts,
            accelerators=clean_accels,
            skipped_account_ids=[],
            skipped_reasons={},
            alias=alias.strip(),
            high_mem=high_mem,
            min_vram_gb=min_vram_gb,
            group_name=group_name.strip() or "default",
            tags=clean_tags,
            notes=notes.strip(),
            keep_alive_enabled=keep_alive_enabled,
            keep_alive_interval_min=keep_alive_interval_min,
            auto_stop_idle_min=auto_stop_idle_min,
            max_runtime_min=max_runtime_min,
            spend_cap_cu=spend_cap_cu,
            interval_sec=interval_sec,
            max_attempts=max_attempts,
            max_wait_min=max_wait_min,
            auto_job_config=auto_job_config,
            status="queued",
            attempts_made=0,
            next_attempt_at=now,
            created_by_user_id=owner_user_id,
            created_at=now,
            expires_at=now + timedelta(minutes=max_wait_min),
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)

        self._spawn_runner(task.id)
        await event_hub.broadcast("snipe.update", {"task_id": task.id, "status": task.status})
        return task

    async def cancel_task(self, db: AsyncSession, task_id: str) -> SnipeTask:
        task = await db.get(SnipeTask, task_id)
        if task is None:
            raise FileNotFoundError(f"Snipe task '{task_id}' not found")
        if task.status in ACTIVE_STATUSES:
            task.status = "cancelled"
            task.finished_at = utcnow()
            task.next_attempt_at = None
            await db.commit()
            await db.refresh(task)
        runner = self._runners.pop(task_id, None)
        if runner is not None and not runner.done():
            runner.cancel()
        await event_hub.broadcast("snipe.update", {"task_id": task.id, "status": task.status})
        return task

    async def delete_task(self, db: AsyncSession, task_id: str) -> bool:
        task = await db.get(SnipeTask, task_id)
        if task is None:
            return False
        runner = self._runners.pop(task_id, None)
        if runner is not None and not runner.done():
            runner.cancel()
        await db.delete(task)
        await db.commit()
        await event_hub.broadcast("snipe.update", {"task_id": task_id, "status": "deleted"})
        return True

    async def _sleep_safe(self, seconds: float) -> None:
        delay = max(0.0, seconds)
        if self.sleep_cap_sec is not None:
            delay = min(delay, self.sleep_cap_sec)
        if delay > 0:
            await asyncio.sleep(delay)

    async def _run_loop(self, task_id: str) -> None:
        factory = get_session_factory()
        skipped_pairs: set[tuple[str, str]] = set()
        consecutive_rate_limits = 0

        try:
            # Mark running on entry & reconstruct any previously skipped pairs
            async with factory() as db:
                task = await db.get(SnipeTask, task_id)
                if task is None or task.status not in ACTIVE_STATUSES:
                    return
                if task.status == "queued":
                    task.status = "running"
                    task.started_at = task.started_at or utcnow()
                    await db.commit()
                for key in (task.skipped_reasons or {}).keys():
                    if ":" in key:
                        aid, acc = key.split(":", 1)
                        skipped_pairs.add((aid, acc))

            await event_hub.broadcast("snipe.update", {"task_id": task_id, "status": "running"})

            while True:
                async with factory() as db:
                    task = await db.get(SnipeTask, task_id)
                    if task is None or task.status not in ACTIVE_STATUSES:
                        return

                    now = utcnow()
                    exp = _ensure_utc(task.expires_at)
                    if exp is not None and now >= exp:
                        await self._finalize_failure(
                            db,
                            task,
                            status="expired",
                            reason=task.last_error or f"已达到最长等待时长（{task.max_wait_min} 分钟）",
                        )
                        return

                    if task.attempts_made >= task.max_attempts:
                        await self._finalize_failure(
                            db,
                            task,
                            status="expired",
                            reason=task.last_error or f"已达到最大尝试次数（{task.max_attempts} 次）",
                        )
                        return

                    skipped_accs = set(task.skipped_account_ids or [])
                    # Priority order: preferred accelerator first across all candidate accounts
                    candidates: list[tuple[str, str]] = [
                        (aid, accel)
                        for accel in (task.accelerators or [])
                        for aid in (task.account_ids or [])
                        if aid not in skipped_accs and (aid, accel) not in skipped_pairs
                    ]
                    if not candidates:
                        await self._finalize_failure(
                            db,
                            task,
                            status="failed",
                            reason="所有候选账号/硬件组合均已因风控、配额或权限限制跳过",
                        )
                        return

                    round_hit_rate_limit = False
                    round_attempted_any_retryable = False
                    interval_sec = task.interval_sec
                    max_attempts = task.max_attempts
                    expires_at = exp

                # Execute one round across active candidates
                for idx, (aid, accel) in enumerate(candidates):
                    async with factory() as db:
                        task = await db.get(SnipeTask, task_id)
                        if task is None or task.status not in ACTIVE_STATUSES:
                            return
                        if task.attempts_made >= max_attempts:
                            await self._finalize_failure(
                                db,
                                task,
                                status="expired",
                                reason=task.last_error or f"已达到最大尝试次数（{max_attempts} 次）",
                            )
                            return
                        if expires_at is not None and utcnow() >= expires_at:
                            await self._finalize_failure(
                                db,
                                task,
                                status="expired",
                                reason=task.last_error or f"已达到最长等待时长（{task.max_wait_min} 分钟）",
                            )
                            return

                        # Skip if account was circuit-broken earlier in this same round
                        if aid in (task.skipped_account_ids or []) or (aid, accel) in skipped_pairs:
                            continue

                        task.attempts_made += 1
                        task.last_attempt_at = utcnow()
                        task.last_tried_account_id = aid
                        task.last_tried_accelerator = accel
                        await db.commit()

                        try:
                            meta = await colab_manager.create_session(
                                db,
                                google_account_id=aid,
                                alias=task.alias or "",
                                accelerator=accel,
                                high_mem=task.high_mem,
                                min_vram_gb=task.min_vram_gb,
                                max_attempts=1,
                                group_name=task.group_name,
                                tags=list(task.tags or []),
                                notes=task.notes,
                                keep_alive_enabled=task.keep_alive_enabled,
                                keep_alive_interval_min=task.keep_alive_interval_min,
                                auto_stop_idle_min=task.auto_stop_idle_min,
                                max_runtime_min=task.max_runtime_min,
                                spend_cap_cu=task.spend_cap_cu,
                                owner_user_id=task.created_by_user_id,
                            )
                        except Exception as exc:
                            err_msg = str(exc)
                            action, human_reason = classify_assign_error(err_msg)
                            task.last_error = err_msg[:1000]
                            if action == "skip_account":
                                skipped_list = list(task.skipped_account_ids or [])
                                if aid not in skipped_list:
                                    skipped_list.append(aid)
                                task.skipped_account_ids = skipped_list
                                reasons = dict(task.skipped_reasons or {})
                                reasons[aid] = human_reason
                                task.skipped_reasons = reasons
                                logger.warning("Snipe %s circuit-broke account %s: %s", task_id, aid, human_reason)
                            elif action == "skip_pair":
                                skipped_pairs.add((aid, accel))
                                reasons = dict(task.skipped_reasons or {})
                                reasons[f"{aid}:{accel}"] = human_reason
                                task.skipped_reasons = reasons
                                logger.warning("Snipe %s skipped pair %s/%s: %s", task_id, aid, accel, human_reason)
                            elif action == "backoff":
                                round_hit_rate_limit = True
                                round_attempted_any_retryable = True
                                logger.info("Snipe %s rate-limited on %s/%s: %s", task_id, aid, accel, err_msg[:160])
                            else:
                                round_attempted_any_retryable = True
                                logger.info("Snipe %s attempt %d failed on %s/%s: %s", task_id, task.attempts_made, aid, accel, err_msg[:160])
                            await db.commit()
                            await event_hub.broadcast(
                                "snipe.update",
                                {"task_id": task_id, "status": "running", "attempts_made": task.attempts_made},
                            )
                        else:
                            # Guard min_vram_gb if real probe returned lower VRAM despite max_attempts=1
                            if (
                                task.min_vram_gb > 0
                                and meta.vram_mib is not None
                                and meta.vram_mib < task.min_vram_gb * 1024
                            ):
                                got_gb = meta.vram_mib // 1024
                                try:
                                    await colab_manager.stop_session(db, meta.endpoint)
                                except Exception:
                                    pass
                                task.last_error = (
                                    f"分配到的 GPU {meta.gpu_name or accel} ({got_gb}GB) 低于要求 {task.min_vram_gb}GB，已释放重排"
                                )
                                round_attempted_any_retryable = True
                                await db.commit()
                            else:
                                # Acquired target runtime!
                                await self._finalize_success(db, task, meta.endpoint, meta.google_account_id, meta.accelerator)
                                return

                    # Short stagger between distinct candidates inside one round
                    if idx < len(candidates) - 1 and round_attempted_any_retryable:
                        stagger = 0.0 if settings.demo_mode else random.uniform(1.5, 3.0)
                        await self._sleep_safe(stagger)

                # All candidates in this round failed; decide whether to wait or exit immediately
                async with factory() as db:
                    task = await db.get(SnipeTask, task_id)
                    if task is None or task.status not in ACTIVE_STATUSES:
                        return
                    remaining = [
                        (aid, accel)
                        for accel in (task.accelerators or [])
                        for aid in (task.account_ids or [])
                        if aid not in (task.skipped_account_ids or []) and (aid, accel) not in skipped_pairs
                    ]
                    if not remaining:
                        await self._finalize_failure(
                            db,
                            task,
                            status="failed",
                            reason=task.last_error or "所有候选账号/硬件组合均已跳过",
                        )
                        return
                    if task.attempts_made >= task.max_attempts:
                        await self._finalize_failure(
                            db,
                            task,
                            status="expired",
                            reason=task.last_error or f"已达到最大尝试次数（{task.max_attempts} 次）",
                        )
                        return

                    if round_hit_rate_limit:
                        consecutive_rate_limits += 1
                        base_delay = min(300.0, float(interval_sec) * (2**min(consecutive_rate_limits, 3)))
                    else:
                        consecutive_rate_limits = 0
                        base_delay = float(interval_sec)

                    jittered = base_delay * random.uniform(0.85, 1.25)
                    if self.sleep_cap_sec is not None:
                        jittered = min(jittered, self.sleep_cap_sec)

                    now = utcnow()
                    exp = _ensure_utc(task.expires_at)
                    if exp is not None:
                        rem_sec = (exp - now).total_seconds()
                        if rem_sec <= 0:
                            await self._finalize_failure(
                                db,
                                task,
                                status="expired",
                                reason=task.last_error or f"已达到最长等待时长（{task.max_wait_min} 分钟）",
                            )
                            return
                        jittered = min(jittered, rem_sec)

                    task.next_attempt_at = now + timedelta(seconds=jittered)
                    await db.commit()

                await self._sleep_safe(jittered)

        except asyncio.CancelledError:
            logger.debug("Snipe runner %s cancelled", task_id)
            raise
        except Exception as exc:
            logger.exception("Unexpected error in snipe runner %s: %s", task_id, exc)
            async with factory() as db:
                task = await db.get(SnipeTask, task_id)
                if task is not None and task.status in ACTIVE_STATUSES:
                    await self._finalize_failure(db, task, status="failed", reason=str(exc)[:500])

    async def _finalize_success(
        self,
        db: AsyncSession,
        task: SnipeTask,
        endpoint: str,
        account_id: str,
        accelerator: str,
    ) -> None:
        now = utcnow()
        task.status = "succeeded"
        task.acquired_endpoint = endpoint
        task.acquired_account_id = account_id
        task.acquired_accelerator = accelerator
        task.next_attempt_at = None
        task.finished_at = now

        job_id: str | None = None
        job_err: str | None = None
        if task.auto_job_config and isinstance(task.auto_job_config, dict):
            cfg = task.auto_job_config
            try:
                job = await launch_reuse_job(
                    db,
                    source_type=str(cfg["source_type"]),
                    source_ref=str(cfg["source_ref"]),
                    source_endpoint=cfg.get("source_endpoint"),
                    target_endpoint=endpoint,
                    setup_script_type=cfg.get("setup_script_type"),
                    setup_script_ref=cfg.get("setup_script_ref"),
                    parameters=cfg.get("parameters") or {},
                    user_id=task.created_by_user_id,
                )
                job_id = job.id
                task.triggered_job_id = job_id
            except Exception as exc:
                job_err = str(exc)[:300]
                task.last_error = f"会话已抢到，但自动启动模板任务失败: {job_err}"
                logger.warning("Snipe %s acquired %s but auto_job failed: %s", task.id, endpoint, job_err)

        await db.commit()
        await db.refresh(task)

        acc = await db.get(GoogleAccount, account_id)
        acc_email = acc.email if acc else account_id
        colab_url = build_colab_browser_url(endpoint)
        details: dict[str, Any] = {
            "task_id": task.id,
            "endpoint": endpoint,
            "account": acc_email,
            "accelerator": accelerator,
            "attempts": task.attempts_made,
            "colab_url": colab_url,
        }
        if job_id:
            details["triggered_job_id"] = job_id
        if job_err:
            details["auto_job_error"] = job_err

        msg = f"第 {task.attempts_made} 次尝试成功抢到 {accelerator}（账号：{acc_email}，端点：{endpoint}）。"
        if job_id:
            msg += f" 已自动派发模板任务 {job_id[:8]}。"
        elif job_err:
            msg += f" 但模板自动启动失败：{job_err}"

        await dispatch_webhook_event(
            db,
            event_type="snipe.succeeded",
            title=f"抢卡成功：{task.name}",
            message=msg,
            details=details,
            dedup_key=f"snipe:{task.id}:succeeded",
        )
        await dispatch_webhook_event(
            db,
            event_type="session.started",
            title=f"会话已启动（自动抢卡）：{task.alias or endpoint}",
            message=msg,
            details=details,
            dedup_key=f"session:{endpoint}:started",
        )
        await event_hub.broadcast(
            "snipe.update",
            {"task_id": task.id, "status": "succeeded", "endpoint": endpoint, "triggered_job_id": job_id},
        )
        try:
            await telemetry_poller.poll_once()
        except Exception:
            pass

    async def _finalize_failure(
        self,
        db: AsyncSession,
        task: SnipeTask,
        *,
        status: str,
        reason: str,
    ) -> None:
        task.status = status
        task.last_error = reason[:1000]
        task.next_attempt_at = None
        task.finished_at = utcnow()
        await db.commit()
        await db.refresh(task)

        await dispatch_webhook_event(
            db,
            event_type="snipe.failed",
            title=f"抢卡结束（{status}）：{task.name}",
            message=f"共尝试 {task.attempts_made} 次后结束：{reason[:300]}",
            details={
                "task_id": task.id,
                "status": status,
                "attempts": task.attempts_made,
                "accelerators": ",".join(task.accelerators or []),
            },
            dedup_key=f"snipe:{task.id}:{status}",
        )
        await event_hub.broadcast("snipe.update", {"task_id": task.id, "status": status, "error": reason[:200]})


snipe_manager = SnipeManager()
