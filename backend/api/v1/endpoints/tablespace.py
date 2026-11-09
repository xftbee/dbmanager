from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Optional

from api.v1.endpoints.instances import get_db, get_current_user
from models.user import User
from services.instance_service import InstanceService
from services.permission_service import PermissionService
from services.tablespace_service import TablespaceService


router = APIRouter(prefix="/tablespace", tags=["Tablespace"])


async def _guard(db: AsyncSession, user: User, instance_id: int, database: Optional[str]):
    """P0 修复：表空间分析属于实例数据，必须校验实例/库权限"""
    if user.role == "admin":
        return
    if not database:
        # 不指定库会返回实例下全部库的统计，非管理员必须收敛到单个库
        raise HTTPException(status_code=403, detail="请指定 database 参数（普通用户不支持跨库汇总）")
    if not await PermissionService.check_user_access(db, user.id, instance_id, database):
        raise HTTPException(status_code=403, detail="无权限访问该数据库")


@router.get("/analyze")
async def analyze_tablespace(
    instance_id: int,
    database: Optional[str] = None,
    top_n: int = 20,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """表空间分析：表大小 / 碎片率 / 索引大小"""
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    await _guard(db, current_user, instance_id, database)

    password = InstanceService.get_decrypted_password(instance)
    return await TablespaceService.get_tablespace(instance, password, database, top_n)


@router.get("/table-analyze")
async def analyze_single_table(
    instance_id: int,
    database: str,
    table: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """分析单个表的碎片情况"""
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    await _guard(db, current_user, instance_id, database)

    password = InstanceService.get_decrypted_password(instance)
    return await TablespaceService.analyze_table(instance, password, database, table)
