"""Tests for sub-path proxy rewriting (AstrBot-style Vite SPAs), upstream auth passthrough, and subdomain proxy."""

from __future__ import annotations

import asyncio
import gzip
import json

import pytest

from app.config import settings
from app.services.demo_backend import demo_store
from app.services.proxy_rewrite import (
    build_external_host_set,
    filter_upstream_cookie_header,
    rewrite_access_control_allow_origin,
    rewrite_css,
    rewrite_html,
    rewrite_js,
    rewrite_location_header,
    rewrite_manifest_json,
    rewrite_set_cookie_header,
    rewrite_upstream_origin,
    rewrite_upstream_referer,
)
from app.services.ssh_mux import ActiveForwardHandle, ssh_mux
from app.services.telemetry import telemetry_poller


def test_rewrite_html_css_js_and_headers():
    html = (
        '<!doctype html><html><head>'
        '<link rel="icon" href="/favicon.ico">'
        '<script type="module" crossorigin src="/assets/index-abc.js" integrity="sha384-xyz"></script>'
        '<link rel="stylesheet" crossorigin href="/assets/index-def.css">'
        '<link rel="stylesheet" href="https://cdn.example.com/ext.css" integrity="sha384-keep">'
        '<script src="./relative.js"></script>'
        '<script src="//cdn.example.com/proto.js"></script>'
        '<style>body{background:url(/assets/bg.png)}</style>'
        '</head><body><img srcset="/img/a.png 1x, /img/b.png 2x"><a href="/p/astrbot/already">ok</a></body></html>'
    )
    out = rewrite_html(html, "/p/astrbot/")

    assert 'href="/p/astrbot/favicon.ico"' in out
    assert 'src="/p/astrbot/assets/index-abc.js"' in out
    assert 'href="/p/astrbot/assets/index-def.css"' in out
    assert 'integrity="sha384-xyz"' not in out
    assert 'href="https://cdn.example.com/ext.css" integrity="sha384-keep"' in out
    assert 'src="./relative.js"' in out
    assert 'src="//cdn.example.com/proto.js"' in out
    assert "url(/p/astrbot/assets/bg.png)" in out
    assert 'srcset="/p/astrbot/img/a.png 1x, /p/astrbot/img/b.png 2x"' in out
    assert 'href="/p/astrbot/already"' in out
    assert 'data-colab-hub-proxy-shim="1"' in out
    assert 'var P="/p/astrbot";' in out

    # Idempotent if applied twice
    assert rewrite_html(out, "/p/astrbot/") == out

    css = (
        '@import "/assets/reset.css";'
        '@font-face{src:url(/assets/mdi.woff2?v=1) format("woff2");}'
        '.a{background:url("./local.png");}'
        '.b{background:url(data:image/png;base64,AAA);}'
        '.c{background:url(//cdn.example.com/x.png);}'
    )
    css_out = rewrite_css(css, "/p/astrbot/")
    assert '@import "/p/astrbot/assets/reset.css";' in css_out
    assert "url(/p/astrbot/assets/mdi.woff2?v=1)" in css_out
    assert 'url("./local.png")' in css_out
    assert "url(data:image/png;base64,AAA)" in css_out
    assert "url(//cdn.example.com/x.png)" in css_out

    js = 'import x from "/assets/chunk-1.js";const p=import("/assets/chunk-2.js");const msg="copied from \'/tmp\'";'
    js_out = rewrite_js(js, "/p/astrbot/")
    assert 'from "/p/astrbot/assets/chunk-1.js"' in js_out
    assert 'import("/p/astrbot/assets/chunk-2.js")' in js_out
    assert "copied from '/tmp'" in js_out

    assert rewrite_location_header("/login?a=1", "/p/astrbot/", 6185) == "/p/astrbot/login?a=1"
    assert rewrite_location_header("http://127.0.0.1:6185/auth/login", "/p/astrbot/", 6185) == "/p/astrbot/auth/login"
    assert rewrite_location_header("http://127.0.0.1:6185/auth/login", "/", 6185) == "/auth/login"
    assert rewrite_location_header("https://google.com/ok", "/p/astrbot/", 6185) == "https://google.com/ok"

    assert rewrite_set_cookie_header("sid=abc; Path=/; HttpOnly", "/p/astrbot/") == "sid=abc; Path=/p/astrbot/; HttpOnly"
    assert rewrite_set_cookie_header("sid=abc; HttpOnly", "/p/astrbot/") == "sid=abc; HttpOnly; Path=/p/astrbot/"

    assert filter_upstream_cookie_header("colab_hub_session=secret; app_sid=123", "colab_hub_session") == "app_sid=123"
    assert filter_upstream_cookie_header("colab_hub_session=secret", "colab_hub_session") is None


async def _start_mock_astrbot_server():
    """Start a tiny local HTTP server mimicking AstrBot (gzipped Vite HTML, CSS fonts, Bearer JWT API)."""

    async def _handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            req_line = (await asyncio.wait_for(reader.readline(), timeout=2.0)).decode("latin-1").strip()
            parts = req_line.split(" ")
            path = parts[1] if len(parts) >= 2 else "/"
            headers: dict[str, str] = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=2.0)
                if line in (b"\r\n", b"\n", b""):
                    break
                k, _, v = line.decode("latin-1").partition(":")
                headers[k.strip().lower()] = v.strip()

            if path == "/" or path.startswith("/?"):
                html = (
                    "<!doctype html><html><head>"
                    '<script type="module" crossorigin src="/assets/index-123.js"></script>'
                    '<link rel="stylesheet" crossorigin href="/assets/index-456.css">'
                    "</head><body><div id='app'>AstrBot</div></body></html>"
                ).encode("utf-8")
                gz = gzip.compress(html)
                resp = (
                    "HTTP/1.1 200 OK\r\n"
                    "Content-Type: text/html; charset=utf-8\r\n"
                    "Content-Encoding: gzip\r\n"
                    "Content-Security-Policy: script-src 'self'\r\n"
                    "Set-Cookie: astr_sid=abc; Path=/; HttpOnly\r\n"
                    f"Content-Length: {len(gz)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + gz
            elif path == "/assets/index-456.css":
                css = b'@font-face{src:url(/assets/mdi.woff2) format("woff2");}'
                resp = (
                    "HTTP/1.1 200 OK\r\n"
                    "Content-Type: text/css; charset=utf-8\r\n"
                    f"Content-Length: {len(css)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + css
            elif path == "/api/stat/version":
                payload = json.dumps(
                    {
                        "version": "3.5.0",
                        "received_auth": headers.get("authorization"),
                        "received_cookie": headers.get("cookie"),
                    }
                ).encode("utf-8")
                resp = (
                    "HTTP/1.1 200 OK\r\n"
                    "Content-Type: application/json\r\n"
                    f"Content-Length: {len(payload)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + payload
            elif path == "/old":
                resp = (
                    "HTTP/1.1 302 Found\r\n"
                    "Location: /dashboard\r\n"
                    "Content-Length: 0\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
            else:
                body = f"not found: {path}".encode("utf-8")
                resp = (
                    "HTTP/1.1 404 Not Found\r\n"
                    "Content-Type: text/plain\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + body

            writer.write(resp)
            await writer.drain()
        finally:
            writer.close()

    srv = await asyncio.start_server(_handler, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    return srv, port


@pytest.mark.asyncio
async def test_subpath_proxy_rewrites_astrbot_and_preserves_upstream_bearer(client):
    demo_store.reset()
    await client.post("/api/v1/auth/setup", json={"username": "admin", "password": "AdminPassword123!"})
    await telemetry_poller.poll_once()

    srv, port = await _start_mock_astrbot_server()
    handle = ActiveForwardHandle(
        forward_id="fwd-astrbot-1",
        slug="astrbot",
        endpoint="m-s-demo-a100-01",
        remote_port=6185,
        local_host="127.0.0.1",
        local_port=port,
        listener=srv,
    )
    ssh_mux._forwards[handle.forward_id] = handle
    try:
        # 1. Gzipped HTML is decompressed, rewritten for /p/astrbot/, CSP dropped, Set-Cookie scoped
        r = await client.get("/p/astrbot/")
        assert r.status_code == 200
        assert "content-encoding" not in {k.lower() for k in r.headers.keys()}
        assert "content-security-policy" not in {k.lower() for k in r.headers.keys()}
        assert 'src="/p/astrbot/assets/index-123.js"' in r.text
        assert 'href="/p/astrbot/assets/index-456.css"' in r.text
        assert 'data-colab-hub-proxy-shim="1"' in r.text
        assert "Path=/p/astrbot/" in (r.headers.get("set-cookie") or "")

        # 2. CSS url(/assets/...) rewritten
        r_css = await client.get("/p/astrbot/assets/index-456.css")
        assert r_css.status_code == 200
        assert "url(/p/astrbot/assets/mdi.woff2)" in r_css.text

        # 3. Redirect Location rewritten
        r_redir = await client.get("/p/astrbot/old", follow_redirects=False)
        assert r_redir.status_code == 302
        assert r_redir.headers["location"] == "/p/astrbot/dashboard"

        # 4. Upstream Bearer JWT + upstream cookie pass through while panel session cookie authenticates and is stripped
        client.cookies.set("app_sid", "upstream-cookie-val")
        r_api = await client.get(
            "/p/astrbot/api/stat/version",
            headers={"Authorization": "Bearer upstream-astrbot-jwt"},
        )
        assert r_api.status_code == 200
        data = r_api.json()
        assert data["version"] == "3.5.0"
        assert data["received_auth"] == "Bearer upstream-astrbot-jwt"
        assert "app_sid=upstream-cookie-val" in (data["received_cookie"] or "")
        assert "astr_sid=abc" in (data["received_cookie"] or "")
        assert settings.cookie_name not in (data["received_cookie"] or "")

        # 5. Colab Hub API key (ch_...) authenticates without leaking to upstream
        api_key = (
            await client.post("/api/v1/auth/api-keys", json={"name": "k1", "scopes": ["read", "write"]})
        ).json()["raw_key"]
        saved = dict(client.cookies)
        client.cookies.clear()
        r_key = await client.get(
            "/p/astrbot/api/stat/version",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        assert r_key.status_code == 200
        assert r_key.json()["received_auth"] is None
        for k, v in saved.items():
            client.cookies.set(k, v)
    finally:
        ssh_mux._forwards.pop(handle.forward_id, None)
        srv.close()
        await srv.wait_closed()


@pytest.mark.asyncio
async def test_subdomain_proxy_and_shared_cookie_domain(client, monkeypatch):
    demo_store.reset()
    monkeypatch.setattr(settings, "proxy_base_domain", "colab.example.com")
    monkeypatch.setattr(settings, "public_origin", None)

    r_setup = await client.post(
        "/api/v1/auth/setup",
        json={"username": "admin", "password": "AdminPassword123!"},
        headers={"Host": "colab.example.com", "X-Forwarded-Proto": "https"},
    )
    assert r_setup.status_code == 201
    # Session cookie carries shared wildcard domain .colab.example.com
    set_cookie_hdr = r_setup.headers.get("set-cookie") or ""
    assert "Domain=.colab.example.com" in set_cookie_hdr
    prefix = f"{settings.cookie_name}="
    assert prefix in set_cookie_hdr
    session_cookie_val = set_cookie_hdr.split(prefix, 1)[1].split(";", 1)[0]
    assert session_cookie_val
    client.cookies.set(settings.cookie_name, session_cookie_val)

    await telemetry_poller.poll_once()

    # Create a forward via API and check serialized subdomain_url
    r_fwd = await client.post(
        "/api/v1/forwards",
        json={"endpoint": "m-s-demo-a100-01", "remote_port": 7860, "slug": "demo-ui", "protocol": "http"},
        headers={"Host": "colab.example.com", "X-Forwarded-Proto": "https"},
    )
    assert r_fwd.status_code == 201
    assert r_fwd.json()["subdomain_url"] == "https://demo-ui.colab.example.com/"

    # Register mock AstrBot server under slug "astrbot"
    srv, port = await _start_mock_astrbot_server()
    handle = ActiveForwardHandle(
        forward_id="fwd-astrbot-sub",
        slug="astrbot",
        endpoint="m-s-demo-a100-01",
        remote_port=6185,
        local_host="127.0.0.1",
        local_port=port,
        listener=srv,
    )
    ssh_mux._forwards[handle.forward_id] = handle
    try:
        # 1. Subdomain serves raw HTML at root "/" with NO sub-path rewriting or shim injection
        r_sub = await client.get(
            "/",
            headers={
                "Host": "astrbot.colab.example.com",
                "X-Forwarded-Proto": "https",
                "Cookie": f"{settings.cookie_name}={session_cookie_val}",
            },
        )
        assert r_sub.status_code == 200
        assert 'src="/assets/index-123.js"' in r_sub.text
        assert 'data-colab-hub-proxy-shim="1"' not in r_sub.text

        # 2. Subdomain serves CSS without rewriting
        r_css = await client.get(
            "/assets/index-456.css",
            headers={
                "Host": "astrbot.colab.example.com",
                "X-Forwarded-Proto": "https",
                "Cookie": f"{settings.cookie_name}={session_cookie_val}",
            },
        )
        assert r_css.status_code == 200
        assert "url(/assets/mdi.woff2)" in r_css.text

        # 3. Unknown subdomain returns 404 JSON instead of panel SPA
        r_missing = await client.get(
            "/",
            headers={
                "Host": "nonexistent.colab.example.com",
                "X-Forwarded-Proto": "https",
                "Cookie": f"{settings.cookie_name}={session_cookie_val}",
            },
        )
        assert r_missing.status_code == 404

        # 4. Unauthenticated browser on subdomain redirects to panel login with full subdomain return URL
        saved = dict(client.cookies)
        client.cookies.clear()
        r_unauth = await client.get(
            "/dashboard",
            headers={
                "Host": "astrbot.colab.example.com",
                "X-Forwarded-Proto": "https",
                "Accept": "text/html",
            },
            follow_redirects=False,
        )
        assert r_unauth.status_code == 302
        assert r_unauth.headers["location"] == (
            "https://colab.example.com/login?next=https%3A%2F%2Fastrbot.colab.example.com%2Fdashboard"
        )
        for k, v in saved.items():
            client.cookies.set(k, v)

        # 5. Panel root host still serves Colab Hub normally
        r_health = await client.get("/api/health", headers={"Host": "colab.example.com"})
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"

        # 6. If public_origin is itself a subdomain of proxy_base_domain, panel host is NOT hijacked
        monkeypatch.setattr(settings, "proxy_base_domain", "example.com")
        monkeypatch.setattr(settings, "public_origin", "https://hub.example.com")
        r_panel = await client.get("/api/health", headers={"Host": "hub.example.com"})
        assert r_panel.status_code == 200
        assert r_panel.json()["status"] == "ok"
    finally:
        ssh_mux._forwards.pop(handle.forward_id, None)
        srv.close()
        await srv.wait_closed()


async def _start_mock_comfyui_server():
    """Start a local HTTP server mimicking ComfyUI's strict origin_only_middleware + manifest/JS."""
    from urllib.parse import urlsplit

    async def _handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            req_line = (await asyncio.wait_for(reader.readline(), timeout=2.0)).decode("latin-1").strip()
            parts = req_line.split(" ")
            path = parts[1] if len(parts) >= 2 else "/"
            headers: dict[str, str] = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=2.0)
                if line in (b"\r\n", b"\n", b""):
                    break
                k, _, v = line.decode("latin-1").partition(":")
                headers[k.strip().lower()] = v.strip()

            host = headers.get("host", "")
            origin = headers.get("origin")
            sec_fetch_site = headers.get("sec-fetch-site")

            # Mimic ComfyUI server.py create_origin_only_middleware
            if origin and urlsplit(origin).netloc != host:
                body = b"403: Origin mismatch"
                resp = (
                    "HTTP/1.1 403 Forbidden\r\n"
                    "Content-Type: text/plain\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + body
            elif sec_fetch_site == "cross-site":
                body = b"403: Cross-site blocked"
                resp = (
                    "HTTP/1.1 403 Forbidden\r\n"
                    "Content-Type: text/plain\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + body
            elif path == "/assets/index-DSOLaEDu.js":
                js = (
                    'import { app } from "/scripts/app.js";'
                    'const ext = import("/extensions/core/node.js");'
                    f'export const seenReferer = {json.dumps(headers.get("referer"))};'
                ).encode("utf-8")
                acao = f"Access-Control-Allow-Origin: {origin}\r\n" if origin else ""
                resp = (
                    "HTTP/1.1 200 OK\r\n"
                    "Content-Type: application/javascript; charset=utf-8\r\n"
                    f"{acao}"
                    f"Content-Length: {len(js)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + js
            elif path == "/assets/manifest-PBprzInP.json":
                manifest = json.dumps(
                    {
                        "name": "ComfyUI",
                        "start_url": "/",
                        "icons": [{"src": "/assets/comfy-icon-192.png", "sizes": "192x192"}],
                    }
                ).encode("utf-8")
                resp = (
                    "HTTP/1.1 200 OK\r\n"
                    "Content-Type: application/json\r\n"
                    f"Content-Length: {len(manifest)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + manifest
            elif path == "/":
                html = b'<!doctype html><html><head><script type="module" crossorigin src="/assets/index-DSOLaEDu.js"></script></head><body>Comfy</body></html>'
                resp = (
                    "HTTP/1.1 200 OK\r\n"
                    "Content-Type: text/html; charset=utf-8\r\n"
                    f"Content-Length: {len(html)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + html
            else:
                body = b"not found"
                resp = (
                    "HTTP/1.1 404 Not Found\r\n"
                    "Content-Type: text/plain\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + body

            writer.write(resp)
            await writer.drain()
        finally:
            writer.close()

    srv = await asyncio.start_server(_handler, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    return srv, port


@pytest.mark.asyncio
async def test_comfyui_strict_origin_middleware_and_manifest_rewriting(client):
    # Unit checks for origin/referer/manifest helpers
    hosts = build_external_host_set("colab.astrbot.cv", scheme="https")
    assert rewrite_upstream_origin("https://colab.astrbot.cv", hosts, 8188) == (
        "http://127.0.0.1:8188",
        "https://colab.astrbot.cv",
    )
    assert rewrite_upstream_origin("https://evil.example", hosts, 8188) == (
        "https://evil.example",
        None,
    )
    assert (
        rewrite_upstream_referer("https://colab.astrbot.cv/p/comfy/queue?x=1", hosts, "/p/comfy/", 8188)
        == "http://127.0.0.1:8188/queue?x=1"
    )
    assert (
        rewrite_access_control_allow_origin("http://127.0.0.1:8188", "http://127.0.0.1:8188", "https://colab.astrbot.cv")
        == "https://colab.astrbot.cv"
    )
    m_out = json.loads(
        rewrite_manifest_json('{"start_url":"/","icons":[{"src":"/comfy-icon-192.png"}]}', "/p/comfy/")
    )
    assert m_out["start_url"] == "/p/comfy/"
    assert m_out["icons"][0]["src"] == "/p/comfy/comfy-icon-192.png"

    demo_store.reset()
    await client.post("/api/v1/auth/setup", json={"username": "admin", "password": "AdminPassword123!"})
    await telemetry_poller.poll_once()

    srv, port = await _start_mock_comfyui_server()
    handle = ActiveForwardHandle(
        forward_id="fwd-comfy-1",
        slug="comfy",
        endpoint="m-s-demo-a100-01",
        remote_port=8188,
        local_host="127.0.0.1",
        local_port=port,
        listener=srv,
    )
    ssh_mux._forwards[handle.forward_id] = handle
    try:
        # 1. Cross-site top-level navigation after login redirect succeeds (Sec-Fetch-Site normalized)
        r_doc = await client.get(
            "/p/comfy/",
            headers={
                "Host": "colab.astrbot.cv",
                "X-Forwarded-Proto": "https",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "cross-site",
            },
        )
        assert r_doc.status_code == 200
        assert 'src="/p/comfy/assets/index-DSOLaEDu.js"' in r_doc.text

        # 2. <script type="module" crossorigin> carries Origin: https://colab.astrbot.cv -> passes ComfyUI 403 check!
        r_js = await client.get(
            "/p/comfy/assets/index-DSOLaEDu.js",
            headers={
                "Host": "colab.astrbot.cv",
                "X-Forwarded-Proto": "https",
                "Origin": "https://colab.astrbot.cv",
                "Referer": "https://colab.astrbot.cv/p/comfy/",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        assert r_js.status_code == 200
        assert r_js.headers.get("access-control-allow-origin") == "https://colab.astrbot.cv"
        assert 'from "/p/comfy/scripts/app.js"' in r_js.text
        assert 'import("/p/comfy/extensions/core/node.js")' in r_js.text
        assert f"http://127.0.0.1:{port}/" in r_js.text

        # 3. Genuine cross-site Origin is NOT rewritten and still blocked with 403 by upstream
        r_evil = await client.get(
            "/p/comfy/assets/index-DSOLaEDu.js",
            headers={
                "Host": "colab.astrbot.cv",
                "X-Forwarded-Proto": "https",
                "Origin": "https://evil.example",
                "Sec-Fetch-Site": "cross-site",
            },
        )
        assert r_evil.status_code == 403

        # 4. Web App Manifest JSON rewrites icon and start_url paths under /p/comfy/
        r_manifest = await client.get(
            "/p/comfy/assets/manifest-PBprzInP.json",
            headers={"Host": "colab.astrbot.cv", "X-Forwarded-Proto": "https"},
        )
        assert r_manifest.status_code == 200
        manifest_data = r_manifest.json()
        assert manifest_data["start_url"] == "/p/comfy/"
        assert manifest_data["icons"][0]["src"] == "/p/comfy/assets/comfy-icon-192.png"
    finally:
        ssh_mux._forwards.pop(handle.forward_id, None)
        srv.close()
        await srv.wait_closed()
