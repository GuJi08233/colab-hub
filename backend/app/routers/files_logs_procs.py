"""Remote VM file manager, live log tailing (with metric parsing), and process manager routes."""

from __future__ import annotations

import asyncio
import base64

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db, get_session_factory
from app.security import (
    AuthPrincipal,
    get_current_principal,
    record_audit,
    require_write,
    resolve_principal_from_token_or_cookie,
)
from app.services.vm_ops import (
    delete_vm_path,
    kill_vm_process,
    list_vm_files,
    list_vm_processes,
    mkdir_vm_path,
    preview_vm_file,
    read_vm_file_bytes,
    tail_vm_log,
    upload_vm_file,
)

router = APIRouter(tags=["files-logs-processes"])


class MkdirRequest(BaseModel):
    dir_path: str = "content"
    folder_name: str = Field(..., min_length=1, max_length=255)


class UploadBase64Request(BaseModel):
    dir_path: str = "content"
    filename: str = Field(..., min_length=1, max_length=255)
    content_b64: str


class KillProcessRequest(BaseModel):
    pid: int = Field(..., ge=2)
    force: bool = False


# ---- Files ----

@router.get("/api/v1/sessions/{endpoint}/files")
async def get_files(
    endpoint: str,
    path: str = Query(default="content"),
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        return await list_vm_files(db, endpoint, path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.get("/api/v1/sessions/{endpoint}/files/preview")
async def get_file_preview(
    endpoint: str,
    path: str = Query(..., min_length=1),
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        return await preview_vm_file(db, endpoint, path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (ValueError, IsADirectoryError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.get("/api/v1/sessions/{endpoint}/files/download")
async def download_file(
    endpoint: str,
    path: str = Query(..., min_length=1),
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> Response:
    try:
        name, mime, raw = await read_vm_file_bytes(db, endpoint, path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (ValueError, IsADirectoryError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return Response(
        content=raw,
        media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.post("/api/v1/sessions/{endpoint}/files/upload")
async def upload_multipart_file(
    endpoint: str,
    request: Request,
    dir_path: str = Form(default="content"),
    file: UploadFile = File(...),
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    raw = await file.read()
    try:
        res = await upload_vm_file(db, endpoint, dir_path, file.filename or "upload.bin", raw)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    await record_audit(
        db,
        action="file.upload",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
        details={"path": res["path"], "size": res["size"]},
    )
    return res


@router.post("/api/v1/sessions/{endpoint}/files/upload-b64")
async def upload_b64_file(
    endpoint: str,
    payload: UploadBase64Request,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        raw = base64.b64decode(payload.content_b64)
        res = await upload_vm_file(db, endpoint, payload.dir_path, payload.filename, raw)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await record_audit(
        db,
        action="file.upload",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
        details={"path": res["path"], "size": res["size"]},
    )
    return res


@router.post("/api/v1/sessions/{endpoint}/files/mkdir")
async def make_dir(
    endpoint: str,
    payload: MkdirRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        res = await mkdir_vm_path(db, endpoint, payload.dir_path, payload.folder_name)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await record_audit(
        db,
        action="file.mkdir",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
        details={"path": res["path"]},
    )
    return res


@router.delete("/api/v1/sessions/{endpoint}/files")
async def remove_file(
    endpoint: str,
    request: Request,
    path: str = Query(..., min_length=1),
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        res = await delete_vm_path(db, endpoint, path)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    await record_audit(
        db,
        action="file.delete",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
        details={"path": res["path"]},
    )
    return res


# ---- Logs ----

@router.get("/api/v1/sessions/{endpoint}/logs/tail")
async def get_log_tail(
    endpoint: str,
    path: str = Query(..., min_length=1),
    lines: int = Query(default=200, ge=10, le=1000),
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        return await tail_vm_log(db, endpoint, path, lines=lines)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.websocket("/ws/logs/{endpoint}")
async def stream_log_ws(
    ws: WebSocket,
    endpoint: str,
    path: str = Query(..., min_length=1),
    lines: int = Query(default=200, ge=10, le=1000),
    interval: float = Query(default=3.0, ge=1.0, le=30.0),
) -> None:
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

    await ws.accept()
    try:
        while True:
            async with factory() as db:
                try:
                    data = await tail_vm_log(db, endpoint, path, lines=lines)
                    await ws.send_json({"type": "log", "data": data})
                except Exception as exc:
                    await ws.send_json({"type": "error", "message": str(exc)})
            await asyncio.sleep(interval)
    except WebSocketDisconnect:
        pass


# ---- Processes ----

@router.get("/api/v1/sessions/{endpoint}/processes")
async def get_processes(
    endpoint: str,
    _principal: AuthPrincipal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        return await list_vm_processes(db, endpoint)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post("/api/v1/sessions/{endpoint}/processes/kill")
async def terminate_process(
    endpoint: str,
    payload: KillProcessRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_write),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        res = await kill_vm_process(db, endpoint, payload.pid, force=payload.force)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    await record_audit(
        db,
        action="process.kill",
        principal=principal,
        target_type="session",
        target_id=endpoint,
        request=request,
        details={"pid": payload.pid, "force": payload.force},
    )
    return res
