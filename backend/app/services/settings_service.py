"""System settings storage service (with optional Fernet encryption for secret keys)."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import SystemSetting, utcnow
from app.security import decrypt_secret, encrypt_secret

SECRET_SETTING_KEYS = frozenset({"github_pat"})

DEFAULT_SETTINGS: dict[str, Any] = {
    "poll_interval_active_sec": settings.poll_interval_active_sec,
    "poll_interval_idle_sec": settings.poll_interval_idle_sec,
    "default_auto_stop_idle_min": 30,
    "default_max_runtime_min": 180,
    "default_keep_alive_interval_min": 5,
    "default_low_balance_threshold_cu": 20.0,
    "default_balance_floor_cu": 5.0,
    "max_concurrent_sessions_per_account": 3,
    "inject_vm_watchdog": True,
    "public_origin": settings.public_origin or "",
}


async def get_all_settings(db: AsyncSession, *, include_secrets: bool = False) -> dict[str, Any]:
    merged = dict(DEFAULT_SETTINGS)
    res = await db.execute(select(SystemSetting))
    rows = res.scalars().all()
    github_pat_set = False
    for row in rows:
        if row.is_secret:
            if row.key == "github_pat":
                github_pat_set = bool(row.value_json)
            if include_secrets and row.value_json:
                try:
                    merged[row.key] = json.loads(decrypt_secret(row.value_json))
                except Exception:
                    merged[row.key] = None
        else:
            try:
                merged[row.key] = json.loads(row.value_json)
            except Exception:
                merged[row.key] = row.value_json
    merged["github_pat_configured"] = github_pat_set
    if not include_secrets:
        merged["github_pat"] = None
    return merged


async def get_setting(db: AsyncSession, key: str, default: Any = None) -> Any:
    row = await db.get(SystemSetting, key)
    if row is None:
        return DEFAULT_SETTINGS.get(key, default)
    if row.is_secret:
        if not row.value_json:
            return default
        try:
            return json.loads(decrypt_secret(row.value_json))
        except Exception:
            return default
    try:
        return json.loads(row.value_json)
    except Exception:
        return row.value_json


async def update_settings(db: AsyncSession, updates: dict[str, Any]) -> dict[str, Any]:
    for key, value in updates.items():
        if key == "github_pat_configured":
            continue
        is_secret = key in SECRET_SETTING_KEYS
        if is_secret and value is None:
            # None means leave unchanged; empty string clears secret
            continue
        serialized = json.dumps(value)
        stored = encrypt_secret(serialized) if (is_secret and value != "") else ("" if is_secret else serialized)
        row = await db.get(SystemSetting, key)
        if row is None:
            row = SystemSetting(key=key, value_json=stored, is_secret=is_secret, updated_at=utcnow())
            db.add(row)
        else:
            row.value_json = stored
            row.is_secret = is_secret
            row.updated_at = utcnow()
    await db.commit()
    return await get_all_settings(db, include_secrets=False)
