"""Authentication, first-admin setup, profile, and personal API key routes."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import ApiKey, User, utcnow
from app.schemas import (
    ApiKeyCreatedOut,
    ApiKeyOut,
    ChangePasswordRequest,
    CreateApiKeyRequest,
    LoginRequest,
    SetupRequest,
    UserOut,
)
from app.security import (
    AuthPrincipal,
    clear_session_cookie,
    create_access_token,
    generate_api_key,
    get_current_principal,
    hash_password,
    record_audit,
    set_session_cookie,
    verify_password,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.get("/status")
async def auth_status(request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    count_res = await db.execute(select(func.count(User.id)))
    user_count = int(count_res.scalar() or 0)
    return {
        "initialized": user_count > 0,
        "demo_mode": settings.demo_mode,
        "app_name": settings.app_name,
        "proxy_base_domain": settings.resolved_proxy_base_domain(),
    }


@router.post("/setup", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def setup_initial_admin(
    payload: SetupRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> User:
    count_res = await db.execute(select(func.count(User.id)))
    if int(count_res.scalar() or 0) > 0:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="System is already initialized",
        )

    admin = User(
        username=payload.username.strip(),
        display_name=payload.display_name.strip() or payload.username.strip(),
        password_hash=hash_password(payload.password),
        role="admin",
        is_active=True,
        last_login_at=utcnow(),
    )
    db.add(admin)
    await db.commit()
    await db.refresh(admin)

    token = create_access_token(admin)
    set_session_cookie(response, request, token)
    await record_audit(
        db,
        action="auth.setup_admin",
        actor_username=admin.username,
        actor_type="web",
        target_type="user",
        target_id=admin.id,
        request=request,
        details={"username": admin.username, "role": "admin"},
    )
    return admin


@router.post("/login")
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict:
    res = await db.execute(select(User).where(User.username == payload.username.strip()))
    user = res.scalar_one_or_none()
    if user is None or not user.is_active or not verify_password(payload.password, user.password_hash):
        await record_audit(
            db,
            action="auth.login",
            actor_username=payload.username.strip(),
            actor_type="web",
            request=request,
            status_str="failure",
            details={"reason": "invalid_credentials"},
        )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")

    user.last_login_at = utcnow()
    await db.commit()
    await db.refresh(user)

    token = create_access_token(user)
    set_session_cookie(response, request, token)
    await record_audit(
        db,
        action="auth.login",
        actor_username=user.username,
        actor_type="web",
        target_type="user",
        target_id=user.id,
        request=request,
    )
    return {"user": UserOut.model_validate(user).model_dump()}


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    clear_session_cookie(response, request)
    await record_audit(db, action="auth.logout", principal=principal, request=request)
    return {"ok": True}


@router.get("/me", response_model=UserOut)
async def get_me(principal: AuthPrincipal = Depends(get_current_principal)) -> User:
    return principal.user


@router.post("/change-password")
async def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    user = await db.get(User, principal.user.id)
    assert user is not None
    if not verify_password(payload.old_password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect")
    user.password_hash = hash_password(payload.new_password)
    await db.commit()
    await record_audit(
        db,
        action="auth.change_password",
        principal=principal,
        target_type="user",
        target_id=user.id,
        request=request,
    )
    return {"ok": True}


@router.get("/api-keys", response_model=list[ApiKeyOut])
async def list_api_keys(
    principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[ApiKey]:
    res = await db.execute(
        select(ApiKey).where(ApiKey.user_id == principal.user.id).order_by(ApiKey.created_at.desc())
    )
    return list(res.scalars().all())


@router.post("/api-keys", response_model=ApiKeyCreatedOut, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    payload: CreateApiKeyRequest,
    request: Request,
    principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> ApiKeyCreatedOut:
    raw, prefix, digest = generate_api_key()
    expires_at = utcnow() + timedelta(days=payload.expires_days) if payload.expires_days else None
    key = ApiKey(
        user_id=principal.user.id,
        name=payload.name.strip(),
        key_prefix=prefix,
        key_hash=digest,
        scopes=list(payload.scopes),
        is_active=True,
        expires_at=expires_at,
    )
    db.add(key)
    await db.commit()
    await db.refresh(key)
    await record_audit(
        db,
        action="api_key.create",
        principal=principal,
        target_type="api_key",
        target_id=key.id,
        request=request,
        details={"name": key.name, "scopes": key.scopes},
    )
    return ApiKeyCreatedOut(
        **ApiKeyOut.model_validate(key).model_dump(),
        raw_key=raw,
    )


@router.delete("/api-keys/{key_id}")
async def revoke_api_key(
    key_id: str,
    request: Request,
    principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    key = await db.get(ApiKey, key_id)
    if key is None or (key.user_id != principal.user.id and principal.user.role != "admin"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    await db.delete(key)
    await db.commit()
    await record_audit(
        db,
        action="api_key.revoke",
        principal=principal,
        target_type="api_key",
        target_id=key_id,
        request=request,
        details={"name": key.name},
    )
    return {"ok": True}
