"""SQLAlchemy ORM models for Colab Hub."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    return str(uuid.uuid4())


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="user")  # admin | user
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    api_keys: Mapped[list["ApiKey"]] = relationship(back_populates="user", cascade="all, delete-orphan")


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(24), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=lambda: ["read", "write", "mcp"])
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped["User"] = relationship(back_populates="api_keys")


class GoogleAccount(Base):
    __tablename__ = "google_accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    label: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    encrypted_credentials: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")  # active | expired | error
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    balance_cu: Mapped[float | None] = mapped_column(Float, nullable=True)
    rate_cu_per_hour: Mapped[float | None] = mapped_column(Float, nullable=True)
    assignments_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    low_balance_threshold_cu: Mapped[float | None] = mapped_column(Float, nullable=True)
    balance_floor_cu: Mapped[float | None] = mapped_column(Float, nullable=True)
    use_public_api: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    added_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SessionMeta(Base):
    __tablename__ = "session_metas"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    endpoint: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    google_account_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("google_accounts.id", ondelete="CASCADE"), index=True
    )
    alias: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    group_name: Mapped[str] = mapped_column(String(64), nullable=False, default="default", index=True)
    tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    owner_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    accelerator: Mapped[str] = mapped_column(String(32), nullable=False, default="NONE")
    variant: Mapped[str] = mapped_column(String(32), nullable=False, default="DEFAULT")
    machine_shape: Mapped[str] = mapped_column(String(32), nullable=False, default="STANDARD")
    gpu_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    vram_mib: Mapped[int | None] = mapped_column(Integer, nullable=True)

    runtime_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    encrypted_proxy_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    kernel_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    keep_alive_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    keep_alive_interval_min: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    auto_stop_idle_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_runtime_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    spend_cap_cu: Mapped[float | None] = mapped_column(Float, nullable=True)
    spend_accrued_cu: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    estimated_rate_cu_h: Mapped[float | None] = mapped_column(Float, nullable=True)

    watchdog_armed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    watchdog_deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pinned_logs: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    # running | idle | stopping | orphan | stopped
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="running", index=True)
    managed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UsageSample(Base):
    __tablename__ = "usage_samples"
    __table_args__ = (Index("ix_usage_account_time", "google_account_id", "sampled_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    google_account_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("google_accounts.id", ondelete="CASCADE"), nullable=False
    )
    sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    balance_cu: Mapped[float] = mapped_column(Float, nullable=False)
    rate_cu_per_hour: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    assignments_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class MetricSample(Base):
    __tablename__ = "metric_samples"
    __table_args__ = (Index("ix_metric_endpoint_time", "endpoint", "sampled_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    endpoint: Mapped[str] = mapped_column(String(128), nullable=False)
    sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    ram_used_gib: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    ram_total_gib: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    vram_used_gib: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    vram_total_gib: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    gpu_util_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    disk_used_gib: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    disk_total_gib: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    proxy_latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    kernel_busy: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class PortForward(Base):
    __tablename__ = "port_forwards"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    slug: Mapped[str | None] = mapped_column(String(64), unique=True, index=True, nullable=True)
    endpoint: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    label: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    remote_port: Mapped[int] = mapped_column(Integer, nullable=False)
    local_host: Mapped[str] = mapped_column(String(64), nullable=False, default="127.0.0.1")
    local_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    protocol: Mapped[str] = mapped_column(String(16), nullable=False, default="http")  # http | tcp
    access_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="panel")  # panel | public | header_token
    auth_header_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    auth_token_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    encrypted_auth_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class JobRun(Base):
    __tablename__ = "job_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    endpoint: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    google_account_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("google_accounts.id", ondelete="SET NULL"), nullable=True
    )
    source_type: Mapped[str] = mapped_column(String(24), nullable=False)  # github | drive_url | drive_mount | inline
    source_ref: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)  # notebook | python | shell
    setup_script_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    parameters: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued", index=True)
    remote_log_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    output_files: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    progress_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    latest_metrics: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WebhookEndpoint(Base):
    __tablename__ = "webhook_endpoints"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    provider: Mapped[str] = mapped_column(String(24), nullable=False, default="generic")
    url: Mapped[str] = mapped_column(Text, nullable=False)
    encrypted_secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    events: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    cooldown_sec: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    created_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    webhook_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("webhook_endpoints.id", ondelete="CASCADE"), index=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    dedup_key: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_preview: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    actor_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    actor_username: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    actor_type: Mapped[str] = mapped_column(String(24), nullable=False, default="web")
    action: Mapped[str] = mapped_column(String(96), nullable=False, index=True)
    target_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    client_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="success")
    details: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)


class CodeTemplate(Base):
    __tablename__ = "code_templates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    kind: Mapped[str] = mapped_column(String(24), nullable=False, default="python")  # notebook | python | shell
    filename: Mapped[str] = mapped_column(String(255), nullable=False, default="script.py")
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    setup_script_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    default_parameters: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    colab_links: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    source_origin: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")  # manual | mcp | imported | upload
    created_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SnipeTask(Base):
    __tablename__ = "snipe_tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    account_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    accelerators: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=lambda: ["T4"])
    skipped_account_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    skipped_reasons: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

    alias: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    high_mem: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    min_vram_gb: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    group_name: Mapped[str] = mapped_column(String(64), nullable=False, default="default")
    tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    keep_alive_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    keep_alive_interval_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    auto_stop_idle_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_runtime_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    spend_cap_cu: Mapped[float | None] = mapped_column(Float, nullable=True)

    interval_sec: Mapped[int] = mapped_column(Integer, nullable=False, default=45)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    max_wait_min: Mapped[int] = mapped_column(Integer, nullable=False, default=120)

    auto_job_config: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # queued | running | succeeded | failed | cancelled | expired
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued", index=True)
    attempts_made: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_tried_account_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    last_tried_accelerator: Mapped[str | None] = mapped_column(String(32), nullable=True)

    acquired_endpoint: Mapped[str | None] = mapped_column(String(128), nullable=True)
    acquired_account_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    acquired_accelerator: Mapped[str | None] = mapped_column(String(32), nullable=True)
    triggered_job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    created_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SystemSetting(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    is_secret: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
