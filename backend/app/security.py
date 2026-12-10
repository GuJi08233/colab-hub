"""Authentication, password hashing, Fernet encryption, RBAC, and audit helpers."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import timedelta, timezone
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import ApiKey, AuditLog, User, utcnow

_ph = PasswordHasher()
_REDACT_KEYS = frozenset(
    {
        "password",
        "new_password",
        "old_password",
        "token",
        "access_token",
        "refresh_token",
        "secret",
        "api_key",
        "code",
        "pat",
        "github_pat",
        "encrypted_credentials",
        "encrypted_secret",
    }
)


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except VerifyMismatchError:
        return False
    except Exception:
        return False


def _fernet() -> Fernet:
    return Fernet(settings.fernet_key())


def encrypt_secret(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Failed to decrypt stored secret (check COLAB_HUB_SECRET_KEY).") from exc


def generate_api_key() -> tuple[str, str, str]:
    """Return (raw_key, prefix, sha256_hash)."""
    raw = "ch_" + secrets.token_urlsafe(32)
    prefix = raw[:12]
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return raw, prefix, digest


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def create_access_token(user: User) -> str:
    now = utcnow()
    exp = now + timedelta(minutes=settings.jwt_expire_minutes)
    payload = {
        "sub": user.id,
        "username": user.username,
        "role": user.role,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "type": "session",
    }
    return jwt.encode(payload, settings.resolved_secret_key(), algorithm="HS256")


def decode_access_token(token: str) -> dict[str, Any]:
    try:
        return jwt.decode(token, settings.resolved_secret_key(), algorithms=["HS256"])
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired") from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session token") from exc


def is_https_request(request: Request) -> bool:
    if settings.cookie_secure.lower() == "true":
        return True
    if settings.cookie_secure.lower() == "false":
        return False
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if forwarded_proto == "https":
        return True
    return request.url.scheme == "https"


def set_session_cookie(response: Response, request: Request, token: str) -> None:
    req_host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    cookie_domain = settings.resolved_cookie_domain(req_host)
    response.set_cookie(
        key=settings.cookie_name,
        value=token,
        httponly=True,
        secure=is_https_request(request),
        samesite=settings.cookie_samesite.lower(),  # type: ignore[arg-type]
        max_age=settings.jwt_expire_minutes * 60,
        path="/",
        domain=cookie_domain,
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    req_host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    cookie_domain = settings.resolved_cookie_domain(req_host)
    response.delete_cookie(
        key=settings.cookie_name,
        httponly=True,
        secure=is_https_request(request),
        samesite=settings.cookie_samesite.lower(),  # type: ignore[arg-type]
        path="/",
        domain=cookie_domain,
    )


def get_client_ip(request: Request | None) -> str | None:
    if request is None:
        return None
    xff = request.headers.get("x-forwarded-for")
    if xff:
        first = xff.split(",")[0].strip()
        if first:
            return first
    xri = request.headers.get("x-real-ip")
    if xri:
        return xri.strip()
    return request.client.host if request.client else None


def redact_dict(data: dict[str, Any] | None) -> dict[str, Any]:
    if not data:
        return {}
    out: dict[str, Any] = {}
    for k, v in data.items():
        if k.lower() in _REDACT_KEYS:
            out[k] = "***REDACTED***"
        elif isinstance(v, dict):
            out[k] = redact_dict(v)
        else:
            out[k] = v
    return out


@dataclass
class AuthPrincipal:
    user: User
    actor_type: str  # "web" | "api_key" | "mcp"
    scopes: list[str]
    api_key_id: str | None = None


async def resolve_principal_from_token_or_cookie(
    db: AsyncSession,
    *,
    authorization: str | None = None,
    cookie_token: str | None = None,
    actor_override: str | None = None,
) -> AuthPrincipal | None:
    # 1. Bearer token (Personal API key or JWT)
    if authorization and authorization.lower().startswith("bearer "):
        raw_token = authorization.split(" ", 1)[1].strip()
        if raw_token.startswith("ch_"):
            digest = hash_api_key(raw_token)
            res = await db.execute(select(ApiKey).where(ApiKey.key_hash == digest, ApiKey.is_active.is_(True)))
            api_key = res.scalar_one_or_none()
            if api_key is None:
                return None
            if api_key.expires_at is not None:
                exp = api_key.expires_at
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                if exp < utcnow():
                    return None
            user = await db.get(User, api_key.user_id)
            if user is None or not user.is_active:
                return None
            api_key.last_used_at = utcnow()
            await db.commit()
            return AuthPrincipal(
                user=user,
                actor_type=actor_override or "api_key",
                scopes=list(api_key.scopes or ["read", "write", "mcp"]),
                api_key_id=api_key.id,
            )
        # Fallback: JWT in Bearer header
        payload = decode_access_token(raw_token)
        user = await db.get(User, payload.get("sub"))
        if user is None or not user.is_active:
            return None
        return AuthPrincipal(
            user=user,
            actor_type=actor_override or "web",
            scopes=["read", "write", "mcp"],
        )

    # 2. Session Cookie JWT
    if cookie_token:
        payload = decode_access_token(cookie_token)
        user = await db.get(User, payload.get("sub"))
        if user is None or not user.is_active:
            return None
        return AuthPrincipal(
            user=user,
            actor_type=actor_override or "web",
            scopes=["read", "write", "mcp"],
        )

    return None


async def resolve_proxy_principal(
    db: AsyncSession,
    *,
    authorization: str | None = None,
    cookie_token: str | None = None,
) -> tuple[AuthPrincipal | None, bool]:
    """Authenticate a port-forward proxy request without breaking upstream Authorization headers.

    Returns ``(principal, strip_authorization_header)``.
    - Colab Hub API keys (``Bearer ch_...``) authenticate directly and are stripped before forwarding.
    - Otherwise a valid panel session cookie authenticates the user while preserving any upstream
      ``Authorization`` header (e.g. AstrBot / Open WebUI's own Bearer JWT).
    - Finally, a non-``ch_`` Bearer token is tried as a panel JWT without failing when it belongs
      to an upstream service.
    """
    if authorization and authorization.lower().startswith("bearer "):
        raw_token = authorization.split(" ", 1)[1].strip()
        if raw_token.startswith("ch_"):
            principal = await resolve_principal_from_token_or_cookie(
                db,
                authorization=authorization,
                cookie_token=None,
            )
            return principal, True

    if cookie_token:
        try:
            principal = await resolve_principal_from_token_or_cookie(
                db,
                authorization=None,
                cookie_token=cookie_token,
            )
            if principal is not None:
                return principal, False
        except HTTPException:
            pass

    if authorization and authorization.lower().startswith("bearer "):
        try:
            principal = await resolve_principal_from_token_or_cookie(
                db,
                authorization=authorization,
                cookie_token=None,
            )
            if principal is not None:
                return principal, True
        except HTTPException:
            pass

    return None, False


async def get_current_principal(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> AuthPrincipal:
    principal = await resolve_principal_from_token_or_cookie(
        db,
        authorization=request.headers.get("authorization"),
        cookie_token=request.cookies.get(settings.cookie_name),
    )
    if principal is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")

    # Light CSRF origin verification for cookie-authenticated state-changing requests
    if principal.actor_type == "web" and request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = (request.headers.get("origin") or "").rstrip("/")
        if origin:
            req_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").strip()
            allowed = set(settings.cors_origin_list())
            if req_host:
                allowed.add(f"http://{req_host}")
                allowed.add(f"https://{req_host}")
            if origin not in allowed:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-origin request rejected")

    return principal


async def require_admin(principal: AuthPrincipal = Depends(get_current_principal)) -> AuthPrincipal:
    if principal.user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin privileges required")
    return principal


async def require_write(principal: AuthPrincipal = Depends(get_current_principal)) -> AuthPrincipal:
    if "write" not in principal.scopes and principal.user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Write scope required")
    return principal


async def record_audit(
    db: AsyncSession,
    *,
    action: str,
    principal: AuthPrincipal | None = None,
    actor_username: str | None = None,
    actor_type: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    request: Request | None = None,
    status_str: str = "success",
    details: dict[str, Any] | None = None,
) -> AuditLog:
    entry = AuditLog(
        actor_user_id=principal.user.id if principal else None,
        actor_username=principal.user.username if principal else (actor_username or "system"),
        actor_type=actor_type or (principal.actor_type if principal else "system"),
        action=action,
        target_type=target_type,
        target_id=target_id,
        client_ip=get_client_ip(request),
        status=status_str,
        details=redact_dict(details),
    )
    db.add(entry)
    await db.commit()
    await db.refresh(entry)
    return entry
