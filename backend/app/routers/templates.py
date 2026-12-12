"""Local reusable code & notebook template library (CRUD, file upload, and remote import)."""

from __future__ import annotations

import json
import posixpath
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import CodeTemplate
from app.security import AuthPrincipal, get_current_principal, record_audit, require_write
from app.services.colab_notebook import (
    publish_template_to_colab,
    save_template_to_mounted_drive,
    template_to_ipynb_bytes,
)
from app.services.source_fetcher import (
    build_notebook_json,
    detect_file_kind,
    extract_notebook_preview,
    fetch_source_preview,
)

router = APIRouter(tags=["templates"])

MAX_TEMPLATE_BYTES = 8 * 1024 * 1024


class NotebookCellInput(BaseModel):
    cell_type: Literal["code", "markdown"] = "code"
    source: str = ""


class CreateTemplateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    kind: Literal["notebook", "python", "shell"] = "python"
    filename: str = Field(default="", max_length=255)
    content: str = Field(default="")
    cells: list[NotebookCellInput] | None = None
    tags: list[str] = Field(default_factory=list)
    setup_script_ref: str | None = None
    default_parameters: dict[str, Any] = Field(default_factory=dict)


class UpdateTemplateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    kind: Literal["notebook", "python", "shell"] | None = None
    filename: str | None = Field(default=None, max_length=255)
    content: str | None = None
    cells: list[NotebookCellInput] | None = None
    tags: list[str] | None = None
    setup_script_ref: str | None = None
    default_parameters: dict[str, Any] | None = None


class ImportTemplateSourceRequest(BaseModel):
    source_type: Literal["github", "drive_url", "drive_mount"]
    source_ref: str = Field(..., min_length=1)
    endpoint: str | None = None
    name: str | None = Field(default=None, max_length=128)
    description: str = Field(default="", max_length=2000)
    tags: list[str] = Field(default_factory=list)


class PublishTemplateColabRequest(BaseModel):
    google_account_id: str = Field(..., min_length=1)
    folder_name: str = Field(default="Colab Hub", max_length=128)
    filename: str | None = Field(default=None, max_length=255)
    force_new: bool = False


class SaveTemplateMountedDriveRequest(BaseModel):
    endpoint: str = Field(..., min_length=1)
    dir_path: str = Field(default="content/drive/MyDrive/Colab Notebooks", max_length=512)
    filename: str | None = Field(default=None, max_length=255)


def _default_filename(name: str, kind: str) -> str:
    ext = ".ipynb" if kind == "notebook" else (".sh" if kind == "shell" else ".py")
    base = "".join(c if (c.isalnum() or c in ("-", "_", ".")) else "_" for c in name.strip())
    base = base.strip("._") or "template"
    if not base.lower().endswith(ext):
        base = base + ext
    return base[:200]


def normalize_template_content(
    *,
    kind: str,
    content: str,
    cells: list[dict[str, Any]] | None = None,
) -> str:
    """Normalize content; for notebook templates, build/validate nbformat v4 JSON."""
    if kind == "notebook":
        if cells is not None:
            return build_notebook_json(cells)
        stripped = (content or "").strip()
        if not stripped:
            return build_notebook_json([{"cell_type": "code", "source": ""}])
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict) and "cells" in parsed:
                # Re-validate via extract_notebook_preview
                extract_notebook_preview(stripped)
                return stripped
        except Exception:
            pass
        # Treat plain text supplied for a notebook as a single code cell
        return build_notebook_json([{"cell_type": "code", "source": content}])
    return content or ""


def _extract_merged_code(notebook_info: dict[str, Any]) -> str:
    parts: list[str] = []
    for cell in notebook_info.get("cells") or []:
        if cell.get("cell_type") == "code":
            src = (cell.get("source") or "").strip()
            if src:
                parts.append(f"# --- Cell #{cell['index'] + 1} ---\n{src}")
    return "\n\n".join(parts)


def serialize_template(tpl: CodeTemplate, *, include_content: bool = True) -> dict[str, Any]:
    raw_content = tpl.content or ""
    notebook_info: dict[str, Any] | None = None
    merged_code: str | None = None
    if tpl.kind == "notebook" and raw_content.strip():
        try:
            notebook_info = extract_notebook_preview(raw_content)
            merged_code = _extract_merged_code(notebook_info)
        except Exception:
            notebook_info = None
    data: dict[str, Any] = {
        "id": tpl.id,
        "name": tpl.name,
        "description": tpl.description,
        "kind": tpl.kind,
        "filename": tpl.filename,
        "tags": tpl.tags or [],
        "setup_script_ref": tpl.setup_script_ref,
        "default_parameters": tpl.default_parameters or {},
        "colab_links": tpl.colab_links or {},
        "source_origin": tpl.source_origin,
        "size": len(raw_content.encode("utf-8")),
        "cell_count": notebook_info["cell_count"] if notebook_info else None,
        "created_at": tpl.created_at.isoformat() if tpl.created_at else None,
        "updated_at": tpl.updated_at.isoformat() if tpl.updated_at else None,
    }
    if include_content:
        data["content"] = raw_content
        if notebook_info is not None:
            data["notebook"] = notebook_info
            data["merged_code"] = merged_code or ""
    return data


@router.get("/api/v1/templates")
async def list_templates(
    kind: str | None = None,
    tag: str | None = None,
    q: str | None = None,
    include_content: bool = Query(default=False),
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = select(CodeTemplate).order_by(desc(CodeTemplate.updated_at))
    if kind:
        stmt = stmt.where(CodeTemplate.kind == kind)
    rows = list((await db.execute(stmt)).scalars().all())
    if tag:
        low_tag = tag.strip().lower()
        rows = [r for r in rows if any(str(t).lower() == low_tag for t in (r.tags or []))]
    if q:
        needle = q.strip().lower()
        rows = [
            r
            for r in rows
            if needle in r.name.lower()
            or needle in (r.description or "").lower()
            or needle in (r.filename or "").lower()
            or any(needle in str(t).lower() for t in (r.tags or []))
        ]
    return [serialize_template(r, include_content=include_content) for r in rows]


@router.get("/api/v1/templates/{template_id}")
async def get_template(
    template_id: str,
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    tpl = await db.get(CodeTemplate, template_id)
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found")
    return serialize_template(tpl, include_content=True)


@router.post("/api/v1/templates", status_code=status.HTTP_201_CREATED)
async def create_template(
    payload: CreateTemplateRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    cells_list = [c.model_dump() for c in payload.cells] if payload.cells is not None else None
    norm_content = normalize_template_content(
        kind=payload.kind,
        content=payload.content,
        cells=cells_list,
    )
    if len(norm_content.encode("utf-8")) > MAX_TEMPLATE_BYTES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Template exceeds 8 MiB limit")

    filename = payload.filename.strip() or _default_filename(payload.name, payload.kind)
    tpl = CodeTemplate(
        name=payload.name.strip(),
        description=payload.description.strip(),
        kind=payload.kind,
        filename=posixpath.basename(filename) or _default_filename(payload.name, payload.kind),
        content=norm_content,
        tags=sorted({t.strip() for t in payload.tags if t.strip()}),
        setup_script_ref=payload.setup_script_ref.strip() if payload.setup_script_ref else None,
        default_parameters=payload.default_parameters or {},
        source_origin="manual",
        created_by_user_id=principal.user.id,
    )
    db.add(tpl)
    await db.commit()
    await db.refresh(tpl)
    await record_audit(
        db,
        action="template.create",
        principal=principal,
        target_type="template",
        target_id=tpl.id,
        request=request,
        details={"name": tpl.name, "kind": tpl.kind, "filename": tpl.filename},
    )
    return serialize_template(tpl, include_content=True)


@router.post("/api/v1/templates/upload", status_code=status.HTTP_201_CREATED)
async def upload_template_file(
    request: Request,
    file: UploadFile = File(...),
    name: str = Form(default=""),
    description: str = Form(default=""),
    tags: str = Form(default=""),
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    raw = await file.read()
    if len(raw) > MAX_TEMPLATE_BYTES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Template file exceeds 8 MiB limit")
    filename = posixpath.basename((file.filename or "template.py").strip()) or "template.py"
    text = raw.decode("utf-8", errors="replace")
    kind = detect_file_kind(filename)
    if kind not in ("notebook", "python", "shell"):
        if text.lstrip().startswith('{"cells"') or '"nbformat"' in text[:500]:
            kind = "notebook"
            if not filename.lower().endswith(".ipynb"):
                filename += ".ipynb"
        else:
            kind = "python"

    norm_content = normalize_template_content(kind=kind, content=text)
    tpl_name = name.strip() or filename.rsplit(".", 1)[0]
    tag_list = sorted({t.strip() for t in tags.split(",") if t.strip()})
    tpl = CodeTemplate(
        name=tpl_name[:128],
        description=description.strip(),
        kind=kind,
        filename=filename,
        content=norm_content,
        tags=tag_list,
        source_origin="upload",
        created_by_user_id=principal.user.id,
    )
    db.add(tpl)
    await db.commit()
    await db.refresh(tpl)
    await record_audit(
        db,
        action="template.upload",
        principal=principal,
        target_type="template",
        target_id=tpl.id,
        request=request,
        details={"name": tpl.name, "kind": tpl.kind, "filename": tpl.filename},
    )
    return serialize_template(tpl, include_content=True)


@router.post("/api/v1/templates/import-source", status_code=status.HTTP_201_CREATED)
async def import_remote_source_as_template(
    payload: ImportTemplateSourceRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        preview = await fetch_source_preview(
            db,
            source_type=payload.source_type,
            source_ref=payload.source_ref,
            endpoint=payload.endpoint,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail=str(exc)) from exc

    filename = preview.get("filename") or "imported.py"
    kind = preview.get("kind") or "python"
    if kind not in ("notebook", "python", "shell"):
        kind = "shell" if filename.lower().endswith(".sh") else "python"

    default_params: dict[str, Any] = {}
    for p in (preview.get("notebook") or {}).get("parameters") or []:
        default_params[p["name"]] = p["default"]

    tpl = CodeTemplate(
        name=(payload.name or filename.rsplit(".", 1)[0]).strip()[:128],
        description=payload.description.strip() or f"Imported from {payload.source_type}: {payload.source_ref}",
        kind=kind,
        filename=filename,
        content=preview.get("content") or "",
        tags=sorted({*(t.strip() for t in payload.tags if t.strip()), payload.source_type}),
        default_parameters=default_params,
        source_origin="imported",
        created_by_user_id=principal.user.id,
    )
    db.add(tpl)
    await db.commit()
    await db.refresh(tpl)
    await record_audit(
        db,
        action="template.import",
        principal=principal,
        target_type="template",
        target_id=tpl.id,
        request=request,
        details={"source_type": payload.source_type, "source_ref": payload.source_ref, "name": tpl.name},
    )
    return serialize_template(tpl, include_content=True)


@router.patch("/api/v1/templates/{template_id}")
async def update_template(
    template_id: str,
    payload: UpdateTemplateRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    tpl = await db.get(CodeTemplate, template_id)
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found")

    if payload.name is not None:
        tpl.name = payload.name.strip()
    if payload.description is not None:
        tpl.description = payload.description.strip()
    if payload.kind is not None:
        tpl.kind = payload.kind
    if payload.filename is not None and payload.filename.strip():
        tpl.filename = posixpath.basename(payload.filename.strip())
    if payload.cells is not None or payload.content is not None:
        cells_list = [c.model_dump() for c in payload.cells] if payload.cells is not None else None
        norm = normalize_template_content(
            kind=tpl.kind,
            content=payload.content if payload.content is not None else tpl.content,
            cells=cells_list,
        )
        if len(norm.encode("utf-8")) > MAX_TEMPLATE_BYTES:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Template exceeds 8 MiB limit")
        tpl.content = norm
    if payload.tags is not None:
        tpl.tags = sorted({t.strip() for t in payload.tags if t.strip()})
    if payload.setup_script_ref is not None:
        tpl.setup_script_ref = payload.setup_script_ref.strip() or None
    if payload.default_parameters is not None:
        tpl.default_parameters = payload.default_parameters

    await db.commit()
    await db.refresh(tpl)
    await record_audit(
        db,
        action="template.update",
        principal=principal,
        target_type="template",
        target_id=tpl.id,
        request=request,
        details={"name": tpl.name, "kind": tpl.kind},
    )
    return serialize_template(tpl, include_content=True)


@router.delete("/api/v1/templates/{template_id}")
async def delete_template(
    template_id: str,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    tpl = await db.get(CodeTemplate, template_id)
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found")
    name = tpl.name
    await db.delete(tpl)
    await db.commit()
    await record_audit(
        db,
        action="template.delete",
        principal=principal,
        target_type="template",
        target_id=template_id,
        request=request,
        details={"name": name},
    )
    return {"ok": True, "id": template_id}


@router.get("/api/v1/templates/{template_id}/download")
async def download_template(
    template_id: str,
    as_notebook: bool = Query(default=True),
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> Response:
    tpl = await db.get(CodeTemplate, template_id)
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found")
    if as_notebook or tpl.kind == "notebook":
        filename, raw = template_to_ipynb_bytes(tpl)
        media_type = "application/x-ipynb+json"
    else:
        filename = tpl.filename or _default_filename(tpl.name, tpl.kind)
        raw = (tpl.content or "").encode("utf-8")
        media_type = "text/plain; charset=utf-8"

    ascii_fallback = "".join(c if (c.isascii() and c not in '"\\/') else "_" for c in filename) or "template.ipynb"
    encoded_name = quote(filename, safe="")
    return Response(
        content=raw,
        media_type=media_type,
        headers={
            "Content-Disposition": f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded_name}"
        },
    )


@router.post("/api/v1/templates/{template_id}/publish-colab")
async def publish_template_colab_route(
    template_id: str,
    payload: PublishTemplateColabRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        res = await publish_template_to_colab(
            db,
            template_id=template_id,
            google_account_id=payload.google_account_id,
            folder_name=payload.folder_name,
            filename=payload.filename,
            force_new=payload.force_new,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail=str(exc)) from exc

    await record_audit(
        db,
        action="template.publish_colab",
        principal=principal,
        target_type="template",
        target_id=template_id,
        request=request,
        details={
            "google_account_id": payload.google_account_id,
            "file_id": res["file_id"],
            "filename": res["filename"],
            "folder_name": res["folder_name"],
            "updated": res["updated"],
        },
    )
    return res


@router.post("/api/v1/templates/{template_id}/save-mounted-drive")
async def save_template_mounted_drive_route(
    template_id: str,
    payload: SaveTemplateMountedDriveRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        res = await save_template_to_mounted_drive(
            db,
            template_id=template_id,
            endpoint=payload.endpoint,
            dir_path=payload.dir_path,
            filename=payload.filename,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail=str(exc)) from exc

    await record_audit(
        db,
        action="template.save_mounted_drive",
        principal=principal,
        target_type="template",
        target_id=template_id,
        request=request,
        details={"endpoint": payload.endpoint, "path": res["path"]},
    )
    return res


@router.delete("/api/v1/templates/{template_id}/colab-links/{account_id}")
async def unlink_template_colab_link(
    template_id: str,
    account_id: str,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    tpl = await db.get(CodeTemplate, template_id)
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found")
    links = dict(tpl.colab_links or {})
    removed = links.pop(account_id, None)
    tpl.colab_links = links
    await db.commit()
    await record_audit(
        db,
        action="template.unlink_colab",
        principal=principal,
        target_type="template",
        target_id=template_id,
        request=request,
        details={"google_account_id": account_id, "removed": bool(removed)},
    )
    return {"ok": True, "removed": bool(removed), "colab_links": links}
