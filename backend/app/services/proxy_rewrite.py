"""Sub-path reverse proxy rewriting helpers (HTML, CSS, JS imports, headers, and runtime shim)."""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

# Maximum buffered response size eligible for text rewriting (10 MiB)
MAX_REWRITE_BYTES = 10 * 1024 * 1024

_HTML_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_CSS_CONTENT_TYPES = frozenset({"text/css"})
_MANIFEST_CONTENT_TYPES = frozenset({"application/manifest+json"})
_JS_CONTENT_TYPES = frozenset(
    {
        "application/javascript",
        "text/javascript",
        "application/x-javascript",
        "application/ecmascript",
        "text/ecmascript",
    }
)

# Match HTML attributes whose values are single URLs: href, src, action, poster, data-src, data-href
_HTML_ATTR_RE = re.compile(
    r"""(?P<prefix>\b(?:href|src|action|poster|data-src|data-href)\s*=\s*)"""
    r"""(?:(?P<quote>["'])(?P<qval>/(?!/).*?)(?P=quote)|(?P<uval>/(?!/)(?:[^\s"'=<>`]+)))""",
    re.IGNORECASE | re.DOTALL,
)

# Match srcset="..." or srcset='...'
_HTML_SRCSET_RE = re.compile(
    r"""(?P<prefix>\bsrcset\s*=\s*)(?P<quote>["'])(?P<val>.*?)(?P=quote)""",
    re.IGNORECASE | re.DOTALL,
)

# Match inline <style ...>...</style> blocks inside HTML
_HTML_STYLE_BLOCK_RE = re.compile(
    r"""(?P<open><style\b[^>]*>)(?P<body>.*?)(?P<close></style>)""",
    re.IGNORECASE | re.DOTALL,
)

# Strip integrity="..." on tags whose local /... URLs were rewritten
_INTEGRITY_ATTR_RE = re.compile(
    r"""\s+\bintegrity\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""",
    re.IGNORECASE,
)

# Match CSS url(/...)
_CSS_URL_RE = re.compile(
    r"""(?P<fn>url\(\s*)(?P<quote>["']?)(?P<path>/(?!/)(?:[^)"']|\\[)"'])+)(?P=quote)(?P<end>\s*\))""",
    re.IGNORECASE,
)

# Match CSS @import "/..." or @import '/...'
_CSS_IMPORT_RE = re.compile(
    r"""(?P<prefix>@import\s+)(?P<quote>["'])(?P<path>/(?!/).*?)(?P=quote)""",
    re.IGNORECASE,
)

# Match explicit static-directory ES module imports inside JS bundles (e.g. import("/assets/foo.js"), ComfyUI "/scripts/", "/extensions/")
_JS_STATIC_IMPORT_RE = re.compile(
    r"""(?P<prefix>(?:\bfrom|\bimport)\s*\(?\s*)(?P<quote>["'])"""
    r"""(?P<path>/(?:assets|static|_next|_nuxt|chunks|scripts|extensions|lib|js|css|fonts|web)/[^"'\\]+)(?P=quote)"""
)

_HEAD_OPEN_RE = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
_FIRST_SCRIPT_RE = re.compile(r"<script\b", re.IGNORECASE)
_SET_COOKIE_PATH_RE = re.compile(r"(?i)(;\s*path\s*=\s*)([^;]*)")


def _normalize_prefix(prefix_path: str) -> str:
    clean = "/" + prefix_path.strip("/")
    return "" if clean == "/" else clean


def _already_prefixed(path: str, prefix: str) -> bool:
    if not prefix:
        return True
    return path == prefix or path.startswith(prefix + "/")


def _rewrite_root_path(path: str, prefix: str) -> str:
    if not prefix or not path.startswith("/") or path.startswith("//"):
        return path
    if _already_prefixed(path, prefix):
        return path
    return prefix + path


def media_type_base(content_type: str | None) -> str:
    if not content_type:
        return ""
    return content_type.split(";", 1)[0].strip().lower()


def is_rewritable_media_type(content_type: str | None) -> bool:
    base = media_type_base(content_type)
    return (
        base in _HTML_CONTENT_TYPES
        or base in _CSS_CONTENT_TYPES
        or base in _JS_CONTENT_TYPES
        or base in _MANIFEST_CONTENT_TYPES
    )


def is_manifest_request(content_type: str | None, subpath: str = "") -> bool:
    """Detect Web App Manifest responses served as application/manifest+json or manifest*.json."""
    base = media_type_base(content_type)
    if base in _MANIFEST_CONTENT_TYPES:
        return True
    if base == "application/json":
        filename = subpath.rsplit("/", 1)[-1].lower()
        if filename.endswith(".webmanifest") or ("manifest" in filename and filename.endswith(".json")):
            return True
    return False


def normalize_host_port(raw_host: str | None, scheme: str = "") -> str:
    """Normalize host[:port], stripping default ports (:80 for http, :443 for https)."""
    host = (raw_host or "").split(",", 1)[0].strip().lower()
    if not host:
        return ""
    low_scheme = scheme.lower()
    if low_scheme == "https" and host.endswith(":443"):
        return host[:-4]
    if low_scheme == "http" and host.endswith(":80"):
        return host[:-3]
    return host


def build_external_host_set(
    host_header: str | None,
    forwarded_host_header: str | None = None,
    scheme: str = "",
) -> set[str]:
    """Collect normalized host[:port] variants identifying the proxy's own external origin."""
    hosts: set[str] = set()
    for raw in (forwarded_host_header, host_header):
        item = (raw or "").split(",", 1)[0].strip().lower()
        if not item:
            continue
        hosts.add(item)
        if scheme:
            hosts.add(normalize_host_port(item, scheme))
        hosts.add(normalize_host_port(item, "https"))
        hosts.add(normalize_host_port(item, "http"))
    hosts.discard("")
    return hosts


def origin_matches_hosts(url_or_origin: str | None, external_hosts: set[str]) -> bool:
    """Return True if the given Origin/Referer URL targets one of external_hosts."""
    if not url_or_origin or not external_hosts:
        return False
    parsed = urlsplit(url_or_origin.strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False
    raw_netloc = parsed.netloc.lower()
    norm_netloc = normalize_host_port(raw_netloc, parsed.scheme)
    return raw_netloc in external_hosts or norm_netloc in external_hosts


def rewrite_upstream_origin(
    origin: str | None,
    external_hosts: set[str],
    local_port: int,
) -> tuple[str | None, str | None]:
    """Rewrite same-origin Origin header to http://127.0.0.1:<local_port> for upstream CSRF/CORS checks.

    Returns (origin_to_forward, matched_client_origin). Genuine cross-site origins are left untouched.
    """
    if not origin or not origin.strip():
        return None, None
    clean = origin.strip()
    if origin_matches_hosts(clean, external_hosts):
        return f"http://127.0.0.1:{local_port}", clean.rstrip("/")
    return clean, None


def rewrite_upstream_referer(
    referer: str | None,
    external_hosts: set[str],
    prefix_path: str,
    local_port: int,
) -> str | None:
    """Rewrite same-origin Referer header to match upstream loopback host and strip sub-path prefix."""
    if not referer or not referer.strip():
        return None
    clean = referer.strip()
    if not origin_matches_hosts(clean, external_hosts):
        return clean
    parsed = urlsplit(clean)
    path = parsed.path or "/"
    prefix = _normalize_prefix(prefix_path)
    if prefix:
        if path == prefix:
            path = "/"
        elif path.startswith(prefix + "/"):
            path = path[len(prefix) :]
    rebuilt = f"http://127.0.0.1:{local_port}{path}"
    if parsed.query:
        rebuilt += f"?{parsed.query}"
    if parsed.fragment:
        rebuilt += f"#{parsed.fragment}"
    return rebuilt


def rewrite_access_control_allow_origin(
    header_val: str,
    upstream_origin: str,
    client_origin: str | None,
) -> str:
    """Map upstream's echoed loopback Access-Control-Allow-Origin back to the browser's external Origin."""
    if client_origin and header_val.strip().rstrip("/") == upstream_origin:
        return client_origin
    return header_val


def rewrite_location_header(location: str, prefix_path: str, local_port: int) -> str:
    """Rewrite upstream Location header for both sub-path and subdomain proxying."""
    prefix = _normalize_prefix(prefix_path)
    val = location.strip()
    if not val:
        return location

    # Rewrite upstream loopback absolute redirects (http://127.0.0.1:<port>/foo or localhost:<port>/foo)
    parsed = urlsplit(val)
    if parsed.scheme in ("http", "https") and parsed.hostname in ("127.0.0.1", "localhost"):
        if parsed.port == local_port:
            path = parsed.path or "/"
            if prefix:
                path = _rewrite_root_path(path, prefix)
            out = path
            if parsed.query:
                out += f"?{parsed.query}"
            if parsed.fragment:
                out += f"#{parsed.fragment}"
            return out
        return location

    # Rewrite root-relative redirect (/login -> /p/slug/login) when in sub-path mode
    if prefix and val.startswith("/") and not val.startswith("//"):
        return _rewrite_root_path(val, prefix)

    return location


def rewrite_set_cookie_header(header_val: str, prefix_path: str) -> str:
    """Scope upstream Set-Cookie Path=/ to the sub-path proxy prefix."""
    prefix = _normalize_prefix(prefix_path)
    if not prefix:
        return header_val
    scoped_path = prefix + "/"

    def _repl(m: re.Match[str]) -> str:
        cur = m.group(2).strip()
        if not cur or cur == "/":
            return f"{m.group(1)}{scoped_path}"
        if cur.startswith("/") and not _already_prefixed(cur, prefix):
            return f"{m.group(1)}{prefix}{cur}"
        return m.group(0)

    if _SET_COOKIE_PATH_RE.search(header_val):
        return _SET_COOKIE_PATH_RE.sub(_repl, header_val, count=1)
    return f"{header_val}; Path={scoped_path}"


def filter_upstream_cookie_header(cookie_header: str | None, panel_cookie_name: str) -> str | None:
    """Strip Colab Hub's own session cookie while preserving upstream application cookies."""
    if not cookie_header:
        return None
    kept: list[str] = []
    for part in cookie_header.split(";"):
        item = part.strip()
        if not item:
            continue
        name = item.split("=", 1)[0].strip()
        if name == panel_cookie_name:
            continue
        kept.append(item)
    return "; ".join(kept) if kept else None


def build_proxy_runtime_shim(prefix_path: str) -> str:
    """Build an inline <script> shim that rewrites runtime root-relative API/asset URLs under prefix_path."""
    prefix = _normalize_prefix(prefix_path)
    if not prefix:
        return ""
    # Escape </script> defensively even though prefix only allows [a-zA-Z0-9_-]
    prefix_js = json.dumps(prefix).replace("</", "<\\/")
    return (
        '<script data-colab-hub-proxy-shim="1">'
        "(function(){"
        "if(window.__COLAB_HUB_PROXY_PREFIX__)return;"
        f"var P={prefix_js};"
        "window.__COLAB_HUB_PROXY_PREFIX__=P;"
        "var ORIGIN=window.location.origin;"
        "function rw(u){"
        'if(typeof u!=="string"||!u)return u;'
        'if(u.charAt(0)==="/"&&u.charAt(1)!=="/"){'
        'if(u===P||u.indexOf(P+"/")===0)return u;'
        "return P+u;"
        "}"
        'if(u.indexOf(ORIGIN+"/")===0){'
        "var p=u.slice(ORIGIN.length);"
        'if(p===P||p.indexOf(P+"/")===0)return u;'
        "return ORIGIN+P+p;"
        "}"
        'if(/^wss?:\\/\\//i.test(u)){'
        "try{"
        "var x=new URL(u);"
        "if(x.host===window.location.host){"
        'if(x.pathname!==P&&x.pathname.indexOf(P+"/")!==0){'
        "x.pathname=P+x.pathname;"
        "return x.toString();"
        "}"
        "}"
        "}catch(_){}"
        "}"
        "return u;"
        "}"
        'if(typeof window.fetch==="function"){'
        "var origFetch=window.fetch;"
        "window.fetch=function(input,init){"
        'if(typeof input==="string"){input=rw(input);}'
        "else if(input instanceof URL){input=new URL(rw(input.toString()));}"
        'else if(typeof Request!=="undefined"&&input instanceof Request){'
        "var nu=rw(input.url);"
        "if(nu!==input.url){try{input=new Request(nu,input);}catch(_){}}"
        "}"
        "return origFetch.call(this,input,init);"
        "};"
        "}"
        'if(typeof XMLHttpRequest!=="undefined"){'
        "var origOpen=XMLHttpRequest.prototype.open;"
        "XMLHttpRequest.prototype.open=function(method,url){"
        "var args=Array.prototype.slice.call(arguments);"
        'if(typeof url==="string")args[1]=rw(url);'
        "else if(url instanceof URL)args[1]=rw(url.toString());"
        "return origOpen.apply(this,args);"
        "};"
        "}"
        'if(typeof window.WebSocket==="function"){'
        "var OrigWS=window.WebSocket;"
        "var PatchedWS=function(url,protocols){"
        'var nu=typeof url==="string"?rw(url):(url instanceof URL?rw(url.toString()):url);'
        "return arguments.length>1?new OrigWS(nu,protocols):new OrigWS(nu);"
        "};"
        "PatchedWS.prototype=OrigWS.prototype;"
        "PatchedWS.CONNECTING=OrigWS.CONNECTING;"
        "PatchedWS.OPEN=OrigWS.OPEN;"
        "PatchedWS.CLOSING=OrigWS.CLOSING;"
        "PatchedWS.CLOSED=OrigWS.CLOSED;"
        "window.WebSocket=PatchedWS;"
        "}"
        'if(typeof window.EventSource==="function"){'
        "var OrigES=window.EventSource;"
        "var PatchedES=function(url,conf){"
        'var nu=typeof url==="string"?rw(url):(url instanceof URL?rw(url.toString()):url);'
        "return arguments.length>1?new OrigES(nu,conf):new OrigES(nu);"
        "};"
        "PatchedES.prototype=OrigES.prototype;"
        "PatchedES.CONNECTING=OrigES.CONNECTING;"
        "PatchedES.OPEN=OrigES.OPEN;"
        "PatchedES.CLOSED=OrigES.CLOSED;"
        "window.EventSource=PatchedES;"
        "}"
        'if(typeof window.Worker==="function"){'
        "var OrigWorker=window.Worker;"
        "var PatchedWorker=function(url,opts){"
        'var nu=typeof url==="string"?rw(url):(url instanceof URL?rw(url.toString()):url);'
        "return arguments.length>1?new OrigWorker(nu,opts):new OrigWorker(nu);"
        "};"
        "PatchedWorker.prototype=OrigWorker.prototype;"
        "window.Worker=PatchedWorker;"
        "}"
        "var origSetAttr=Element.prototype.setAttribute;"
        "Element.prototype.setAttribute=function(name,value){"
        'if(typeof name==="string"&&typeof value==="string"){'
        "var ln=name.toLowerCase();"
        'if((ln==="src"||ln==="href"||ln==="action"||ln==="poster")&&'
        '(this.tagName==="SCRIPT"||this.tagName==="LINK"||this.tagName==="IMG"||'
        'this.tagName==="SOURCE"||this.tagName==="VIDEO"||this.tagName==="AUDIO"||'
        'this.tagName==="IFRAME"||this.tagName==="FORM")){'
        "value=rw(value);"
        "}"
        "}"
        "return origSetAttr.call(this,name,value);"
        "};"
        "function patchProp(Proto,prop){"
        "if(!Proto)return;"
        "var d=Object.getOwnPropertyDescriptor(Proto,prop);"
        "if(d&&d.set&&d.configurable){"
        "Object.defineProperty(Proto,prop,{"
        "configurable:true,enumerable:d.enumerable,get:d.get,"
        'set:function(v){d.set.call(this,typeof v==="string"?rw(v):v);}'
        "});"
        "}"
        "}"
        'patchProp(window.HTMLScriptElement&&HTMLScriptElement.prototype,"src");'
        'patchProp(window.HTMLLinkElement&&HTMLLinkElement.prototype,"href");'
        'patchProp(window.HTMLImageElement&&HTMLImageElement.prototype,"src");'
        'patchProp(window.HTMLSourceElement&&HTMLSourceElement.prototype,"src");'
        'patchProp(window.HTMLIFrameElement&&HTMLIFrameElement.prototype,"src");'
        "if(window.history){"
        '["pushState","replaceState"].forEach(function(fn){'
        "var orig=window.history[fn];"
        'if(typeof orig==="function"){'
        "window.history[fn]=function(s,t,u){"
        'if(typeof u==="string")u=rw(u);'
        "else if(u instanceof URL)u=rw(u.toString());"
        "return orig.call(this,s,t,u);"
        "};"
        "}"
        "});"
        "}"
        'if(window.navigator&&typeof window.navigator.sendBeacon==="function"){'
        "var origBeacon=window.navigator.sendBeacon.bind(window.navigator);"
        "window.navigator.sendBeacon=function(u,d){"
        'if(typeof u==="string")u=rw(u);'
        "else if(u instanceof URL)u=rw(u.toString());"
        "return origBeacon(u,d);"
        "};"
        "}"
        "})();"
        "</script>"
    )


def rewrite_css(css_text: str, prefix_path: str) -> str:
    prefix = _normalize_prefix(prefix_path)
    if not prefix:
        return css_text

    def _repl_url(m: re.Match[str]) -> str:
        path = m.group("path")
        new_path = _rewrite_root_path(path, prefix)
        return f"{m.group('fn')}{m.group('quote')}{new_path}{m.group('quote')}{m.group('end')}"

    def _repl_import(m: re.Match[str]) -> str:
        path = m.group("path")
        new_path = _rewrite_root_path(path, prefix)
        return f"{m.group('prefix')}{m.group('quote')}{new_path}{m.group('quote')}"

    out = _CSS_URL_RE.sub(_repl_url, css_text)
    out = _CSS_IMPORT_RE.sub(_repl_import, out)
    return out


def rewrite_js(js_text: str, prefix_path: str) -> str:
    prefix = _normalize_prefix(prefix_path)
    if not prefix:
        return js_text

    def _repl(m: re.Match[str]) -> str:
        new_path = _rewrite_root_path(m.group("path"), prefix)
        return f"{m.group('prefix')}{m.group('quote')}{new_path}{m.group('quote')}"

    return _JS_STATIC_IMPORT_RE.sub(_repl, js_text)


def rewrite_html(html_text: str, prefix_path: str) -> str:
    prefix = _normalize_prefix(prefix_path)
    if not prefix:
        return html_text

    # 1. Rewrite href/src/action/poster/data-src/data-href="/..."
    def _repl_attr(m: re.Match[str]) -> str:
        if m.group("quote") is not None:
            new_val = _rewrite_root_path(m.group("qval"), prefix)
            return f"{m.group('prefix')}{m.group('quote')}{new_val}{m.group('quote')}"
        new_val = _rewrite_root_path(m.group("uval"), prefix)
        return f"{m.group('prefix')}{new_val}"

    out = _HTML_ATTR_RE.sub(_repl_attr, html_text)

    # 2. Rewrite srcset="/a.png 1x, /b.png 2x"
    def _repl_srcset(m: re.Match[str]) -> str:
        items = []
        for entry in m.group("val").split(","):
            stripped = entry.strip()
            if not stripped:
                continue
            parts = stripped.split(None, 1)
            url_part = _rewrite_root_path(parts[0], prefix)
            items.append(f"{url_part} {parts[1]}" if len(parts) > 1 else url_part)
        return f"{m.group('prefix')}{m.group('quote')}{', '.join(items)}{m.group('quote')}"

    out = _HTML_SRCSET_RE.sub(_repl_srcset, out)

    # 3. Rewrite inline <style>...</style> url(/...)
    out = _HTML_STYLE_BLOCK_RE.sub(
        lambda m: f"{m.group('open')}{rewrite_css(m.group('body'), prefix)}{m.group('close')}",
        out,
    )

    # 4. Strip SRI integrity="..." on tags pointing to rewritten prefix assets so modified CSS/JS isn't blocked
    out = re.sub(
        r"""<(?:script|link)\b[^>]*>""",
        lambda m: _INTEGRITY_ATTR_RE.sub("", m.group(0)) if prefix in m.group(0) else m.group(0),
        out,
        flags=re.IGNORECASE,
    )

    # 5. Inject runtime proxy shim as early as possible in <head>
    if 'data-colab-hub-proxy-shim="1"' not in out:
        shim = build_proxy_runtime_shim(prefix)
        head_match = _HEAD_OPEN_RE.search(out)
        if head_match:
            pos = head_match.end()
            out = out[:pos] + shim + out[pos:]
        else:
            script_match = _FIRST_SCRIPT_RE.search(out)
            if script_match:
                pos = script_match.start()
                out = out[:pos] + shim + out[pos:]
            else:
                out = shim + out

    return out


def rewrite_manifest_json(manifest_text: str, prefix_path: str) -> str:
    """Rewrite root-relative URLs inside a Web App Manifest JSON."""
    prefix = _normalize_prefix(prefix_path)
    if not prefix:
        return manifest_text
    try:
        data = json.loads(manifest_text)
    except (json.JSONDecodeError, TypeError):
        return manifest_text
    if not isinstance(data, dict):
        return manifest_text

    def _rw_field(obj: dict, key: str) -> None:
        val = obj.get(key)
        if isinstance(val, str):
            obj[key] = _rewrite_root_path(val, prefix)

    for key in ("start_url", "scope", "id"):
        _rw_field(data, key)

    for list_key in ("icons", "screenshots"):
        items = data.get(list_key)
        if isinstance(items, list):
            for entry in items:
                if isinstance(entry, dict):
                    _rw_field(entry, "src")

    shortcuts = data.get("shortcuts")
    if isinstance(shortcuts, list):
        for sc in shortcuts:
            if isinstance(sc, dict):
                _rw_field(sc, "url")
                sc_icons = sc.get("icons")
                if isinstance(sc_icons, list):
                    for ic in sc_icons:
                        if isinstance(ic, dict):
                            _rw_field(ic, "src")

    return json.dumps(data, ensure_ascii=False)


def rewrite_response_body(
    body: bytes,
    content_type: str | None,
    prefix_path: str,
    *,
    subpath: str = "",
) -> bytes:
    """Rewrite a buffered response body for sub-path proxying."""
    prefix = _normalize_prefix(prefix_path)
    if not prefix or not body:
        return body

    base = media_type_base(content_type)
    encoding = "utf-8"
    if content_type and "charset=" in content_type.lower():
        try:
            charset = content_type.lower().split("charset=", 1)[1].split(";", 1)[0].strip().strip('"\'')
            if charset:
                encoding = charset
        except Exception:
            encoding = "utf-8"

    try:
        text = body.decode(encoding, errors="replace")
    except LookupError:
        encoding = "utf-8"
        text = body.decode("utf-8", errors="replace")

    if base in _HTML_CONTENT_TYPES:
        rewritten = rewrite_html(text, prefix)
    elif base in _CSS_CONTENT_TYPES:
        rewritten = rewrite_css(text, prefix)
    elif base in _JS_CONTENT_TYPES:
        rewritten = rewrite_js(text, prefix)
    elif is_manifest_request(content_type, subpath):
        rewritten = rewrite_manifest_json(text, prefix)
    else:
        return body

    return rewritten.encode(encoding, errors="replace")
