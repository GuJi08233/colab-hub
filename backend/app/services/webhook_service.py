"""Multi-platform Webhook notification engine with HMAC signing, cooldown deduplication, and delivery logs."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import WebhookDelivery, WebhookEndpoint, utcnow
from app.security import decrypt_secret

logger = logging.getLogger("colab-hub.webhook")

SUPPORTED_EVENTS = [
    "job.completed",
    "job.failed",
    "account.low_balance",
    "session.anomaly",
    "session.guard_stop",
    "session.started",
    "session.stopped",
    "snipe.succeeded",
    "snipe.failed",
    "webhook.test",
]


def format_provider_payload(
    provider: str,
    *,
    event_type: str,
    title: str,
    message: str,
    details: dict[str, Any],
    secret: str | None = None,
) -> tuple[dict[str, Any], dict[str, str], dict[str, str]]:
    """Return (json_body, extra_headers, extra_query_params)."""
    now_ts = int(time.time())
    detail_lines = "\n".join(f"- **{k}**: `{v}`" for k, v in details.items()) if details else ""
    full_text = f"[{event_type}] {title}\n{message}" + (f"\n{detail_lines}" if detail_lines else "")

    if provider == "feishu":
        body: dict[str, Any] = {
            "msg_type": "interactive",
            "card": {
                "header": {"title": {"tag": "plain_text", "content": f"Colab Hub · {title}"}},
                "elements": [{"tag": "markdown", "content": f"**事件**: `{event_type}`\n{message}\n{detail_lines}"}],
            },
        }
        if secret:
            string_to_sign = f"{now_ts}\n{secret}"
            hmac_code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
            body["timestamp"] = str(now_ts)
            body["sign"] = base64.b64encode(hmac_code).decode("utf-8")
        return body, {}, {}

    if provider == "dingtalk":
        body = {
            "msgtype": "markdown",
            "markdown": {
                "title": f"Colab Hub · {title}",
                "text": f"### Colab Hub · {title}\n- **事件**: `{event_type}`\n\n{message}\n\n{detail_lines}",
            },
        }
        qparams: dict[str, str] = {}
        if secret:
            ts_ms = str(now_ts * 1000)
            to_sign = f"{ts_ms}\n{secret}".encode("utf-8")
            sign = base64.b64encode(hmac.new(secret.encode("utf-8"), to_sign, digestmod=hashlib.sha256).digest()).decode("utf-8")
            qparams = {"timestamp": ts_ms, "sign": sign}
        return body, {}, qparams

    if provider == "slack":
        return {"text": f"*Colab Hub · {title}*\n`{event_type}`\n{message}\n{detail_lines}"}, {}, {}

    if provider == "discord":
        color = 0xEF4444 if any(x in event_type for x in ("failed", "anomaly", "low_balance")) else 0x10B981
        return {
            "embeds": [
                {
                    "title": f"Colab Hub · {title}",
                    "description": f"`{event_type}`\n{message}\n{detail_lines}",
                    "color": color,
                }
            ]
        }, {}, {}

    if provider == "telegram":
        # secret may store chat_id when URL is https://api.telegram.org/bot<TOKEN>/sendMessage
        payload: dict[str, Any] = {"text": full_text, "parse_mode": "Markdown"}
        if secret:
            payload["chat_id"] = secret.strip()
        return payload, {}, {}

    # generic JSON webhook
    body = {
        "source": "colab-hub",
        "event": event_type,
        "title": title,
        "message": message,
        "details": details,
        "timestamp": utcnow().isoformat(),
    }
    headers: dict[str, str] = {"X-Colab-Hub-Event": event_type}
    if secret:
        raw = json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")
        sig = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        headers["X-Colab-Hub-Signature"] = f"sha256={sig}"
    return body, headers, {}


async def _deliver_one(
    db: AsyncSession,
    endpoint: WebhookEndpoint,
    *,
    event_type: str,
    title: str,
    message: str,
    details: dict[str, Any],
    dedup_key: str | None = None,
    bypass_cooldown: bool = False,
) -> WebhookDelivery | None:
    if not bypass_cooldown and dedup_key and endpoint.cooldown_sec > 0:
        cutoff = utcnow() - timedelta(seconds=endpoint.cooldown_sec)
        recent = (
            await db.execute(
                select(WebhookDelivery)
                .where(
                    WebhookDelivery.webhook_id == endpoint.id,
                    WebhookDelivery.dedup_key == dedup_key,
                    WebhookDelivery.created_at >= cutoff,
                )
                .order_by(desc(WebhookDelivery.created_at))
                .limit(1)
            )
        ).scalar_one_or_none()
        if recent is not None:
            return None

    secret: str | None = None
    if endpoint.encrypted_secret:
        try:
            secret = decrypt_secret(endpoint.encrypted_secret)
        except Exception:
            secret = None

    body, headers, qparams = format_provider_payload(
        endpoint.provider,
        event_type=event_type,
        title=title,
        message=message,
        details=details,
        secret=secret,
    )
    target_url = endpoint.url
    if qparams:
        sep = "&" if "?" in target_url else "?"
        target_url = f"{target_url}{sep}{urlencode(qparams)}"

    status_code: int | None = None
    success = False
    err_msg: str | None = None

    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=10.0) as hc:
                resp = await hc.post(target_url, json=body, headers=headers)
                status_code = resp.status_code
                if 200 <= resp.status_code < 300:
                    success = True
                    err_msg = None
                    break
                err_msg = f"HTTP {resp.status_code}: {resp.text[:200]}"
        except Exception as exc:
            err_msg = str(exc)[:300]
            if attempt == 0:
                continue

    delivery = WebhookDelivery(
        webhook_id=endpoint.id,
        event_type=event_type,
        dedup_key=dedup_key,
        status_code=status_code,
        success=success,
        error_message=err_msg,
        payload_preview=json.dumps({"title": title, "message": message}, ensure_ascii=False)[:400],
    )
    db.add(delivery)
    await db.commit()
    await db.refresh(delivery)
    return delivery


async def dispatch_webhook_event(
    db: AsyncSession,
    *,
    event_type: str,
    title: str,
    message: str,
    details: dict[str, Any] | None = None,
    dedup_key: str | None = None,
) -> list[WebhookDelivery]:
    rows = (
        await db.execute(select(WebhookEndpoint).where(WebhookEndpoint.is_active.is_(True)))
    ).scalars().all()
    deliveries: list[WebhookDelivery] = []
    for ep in rows:
        subscribed = ep.events or []
        if "*" not in subscribed and event_type not in subscribed:
            continue
        d = await _deliver_one(
            db,
            ep,
            event_type=event_type,
            title=title,
            message=message,
            details=details or {},
            dedup_key=dedup_key,
        )
        if d is not None:
            deliveries.append(d)
    return deliveries


async def send_test_webhook(db: AsyncSession, webhook_id: str) -> WebhookDelivery:
    ep = await db.get(WebhookEndpoint, webhook_id)
    if ep is None:
        raise ValueError("Webhook endpoint not found")
    delivery = await _deliver_one(
        db,
        ep,
        event_type="webhook.test",
        title="测试通知",
        message="这是一条来自 Colab Hub 的测试 Webhook 消息，配置正常。",
        details={"webhook_name": ep.name, "provider": ep.provider},
        bypass_cooldown=True,
    )
    assert delivery is not None
    return delivery
