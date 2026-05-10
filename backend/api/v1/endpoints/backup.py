from fastapi import APIRouter, HTTPException, Depends, BackgroundTasks, Query
from pydantic import BaseModel
from typing import Optional
from sqlalchemy.ext.asyncio import AsyncSession
from datetime import datetime

from db.database import get_db
from services.backup_service import BackupService
from core.security import get_current_user
from models.user import User


router = APIRouter(prefix="/backup", tags=["备份恢复"])


class BackupCreateRequest(BaseModel):
    instance_id: int
    database: Optional[str] = None
    backup_type: str = "full"


class BackupRestoreRequest(BaseModel):
    instance_id: int
    file_path: str
    target_database: Optional[str] = None


@router.post("/create")
async def create_backup(
    req: BackupCreateRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """发起一次手动备份"""
    task = await BackupService.create_backup(
        db=db,
        instance_id=req.instance_id,
        database_name=req.database,
        backup_type=req.backup_type,
        user_id=current_user.id,
    )
    await db.commit()

    # 后台执行实际备份
    background_tasks.add_task(
        BackupService.execute_backup,
        req.instance_id, req.database, req.backup_type, task.id,
    )
    return {"message": "备份任务已创建", "task_id": task.id}


@router.get("/list")
async def list_backups(
    instance_id: Optional[int] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """获取备份记录列表"""
    result = await BackupService.list_backups(db, instance_id, page, page_size)
    return result


@router.post("/restore")
async def restore_backup(
    req: BackupRestoreRequest,
    current_user: User = Depends(get_current_user),
):
    """从备份文件恢复数据库"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="只有管理员可以执行恢复操作")
    result = await BackupService.restore_backup(
        req.instance_id, req.file_path, req.target_database
    )
    if result["status"] == "failed":
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@router.get("/files")
async def list_backup_files(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """列出实例的所有备份文件"""
    files = await BackupService.get_backup_files(instance_id)
    return {"files": files}


@router.delete("/files")
async def delete_backup_file(
    file_path: str,
    current_user: User = Depends(get_current_user),
):
    """删除指定的备份文件"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="只有管理员可以删除备份文件")
    success = await BackupService.delete_backup_file(file_path)
    if not success:
        raise HTTPException(status_code=400, detail="删除失败，文件不存在或路径无效")
    return {"message": "删除成功"}
