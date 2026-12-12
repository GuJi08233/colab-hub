"""Multi-account Google Colab manager wrapping colab_cli core classes directly."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from importlib import resources
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import requests
from colab_cli.auth import PUBLIC_SCOPES, REMOTE_REDIRECT_URI
from colab_cli.client import (
    Accelerator,
    Client,
    ColabRequestError,
    Prod,
    Shape,
    TooManyAssignmentsError,
    Variant,
    resolve_assign_shape,
)
from colab_cli.runtime import ColabRuntime
from colab_cli.utils import get_status_code
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import GoogleAccount, SessionMeta, utcnow
from app.security import decrypt_secret, encrypt_secret
from app.services.demo_backend import demo_store
from app.services.settings_service import get_setting

logger = logging.getLogger("colab-hub.colab")

TOKEN_REFRESH_MARGIN = timedelta(minutes=5)
OAUTH_FLOW_TTL_SEC = 900  # 15 minutes

GPU_ACCELERATORS = {"T4", "L4", "G4", "A100", "H100"}
TPU_ACCELERATORS = {"V5E1", "V6E1"}

PUBLISHED_RATES_CU_H: dict[tuple[str, str], float] = {
    ("NONE", "STANDARD"): 0.08,
    ("NONE", "HIGH_RAM"): 0.16,
    ("T4", "STANDARD"): 1.96,
    ("T4", "HIGH_RAM"): 2.45,
    ("L4", "STANDARD"): 4.82,
    ("G4", "STANDARD"): 5.20,
    ("A100", "STANDARD"): 8.95,
    ("A100", "HIGH_RAM"): 11.77,
    ("H100", "STANDARD"): 17.65,
    ("V5E1", "STANDARD"): 5.50,
    ("V6E1", "STANDARD"): 8.40,
}


_TOKEN_QUERY_RE = re.compile(r"(colab-runtime-proxy-token=)[^&\s\"']+", re.IGNORECASE)


def _redact_tokens(text: str) -> str:
    return _TOKEN_QUERY_RE.sub(r"\1[REDACTED]", text)


def _summarize_colab_error_body(raw_body: str | None) -> str:
    if not raw_body:
        return ""
    cleaned = raw_body.lstrip()
    if cleaned.startswith(")]}'"):
        cleaned = cleaned[4:].lstrip("\r\n ")
    if not cleaned:
        return ""
    try:
        parsed = json.loads(cleaned)
    except Exception:
        one_line = " ".join(cleaned.split())
        return _redact_tokens(one_line[:240])
    if isinstance(parsed, dict):
        outcome = parsed.get("outcome")
        if outcome is not None:
            suffix = " (DENYLISTED / 账号受限)" if outcome == 5 else ""
            extra = parsed.get("error") or parsed.get("message") or ""
            return f"outcome={outcome}{suffix}" + (f": {extra}" if extra else "")
        err = parsed.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("status") or json.dumps(err, ensure_ascii=False)
            return _redact_tokens(str(msg)[:240])
        if err:
            return _redact_tokens(str(err)[:240])
        if parsed.get("message"):
            return _redact_tokens(str(parsed["message"])[:240])
        return _redact_tokens(json.dumps(parsed, ensure_ascii=False)[:240])
    return _redact_tokens(str(parsed)[:240])


def _format_assign_validation_error(exc: ValidationError, accelerator: Accelerator) -> str:
    for err in exc.errors():
        inp = err.get("input")
        if isinstance(inp, dict) and "outcome" in inp:
            outcome = inp.get("outcome")
            if outcome == 5:
                return (
                    f"Google Colab 拒绝分配 {accelerator.value}（outcome=5 / DENYLISTED）："
                    "当前账号可能触发了风控限制，请先在 Colab 网页端检查或稍后再试。"
                )
            return (
                f"Google Colab 拒绝分配 {accelerator.value}（outcome={outcome}）："
                "可能已达到当前账号的 GPU 配额/冷却限制或暂无可用库存，请稍后再试、切换账号或改用 CPU。"
            )
    return f"Google Colab returned an unexpected assign response for {accelerator.value}: {exc}"


def build_colab_browser_url(endpoint: str) -> str:
    host = "https://colab.research.google.com"
    backend_path = f"/tun/m/{endpoint}"
    dbu_value = quote(backend_path, safe="")
    return f"{host}/notebooks/empty.ipynb?dbu={dbu_value}#datalabBackendUrl={host}{backend_path}"


def load_bundled_oauth_config() -> dict[str, Any]:
    config_resource = resources.files("colab_cli").joinpath("oauth_config.json")
    return json.loads(config_resource.read_text(encoding="utf-8"))


def resolve_hardware(
    accelerator_str: str | None,
    high_mem: bool = False,
) -> tuple[Variant, Accelerator, Shape]:
    raw = (accelerator_str or "NONE").strip().upper()
    if raw in ("CPU", "NONE", ""):
        acc = Accelerator.NONE
        variant = Variant.DEFAULT
    elif raw in GPU_ACCELERATORS:
        acc = Accelerator(raw)
        variant = Variant.GPU
    elif raw in TPU_ACCELERATORS:
        acc = Accelerator(raw)
        variant = Variant.TPU
    else:
        raise ValueError(f"Unsupported accelerator: {accelerator_str}")
    shape = resolve_assign_shape(acc, high_mem=high_mem)
    return variant, acc, shape


class ColabManager:
    """Thread-safe multi-account Colab controller with optional demo mode."""

    def __init__(self) -> None:
        self._pending_flows: dict[str, tuple[InstalledAppFlow | None, float]] = {}
        self._pre_stop_hooks: list[Callable[[str], Awaitable[None]]] = []
        self._post_create_hooks: list[Callable[[SessionMeta, AsyncSession], Awaitable[None]]] = []

    def register_pre_stop_hook(self, hook: Callable[[str], Awaitable[None]]) -> None:
        self._pre_stop_hooks.append(hook)

    def register_post_create_hook(self, hook: Callable[[SessionMeta, AsyncSession], Awaitable[None]]) -> None:
        self._post_create_hooks.append(hook)

    def _prune_flows(self) -> None:
        now = time.monotonic()
        expired = [k for k, (_, ts) in self._pending_flows.items() if now - ts > OAUTH_FLOW_TTL_SEC]
        for k in expired:
            self._pending_flows.pop(k, None)

    async def seed_demo_accounts(self, db: AsyncSession) -> None:
        if not settings.demo_mode:
            return
        res = await db.execute(select(GoogleAccount))
        if res.scalars().first() is not None:
            return
        for email, info in demo_store.accounts.items():
            acc = GoogleAccount(
                email=email,
                label="Demo 主账号" if "researcher" in email else "Demo 备用池",
                encrypted_credentials=encrypt_secret(json.dumps({"demo": True, "email": email})),
                status="active",
                balance_cu=info["balance_cu"],
                rate_cu_per_hour=0.0,
                low_balance_threshold_cu=20.0,
                balance_floor_cu=5.0,
            )
            db.add(acc)
        await db.commit()

    def start_oauth_flow(self) -> dict[str, str]:
        self._prune_flows()
        if settings.demo_mode:
            flow_id = f"demo-flow-{uuid.uuid4().hex[:12]}"
            self._pending_flows[flow_id] = (None, time.monotonic())
            return {
                "flow_id": flow_id,
                "auth_url": f"https://accounts.google.com/o/oauth2/auth?demo_flow={flow_id}",
                "instructions": "Demo 模式：直接输入任意邮箱（如 user@example.com）或任意文本作为授权码即可添加模拟 Google 账号。",
            }

        client_config = load_bundled_oauth_config()
        flow = InstalledAppFlow.from_client_config(client_config, PUBLIC_SCOPES)
        flow.redirect_uri = REMOTE_REDIRECT_URI
        auth_url, state = flow.authorization_url(prompt="consent", token_usage="remote")
        flow_id = state or uuid.uuid4().hex
        self._pending_flows[flow_id] = (flow, time.monotonic())
        return {
            "flow_id": flow_id,
            "auth_url": auth_url,
            "instructions": (
                "请在浏览器中打开授权链接，选择要绑定的 Google 账号并批准权限，"
                "然后复制页面显示的授权码粘贴到下方。"
            ),
        }

    def _exchange_code_sync(self, flow: InstalledAppFlow, code: str) -> tuple[Credentials, str]:
        flow.oauth2session.scope = None
        token = flow.fetch_token(code=code.strip())
        flow.oauth2session.scope = token.get("scope")
        creds = flow.credentials
        if not creds.valid:
            creds.refresh(Request())
        email = self._lookup_email_sync(creds.token)
        return creds, email

    @staticmethod
    def _lookup_email_sync(access_token: str) -> str:
        url = f"https://oauth2.googleapis.com/tokeninfo?access_token={quote(access_token, safe='')}"
        with urllib.request.urlopen(url, timeout=15) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        email = (info.get("email") or "").strip().lower()
        if not email:
            raise RuntimeError("OAuth tokeninfo did not return an email address (ensure userinfo.email scope).")
        return email

    async def finish_oauth_flow(
        self,
        db: AsyncSession,
        *,
        flow_id: str,
        code: str,
        label: str = "",
        user_id: str | None = None,
    ) -> GoogleAccount:
        self._prune_flows()
        entry = self._pending_flows.pop(flow_id, None)
        if entry is None:
            raise ValueError("OAuth flow expired or invalid. Please start again.")
        flow, _ = entry

        if settings.demo_mode:
            cleaned = code.strip()
            email = cleaned if "@" in cleaned else f"demo-{uuid.uuid4().hex[:6]}@example.com"
            demo_store.accounts.setdefault(email, {"email": email, "balance_cu": 150.0, "base_rate": 0.0})
            cred_json = json.dumps({"demo": True, "email": email})
        else:
            assert flow is not None
            creds, email = await asyncio.to_thread(self._exchange_code_sync, flow, code)
            cred_json = creds.to_json()

        encrypted = encrypt_secret(cred_json)
        res = await db.execute(select(GoogleAccount).where(GoogleAccount.email == email))
        existing = res.scalar_one_or_none()
        if existing is not None:
            existing.encrypted_credentials = encrypted
            if label.strip():
                existing.label = label.strip()
            existing.status = "active"
            existing.last_error = None
            existing.updated_at = utcnow()
            await db.commit()
            await db.refresh(existing)
            return existing

        low_bal = float(await get_setting(db, "default_low_balance_threshold_cu", 20.0))
        floor_bal = float(await get_setting(db, "default_balance_floor_cu", 5.0))
        account = GoogleAccount(
            email=email,
            label=label.strip() or email.split("@")[0],
            encrypted_credentials=encrypted,
            status="active",
            low_balance_threshold_cu=low_bal,
            balance_floor_cu=floor_bal,
            added_by_user_id=user_id,
        )
        db.add(account)
        await db.commit()
        await db.refresh(account)
        return account

    def _build_client_sync(self, cred_json: str, use_public_api: bool = False) -> tuple[Credentials, AuthorizedSession, Client, str | None]:
        info = json.loads(cred_json)
        creds = Credentials.from_authorized_user_info(info)
        refreshed_json: str | None = None
        if not creds.valid:
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
                refreshed_json = creds.to_json()
            else:
                raise RuntimeError("Stored OAuth token is invalid or missing refresh_token; please re-authorize.")
        auth_session = AuthorizedSession(creds)
        client = Client(Prod(), auth_session, use_public_api=use_public_api)
        return creds, auth_session, client, refreshed_json

    async def get_account_client(
        self, db: AsyncSession, account: GoogleAccount
    ) -> tuple[Credentials, AuthorizedSession, Client]:
        cred_json = decrypt_secret(account.encrypted_credentials)
        try:
            creds, auth_session, client, refreshed_json = await asyncio.to_thread(
                self._build_client_sync, cred_json, account.use_public_api
            )
        except Exception as exc:
            account.status = "expired"
            account.last_error = str(exc)
            await db.commit()
            raise
        if refreshed_json:
            account.encrypted_credentials = encrypt_secret(refreshed_json)
            account.status = "active"
            account.last_error = None
            await db.commit()
        return creds, auth_session, client

    async def fetch_usage(self, db: AsyncSession, account: GoogleAccount) -> dict[str, Any]:
        if settings.demo_mode:
            return demo_store.get_usage(account.email)
        _, _, client = await self.get_account_client(db, account)
        info = await asyncio.to_thread(client.get_consumption_user_info)
        return {
            "paid_compute_units_balance": float(info.paid_compute_units_balance),
            "consumption_rate_hourly": float(info.consumption_rate_hourly),
            "assignments_count": int(info.assignments_count),
        }

    async def fetch_assignments(self, db: AsyncSession, account: GoogleAccount) -> list[dict[str, Any]]:
        if settings.demo_mode:
            return demo_store.list_assignments(account.email)
        _, _, client = await self.get_account_client(db, account)
        items = await asyncio.to_thread(client.list_assignments)
        out: list[dict[str, Any]] = []
        for a in items:
            shape_str = "HIGH_RAM" if a.machine_shape == Shape.HIGH_RAM else "STANDARD"
            var_name = a.variant.name if hasattr(a.variant, "name") else str(a.variant)
            out.append(
                {
                    "endpoint": a.endpoint,
                    "accelerator": a.accelerator.value,
                    "variant": var_name,
                    "machine_shape": shape_str,
                    "gpu_name": None,
                    "vram_mib": None,
                    "url": a.runtime_proxy_info.url,
                    "token": a.runtime_proxy_info.token,
                    "token_expires_at": a.runtime_proxy_info.expires_at(),
                    "started_at": None,
                }
            )
        return out

    async def ensure_fresh_proxy(
        self,
        db: AsyncSession,
        meta: SessionMeta,
        *,
        force: bool = False,
    ) -> tuple[str, str]:
        """Return (runtime_url, proxy_token), refreshing via list_assignments when near expiry."""
        now = utcnow()
        exp = meta.token_expires_at
        if exp is not None and exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        needs_refresh = (
            force
            or not meta.runtime_url
            or not meta.encrypted_proxy_token
            or exp is None
            or (exp - now) <= TOKEN_REFRESH_MARGIN
        )
        if not needs_refresh:
            return meta.runtime_url, decrypt_secret(meta.encrypted_proxy_token)  # type: ignore[arg-type]

        account = await db.get(GoogleAccount, meta.google_account_id)
        if account is None:
            raise RuntimeError("Associated Google account not found")
        assignments = await self.fetch_assignments(db, account)
        match = next((a for a in assignments if a["endpoint"] == meta.endpoint), None)
        if match is None:
            meta.status = "stopped"
            meta.stopped_at = now
            await db.commit()
            raise RuntimeError(f"Runtime {meta.endpoint} is no longer active on Colab")

        meta.runtime_url = match["url"]
        meta.encrypted_proxy_token = encrypt_secret(match["token"])
        meta.token_expires_at = match["token_expires_at"]
        meta.last_seen_at = now
        await db.commit()
        return match["url"], match["token"]

    def _probe_gpu_vram_sync(self, url: str, token: str) -> tuple[str | None, int | None]:
        rt = ColabRuntime(url, token)
        code = (
            "import json, subprocess\n"
            "try:\n"
            "    out = subprocess.check_output(['nvidia-smi','--query-gpu=name,memory.total',"
            "'--format=csv,noheader,nounits'], text=True, timeout=10).strip().splitlines()[0]\n"
            "    name, mem = [x.strip() for x in out.split(',', 1)]\n"
            "    print('__CH_GPU__' + json.dumps({'name': name, 'vram_mib': int(float(mem))}))\n"
            "except Exception:\n"
            "    print('__CH_GPU__' + json.dumps({'name': None, 'vram_mib': None}))\n"
        )
        try:
            outputs = rt.execute_code(code, timeout=30.0)
            for o in outputs:
                txt = o.get("text") or ""
                for line in txt.splitlines():
                    if line.startswith("__CH_GPU__"):
                        data = json.loads(line[len("__CH_GPU__") :])
                        return data.get("name"), data.get("vram_mib")
        finally:
            try:
                rt.stop(shutdown_kernel=False)
            except Exception:
                pass
        return None, None

    def _assign_once_sync(
        self,
        client: Client,
        variant: Variant,
        accelerator: Accelerator,
        shape: Shape,
    ) -> tuple[str, str, str, datetime]:
        old_retries = os.environ.get("COLAB_CLI_ASSIGN_RETRIES")
        old_timeout = os.environ.get("COLAB_CLI_REQUEST_TIMEOUT")
        os.environ["COLAB_CLI_ASSIGN_RETRIES"] = "0"
        os.environ["COLAB_CLI_REQUEST_TIMEOUT"] = "60"
        try:
            res = client.assign(uuid.uuid4(), variant=variant, accelerator=accelerator, shape=shape)
            proxy = res.runtime_proxy_info
            return res.endpoint, proxy.url, proxy.token, proxy.expires_at()
        except TooManyAssignmentsError as exc:
            raise RuntimeError("Too many concurrent Colab sessions or quota exceeded (HTTP 412).") from exc
        except ValidationError as exc:
            raise RuntimeError(_format_assign_validation_error(exc, accelerator)) from exc
        except ColabRequestError as exc:
            code = get_status_code(exc)
            body_hint = _summarize_colab_error_body(getattr(exc, "response_body", None))
            suffix = f" ({body_hint})" if body_hint else ""
            if code == 400 and accelerator != Accelerator.NONE:
                raise RuntimeError(f"Account is not entitled to {accelerator.value} (HTTP 400){suffix}.") from exc
            if code == 503:
                raise RuntimeError(
                    f"Colab temporarily out of {accelerator.value} capacity or restricted (HTTP 503){suffix}."
                ) from exc
            if code == 429:
                raise RuntimeError(f"Google Colab rate limit / quota exceeded (HTTP 429){suffix}.") from exc
            if code == 402:
                raise RuntimeError(f"Google Colab compute units required for {accelerator.value} (HTTP 402){suffix}.") from exc
            base_msg = _redact_tokens(str(exc))
            raise RuntimeError(f"{base_msg}{suffix}") from exc
        finally:
            if old_retries is None:
                os.environ.pop("COLAB_CLI_ASSIGN_RETRIES", None)
            else:
                os.environ["COLAB_CLI_ASSIGN_RETRIES"] = old_retries
            if old_timeout is None:
                os.environ.pop("COLAB_CLI_REQUEST_TIMEOUT", None)
            else:
                os.environ["COLAB_CLI_REQUEST_TIMEOUT"] = old_timeout

    async def create_session(
        self,
        db: AsyncSession,
        *,
        google_account_id: str,
        alias: str = "",
        accelerator: str = "NONE",
        high_mem: bool = False,
        min_vram_gb: int = 0,
        max_attempts: int = 3,
        group_name: str = "default",
        tags: list[str] | None = None,
        notes: str = "",
        keep_alive_enabled: bool = False,
        keep_alive_interval_min: int | None = None,
        auto_stop_idle_min: int | None = None,
        max_runtime_min: int | None = None,
        spend_cap_cu: float | None = None,
        owner_user_id: str | None = None,
    ) -> SessionMeta:
        account = await db.get(GoogleAccount, google_account_id)
        if account is None:
            raise ValueError("Google account not found")

        variant, acc_enum, shape = resolve_hardware(accelerator, high_mem=high_mem)
        if min_vram_gb > 0 and variant != Variant.GPU:
            raise ValueError("min_vram_gb is only valid for GPU accelerators")

        # Enforce per-account concurrency guardrail
        max_conc = int(await get_setting(db, "max_concurrent_sessions_per_account", 3))
        active_res = await db.execute(
            select(SessionMeta).where(
                SessionMeta.google_account_id == account.id,
                SessionMeta.status.in_(("running", "idle", "orphan")),
            )
        )
        if len(active_res.scalars().all()) >= max_conc:
            raise RuntimeError(f"Account already reached max concurrent sessions limit ({max_conc}).")

        max_attempts = max(1, min(int(max_attempts), 6))
        min_vram_mib = min_vram_gb * 1024
        shape_str = "HIGH_RAM" if shape == Shape.HIGH_RAM else "STANDARD"

        chosen_ep: str | None = None
        chosen_url: str = ""
        chosen_token: str = ""
        chosen_exp: datetime = utcnow() + timedelta(minutes=55)
        gpu_name: str | None = None
        vram_mib: int | None = None

        if settings.demo_mode:
            assigned = demo_store.assign(
                account.email,
                accelerator=acc_enum.value,
                variant=variant.value,
                machine_shape=shape_str,
            )
            chosen_ep = assigned["endpoint"]
            chosen_url = assigned["url"]
            chosen_token = assigned["token"]
            chosen_exp = assigned["token_expires_at"]
            gpu_name = assigned["gpu_name"]
            vram_mib = assigned["vram_mib"]
            if min_vram_mib > 0 and (vram_mib or 0) < min_vram_mib:
                demo_store.unassign(chosen_ep)
                raise RuntimeError(
                    f"Assigned GPU {gpu_name} ({(vram_mib or 0) // 1024}GB) is below min_vram_gb={min_vram_gb}GB."
                )
        else:
            _, _, client = await self.get_account_client(db, account)
            for attempt in range(1, max_attempts + 1):
                ep, url, tok, exp = await asyncio.to_thread(
                    self._assign_once_sync, client, variant, acc_enum, shape
                )
                if min_vram_mib > 0:
                    g_name, g_vram = await asyncio.to_thread(self._probe_gpu_vram_sync, url, tok)
                    if g_vram is not None and g_vram < min_vram_mib and attempt < max_attempts:
                        logger.info(
                            "Attempt %d/%d got %s (%d MiB < %d MiB); releasing and retrying...",
                            attempt,
                            max_attempts,
                            g_name,
                            g_vram,
                            min_vram_mib,
                        )
                        await asyncio.to_thread(client.unassign, ep)
                        await asyncio.sleep(3)
                        continue
                    gpu_name, vram_mib = g_name, g_vram
                chosen_ep, chosen_url, chosen_token, chosen_exp = ep, url, tok, exp
                break

        assert chosen_ep is not None
        now = utcnow()
        default_idle = int(await get_setting(db, "default_auto_stop_idle_min", 30))
        default_max_rt = int(await get_setting(db, "default_max_runtime_min", 180))
        default_ka = int(await get_setting(db, "default_keep_alive_interval_min", 5))

        clean_tags = sorted({t.strip() for t in (tags or []) if t.strip()})
        meta = SessionMeta(
            endpoint=chosen_ep,
            google_account_id=account.id,
            alias=alias.strip() or f"{acc_enum.value.lower()}-{chosen_ep[-6:]}",
            group_name=group_name.strip() or "default",
            tags=clean_tags,
            notes=notes.strip(),
            owner_user_id=owner_user_id,
            accelerator=acc_enum.value,
            variant=variant.value,
            machine_shape=shape_str,
            gpu_name=gpu_name,
            vram_mib=vram_mib,
            runtime_url=chosen_url,
            encrypted_proxy_token=encrypt_secret(chosen_token),
            token_expires_at=chosen_exp,
            keep_alive_enabled=keep_alive_enabled,
            keep_alive_interval_min=keep_alive_interval_min or default_ka,
            auto_stop_idle_min=0 if keep_alive_enabled else (default_idle if auto_stop_idle_min is None else auto_stop_idle_min),
            max_runtime_min=default_max_rt if max_runtime_min is None else max_runtime_min,
            spend_cap_cu=spend_cap_cu,
            estimated_rate_cu_h=PUBLISHED_RATES_CU_H.get((acc_enum.value, shape_str)),
            status="running",
            managed=True,
            created_at=now,
            started_at=now,
            last_seen_at=now,
            last_activity_at=now,
        )
        db.add(meta)
        await db.commit()
        await db.refresh(meta)

        for hook in self._post_create_hooks:
            try:
                await hook(meta, db)
            except Exception as exc:
                logger.warning("Post-create hook failed for %s: %s", chosen_ep, exc)

        return meta

    async def stop_session(self, db: AsyncSession, endpoint: str) -> SessionMeta:
        res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
        meta = res.scalar_one_or_none()
        if meta is None:
            raise ValueError(f"Session {endpoint} not found")

        for hook in self._pre_stop_hooks:
            try:
                await hook(endpoint)
            except Exception as exc:
                logger.warning("Pre-stop hook failed for %s: %s", endpoint, exc)

        if settings.demo_mode:
            demo_store.unassign(endpoint)
        else:
            account = await db.get(GoogleAccount, meta.google_account_id)
            if account is not None:
                _, _, client = await self.get_account_client(db, account)
                try:
                    await asyncio.to_thread(client.unassign, endpoint)
                except ColabRequestError as exc:
                    if get_status_code(exc) != 404:
                        raise

        now = utcnow()
        meta.status = "stopped" if settings.demo_mode else "stopping"
        meta.stopped_at = now
        meta.keep_alive_enabled = False
        meta.watchdog_armed = False
        await db.commit()
        await db.refresh(meta)
        return meta

    async def restart_kernel(self, db: AsyncSession, endpoint: str) -> dict[str, Any]:
        res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
        meta = res.scalar_one_or_none()
        if meta is None:
            raise ValueError(f"Session {endpoint} not found")

        if settings.demo_mode:
            rt = demo_store.runtimes.get(endpoint)
            if rt is None:
                raise RuntimeError("Runtime is not active")
            rt.kernel_busy = False
            meta.last_activity_at = utcnow()
            await db.commit()
            return {"ok": True, "restarted": 1}

        url, token = await self.ensure_fresh_proxy(db, meta)

        def _restart_sync() -> int:
            headers = {
                "X-Colab-Runtime-Proxy-Token": token,
                "X-Colab-Client-Agent": "colab-cli",
            }
            params = {"authuser": "0", "colab-runtime-proxy-token": token}
            k_resp = requests.get(f"{url.rstrip('/')}/api/kernels", headers=headers, params=params, timeout=15)
            k_resp.raise_for_status()
            kernels = k_resp.json() or []
            count = 0
            for k in kernels:
                kid = k.get("id")
                if kid:
                    r = requests.post(
                        f"{url.rstrip('/')}/api/kernels/{kid}/restart",
                        headers=headers,
                        params=params,
                        data=b"{}",
                        timeout=20,
                    )
                    if r.ok:
                        count += 1
            return count

        restarted = await asyncio.to_thread(_restart_sync)
        meta.last_activity_at = utcnow()
        await db.commit()
        return {"ok": True, "restarted": restarted}


colab_manager = ColabManager()
