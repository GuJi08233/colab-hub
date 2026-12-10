"""Port forwarding management and authenticated domain-path HTTP / SSE / WebSocket reverse proxy."""

from __future__ import annotations

import asyncio
from typing import Literal
from urllib.parse import quote

import httpx
import websockets
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db, get_session_factory
from app.models import PortForward
from app.security import (
    AuthPrincipal,
    get_current_principal,
    is_https_request,
    record_audit,
    require_write,
    resolve_principal_from_token_or_cookie,
)
from app.services.ssh_mux import ActiveForwardHandle, ssh_mux

router = APIRouter(tags=["port-forwards"])

_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)


class CreateForwardRequest(BaseModel):
    endpoint: str
    remote_port: int = Field(..., ge=1, le=65535)
    label: str = Field(default="", max_length=128)
    slug: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    local_host: str = Field(default="127.0.0.1", max_length=64)
    local_port: int = Field(default=0, ge=0, le=65535)
    protocol: Literal["http", "tcp"] = "http"


def _serialize_forward(pf: PortForward) -> dict:
    active = ssh_mux.get_active_forward(pf.id) is not None
    route_key = pf.slug or pf.id
    return {
        "id": pf.id,
        "slug": pf.slug,
        "endpoint": pf.endpoint,
        "label": pf.label,
        "remote_port": pf.remote_port,
        "local_host": pf.local_host,
        "local_port": pf.local_port,
        "protocol": pf.protocol,
        "status": "active" if active else "stopped",
        "proxy_url": f"/p/{route_key}/" if pf.protocol == "http" and active else None,
        "legacy_proxy_url": f"/api/v1/forwards/{pf.id}/proxy/" if pf.protocol == "http" and active else None,
        "last_error": pf.last_error,
        "created_at": pf.created_at.isoformat() if pf.created_at else None,
    }


@router.get("/api/v1/forwards")
async def list_forwards(
    endpoint: str | None = None,
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    stmt = select(PortForward).order_by(desc(PortForward.created_at))
    if endpoint:
        stmt = stmt.where(PortForward.endpoint == endpoint)
    rows = (await db.execute(stmt)).scalars().all()
    return [_serialize_forward(r) for r in rows]


@router.post("/api/v1/forwards", status_code=status.HTTP_201_CREATED)
async def create_forward(
    payload: CreateForwardRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        pf = await ssh_mux.start_port_forward(
            db,
            endpoint=payload.endpoint,
            remote_port=payload.remote_port,
            label=payload.label,
            slug=payload.slug,
            local_host=payload.local_host,
            local_port=payload.local_port,
            protocol=payload.protocol,
            user_id=principal.user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    await record_audit(
        db,
        action="forward.create",
        principal=principal,
        target_type="port_forward",
        target_id=pf.id,
        request=request,
        details={
            "endpoint": pf.endpoint,
            "remote_port": pf.remote_port,
            "local_port": pf.local_port,
            "slug": pf.slug,
            "protocol": pf.protocol,
        },
    )
    return _serialize_forward(pf)


@router.delete("/api/v1/forwards/{forward_id}")
async def delete_forward(
    forward_id: str,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    ok = await ssh_mux.stop_port_forward(db, forward_id)
    if not ok:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Port forward not found")
    await record_audit(
        db,
        action="forward.delete",
        principal=principal,
        target_type="port_forward",
        target_id=forward_id,
        request=request,
    )
    return {"ok": True}


async def _authenticate_proxy_http(request: Request, db: AsyncSession) -> AuthPrincipal | Response:
    principal = await resolve_principal_from_token_or_cookie(
        db,
        authorization=request.headers.get("authorization"),
        cookie_token=request.cookies.get(settings.cookie_name),
    )
    if principal is not None:
        return principal

    # Browser navigation -> redirect to login page with return path
    accept = (request.headers.get("accept") or "").lower()
    if request.method == "GET" and "text/html" in accept and not request.headers.get("authorization"):
        next_target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(url=f"/login?next={quote(next_target, safe='/?=&')}", status_code=302)

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")


async def _proxy_http_to_handle(
    request: Request,
    handle: ActiveForwardHandle,
    prefix_path: str,
    subpath: str,
) -> Response:
    target_url = f"http://127.0.0.1:{handle.local_port}/{subpath}"
    if request.url.query:
        target_url += f"?{request.url.query}"

    fwd_headers = {
        k: v
        for k, v in request.headers.items()
        if k.lower() not in _HOP_BY_HOP and k.lower() != "cookie"
    }
    fwd_headers["X-Forwarded-Prefix"] = prefix_path.rstrip("/")
    fwd_headers["X-Script-Name"] = prefix_path.rstrip("/")
    fwd_headers["X-Forwarded-Proto"] = "https" if is_https_request(request) else "http"
    req_host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if req_host:
        fwd_headers["X-Forwarded-Host"] = req_host

    body = await request.body()
    client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=None), follow_redirects=False)
    try:
        upstream_req = client.build_request(
            request.method,
            target_url,
            headers=fwd_headers,
            content=body if body else None,
        )
        upstream = await client.send(upstream_req, stream=True)
    except Exception as exc:
        await client.aclose()
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Upstream unreachable: {exc}") from exc

    resp_headers: dict[str, str] = {}
    for k, v in upstream.headers.items():
        if k.lower() in _HOP_BY_HOP:
            continue
        if k.lower() == "location" and v.startswith("/") and not v.startswith(prefix_path):
            resp_headers[k] = prefix_path.rstrip("/") + v
        else:
            resp_headers[k] = v

    async def _stream_body():
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(
        _stream_body(),
        status_code=upstream.status_code,
        headers=resp_headers,
        media_type=upstream.headers.get("content-type"),
    )


async def _proxy_ws_to_handle(ws: WebSocket, key: str, subpath: str) -> None:
    factory = get_session_factory()
    async with factory() as db:
        principal = await resolve_principal_from_token_or_cookie(
            db,
            authorization=ws.headers.get("authorization"),
            cookie_token=ws.cookies.get(settings.cookie_name),
        )
    if principal is None:
        await ws.close(code=4401)
        return

    handle = ssh_mux.get_active_forward(key)
    if handle is None:
        await ws.close(code=4404)
        return

    query = ws.url.query
    upstream_url = f"ws://127.0.0.1:{handle.local_port}/{subpath}" + (f"?{query}" if query else "")
    subprotocols = [
        p.strip()
        for p in (ws.headers.get("sec-websocket-protocol") or "").split(",")
        if p.strip()
    ]

    try:
        async with websockets.connect(
            upstream_url,
            subprotocols=subprotocols or None,  # type: ignore[arg-type]
            max_size=None,
            ping_interval=20,
            ping_timeout=10,
        ) as upstream_ws:
            await ws.accept(subprotocol=upstream_ws.subprotocol)

            async def _client_to_up() -> None:
                while True:
                    msg = await ws.receive()
                    if msg.get("type") == "websocket.disconnect":
                        break
                    if msg.get("text") is not None:
                        await upstream_ws.send(msg["text"])
                    elif msg.get("bytes") is not None:
                        await upstream_ws.send(msg["bytes"])

            async def _up_to_client() -> None:
                async for msg in upstream_ws:
                    if isinstance(msg, bytes):
                        await ws.send_bytes(msg)
                    else:
                        await ws.send_text(msg)

            t1 = asyncio.create_task(_client_to_up())
            t2 = asyncio.create_task(_up_to_client())
            _, pending = await asyncio.wait([t1, t2], return_when=asyncio.FIRST_COMPLETED)
            for p in pending:
                p.cancel()
    except WebSocketDisconnect:
        pass
    except Exception:
        try:
            await ws.close(code=1011)
        except Exception:
            pass


# ---- Clean Domain-Path Authenticated Proxy: /p/{slug_or_id}/... ----

@router.get("/p/{key}", include_in_schema=False)
async def proxy_short_root_redirect(
    key: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Response:
    auth_res = await _authenticate_proxy_http(request, db)
    if isinstance(auth_res, Response):
        return auth_res
    handle = ssh_mux.get_active_forward(key)
    if handle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active port forward not found")
    q = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(url=f"/p/{key}/{q}", status_code=307)


@router.api_route(
    "/p/{key}/{subpath:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    include_in_schema=False,
)
async def proxy_short_http(
    key: str,
    subpath: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Response:
    auth_res = await _authenticate_proxy_http(request, db)
    if isinstance(auth_res, Response):
        return auth_res
    handle = ssh_mux.get_active_forward(key)
    if handle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active port forward not found")
    return await _proxy_http_to_handle(request, handle, f"/p/{key}/", subpath)


@router.websocket("/p/{key}/{subpath:path}")
async def proxy_short_ws(ws: WebSocket, key: str, subpath: str) -> None:
    await _proxy_ws_to_handle(ws, key, subpath)


# ---- Backward-compatible proxy path: /api/v1/forwards/{forward_id}/proxy/... ----

@router.api_route(
    "/api/v1/forwards/{forward_id}/proxy/{subpath:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    include_in_schema=False,
)
async def proxy_forwarded_http(
    forward_id: str,
    subpath: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Response:
    auth_res = await _authenticate_proxy_http(request, db)
    if isinstance(auth_res, Response):
        return auth_res
    handle = ssh_mux.get_active_forward(forward_id)
    if handle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active port forward not found")
    return await _proxy_http_to_handle(request, handle, f"/api/v1/forwards/{forward_id}/proxy/", subpath)


@router.websocket("/api/v1/forwards/{forward_id}/proxy/{subpath:path}")
async def proxy_forwarded_ws(ws: WebSocket, forward_id: str, subpath: str) -> None:
    await _proxy_ws_to_handle(ws, forward_id, subpath)
