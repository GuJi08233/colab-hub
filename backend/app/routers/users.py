"""Admin user management routes (RBAC)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import User
from app.schemas import CreateUserRequest, UpdateUserRequest, UserOut
from app.security import AuthPrincipal, hash_password, record_audit, require_admin

router = APIRouter(prefix="/api/v1/users", tags=["users"])


@router.get("", response_model=list[UserOut])
async def list_users(
    _admin: AuthPrincipal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[User]:
    res = await db.execute(select(User).order_by(User.created_at.asc()))
    return list(res.scalars().all())


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: CreateUserRequest,
    request: Request,
    admin: AuthPrincipal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> User:
    existing = await db.execute(select(User).where(User.username == payload.username.strip()))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already exists")

    user = User(
        username=payload.username.strip(),
        display_name=payload.display_name.strip() or payload.username.strip(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        is_active=True,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    await record_audit(
        db,
        action="user.create",
        principal=admin,
        target_type="user",
        target_id=user.id,
        request=request,
        details={"username": user.username, "role": user.role},
    )
    return user


@router.patch("/{user_id}", response_model=UserOut)
async def update_user(
    user_id: str,
    payload: UpdateUserRequest,
    request: Request,
    admin: AuthPrincipal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> User:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    # Prevent demoting/disabling the last active admin
    if user.role == "admin" and (payload.role == "user" or payload.is_active is False):
        res = await db.execute(select(func.count(User.id)).where(User.role == "admin", User.is_active.is_(True)))
        if int(res.scalar() or 0) <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot demote or disable the last active admin",
            )

    changed: dict[str, object] = {}
    if payload.display_name is not None:
        user.display_name = payload.display_name.strip()
        changed["display_name"] = user.display_name
    if payload.role is not None:
        user.role = payload.role
        changed["role"] = user.role
    if payload.is_active is not None:
        user.is_active = payload.is_active
        changed["is_active"] = user.is_active
    if payload.new_password:
        user.password_hash = hash_password(payload.new_password)
        changed["password_reset"] = True

    await db.commit()
    await db.refresh(user)
    await record_audit(
        db,
        action="user.update",
        principal=admin,
        target_type="user",
        target_id=user.id,
        request=request,
        details=changed,
    )
    return user


@router.delete("/{user_id}")
async def delete_user(
    user_id: str,
    request: Request,
    admin: AuthPrincipal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    if user_id == admin.user.id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot delete your own account")
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if user.role == "admin":
        res = await db.execute(select(func.count(User.id)).where(User.role == "admin", User.is_active.is_(True)))
        if int(res.scalar() or 0) <= 1:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot delete the last admin")
    username = user.username
    await db.delete(user)
    await db.commit()
    await record_audit(
        db,
        action="user.delete",
        principal=admin,
        target_type="user",
        target_id=user_id,
        request=request,
        details={"username": username},
    )
    return {"ok": True}
