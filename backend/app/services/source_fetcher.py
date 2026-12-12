"""On-demand GitHub & Google Drive template viewer and one-click session runner (no standalone template library)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
from typing import Any
from urllib.parse import urlparse

import httpx
import nbformat
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_session_factory
from app.models import CodeTemplate, JobRun, SessionMeta, utcnow
from app.services.colab_manager import colab_manager
from app.services.demo_backend import demo_store
from app.services.log_parser import parse_log_analysis
from app.services.runtime_exec import runtime_executor
from app.services.settings_service import get_setting
from app.services.vm_ops import (
    list_vm_files,
    read_vm_file_bytes,
    tail_vm_log,
    upload_vm_file,
)
from app.services.webhook_service import dispatch_webhook_event
from app.services.ws_hub import event_hub

logger = logging.getLogger("colab-hub.sources")

_TOKEN_QUERY_RE = re.compile(r"(colab-runtime-proxy-token=)[^&\s\"']+", re.IGNORECASE)


def _redact_error(exc: Exception) -> str:
    return _TOKEN_QUERY_RE.sub(r"\1[REDACTED]", str(exc))


_PARAM_LINE_RE = re.compile(
    r"^(?P<name>[a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*(?P<value>.+?)\s*#\s*@param\b(?P<meta>.*)$"
)
_GH_REPO_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/(?P<owner>[^/]+)/(?P<repo>[^/?#]+?)(?:\.git)?(?:/(?:tree|blob)/(?P<ref>[^/]+)(?:/(?P<path>.*))?)?$"
)
_COLAB_GH_RE = re.compile(
    r"^https?://colab\.research\.google\.com/github/(?P<owner>[^/]+)/(?P<repo>[^/]+)/blob/(?P<ref>[^/]+)/(?P<path>.+)$"
)
_DRIVE_ID_PATTERNS = (
    re.compile(r"colab\.research\.google\.com/drive/([a-zA-Z0-9_-]{10,})"),
    re.compile(r"drive\.google\.com/file/d/([a-zA-Z0-9_-]{10,})"),
    re.compile(r"drive\.google\.com/open\?id=([a-zA-Z0-9_-]{10,})"),
    re.compile(r"drive\.google\.com/uc\?[^#]*\bid=([a-zA-Z0-9_-]{10,})"),
)

# Detached headless Notebook executor script deployed on the Colab VM
_NB_JOB_WORKER_PY = r'''
import ast, json, os, re, sys, time
import nbformat
from nbclient import NotebookClient
from nbconvert import HTMLExporter

JOB_DIR = sys.argv[1]
NB_PATH = sys.argv[2]
PARAMS_PATH = sys.argv[3]
LOG_PATH = os.path.join(JOB_DIR, "run.log")
STATUS_PATH = os.path.join(JOB_DIR, "status.json")
OUT_DIR = os.path.join(JOB_DIR, "outputs")
os.makedirs(OUT_DIR, exist_ok=True)

def write_status(state, **extra):
    payload = {"state": state, "updated_at": time.time(), **extra}
    tmp = STATUS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    os.replace(tmp, STATUS_PATH)

def log(msg):
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(msg)
        if not msg.endswith("\n"):
            f.write("\n")
        f.flush()

def inject_params(nb, params):
    if not params:
        return
    remaining = dict(params)
    param_re = re.compile(r"^([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*(.+?)(\s*#\s*@param.*)$")
    for cell in nb.cells:
        if cell.cell_type != "code":
            continue
        new_lines = []
        changed = False
        for line in cell.source.splitlines():
            m = param_re.match(line)
            if m and m.group(1) in remaining:
                name = m.group(1)
                val_repr = repr(remaining.pop(name))
                new_lines.append(f"{name} = {val_repr}{m.group(3)}")
                changed = True
            else:
                new_lines.append(line)
        if changed:
            cell.source = "\n".join(new_lines)
    if remaining:
        lines = [f"{k} = {repr(v)}" for k, v in remaining.items() if k.isidentifier()]
        if lines:
            inj = nbformat.v4.new_code_cell("\n".join(lines))
            inj.metadata["tags"] = ["injected-parameters"]
            nb.cells.insert(0, inj)

class StreamingClient(NotebookClient):
    def process_message(self, msg, cell, cell_index):
        out = super().process_message(msg, cell, cell_index)
        mtype = msg.get("msg_type")
        content = msg.get("content") or {}
        if mtype == "stream":
            log(content.get("text", ""))
        elif mtype == "error":
            log(f"{content.get('ename')}: {content.get('evalue')}")
        elif mtype == "execute_result":
            txt = (content.get("data") or {}).get("text/plain")
            if txt:
                log(str(txt)[:1000])
        return out

try:
    write_status("running", cell=0)
    nb = nbformat.read(NB_PATH, as_version=4)
    params = json.load(open(PARAMS_PATH, encoding="utf-8")) if os.path.exists(PARAMS_PATH) else {}
    inject_params(nb, params)
    base_name = os.path.splitext(os.path.basename(NB_PATH))[0]
    exec_nb_path = os.path.join(OUT_DIR, f"{base_name}.executed.ipynb")
    html_path = os.path.join(OUT_DIR, f"{base_name}.html")

    client = StreamingClient(nb, timeout=None, startup_timeout=180, kernel_name="python3", resources={"metadata": {"path": "/content"}})
    log(f"[colab-hub] Starting notebook {os.path.basename(NB_PATH)} ({len(nb.cells)} cells)")
    with client.setup_kernel():
        for idx, cell in enumerate(nb.cells):
            write_status("running", cell=idx + 1, total_cells=len(nb.cells))
            if cell.cell_type == "code" and cell.source.strip():
                log(f"\n--- Cell {idx + 1}/{len(nb.cells)} ---")
                client.execute_cell(cell, idx)
            nbformat.write(nb, exec_nb_path)

    exporter = HTMLExporter()
    html_body, _ = exporter.from_notebook_node(nb)
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_body)

    outputs = [exec_nb_path, html_path]
    log("[colab-hub] Notebook completed successfully.")
    write_status("completed", outputs=outputs)
except Exception as exc:
    log(f"[colab-hub] Notebook failed: {exc}")
    write_status("failed", error=str(exc))
    sys.exit(1)
'''


def detect_file_kind(filename: str) -> str:
    low = filename.lower()
    if low.endswith(".ipynb"):
        return "notebook"
    if low.endswith(".sh") or low.endswith(".bash"):
        return "shell"
    if low.endswith(".py"):
        return "python"
    if low.endswith("requirements.txt") or low.endswith(".txt"):
        return "setup"
    return "text"


def build_notebook_json(cells: list[dict[str, Any]]) -> str:
    """Build a valid nbformat v4 .ipynb JSON string from a list of {cell_type, source} dicts."""
    nb = nbformat.v4.new_notebook()
    nb.metadata["kernelspec"] = {
        "display_name": "Python 3",
        "language": "python",
        "name": "python3",
    }
    nb.metadata["language_info"] = {"name": "python"}
    nb_cells = []
    for item in cells:
        ctype = str(item.get("cell_type") or "code").strip().lower()
        src = str(item.get("source") or "")
        if ctype == "markdown":
            nb_cells.append(nbformat.v4.new_markdown_cell(src))
        else:
            nb_cells.append(nbformat.v4.new_code_cell(src))
    if not nb_cells:
        nb_cells.append(nbformat.v4.new_code_cell(""))
    nb.cells = nb_cells
    return nbformat.writes(nb)


def extract_notebook_preview(raw_text: str) -> dict[str, Any]:
    nb = nbformat.reads(raw_text, as_version=4)
    cells = []
    params: list[dict[str, Any]] = []
    for idx, cell in enumerate(nb.cells):
        src = cell.source if isinstance(cell.source, str) else "".join(cell.source)
        cells.append(
            {
                "index": idx,
                "cell_type": cell.cell_type,
                "source": src[:8000],
            }
        )
        if cell.cell_type == "code":
            for line in src.splitlines():
                m = _PARAM_LINE_RE.match(line.strip())
                if m:
                    params.append(
                        {
                            "name": m.group("name"),
                            "default": m.group("value").strip(),
                            "meta": m.group("meta").strip(),
                        }
                    )
    return {
        "cell_count": len(nb.cells),
        "cells": cells[:80],
        "parameters": params,
    }


def rewrite_source_url(url: str) -> tuple[str, str, str]:
    """Return (source_type, download_url, inferred_filename)."""
    u = url.strip()
    m_cgh = _COLAB_GH_RE.match(u)
    if m_cgh:
        raw = f"https://raw.githubusercontent.com/{m_cgh.group('owner')}/{m_cgh.group('repo')}/{m_cgh.group('ref')}/{m_cgh.group('path')}"
        return "github", raw, m_cgh.group("path").split("/")[-1]

    m_gh = _GH_REPO_RE.match(u)
    if m_gh and m_gh.group("path"):
        raw = f"https://raw.githubusercontent.com/{m_gh.group('owner')}/{m_gh.group('repo')}/{m_gh.group('ref')}/{m_gh.group('path')}"
        return "github", raw, m_gh.group("path").split("/")[-1]

    if "raw.githubusercontent.com/" in u:
        return "github", u, urlparse(u).path.split("/")[-1] or "script.py"

    for pat in _DRIVE_ID_PATTERNS:
        m = pat.search(u)
        if m:
            fid = m.group(1)
            return "drive_url", f"https://drive.google.com/uc?export=download&id={fid}", f"drive_{fid}.ipynb"

    parsed = urlparse(u)
    if parsed.scheme != "https":
        raise ValueError("Only https:// GitHub or Google Drive URLs are supported")
    return "github", u, parsed.path.split("/")[-1] or "file.txt"


async def _github_headers(db: AsyncSession) -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "colab-hub/0.1"}
    pat = await get_setting(db, "github_pat", None)
    if pat:
        headers["Authorization"] = f"Bearer {pat}"
    return headers


async def browse_github_repo(
    db: AsyncSession,
    *,
    repo_or_url: str,
    path: str = "",
    ref: str | None = None,
) -> dict[str, Any]:
    raw_in = repo_or_url.strip().rstrip("/")
    owner = ""
    repo = ""
    target_path = path.strip("/")
    target_ref = ref

    m = _GH_REPO_RE.match(raw_in)
    if m:
        owner = m.group("owner")
        repo = m.group("repo")
        target_ref = target_ref or m.group("ref")
        if not target_path and m.group("path"):
            target_path = m.group("path").strip("/")
    elif "/" in raw_in and not raw_in.startswith("http"):
        parts = raw_in.split("/", 1)
        owner, repo = parts[0].strip(), parts[1].strip()
    else:
        raise ValueError("Please provide owner/repo or a https://github.com/owner/repo URL")

    api_url = f"https://api.github.com/repos/{owner}/{repo}/contents/{target_path}"
    params = {"ref": target_ref} if target_ref else {}
    headers = await _github_headers(db)

    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as hc:
        r = await hc.get(api_url, headers=headers, params=params)
        if r.status_code == 404:
            raise FileNotFoundError(f"GitHub path not found: {owner}/{repo}/{target_path}")
        if r.status_code == 403:
            raise RuntimeError("GitHub API rate limit or private repo access denied (configure GitHub PAT in Settings).")
        r.raise_for_status()
        data = r.json()

    entries = data if isinstance(data, list) else [data]
    items = []
    for e in entries:
        etype = "directory" if e.get("type") == "dir" else "file"
        name = e.get("name", "")
        items.append(
            {
                "name": name,
                "path": e.get("path", ""),
                "type": etype,
                "size": int(e.get("size") or 0),
                "kind": "directory" if etype == "directory" else detect_file_kind(name),
                "html_url": e.get("html_url"),
                "download_url": e.get("download_url"),
            }
        )
    items.sort(key=lambda x: (x["type"] != "directory", x["name"].lower()))
    return {
        "owner": owner,
        "repo": repo,
        "ref": target_ref or "HEAD",
        "path": target_path,
        "items": items,
    }


async def browse_drive_mounted(db: AsyncSession, endpoint: str, path: str = "content/drive/MyDrive") -> dict[str, Any]:
    res = await list_vm_files(db, endpoint, path)
    for item in res["items"]:
        item["kind"] = "directory" if item["type"] == "directory" else detect_file_kind(item["name"])
    return res


async def fetch_source_preview(
    db: AsyncSession,
    *,
    source_type: str,
    source_ref: str,
    endpoint: str | None = None,
) -> dict[str, Any]:
    """Fetch & preview a local template, notebook, python script, shell script, or requirements file."""
    if source_type == "local_template":
        tpl = await db.get(CodeTemplate, source_ref)
        if tpl is None:
            raise FileNotFoundError(f"Local template '{source_ref}' not found")
        text = tpl.content or ""
        kind = tpl.kind if tpl.kind in ("notebook", "python", "shell") else detect_file_kind(tpl.filename)
        result: dict[str, Any] = {
            "source_type": "local_template",
            "source_ref": tpl.id,
            "template_id": tpl.id,
            "name": tpl.name,
            "description": tpl.description,
            "filename": tpl.filename,
            "kind": kind,
            "size": len(text.encode("utf-8")),
            "content": text,
            "default_parameters": tpl.default_parameters or {},
            "setup_script_ref": tpl.setup_script_ref,
            "colab_links": tpl.colab_links or {},
        }
        if kind == "notebook":
            result["notebook"] = extract_notebook_preview(text)
        return result

    if source_type == "drive_mount":
        if not endpoint:
            raise ValueError("endpoint is required to preview a mounted Google Drive file")
        name, _, raw = await read_vm_file_bytes(db, endpoint, source_ref, max_bytes=4 * 1024 * 1024)
        text = raw.decode("utf-8", errors="replace")
        kind = detect_file_kind(name)
        result: dict[str, Any] = {
            "source_type": "drive_mount",
            "source_ref": source_ref,
            "endpoint": endpoint,
            "filename": name,
            "kind": kind,
            "size": len(raw),
            "content": text[:100000],
        }
        if kind == "notebook":
            result["notebook"] = extract_notebook_preview(text)
        return result

    inferred_type, dl_url, filename = rewrite_source_url(source_ref)
    headers = await _github_headers(db) if inferred_type == "github" else {"User-Agent": "colab-hub/0.1"}

    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as hc:
        r = await hc.get(dl_url, headers=headers)
        r.raise_for_status()
        content_type = (r.headers.get("content-type") or "").lower()
        text = r.text
        if inferred_type == "drive_url" and "text/html" in content_type and "<html" in text[:500].lower():
            raise RuntimeError(
                "Google Drive 返回了登录/确认网页而非原始文件。请将该文件设为“知道链接的任何人可查看”，"
                "或者挂载 Google Drive 后直接从“已挂载 Drive 目录”选择。"
            )
        cd = r.headers.get("content-disposition") or ""
        m_fn = re.search(r'filename="?([^";]+)"?', cd)
        if m_fn:
            filename = m_fn.group(1).strip()

    kind = detect_file_kind(filename)
    if kind == "text" and text.lstrip().startswith('{"cells"') or '"nbformat"' in text[:500]:
        kind = "notebook"
        if not filename.endswith(".ipynb"):
            filename = filename + ".ipynb"

    result = {
        "source_type": inferred_type,
        "source_ref": source_ref,
        "download_url": dl_url,
        "filename": filename,
        "kind": kind,
        "size": len(text.encode("utf-8")),
        "content": text[:100000],
    }
    if kind == "notebook":
        result["notebook"] = extract_notebook_preview(text)
    return result


async def launch_reuse_job(
    db: AsyncSession,
    *,
    source_type: str,
    source_ref: str,
    source_endpoint: str | None = None,
    target_endpoint: str | None = None,
    create_session_payload: dict[str, Any] | None = None,
    setup_script_type: str | None = None,
    setup_script_ref: str | None = None,
    parameters: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> JobRun:
    # 1. Fetch primary source content on demand
    preview = await fetch_source_preview(
        db,
        source_type=source_type,
        source_ref=source_ref,
        endpoint=source_endpoint or target_endpoint,
    )
    kind = preview["kind"]
    if kind not in ("notebook", "python", "shell"):
        kind = "shell" if preview["filename"].endswith(".sh") else "python"

    setup_preview: dict[str, Any] | None = None
    if setup_script_ref:
        setup_preview = await fetch_source_preview(
            db,
            source_type=setup_script_type or source_type,
            source_ref=setup_script_ref,
            endpoint=source_endpoint or target_endpoint,
        )

    # 2. Resolve or provision target session
    meta: SessionMeta | None = None
    if target_endpoint:
        res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == target_endpoint))
        meta = res.scalar_one_or_none()
        if meta is None or meta.status == "stopped":
            raise ValueError(f"Target active session {target_endpoint} not found")
    elif create_session_payload:
        meta = await colab_manager.create_session(
            db,
            google_account_id=create_session_payload["google_account_id"],
            alias=create_session_payload.get("alias") or f"job-{preview['filename'].split('.')[0][:24]}",
            accelerator=create_session_payload.get("accelerator", "T4"),
            high_mem=bool(create_session_payload.get("high_mem", False)),
            min_vram_gb=int(create_session_payload.get("min_vram_gb", 0)),
            group_name=create_session_payload.get("group_name", "jobs"),
            tags=list(create_session_payload.get("tags") or ["reuse"]),
            owner_user_id=user_id,
        )
    else:
        raise ValueError("Provide either target_endpoint or create_session_payload")

    job = JobRun(
        endpoint=meta.endpoint,
        google_account_id=meta.google_account_id,
        source_type=preview["source_type"],
        source_ref=source_ref,
        kind=kind,
        setup_script_ref=setup_script_ref,
        parameters=parameters or {},
        status="queued",
        created_by_user_id=user_id,
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)

    asyncio.create_task(
        _execute_job_background(
            job_id=job.id,
            endpoint=meta.endpoint,
            filename=preview["filename"],
            content=preview["content"],
            kind=kind,
            setup_preview=setup_preview,
            parameters=parameters or {},
        ),
        name=f"job-{job.id[:8]}",
    )
    return job


async def _execute_job_background(
    *,
    job_id: str,
    endpoint: str,
    filename: str,
    content: str,
    kind: str,
    setup_preview: dict[str, Any] | None,
    parameters: dict[str, Any],
) -> None:
    factory = get_session_factory()
    job_dir_rel = f"content/colab_hub_jobs/{job_id[:8]}"
    log_rel = f"{job_dir_rel}/run.log"

    async with factory() as db:
        job = await db.get(JobRun, job_id)
        if job is None:
            return
        job.status = "installing" if setup_preview else "running"
        job.started_at = utcnow()
        job.remote_log_path = log_rel
        await db.commit()

    await event_hub.broadcast("job.update", {"job_id": job_id, "status": "running", "endpoint": endpoint})

    try:
        if settings.demo_mode:
            log_lines = [f"[colab-hub] Starting {kind} reuse job from {filename}"]
            if setup_preview:
                log_lines.append(f"[colab-hub] Running env setup: {setup_preview['filename']} ... OK")
            if parameters:
                log_lines.append(f"[colab-hub] Injected parameters: {json.dumps(parameters, ensure_ascii=False)}")
            log_lines.extend(
                [
                    "step 1/3 loss=0.9120 lr=0.0002",
                    "step 2/3 loss=0.5810 lr=0.0002",
                    " 100%|██████████| 3/3 [00:02<00:00, 1.50it/s] loss=0.3420 val_loss=0.3910",
                    "[colab-hub] Job completed successfully.",
                ]
            )
            demo_store.write_file(endpoint, log_rel, ("\n".join(log_lines) + "\n").encode("utf-8"))
            out_files = [log_rel]
            if kind == "notebook":
                exec_nb = f"{job_dir_rel}/outputs/{filename}.executed.ipynb"
                demo_store.write_file(endpoint, exec_nb, content.encode("utf-8"))
                out_files.append(exec_nb)
            parsed = parse_log_analysis("\n".join(log_lines))
            async with factory() as db:
                job = await db.get(JobRun, job_id)
                if job:
                    job.status = "completed"
                    job.progress_pct = 100.0
                    job.latest_metrics = parsed["latest_metrics"]
                    job.output_files = out_files
                    job.finished_at = utcnow()
                    await db.commit()
                    await dispatch_webhook_event(
                        db,
                        event_type="job.completed",
                        title=f"任务完成：{filename}",
                        message=f"在 {endpoint} 上成功执行完成。",
                        details={"job_id": job_id, "endpoint": endpoint, "metrics": parsed["latest_metrics"]},
                        dedup_key=f"job:{job_id}:completed",
                    )
            await event_hub.broadcast("job.update", {"job_id": job_id, "status": "completed", "endpoint": endpoint})
            return

        # Real Colab execution
        async with factory() as db:
            # 1. Upload source & optional setup script (upload_vm_file auto-creates job_dir_rel)
            q_job_dir = shlex.quote(f"/{job_dir_rel}")
            q_log = shlex.quote(f"/{log_rel}")
            q_src = shlex.quote(f"/{job_dir_rel}/{filename}")
            await upload_vm_file(db, endpoint, job_dir_rel, filename, content.encode("utf-8"))
            if setup_preview:
                setup_name = setup_preview["filename"]
                q_setup = shlex.quote(f"/{job_dir_rel}/{setup_name}")
                await upload_vm_file(db, endpoint, job_dir_rel, setup_name, setup_preview["content"].encode("utf-8"))
                if setup_name.lower().endswith(".txt"):
                    setup_cmd = f"pip install -q -r {q_setup} >> {q_log} 2>&1"
                else:
                    setup_cmd = f"bash {q_setup} >> {q_log} 2>&1"
                await runtime_executor.execute_code(db, endpoint, setup_cmd, kind="shell", timeout=600.0)

            job = await db.get(JobRun, job_id)
            if job:
                job.status = "running"
                await db.commit()

            # 2. Run primary workload
            if kind == "notebook":
                await upload_vm_file(db, endpoint, job_dir_rel, "worker.py", _NB_JOB_WORKER_PY.encode("utf-8"))
                await upload_vm_file(
                    db, endpoint, job_dir_rel, "params.json", json.dumps(parameters, ensure_ascii=False).encode("utf-8")
                )
                q_worker = shlex.quote(f"/{job_dir_rel}/worker.py")
                q_params = shlex.quote(f"/{job_dir_rel}/params.json")
                cmd = f"python3 -u {q_worker} {q_job_dir} {q_src} {q_params}"
            elif kind == "shell":
                cmd = f"bash {q_src} >> {q_log} 2>&1"
            else:
                env_prefix = " ".join(
                    f"{k}={shlex.quote(str(v))}" for k, v in parameters.items() if k.isidentifier()
                )
                cmd = f"{env_prefix} python3 -u {q_src} >> {q_log} 2>&1".strip()

            await runtime_executor.execute_code(db, endpoint, cmd, kind="shell", timeout=None)

            # 3. Parse final log & gather output files
            parsed = {}
            try:
                parsed = await tail_vm_log(db, endpoint, log_rel, lines=300)
            except Exception:
                pass

            out_files = [log_rel]
            if kind == "notebook":
                try:
                    out_listing = await list_vm_files(db, endpoint, f"{job_dir_rel}/outputs")
                    out_files.extend(i["path"] for i in out_listing["items"] if i["type"] == "file")
                except Exception:
                    pass

            job = await db.get(JobRun, job_id)
            if job:
                job.status = "completed"
                job.progress_pct = 100.0
                job.latest_metrics = parsed.get("latest_metrics") or {}
                job.output_files = out_files
                job.finished_at = utcnow()
                await db.commit()
                await dispatch_webhook_event(
                    db,
                    event_type="job.completed",
                    title=f"任务完成：{filename}",
                    message=f"在 {endpoint} 上成功执行完成。",
                    details={"job_id": job_id, "endpoint": endpoint, "metrics": job.latest_metrics},
                    dedup_key=f"job:{job_id}:completed",
                )
        await event_hub.broadcast("job.update", {"job_id": job_id, "status": "completed", "endpoint": endpoint})
    except Exception as exc:
        safe_err = _redact_error(exc)
        logger.warning("Job %s failed: %s", job_id, safe_err)
        async with factory() as db:
            job = await db.get(JobRun, job_id)
            if job:
                job.status = "failed"
                job.error_message = safe_err[:1000]
                job.finished_at = utcnow()
                await db.commit()
                await dispatch_webhook_event(
                    db,
                    event_type="job.failed",
                    title=f"任务失败：{filename}",
                    message=f"在 {endpoint} 上执行失败：{safe_err[:300]}",
                    details={"job_id": job_id, "endpoint": endpoint},
                    dedup_key=f"job:{job_id}:failed",
                )
        await event_hub.broadcast(
            "job.update", {"job_id": job_id, "status": "failed", "endpoint": endpoint, "error": safe_err[:300]}
        )
