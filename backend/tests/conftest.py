"""Shared pytest fixtures for Colab Hub backend tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.database import create_all_tables, dispose_engine, init_engine
from app.main import create_app


@pytest.fixture
async def client(tmp_path: Path):
    settings.data_dir = str(tmp_path)
    settings.database_url = f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}"
    settings.secret_key = "test-super-secret-key-for-colab-hub-123456"
    settings.demo_mode = True
    settings.cookie_secure = "auto"

    await dispose_engine()
    init_engine(settings.database_url)
    await create_all_tables()

    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac

    await dispose_engine()
