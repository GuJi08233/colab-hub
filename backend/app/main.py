"""FastAPI application factory and entrypoint."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.database import create_all_tables, dispose_engine, init_engine
from app.mcp_server import build_mcp_http_app, mcp_server
from app.routers import accounts as accounts_router
from app.routers import analytics as analytics_router
from app.routers import audit as audit_router
from app.routers import auth as auth_router
from app.routers import files_logs_procs as vmops_router
from app.routers import forwards as forwards_router
from app.routers import sessions as sessions_router
from app.routers import settings as settings_router
from app.routers import snipe as snipe_router
from app.routers import sources_jobs as sources_router
from app.routers import templates as templates_router
from app.routers import terminal as terminal_router
from app.routers import users as users_router
from app.routers import webhooks as webhooks_router
from app.services import guardrails as _guardrails  # noqa: F401  registers hooks
from app.services.snipe_service import snipe_manager
from app.services.ssh_mux import ssh_mux
from app.services.telemetry import telemetry_poller


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_engine()
    await create_all_tables()
    telemetry_poller.start()
    await snipe_manager.start()
    async with mcp_server.session_manager.run():
        yield
    await snipe_manager.stop()
    await telemetry_poller.stop()
    await ssh_mux.close_all()
    await dispose_engine()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Colab Hub API",
        version="0.1.0",
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    origins = settings.cors_origin_list()
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    # Outermost ASGI middleware: routes <slug>.<COLAB_HUB_PROXY_BASE_DOMAIN> directly to active port forwards
    app.add_middleware(forwards_router.SubdomainProxyMiddleware)

    @app.get("/api/health", tags=["system"])
    async def health() -> dict:
        return {"status": "ok", "version": "0.1.0", "demo_mode": settings.demo_mode}

    app.include_router(auth_router.router)
    app.include_router(users_router.router)
    app.include_router(accounts_router.router)
    app.include_router(sessions_router.router)
    app.include_router(snipe_router.router)
    app.include_router(terminal_router.router)
    app.include_router(vmops_router.router)
    app.include_router(forwards_router.router)
    app.include_router(sources_router.router)
    app.include_router(templates_router.router)
    app.include_router(webhooks_router.router)
    app.include_router(analytics_router.router)
    app.include_router(audit_router.router)
    app.include_router(settings_router.router)

    # Mount Streamable HTTP MCP Server at /mcp (Bearer API Key authenticated)
    app.mount("/mcp", build_mcp_http_app())

    dist = settings.resolved_frontend_dist()
    if dist is not None:
        assets_dir = dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str):
            if full_path.startswith(("api/", "ws/", "p/")) or full_path in ("mcp", "p"):
                return {"detail": "Not found"}
            candidate = dist / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(dist / "index.html")

    return app


app = create_app()
