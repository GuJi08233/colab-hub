"""Publish local templates as real Google Colab Notebooks in Google Drive (or mounted Drive)."""

from __future__ import annotations

import asyncio
import json
import logging
import posixpath
import uuid
from typing import Any
from urllib.parse import quote

import nbformat
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import CodeTemplate, GoogleAccount, utcnow
from app.services.colab_manager import colab_manager
from app.services.demo_backend import demo_store
from app.services.vm_ops import list_vm_files, upload_vm_file

logger = logging.getLogger("colab-hub.colab_notebook")

DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"
DRIVE_UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"
COLAB_MIME_TYPE = "application/vnd.google.colaboratory"
FOLDER_MIME_TYPE = "application/vnd.google-apps.folder"
DRIVE_SCOPES = frozenset(
    {
        "https://www.googleapis.com/auth/drive.file",
        "https://www.googleapis.com/auth/drive",
    }
)


def build_colab_drive_url(file_id: str) -> str:
    return f"https://colab.research.google.com/drive/{quote(file_id, safe='')}"


def ensure_ipynb_filename(filename: str | None, fallback_name: str = "notebook") -> str:
    raw = posixpath.basename((filename or "").strip())
    if not raw:
        raw = "".join(c if (c.isalnum() or c in ("-", "_", ".", " ")) else "_" for c in fallback_name.strip())
        raw = raw.strip("._ ") or "notebook"
    low = raw.lower()
    for ext in (".py", ".sh", ".bash", ".txt"):
        if low.endswith(ext):
            raw = raw[: -len(ext)] + ".ipynb"
            break
    if not raw.lower().endswith(".ipynb"):
        raw = raw + ".ipynb"
    return raw[:200]


def template_to_ipynb_bytes(
    tpl: CodeTemplate,
    *,
    filename_override: str | None = None,
) -> tuple[str, bytes]:
    """Convert any CodeTemplate (notebook, python, or shell) into a Colab-ready .ipynb file."""
    target_filename = ensure_ipynb_filename(filename_override or tpl.filename, tpl.name or "notebook")
    raw_content = tpl.content or ""

    if tpl.kind == "notebook":
        try:
            nb = nbformat.reads(raw_content, as_version=4)
        except Exception:
            nb = nbformat.v4.new_notebook(cells=[nbformat.v4.new_code_cell(raw_content)])
    else:
        cells = []
        if tpl.name or tpl.description:
            header = f"# {tpl.name.strip()}" if tpl.name else "# Colab Notebook"
            if tpl.description and tpl.description.strip():
                header += f"\n\n{tpl.description.strip()}"
            cells.append(nbformat.v4.new_markdown_cell(header))
        if tpl.kind == "shell":
            src = raw_content.lstrip()
            if not src.startswith("%%bash"):
                src = "%%bash\n" + raw_content
            cells.append(nbformat.v4.new_code_cell(src))
        else:
            cells.append(nbformat.v4.new_code_cell(raw_content))
        nb = nbformat.v4.new_notebook(cells=cells)

    if not nb.cells:
        nb.cells = [nbformat.v4.new_code_cell("")]

    nb.metadata.setdefault(
        "kernelspec",
        {
            "display_name": "Python 3",
            "language": "python",
            "name": "python3",
        },
    )
    nb.metadata.setdefault("language_info", {"name": "python"})
    colab_meta = nb.metadata.get("colab")
    if not isinstance(colab_meta, dict):
        colab_meta = {}
    colab_meta.setdefault("provenance", [])
    colab_meta.setdefault("name", target_filename)
    nb.metadata["colab"] = colab_meta

    for cell in nb.cells:
        if not cell.get("id"):
            cell["id"] = uuid.uuid4().hex[:8]

    return target_filename, nbformat.writes(nb).encode("utf-8")


def _build_multipart_related(
    metadata: dict[str, Any],
    media_bytes: bytes,
    media_content_type: str = COLAB_MIME_TYPE,
) -> tuple[bytes, str]:
    boundary = f"colab_hub_{uuid.uuid4().hex}"
    meta_bytes = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
    body = (
        f"--{boundary}\r\n"
        "Content-Type: application/json; charset=UTF-8\r\n\r\n"
    ).encode("utf-8")
    body += meta_bytes
    body += (
        f"\r\n--{boundary}\r\n"
        f"Content-Type: {media_content_type}\r\n\r\n"
    ).encode("utf-8")
    body += media_bytes
    body += f"\r\n--{boundary}--\r\n".encode("utf-8")
    return body, f"multipart/related; boundary={boundary}"


def _format_drive_error(resp: Any, action: str) -> str:
    status_code = getattr(resp, "status_code", 0)
    reason = ""
    msg = ""
    try:
        data = resp.json()
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            msg = str(err.get("message") or "")
            errs = err.get("errors")
            if isinstance(errs, list) and errs and isinstance(errs[0], dict):
                reason = str(errs[0].get("reason") or "")
    except Exception:
        msg = (getattr(resp, "text", "") or "").strip()[:240]

    low = f"{reason} {msg}".lower()
    if status_code in (401, 403):
        if "insufficient" in low or "scope" in low:
            return (
                f"Google Drive 权限不足（HTTP {status_code}: {msg or reason}）。"
                "请在「账号池」重新授权该 Google 账号以获取 drive.file 权限，"
                "或改用「写入已挂载 Drive」/「下载 .ipynb」方式。"
            )
        if "accessnotconfigured" in low or "service_disabled" in low or "has not been used" in low:
            return (
                f"当前 OAuth 客户端调用 Google Drive API 受限（HTTP {status_code}: {msg or reason}）。"
                "建议改用「写入已挂载 Drive」写入原 Colab Notebooks 目录，或点击「下载 .ipynb」手动上传。"
            )
        return (
            f"Google Drive API 拒绝请求（HTTP {status_code}: {msg or reason}）。"
            "可尝试在「账号池」重新授权，或改用「写入已挂载 Drive」/「下载 .ipynb」。"
        )
    return f"Google Drive {action} 失败（HTTP {status_code}）: {msg or reason or 'unknown error'}"


def _publish_via_drive_sync(
    auth_session: Any,
    creds: Any,
    *,
    filename: str,
    ipynb_bytes: bytes,
    folder_name: str,
    existing_file_id: str | None,
    force_new: bool,
) -> dict[str, Any]:
    scopes = getattr(creds, "scopes", None) or []
    if scopes and not any(s in DRIVE_SCOPES for s in scopes):
        raise RuntimeError(
            "当前 Google 账号的 OAuth 凭据缺少 drive.file 权限。"
            "请在「账号池」重新授权绑定该账号，或改用「写入已挂载 Drive」/「下载 .ipynb」。"
        )

    # 1. Try updating existing linked file in-place when requested
    if existing_file_id and not force_new:
        patch_meta = {
            "name": filename,
            "mimeType": COLAB_MIME_TYPE,
        }
        body, ctype = _build_multipart_related(patch_meta, ipynb_bytes, COLAB_MIME_TYPE)
        patch_resp = auth_session.request(
            "PATCH",
            f"{DRIVE_UPLOAD_URL}/{quote(existing_file_id, safe='')}",
            params={"uploadType": "multipart", "fields": "id,name,webViewLink,parents"},
            headers={"Content-Type": ctype, "Accept": "application/json"},
            data=body,
            timeout=45,
        )
        if patch_resp.ok:
            data = patch_resp.json()
            fid = data["id"]
            parents = data.get("parents") or []
            return {
                "file_id": fid,
                "filename": data.get("name") or filename,
                "folder_id": parents[0] if parents else None,
                "folder_name": folder_name,
                "colab_url": build_colab_drive_url(fid),
                "drive_web_url": data.get("webViewLink") or f"https://drive.google.com/file/d/{fid}/view",
                "updated": True,
            }
        if patch_resp.status_code != 404:
            raise RuntimeError(_format_drive_error(patch_resp, "更新笔记本"))
        # If 404 (deleted in Drive), fall through to create a new file

    # 2. Ensure target folder exists (optional; empty string means Drive root)
    folder_id: str | None = None
    clean_folder = folder_name.strip()
    if clean_folder:
        escaped = clean_folder.replace("\\", "\\\\").replace("'", "\\'")
        q = (
            f"mimeType = '{FOLDER_MIME_TYPE}' and name = '{escaped}' "
            "and 'root' in parents and trashed = false"
        )
        list_resp = auth_session.request(
            "GET",
            DRIVE_FILES_URL,
            params={"q": q, "fields": "files(id,name)", "pageSize": "5", "spaces": "drive"},
            headers={"Accept": "application/json"},
            timeout=25,
        )
        if not list_resp.ok:
            raise RuntimeError(_format_drive_error(list_resp, "查询目录"))
        files = (list_resp.json() or {}).get("files") or []
        if files:
            folder_id = files[0]["id"]
        else:
            mk_resp = auth_session.request(
                "POST",
                DRIVE_FILES_URL,
                params={"fields": "id,name"},
                headers={"Accept": "application/json"},
                json={"name": clean_folder, "mimeType": FOLDER_MIME_TYPE},
                timeout=25,
            )
            if not mk_resp.ok:
                raise RuntimeError(_format_drive_error(mk_resp, "创建目录"))
            folder_id = (mk_resp.json() or {}).get("id")

    # 3. Create the Colab notebook file via multipart upload
    create_meta: dict[str, Any] = {
        "name": filename,
        "mimeType": COLAB_MIME_TYPE,
    }
    if folder_id:
        create_meta["parents"] = [folder_id]
    body, ctype = _build_multipart_related(create_meta, ipynb_bytes, COLAB_MIME_TYPE)
    create_resp = auth_session.request(
        "POST",
        DRIVE_UPLOAD_URL,
        params={"uploadType": "multipart", "fields": "id,name,webViewLink,parents"},
        headers={"Content-Type": ctype, "Accept": "application/json"},
        data=body,
        timeout=45,
    )
    if not create_resp.ok:
        raise RuntimeError(_format_drive_error(create_resp, "创建笔记本"))
    data = create_resp.json()
    fid = data["id"]
    parents = data.get("parents") or ([folder_id] if folder_id else [])
    return {
        "file_id": fid,
        "filename": data.get("name") or filename,
        "folder_id": parents[0] if parents else None,
        "folder_name": clean_folder,
        "colab_url": build_colab_drive_url(fid),
        "drive_web_url": data.get("webViewLink") or f"https://drive.google.com/file/d/{fid}/view",
        "updated": False,
    }


async def publish_template_to_colab(
    db: AsyncSession,
    *,
    template_id: str,
    google_account_id: str,
    folder_name: str = "Colab Hub",
    filename: str | None = None,
    force_new: bool = False,
) -> dict[str, Any]:
    """Create or update a real Google Colab Notebook in the user's Google Drive via Drive API v3."""
    tpl = await db.get(CodeTemplate, template_id)
    if tpl is None:
        raise FileNotFoundError(f"Template '{template_id}' not found")

    account = await db.get(GoogleAccount, google_account_id)
    if account is None:
        raise ValueError("Google account not found")

    ipynb_name, ipynb_bytes = template_to_ipynb_bytes(tpl, filename_override=filename)
    existing_links = dict(tpl.colab_links or {})
    prev_entry = existing_links.get(account.id) if isinstance(existing_links.get(account.id), dict) else None
    existing_file_id = prev_entry.get("file_id") if prev_entry else None

    clean_folder = folder_name.strip()
    if settings.demo_mode:
        res = demo_store.upsert_drive_notebook(
            account.email,
            filename=ipynb_name,
            content=ipynb_bytes,
            folder_name=clean_folder,
            existing_file_id=None if force_new else existing_file_id,
        )
    else:
        creds, auth_session, _ = await colab_manager.get_account_client(db, account)
        res = await asyncio.to_thread(
            _publish_via_drive_sync,
            auth_session,
            creds,
            filename=ipynb_name,
            ipynb_bytes=ipynb_bytes,
            folder_name=clean_folder,
            existing_file_id=existing_file_id,
            force_new=force_new,
        )

    synced_at = utcnow().isoformat()
    link_record = {
        "account_id": account.id,
        "account_email": account.email,
        "file_id": res["file_id"],
        "filename": res["filename"],
        "folder_id": res.get("folder_id"),
        "folder_name": res.get("folder_name", clean_folder),
        "colab_url": res["colab_url"],
        "drive_web_url": res["drive_web_url"],
        "synced_at": synced_at,
    }
    existing_links[account.id] = link_record
    tpl.colab_links = existing_links
    tpl.updated_at = utcnow()
    await db.commit()
    await db.refresh(tpl)

    return {
        **link_record,
        "template_id": tpl.id,
        "template_name": tpl.name,
        "updated": bool(res.get("updated", False)),
        "size": len(ipynb_bytes),
    }


async def save_template_to_mounted_drive(
    db: AsyncSession,
    *,
    template_id: str,
    endpoint: str,
    dir_path: str = "content/drive/MyDrive/Colab Notebooks",
    filename: str | None = None,
) -> dict[str, Any]:
    """Write a template as a standard .ipynb file into a mounted Google Drive folder on an active session."""
    tpl = await db.get(CodeTemplate, template_id)
    if tpl is None:
        raise FileNotFoundError(f"Template '{template_id}' not found")

    clean_dir = posixpath.normpath("/" + (dir_path or "content/drive/MyDrive/Colab Notebooks")).lstrip("/")
    if not clean_dir.startswith("content/drive/MyDrive"):
        raise ValueError("dir_path 必须位于已挂载的 Google Drive 目录（content/drive/MyDrive/...）下")

    # Verify Google Drive is actually mounted before writing so we never silently write to ephemeral local disk
    if settings.demo_mode:
        rt = demo_store.runtimes.get(endpoint)
        if rt is None:
            raise FileNotFoundError(f"Active session {endpoint} not found")
        if not rt.drive_mounted:
            raise RuntimeError(
                "目标会话尚未挂载 Google Drive（未检测到 /content/drive/MyDrive）。"
                "请先在会话详情页点击「挂载 Drive」，或改用「直连 Drive API 创建」。"
            )
    else:
        try:
            await list_vm_files(db, endpoint, "content/drive/MyDrive")
        except FileNotFoundError as exc:
            raise RuntimeError(
                "目标会话尚未挂载 Google Drive（未检测到 /content/drive/MyDrive）。"
                "请先在会话详情页点击「挂载 Drive」，或改用「直连 Drive API 创建」。"
            ) from exc

    ipynb_name, ipynb_bytes = template_to_ipynb_bytes(tpl, filename_override=filename)
    uploaded = await upload_vm_file(db, endpoint, clean_dir, ipynb_name, ipynb_bytes)
    return {
        "ok": True,
        "template_id": tpl.id,
        "template_name": tpl.name,
        "endpoint": endpoint,
        "path": uploaded["path"],
        "filename": ipynb_name,
        "size": uploaded["size"],
        "colab_home_url": "https://colab.research.google.com/",
    }
