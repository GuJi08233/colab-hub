"""Shared Pydantic schemas for Colab Hub API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class SetupRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9._-]+$")
    password: str = Field(..., min_length=8, max_length=128)
    display_name: str = Field(default="", max_length=128)


class LoginRequest(BaseModel):
    username: str
    password: str


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str = Field(..., min_length=8, max_length=128)


class UserOut(BaseModel):
    id: str
    username: str
    display_name: str
    role: str
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None = None

    model_config = {"from_attributes": True}


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9._-]+$")
    password: str = Field(..., min_length=8, max_length=128)
    display_name: str = Field(default="", max_length=128)
    role: Literal["admin", "user"] = "user"


class UpdateUserRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=128)
    role: Literal["admin", "user"] | None = None
    is_active: bool | None = None
    new_password: str | None = Field(default=None, min_length=8, max_length=128)


class CreateApiKeyRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    scopes: list[Literal["read", "write", "mcp"]] = Field(default_factory=lambda: ["read", "write", "mcp"])
    expires_days: int | None = Field(default=None, ge=1, le=3650)


class ApiKeyOut(BaseModel):
    id: str
    name: str
    key_prefix: str
    scopes: list[str]
    is_active: bool
    created_at: datetime
    last_used_at: datetime | None = None
    expires_at: datetime | None = None

    model_config = {"from_attributes": True}


class ApiKeyCreatedOut(ApiKeyOut):
    raw_key: str


class AuditLogOut(BaseModel):
    id: int
    timestamp: datetime
    actor_user_id: str | None
    actor_username: str
    actor_type: str
    action: str
    target_type: str | None
    target_id: str | None
    client_ip: str | None
    status: str
    details: dict[str, Any]

    model_config = {"from_attributes": True}


class GuardrailDefaults(BaseModel):
    poll_interval_active_sec: float = Field(default=15.0, ge=5.0, le=300.0)
    poll_interval_idle_sec: float = Field(default=60.0, ge=15.0, le=600.0)
    default_auto_stop_idle_min: int = Field(default=30, ge=0, le=1440)
    default_max_runtime_min: int = Field(default=180, ge=0, le=1440)
    default_keep_alive_interval_min: int = Field(default=5, ge=1, le=60)
    default_low_balance_threshold_cu: float = Field(default=20.0, ge=0.0)
    default_balance_floor_cu: float = Field(default=5.0, ge=0.0)
    max_concurrent_sessions_per_account: int = Field(default=3, ge=1, le=20)
    inject_vm_watchdog: bool = True
    github_pat: str | None = None
    github_pat_configured: bool = False
    public_origin: str | None = None
