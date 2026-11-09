from fastapi import APIRouter, HTTPException, Depends, BackgroundTasks, Query
from pydantic import BaseModel
from typing import Optional, Any, Dict
from sqlalchemy.ext.asyncio import AsyncSession
from datetime import datetime

from db.database import get_db
from services.backup_service import BackupService
from core.security import get_current_user
from models.user import User


router = APIRouter(prefix="/backup", tags=["备份恢复"])


async def guard_instance_access(db, user: User, instance_id: int):
    """P0 修复：备份属于敏感资产，非管理员需实例归属或已授权"""
    if user.role == "admin":
        return
    from services.instance_service import InstanceService
    from services.permission_service import PermissionService

    instance = await InstanceService.get_instance(db, instance_id)
    if instance is not None and getattr(instance, "created_by", None) == user.id:
        return
    if await PermissionService.check_instance_access(db, user.id, instance_id):
        return
    raise HTTPException(status_code=403, detail="您没有权限查看该实例的备份")


# ─────────────────────────────────────────────────────────
# 请求模型
# ─────────────────────────────────────────────────────────

class BackupCreateRequest(BaseModel):
    instance_id: int
    database: Optional[str] = None
    backup_type: str = "full"


class BackupRestoreRequest(BaseModel):
    instance_id: int
    file_path: str
    target_database: Optional[str] = None


class ScheduledBackupCreate(BaseModel):
    instance_id: int
    database_name: Optional[str] = None
    backup_type: str = "full"
    schedule_cron: str           # 标准 5 段 Cron，如 "0 2 * * *"
    enabled: int = 1
    retention_days: int = 7


class ScheduledBackupUpdate(BaseModel):
    database_name: Optional[str] = None
    backup_type: Optional[str] = None
    schedule_cron: Optional[str] = None
    enabled: Optional[int] = None
    retention_days: Optional[int] = None


# ─────────────────────────────────────────────────────────
# 手动备份
# ─────────────────────────────────────────────────────────

@router.post("/create")
async def create_backup(
    req: BackupCreateRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """发起一次手动备份（后台异步执行）"""
    await guard_instance_access(db, current_user, req.instance_id)
    task = await BackupService.create_backup(
        db=db,
        instance_id=req.instance_id,
        database_name=req.database,
        backup_type=req.backup_type,
        user_id=current_user.id,
    )
    await db.commit()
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
    """获取备份记录列表（非管理员只能看自己有权实例的记录）"""
    if instance_id is not None:
        await guard_instance_access(db, current_user, instance_id)
    elif current_user.role != "admin":
        from services.permission_service import PermissionService
        allowed = await PermissionService.get_accessible_instance_ids(db, current_user.id)
        if not allowed:
            return {"total": 0, "page": page, "page_size": page_size, "items": []}
        # 多实例聚合：逐实例取数后合并（保持原有分页语义不变的部分由 service 保证）
        merged = {"total": 0, "page": page, "page_size": page_size, "items": []}
        for iid in allowed:
            part = await BackupService.list_backups(db, iid, page, page_size)
            merged["total"] += int(part.get("total") or 0)
            merged["items"].extend(part.get("items") or [])
        return merged
    result = await BackupService.list_backups(db, instance_id, page, page_size)
    return result


@router.post("/restore")
async def restore_backup(
    req: BackupRestoreRequest,
    current_user: User = Depends(get_current_user),
):
    """从备份文件恢复数据库（仅管理员）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="只有管理员可以执行恢复操作")

    # P0 修复：路径遍历防护，file_path 必须在 BACKUP_DIR 内
    from services.backup_service import BACKUP_DIR
    from pathlib import Path
    try:
        resolved = Path(req.file_path).resolve()
        backup_root = Path(BACKUP_DIR).resolve()
        if not str(resolved).startswith(str(backup_root)):
            raise HTTPException(status_code=400, detail="非法文件路径，禁止访问备份目录之外的文件")
    except ValueError:
        raise HTTPException(status_code=400, detail="无效的文件路径")

    result = await BackupService.restore_backup(
        req.instance_id, str(resolved), req.target_database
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
    await guard_instance_access(db, current_user, instance_id)
    files = await BackupService.get_backup_files(instance_id)
    return {"files": files}


@router.delete("/files")
async def delete_backup_file(
    file_path: str,
    current_user: User = Depends(get_current_user),
):
    """删除指定的备份文件（仅管理员）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="只有管理员可以删除备份文件")
    success = await BackupService.delete_backup_file(file_path)
    if not success:
        raise HTTPException(status_code=400, detail="删除失败，文件不存在或路径无效")
    return {"message": "删除成功"}


# ─────────────────────────────────────────────────────────
# 定时备份 CRUD
# ─────────────────────────────────────────────────────────

@router.get("/schedules")
async def list_schedules(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """获取定时备份计划（非管理员只看有权实例）"""
    items = await BackupService.list_scheduled_backups(db)
    if current_user.role != "admin":
        from services.permission_service import PermissionService
        allowed = set(await PermissionService.get_accessible_instance_ids(db, current_user.id))
        items = [s for s in items if getattr(s, "instance_id", None) in allowed]
    return [_sb_to_dict(s) for s in items]


@router.post("/schedules")
async def create_schedule(
    req: ScheduledBackupCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """创建定时备份计划（仅管理员）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="只有管理员可以创建定时备份")
    sb = await BackupService.create_scheduled_backup(db, req.model_dump(), current_user.id)
    return _sb_to_dict(sb)


@router.put("/schedules/{backup_id}")
async def update_schedule(
    backup_id: int,
    req: ScheduledBackupUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """更新定时备份计划（仅管理员）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="只有管理员可以更新定时备份")
    data = {k: v for k, v in req.model_dump().items() if v is not None}
    sb = await BackupService.update_scheduled_backup(db, backup_id, data)
    if not sb:
        raise HTTPException(status_code=404, detail="定时备份计划不存在")
    return _sb_to_dict(sb)


@router.delete("/schedules/{backup_id}")
async def delete_schedule(
    backup_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """删除定时备份计划（仅管理员）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="只有管理员可以删除定时备份")
    ok = await BackupService.delete_scheduled_backup(db, backup_id)
    if not ok:
        raise HTTPException(status_code=404, detail="定时备份计划不存在")
    return {"success": True}


@router.post("/schedules/{backup_id}/toggle")
async def toggle_schedule(
    backup_id: int,
    body: Dict[str, Any],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """启用 / 禁用定时备份计划（仅管理员）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="无权限")
    enabled = bool(body.get("enabled", True))
    sb = await BackupService.toggle_scheduled_backup(db, backup_id, enabled)
    if not sb:
        raise HTTPException(status_code=404, detail="定时备份计划不存在")
    return _sb_to_dict(sb)


@router.post("/schedules/{backup_id}/run")
async def run_schedule_now(
    backup_id: int,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """立即触发一次定时备份（仅管理员）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="无权限")
    sb = await BackupService.get_scheduled_backup(db, backup_id)
    if not sb:
        raise HTTPException(status_code=404, detail="定时备份计划不存在")
    background_tasks.add_task(BackupService._execute_scheduled_backup, backup_id)
    return {"message": "已触发备份，请在备份历史中查看结果"}


# ─────────────────────────────────────────────────────────
# 手动清理过期备份
# ─────────────────────────────────────────────────────────

@router.post("/cleanup")
async def cleanup_backups(
    instance_id: int,
    retention_days: int = Query(7, ge=1),
    current_user: User = Depends(get_current_user),
):
    """手动触发清理过期备份文件（仅管理员）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="只有管理员可以执行清理")
    removed = await BackupService.cleanup_expired_backups(instance_id, retention_days)
    return {"message": f"清理完成，共删除 {removed} 个过期文件"}


# ─────────────────────────────────────────────────────────
# Helper
# ─────────────────────────────────────────────────────────

def _sb_to_dict(sb) -> dict:
    return {
        "id": sb.id,
        "instance_id": sb.instance_id,
        "database_name": sb.database_name,
        "backup_type": sb.backup_type,
        "schedule_cron": sb.schedule_cron,
        "enabled": sb.enabled,
        "retention_days": sb.retention_days,
        "created_by": sb.created_by,
        "created_at": sb.created_at.isoformat() if sb.created_at else None,
        "updated_at": sb.updated_at.isoformat() if sb.updated_at else None,
    }
