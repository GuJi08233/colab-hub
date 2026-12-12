"""Port forwarding management and authenticated domain-path / subdomain HTTP, SSE & WebSocket proxy."""

from __future__ import annotations

import asyncio
import hmac
import re
from typing import Any, Literal
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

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
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import settings
from app.database import get_db, get_session_factory
from app.models import PortForward
from app.security import (
    AuthPrincipal,
    decrypt_secret,
    get_current_principal,
    is_https_request,
    record_audit,
    require_write,
    resolve_proxy_principal,
)
from app.services.proxy_rewrite import (
    MAX_REWRITE_BYTES,
    build_external_host_set,
    filter_upstream_cookie_header,
    is_manifest_request,
    is_rewritable_media_type,
    media_type_base,
    rewrite_access_control_allow_origin,
    rewrite_location_header,
    rewrite_response_body,
    rewrite_set_cookie_header,
    rewrite_upstream_origin,
    rewrite_upstream_referer,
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

_REWRITE_DROP_HEADERS = frozenset(
    {
        "content-encoding",
        "etag",
    }
)

_HTML_CSP_HEADERS = frozenset(
    {
        "content-security-policy",
        "content-security-policy-report-only",
    }
)

_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class CreateForwardRequest(BaseModel):
    endpoint: str
    remote_port: int = Field(..., ge=1, le=65535)
    label: str = Field(default="", max_length=128)
    slug: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    local_host: str = Field(default="127.0.0.1", max_length=64)
    local_port: int = Field(default=0, ge=0, le=65535)
    protocol: Literal["http", "tcp"] = "http"
    access_mode: Literal["panel", "public", "header_token"] = "panel"
    auth_header_name: str | None = Field(default=None, max_length=64)
    auth_token_prefix: str | None = Field(default=None, max_length=32)
    auth_token: str | None = Field(default=None, max_length=256)


class UpdateForwardRequest(BaseModel):
    label: str | None = Field(default=None, max_length=128)
    access_mode: Literal["panel", "public", "header_token"] | None = None
    auth_header_name: str | None = Field(default=None, max_length=64)
    auth_token_prefix: str | None = Field(default=None, max_length=32)
    auth_token: str | None = Field(default=None, max_length=256)
    regenerate_token: bool = False


def _extract_port_suffix(raw_host: str, scheme: str) -> str:
    host = raw_host.split(",", 1)[0].strip()
    if ":" not in host or host.startswith("["):
        return ""
    port = host.rsplit(":", 1)[1].strip()
    if not port.isdigit():
        return ""
    if (scheme == "https" and port == "443") or (scheme == "http" and port == "80"):
        return ""
    return f":{port}"


def _build_subdomain_url(route_key: str, request: Request | None = None) -> str | None:
    base_domain = settings.resolved_proxy_base_domain()
    if not base_domain:
        return None
    label = route_key.strip().lower()
    if not _DNS_LABEL_RE.fullmatch(label):
        return None

    if request is not None:
        scheme = "https" if is_https_request(request) else "http"
        req_host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
        port_suffix = _extract_port_suffix(req_host, scheme)
    else:
        po = (settings.public_origin or "").strip()
        scheme = "https" if po.lower().startswith("https://") else "http"
        port_suffix = ""
        if po:
            parsed = urlsplit(po)
            if parsed.port and not ((scheme == "https" and parsed.port == 443) or (scheme == "http" and parsed.port == 80)):
                port_suffix = f":{parsed.port}"

    return f"{scheme}://{label}.{base_domain}{port_suffix}/"


def _serialize_forward(pf: PortForward, request: Request | None = None) -> dict:
    active = ssh_mux.get_active_forward(pf.id) is not None
    route_key = pf.slug or pf.id
    is_http_active = pf.protocol == "http" and active
    raw_token: str | None = None
    if pf.encrypted_auth_token:
        try:
            raw_token = decrypt_secret(pf.encrypted_auth_token)
        except Exception:
            raw_token = None
    return {
        "id": pf.id,
        "slug": pf.slug,
        "endpoint": pf.endpoint,
        "label": pf.label,
        "remote_port": pf.remote_port,
        "local_host": pf.local_host,
        "local_port": pf.local_port,
        "protocol": pf.protocol,
        "access_mode": pf.access_mode or "panel",
        "auth_header_name": pf.auth_header_name,
        "auth_token_prefix": pf.auth_token_prefix,
        "has_auth_token": bool(raw_token),
        "auth_token": raw_token,
        "status": "active" if active else "stopped",
        "proxy_url": f"/p/{route_key}/" if is_http_active else None,
        "subdomain_url": _build_subdomain_url(route_key, request) if is_http_active else None,
        "legacy_proxy_url": f"/api/v1/forwards/{pf.id}/proxy/" if is_http_active else None,
        "last_error": pf.last_error,
        "created_at": pf.created_at.isoformat() if pf.created_at else None,
    }


@router.get("/api/v1/forwards")
async def list_forwards(
    request: Request,
    endpoint: str | None = None,
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    stmt = select(PortForward).order_by(desc(PortForward.created_at))
    if endpoint:
        stmt = stmt.where(PortForward.endpoint == endpoint)
    rows = (await db.execute(stmt)).scalars().all()
    return [_serialize_forward(r, request) for r in rows]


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
            access_mode=payload.access_mode,
            auth_header_name=payload.auth_header_name,
            auth_token_prefix=payload.auth_token_prefix,
            auth_token=payload.auth_token,
            user_id=principal.user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail=str(exc)) from exc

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
            "access_mode": pf.access_mode,
        },
    )
    return _serialize_forward(pf, request)


@router.patch("/api/v1/forwards/{forward_id}")
async def update_forward(
    forward_id: str,
    payload: UpdateForwardRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        pf = await ssh_mux.update_port_forward(
            db,
            forward_id,
            label=payload.label,
            access_mode=payload.access_mode,
            auth_header_name=payload.auth_header_name,
            auth_token_prefix=payload.auth_token_prefix,
            auth_token=payload.auth_token,
            regenerate_token=payload.regenerate_token,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if pf is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Port forward not found")
    await record_audit(
        db,
        action="forward.update",
        principal=principal,
        target_type="port_forward",
        target_id=pf.id,
        request=request,
        details={"access_mode": pf.access_mode, "auth_header_name": pf.auth_header_name},
    )
    return _serialize_forward(pf, request)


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


async def _authenticate_proxy_http(
    request: Request,
    db: AsyncSession,
    *,
    is_subdomain: bool = False,
) -> tuple[AuthPrincipal, bool] | Response:
    principal, strip_auth = await resolve_proxy_principal(
        db,
        authorization=request.headers.get("authorization"),
        cookie_token=request.cookies.get(settings.cookie_name),
    )
    if principal is not None:
        return principal, strip_auth

    # Browser navigation -> redirect to login page with return path
    accept = (request.headers.get("accept") or "").lower()
    if request.method == "GET" and "text/html" in accept and not request.headers.get("authorization"):
        if is_subdomain:
            scheme = "https" if is_https_request(request) else "http"
            req_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
            full_next = f"{scheme}://{req_host}{request.url.path}" + (f"?{request.url.query}" if request.url.query else "")
            if settings.public_origin:
                panel_origin = settings.public_origin.strip().rstrip("/")
            else:
                base_domain = settings.resolved_proxy_base_domain() or req_host.split(":", 1)[0]
                port_suffix = _extract_port_suffix(req_host, scheme)
                panel_origin = f"{scheme}://{base_domain}{port_suffix}"
            return RedirectResponse(url=f"{panel_origin}/login?next={quote(full_next, safe='')}", status_code=302)

        next_target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(url=f"/login?next={quote(next_target, safe='/?=&')}", status_code=302)

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")


def _strip_query_param(query: str, key_to_drop: str) -> str:
    if not query:
        return ""
    kept = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k != key_to_drop]
    return urlencode(kept)


def _matches_forward_header_token(
    handle: ActiveForwardHandle,
    headers: Any,
    query_token: str | None = None,
) -> tuple[bool, set[str]]:
    """Check whether incoming request satisfies a header_token forward policy."""
    if handle.access_mode != "header_token" or not handle.auth_token or not handle.auth_header_name:
        return False, set()
    header_name = handle.auth_header_name
    raw_val = (headers.get(header_name) or "").strip()
    expected = f"{handle.auth_token_prefix or ''}{handle.auth_token}"
    if raw_val and hmac.compare_digest(raw_val, expected):
        return True, {header_name.lower()}
    if query_token and hmac.compare_digest(query_token.strip(), handle.auth_token):
        return True, set()
    return False, set()


async def _authorize_forward_http(
    request: Request,
    db: AsyncSession,
    handle: ActiveForwardHandle | None,
    *,
    is_subdomain: bool = False,
) -> tuple[bool, set[str]] | Response:
    """Authorize HTTP proxy request according to the forward's access_mode.

    Returns (strip_authorization, extra_strip_headers) or a redirect Response.
    """
    if handle is None:
        auth_res = await _authenticate_proxy_http(request, db, is_subdomain=is_subdomain)
        if isinstance(auth_res, Response):
            return auth_res
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active port forward not found")

    if handle.access_mode == "public":
        return False, set()

    if handle.access_mode == "header_token":
        matched, strip_hdrs = _matches_forward_header_token(
            handle,
            request.headers,
            query_token=request.query_params.get("_ch_token"),
        )
        if matched:
            return False, strip_hdrs
        # Logged-in Colab Hub panel users / API keys also retain access so owners can open directly
        principal, strip_auth = await resolve_proxy_principal(
            db,
            authorization=request.headers.get("authorization"),
            cookie_token=request.cookies.get(settings.cookie_name),
        )
        if principal is not None:
            return strip_auth, set()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Missing or invalid authentication header '{handle.auth_header_name}'",
        )

    auth_res = await _authenticate_proxy_http(request, db, is_subdomain=is_subdomain)
    if isinstance(auth_res, Response):
        return auth_res
    _principal, strip_auth = auth_res
    return strip_auth, set()


async def _proxy_http_to_handle(
    request: Request,
    handle: ActiveForwardHandle,
    prefix_path: str,
    subpath: str,
    *,
    strip_authorization: bool = False,
    extra_strip_headers: set[str] | None = None,
) -> Response:
    is_subpath = prefix_path.strip("/") != ""
    target_url = f"http://127.0.0.1:{handle.local_port}/{subpath}"
    clean_query = _strip_query_param(request.url.query, "_ch_token") if handle.access_mode == "header_token" else request.url.query
    if clean_query:
        target_url += f"?{clean_query}"

    req_scheme = "https" if is_https_request(request) else "http"
    external_hosts = build_external_host_set(
        request.headers.get("host"),
        request.headers.get("x-forwarded-host"),
        scheme=req_scheme,
    )
    upstream_origin = f"http://127.0.0.1:{handle.local_port}"
    rewritten_origin, matched_client_origin = rewrite_upstream_origin(
        request.headers.get("origin"),
        external_hosts,
        handle.local_port,
    )
    rewritten_referer = rewrite_upstream_referer(
        request.headers.get("referer"),
        external_hosts,
        prefix_path,
        handle.local_port,
    )
    is_safe_navigate = (
        request.method in ("GET", "HEAD")
        and (request.headers.get("sec-fetch-mode") or "").lower() == "navigate"
    )

    drop_extra = extra_strip_headers or set()
    fwd_headers: dict[str, str] = {}
    for k, v in request.headers.items():
        lk = k.lower()
        if lk in _HOP_BY_HOP or lk in ("cookie", "origin", "referer") or lk in drop_extra:
            continue
        if strip_authorization and lk == "authorization":
            continue
        if is_subpath and lk == "accept-encoding":
            continue
        if lk == "sec-fetch-site" and (matched_client_origin is not None or is_safe_navigate):
            fwd_headers[k] = "same-origin"
            continue
        fwd_headers[k] = v

    if rewritten_origin:
        fwd_headers["Origin"] = rewritten_origin
    if rewritten_referer:
        fwd_headers["Referer"] = rewritten_referer

    upstream_cookie = filter_upstream_cookie_header(request.headers.get("cookie"), settings.cookie_name)
    if upstream_cookie:
        fwd_headers["Cookie"] = upstream_cookie

    if is_subpath:
        # Request encodings httpx can always decode cleanly if rewriting HTML/CSS/JS/Manifest
        fwd_headers["Accept-Encoding"] = "gzip, deflate"
        fwd_headers["X-Forwarded-Prefix"] = prefix_path.rstrip("/")
        fwd_headers["X-Script-Name"] = prefix_path.rstrip("/")

    fwd_headers["X-Forwarded-Proto"] = req_scheme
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

    ct = upstream.headers.get("content-type")
    ct_base = media_type_base(ct)
    cl_header = upstream.headers.get("content-length")
    size_within_limit = not (cl_header and cl_header.isdigit() and int(cl_header) > MAX_REWRITE_BYTES)
    should_rewrite = (
        is_subpath
        and request.method != "HEAD"
        and upstream.status_code not in (204, 304)
        and size_within_limit
        and (is_rewritable_media_type(ct) or is_manifest_request(ct, subpath))
    )

    resp_header_pairs: list[tuple[str, str]] = []
    for k, v in upstream.headers.multi_items():
        lk = k.lower()
        if lk in _HOP_BY_HOP:
            continue
        if should_rewrite and lk in _REWRITE_DROP_HEADERS:
            continue
        if should_rewrite and ct_base in ("text/html", "application/xhtml+xml") and lk in _HTML_CSP_HEADERS:
            continue
        if lk == "location":
            v = rewrite_location_header(v, prefix_path, handle.local_port)
        elif lk == "set-cookie" and is_subpath:
            v = rewrite_set_cookie_header(v, prefix_path)
        elif lk == "access-control-allow-origin":
            v = rewrite_access_control_allow_origin(v, upstream_origin, matched_client_origin)
        resp_header_pairs.append((k, v))

    if should_rewrite:
        chunks: list[bytes] = []
        total = 0
        exceeded = False
        try:
            async for chunk in upstream.aiter_bytes():
                total += len(chunk)
                chunks.append(chunk)
                if total > MAX_REWRITE_BYTES:
                    exceeded = True
                    break

            if not exceeded:
                raw_body = b"".join(chunks)
                rewritten = rewrite_response_body(raw_body, ct, prefix_path, subpath=subpath)
                await upstream.aclose()
                await client.aclose()
                resp = Response(content=rewritten, status_code=upstream.status_code, media_type=ct)
                for k, v in resp_header_pairs:
                    if k.lower() != "content-type":
                        resp.headers.append(k, v)
                return resp
        except Exception:
            await upstream.aclose()
            await client.aclose()
            raise

        # Body exceeded rewrite limit mid-stream: finish streaming decompressed chunks without rewriting
        async def _stream_overflow():
            try:
                for c in chunks:
                    yield c
                async for c in upstream.aiter_bytes():
                    yield c
            finally:
                await upstream.aclose()
                await client.aclose()

        resp = StreamingResponse(_stream_overflow(), status_code=upstream.status_code, media_type=ct)
        for k, v in resp_header_pairs:
            if k.lower() != "content-type":
                resp.headers.append(k, v)
        return resp

    async def _stream_raw_body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    resp = StreamingResponse(
        _stream_raw_body(),
        status_code=upstream.status_code,
        media_type=ct,
    )
    for k, v in resp_header_pairs:
        if k.lower() != "content-type":
            resp.headers.append(k, v)
    return resp


async def _proxy_ws_to_handle(ws: WebSocket, key: str, subpath: str) -> None:
    handle = ssh_mux.get_active_forward(key)
    strip_auth = False
    drop_hdrs: set[str] = set()

    if handle is None:
        factory = get_session_factory()
        async with factory() as db:
            principal, _ = await resolve_proxy_principal(
                db,
                authorization=ws.headers.get("authorization"),
                cookie_token=ws.cookies.get(settings.cookie_name),
            )
        await ws.close(code=4401 if principal is None else 4404)
        return

    if handle.access_mode == "public":
        pass
    elif handle.access_mode == "header_token":
        matched, drop_hdrs = _matches_forward_header_token(
            handle,
            ws.headers,
            query_token=ws.query_params.get("_ch_token"),
        )
        if not matched:
            factory = get_session_factory()
            async with factory() as db:
                principal, strip_auth = await resolve_proxy_principal(
                    db,
                    authorization=ws.headers.get("authorization"),
                    cookie_token=ws.cookies.get(settings.cookie_name),
                )
            if principal is None:
                await ws.close(code=4401)
                return
    else:
        factory = get_session_factory()
        async with factory() as db:
            principal, strip_auth = await resolve_proxy_principal(
                db,
                authorization=ws.headers.get("authorization"),
                cookie_token=ws.cookies.get(settings.cookie_name),
            )
        if principal is None:
            await ws.close(code=4401)
            return

    query = _strip_query_param(ws.url.query, "_ch_token") if handle.access_mode == "header_token" else ws.url.query
    upstream_url = f"ws://127.0.0.1:{handle.local_port}/{subpath}" + (f"?{query}" if query else "")
    subprotocols = [
        p.strip()
        for p in (ws.headers.get("sec-websocket-protocol") or "").split(",")
        if p.strip()
    ]
    extra_headers: dict[str, str] = {}
    upstream_cookie = filter_upstream_cookie_header(ws.headers.get("cookie"), settings.cookie_name)
    if upstream_cookie:
        extra_headers["Cookie"] = upstream_cookie
    if not strip_auth and "authorization" not in drop_hdrs and ws.headers.get("authorization"):
        extra_headers["Authorization"] = ws.headers["authorization"]

    ws_proto = (ws.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
    if ws_proto not in ("http", "https"):
        ws_proto = "https" if ws.url.scheme == "wss" else "http"
    ws_external_hosts = build_external_host_set(
        ws.headers.get("host"),
        ws.headers.get("x-forwarded-host"),
        scheme=ws_proto,
    )
    ws_origin, _ = rewrite_upstream_origin(
        ws.headers.get("origin"),
        ws_external_hosts,
        handle.local_port,
    )
    req_host = ws.headers.get("x-forwarded-host") or ws.headers.get("host")
    extra_headers["X-Forwarded-Proto"] = ws_proto
    if req_host:
        extra_headers["X-Forwarded-Host"] = req_host

    try:
        async with websockets.connect(
            upstream_url,
            origin=ws_origin,  # type: ignore[arg-type]
            subprotocols=subprotocols or None,  # type: ignore[arg-type]
            additional_headers=extra_headers or None,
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


# ---- Optional Independent Subdomain Proxy Middleware: https://<slug>.<COLAB_HUB_PROXY_BASE_DOMAIN>/ ----


def _extract_subdomain_key(scope: Scope, base_domain: str) -> str | None:
    raw_headers = {k.lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
    raw_host = (raw_headers.get(b"x-forwarded-host") or raw_headers.get(b"host") or "").split(",", 1)[0].strip()
    host = raw_host.split(":", 1)[0].strip().lower()
    if not host or host == base_domain:
        return None

    # Never hijack the main panel host if COLAB_HUB_PUBLIC_ORIGIN is a subdomain of proxy_base_domain
    if settings.public_origin:
        panel_host = (urlsplit(settings.public_origin.strip()).hostname or "").lower()
        if panel_host and host == panel_host:
            return None

    suffix = f".{base_domain}"
    if not host.endswith(suffix):
        return None
    label = host[: -len(suffix)]
    if not label or "." in label:
        return None
    return label


async def _handle_subdomain_http(request: Request, sub_key: str) -> Response:
    handle = ssh_mux.get_active_forward(sub_key)
    factory = get_session_factory()
    async with factory() as db:
        try:
            auth_res = await _authorize_forward_http(request, db, handle, is_subdomain=True)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    if isinstance(auth_res, Response):
        return auth_res
    assert handle is not None
    strip_auth, extra_strip = auth_res
    subpath = request.url.path.lstrip("/")
    try:
        return await _proxy_http_to_handle(
            request,
            handle,
            "/",
            subpath,
            strip_authorization=strip_auth,
            extra_strip_headers=extra_strip,
        )
    except HTTPException as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


class SubdomainProxyMiddleware:
    """Pure ASGI middleware routing <slug>.<proxy_base_domain> HTTP & WS traffic to active port forwards."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        base_domain = settings.resolved_proxy_base_domain()
        if not base_domain:
            await self.app(scope, receive, send)
            return

        sub_key = _extract_subdomain_key(scope, base_domain)
        if not sub_key:
            await self.app(scope, receive, send)
            return

        if scope["type"] == "http":
            request = Request(scope, receive=receive)
            response = await _handle_subdomain_http(request, sub_key)
            await response(scope, receive, send)
            return

        ws = WebSocket(scope, receive=receive, send=send)
        subpath = (scope.get("path") or "/").lstrip("/")
        await _proxy_ws_to_handle(ws, sub_key, subpath)


# ---- Clean Domain-Path Authenticated Proxy: /p/{slug_or_id}/... ----


@router.get("/p/{key}", include_in_schema=False)
async def proxy_short_root_redirect(
    key: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Response:
    handle = ssh_mux.get_active_forward(key)
    auth_res = await _authorize_forward_http(request, db, handle)
    if isinstance(auth_res, Response):
        return auth_res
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
    handle = ssh_mux.get_active_forward(key)
    auth_res = await _authorize_forward_http(request, db, handle)
    if isinstance(auth_res, Response):
        return auth_res
    assert handle is not None
    strip_auth, extra_strip = auth_res
    return await _proxy_http_to_handle(
        request,
        handle,
        f"/p/{key}/",
        subpath,
        strip_authorization=strip_auth,
        extra_strip_headers=extra_strip,
    )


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
    handle = ssh_mux.get_active_forward(forward_id)
    auth_res = await _authorize_forward_http(request, db, handle)
    if isinstance(auth_res, Response):
        return auth_res
    assert handle is not None
    strip_auth, extra_strip = auth_res
    return await _proxy_http_to_handle(
        request,
        handle,
        f"/api/v1/forwards/{forward_id}/proxy/",
        subpath,
        strip_authorization=strip_auth,
        extra_strip_headers=extra_strip,
    )


@router.websocket("/api/v1/forwards/{forward_id}/proxy/{subpath:path}")
async def proxy_forwarded_ws(ws: WebSocket, forward_id: str, subpath: str) -> None:
    await _proxy_ws_to_handle(ws, forward_id, subpath)
