from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import Any, Dict, Optional

from api.v1.endpoints.instances import get_db, get_current_user
from models.user import User
from services.lock_service import LockService


router = APIRouter(prefix="/lock", tags=["LockAnalysis"])


@router.get("/analyze")
async def analyze_locks(
    instance_id: int,
    database: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """锁分析：锁等待 / 事务 / PROCESSLIST / 死锁"""
    from models.connection import DbConnection
    from services.connection_service import ConnectionService

    instance = db.query(DbConnection).filter(DbConnection.id == instance_id).first()
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可查看锁分析")

    password = ConnectionService.get_decrypted_password(instance)
    result = await LockService.get_lock_analysis(instance, password, database)
    return result


@router.post("/kill")
async def kill_session(
    body: Dict[str, Any],
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """终止指定会话（KILL）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可终止会话")

    instance_id = body.get("instance_id")
    process_id = body.get("process_id")

    if not instance_id or not process_id:
        raise HTTPException(status_code=400, detail="缺少参数")

    from models.connection import DbConnection
    from services.connection_service import ConnectionService

    instance = db.query(DbConnection).filter(DbConnection.id == instance_id).first()
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    password = ConnectionService.get_decrypted_password(instance)
    result = await LockService.kill_session(instance, password, int(process_id))
    return result
