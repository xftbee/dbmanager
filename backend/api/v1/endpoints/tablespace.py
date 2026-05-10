from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import Any, Optional

from api.v1.endpoints.instances import get_db, get_current_user
from models.user import User
from services.tablespace_service import TablespaceService


router = APIRouter(prefix="/tablespace", tags=["Tablespace"])


@router.get("/analyze")
async def analyze_tablespace(
    instance_id: int,
    database: Optional[str] = None,
    top_n: int = 20,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """表空间分析：表大小 / 碎片率 / 索引大小"""
    from models.connection import DbConnection
    from services.connection_service import ConnectionService

    instance = db.query(DbConnection).filter(DbConnection.id == instance_id).first()
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    if current_user.role != "admin":
        from services.permission_service import PermissionService
        dbs = [database] if database else []
        has_access = False
        for db_name in dbs or ["mysql"]:
            if await PermissionService.check_user_access(db, current_user.id, instance.id, db_name):
                has_access = True
                break
        if not has_access and dbs:
            raise HTTPException(status_code=403, detail="无权限访问该数据库")

    password = ConnectionService.get_decrypted_password(instance)
    result = await TablespaceService.get_tablespace(instance, password, database, top_n)
    return result


@router.get("/table-analyze")
async def analyze_single_table(
    instance_id: int,
    database: str,
    table: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """分析单个表的碎片情况"""
    from models.connection import DbConnection
    from services.connection_service import ConnectionService

    instance = db.query(DbConnection).filter(DbConnection.id == instance_id).first()
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    password = ConnectionService.get_decrypted_password(instance)
    result = await TablespaceService.analyze_table(instance, password, database, table)
    return result
