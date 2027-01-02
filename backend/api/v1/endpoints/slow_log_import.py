"""云 RDS 慢日志文本导入端点（issue #18）。

路由前缀 `/aiops/slow-sql`：
- POST /import          multipart 上传（字段：file / instance_id / format / limit）
- POST /import-text     接口拉取通道：JSON 提交文本（脚本/采集器可直接 POST）
- POST /import-dir      目录拉取：读取 SLOW_LOG_IMPORT_DIR 之下目录内文件（逐个导入）
- GET  /imports         导入历史（可按 instance_id 过滤）
- GET  /imports/{id}    单次导入结果（含归因）

权限与 `/aiops/slow-sql` 同口径：需登录；非管理员需有实例访问权（IDOR 校验）。
失败路径显式写审计（action_type=slow_log_import, status=fail），成功由服务层写审计。
"""
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.security import get_current_user
from db.database import get_db
from models.user import User
from services.slow_log_import_service import (
    SlowLogImportError,
    SlowLogImportService,
)

router = APIRouter(prefix="/aiops/slow-sql", tags=["慢日志导入"])


class SlowLogImportTextRequest(BaseModel):
    instance_id: int
    content: str
    filename: Optional[str] = None
    format: str = "auto"
    limit: int = Field(10, ge=1, le=50)


class SlowLogImportDirRequest(BaseModel):
    instance_id: int
    directory: str = "."
    format: str = "auto"
    limit: int = Field(10, ge=1, le=50)


def _err_detail(e: SlowLogImportError) -> dict:
    detail = {"code": e.code, "message": e.message}
    detail.update(e.extra or {})
    return detail


async def _fail_audit_and_raise(db, user, instance_id, fmt, filename, e: SlowLogImportError):
    await SlowLogImportService.log_failure(db, user, instance_id, fmt, filename, e.message, e.code)
    await db.commit()
    raise HTTPException(status_code=e.status_code, detail=_err_detail(e))


@router.post("/import")
async def import_slow_log_file(
    instance_id: int = Form(...),
    format: str = Form("auto"),
    limit: int = Form(10),
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """手工上传慢日志文本文件（支持 .log / .txt / .csv，UTF-8 或 GBK）。"""
    if limit < 1 or limit > 50:
        raise HTTPException(status_code=400, detail={"code": "INVALID_LIMIT", "message": "limit 需在 1~50 之间"})
    max_bytes = int(getattr(settings, "SLOW_LOG_IMPORT_MAX_BYTES", 5 * 1024 * 1024) or 5 * 1024 * 1024)
    # 多读 1 字节用于判定超限，避免把超大文件整个读进内存
    data = await file.read(max_bytes + 1)
    try:
        return await SlowLogImportService.import_content(
            db, current_user, instance_id,
            data=data, filename=file.filename, fmt=format, limit=limit,
        )
    except SlowLogImportError as e:
        await _fail_audit_and_raise(db, current_user, instance_id, format, file.filename, e)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/import-text")
async def import_slow_log_text(
    body: SlowLogImportTextRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """接口拉取通道：提交文本内容（外部采集器从云 API/日志服务取到后 POST 过来）。"""
    try:
        return await SlowLogImportService.import_content(
            db, current_user, body.instance_id,
            data=body.content, filename=body.filename, fmt=body.format, limit=body.limit,
        )
    except SlowLogImportError as e:
        await _fail_audit_and_raise(db, current_user, body.instance_id, body.format, body.filename, e)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/import-dir")
async def import_slow_log_dir(
    body: SlowLogImportDirRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """目录拉取：扫描 SLOW_LOG_IMPORT_DIR 之下指定目录，逐个文件导入并返回逐文件结果。"""
    try:
        result = await SlowLogImportService.import_directory(
            db, current_user, body.instance_id, body.directory,
            fmt=body.format, limit=body.limit,
        )
        await db.commit()
        return result
    except SlowLogImportError as e:
        await _fail_audit_and_raise(db, current_user, body.instance_id, body.format, body.directory, e)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/imports")
async def list_slow_log_imports(
    instance_id: Optional[int] = Query(None),
    limit: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await SlowLogImportService.list_imports(db, current_user, instance_id=instance_id, limit=limit)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/imports/{import_id}")
async def get_slow_log_import(
    import_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await SlowLogImportService.get_import(db, current_user, import_id)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
