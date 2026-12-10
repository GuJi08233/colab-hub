"""Application settings and secret key management."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
from pathlib import Path
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="COLAB_HUB_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Colab Hub"
    host: str = "127.0.0.1"
    port: int = 8000
    data_dir: str = "./data"
    database_url: str | None = None

    # Secret key for JWT signing & Fernet encryption (auto-persisted in data_dir/.secret_key if omitted)
    secret_key: str | None = None

    # Reverse proxy / cookie settings
    public_origin: str | None = None
    proxy_base_domain: str | None = None  # e.g. "colab.example.com" -> https://<slug>.colab.example.com/
    trusted_proxies: str = "127.0.0.1,::1"
    cookie_name: str = "colab_hub_session"
    cookie_domain: str | None = None  # auto-defaults to ".<proxy_base_domain>" when matching host
    cookie_secure: str = "auto"  # "auto" | "true" | "false"
    cookie_samesite: str = "lax"
    jwt_expire_minutes: int = 60 * 24 * 7  # 7 days

    # CORS origins for local Vite dev server (comma-separated)
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # Polling & Demo mode
    demo_mode: bool = False
    poll_interval_active_sec: float = 15.0
    poll_interval_idle_sec: float = 60.0
    frontend_dist_dir: str | None = None

    def resolved_data_dir(self) -> Path:
        p = Path(self.data_dir).expanduser().resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        db_path = self.resolved_data_dir() / "colab_hub.db"
        return f"sqlite+aiosqlite:///{db_path.as_posix()}"

    def resolved_secret_key(self) -> str:
        if self.secret_key and len(self.secret_key.strip()) >= 16:
            return self.secret_key.strip()
        key_file = self.resolved_data_dir() / ".secret_key"
        if key_file.exists():
            stored = key_file.read_text(encoding="utf-8").strip()
            if len(stored) >= 16:
                return stored
        generated = secrets.token_urlsafe(48)
        key_file.write_text(generated, encoding="utf-8")
        try:
            os.chmod(key_file, 0o600)
        except OSError:
            pass
        return generated

    def fernet_key(self) -> bytes:
        digest = hashlib.sha256(self.resolved_secret_key().encode("utf-8")).digest()
        return base64.urlsafe_b64encode(digest)

    def cors_origin_list(self) -> List[str]:
        items = [x.strip().rstrip("/") for x in self.cors_origins.split(",") if x.strip()]
        if self.public_origin:
            po = self.public_origin.strip().rstrip("/")
            if po and po not in items:
                items.append(po)
        return items

    def resolved_proxy_base_domain(self) -> str | None:
        raw = (self.proxy_base_domain or "").strip().lower().lstrip(".")
        if not raw:
            return None
        if "://" in raw:
            raw = raw.split("://", 1)[1]
        raw = raw.split("/", 1)[0].split(":", 1)[0].strip().lstrip(".")
        return raw or None

    def resolved_cookie_domain(self, request_host: str | None = None) -> str | None:
        explicit = (self.cookie_domain or "").strip().lower()
        if explicit:
            return explicit
        base = self.resolved_proxy_base_domain()
        if not base:
            return None
        if request_host:
            host_only = request_host.split(",", 1)[0].strip().split(":", 1)[0].strip().lower()
            if host_only == base or host_only.endswith("." + base):
                return f".{base}"
            return None
        return f".{base}"

    def resolved_frontend_dist(self) -> Path | None:
        if self.frontend_dist_dir:
            p = Path(self.frontend_dist_dir).expanduser().resolve()
            return p if p.is_dir() else None
        default_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
        return default_dist if default_dist.is_dir() else None


settings = Settings()
