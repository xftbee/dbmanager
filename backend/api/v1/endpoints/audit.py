from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Optional
from datetime import datetime
from db.database import get_db
from schemas.audit import AuditLogFilter
from services.audit_service import AuditService
from core.security import get_current_user, get_current_admin
from models.user import User

router = APIRouter(prefix="/audit", tags=["审计日志"])


@router.get("/logs")
async def get_audit_logs(
    user_id: Optional[int] = None,
    connection_id: Optional[int] = None,
    action_type: Optional[str] = None,
    sql_type: Optional[str] = None,
    status: Optional[str] = None,
    keyword: Optional[str] = None,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    # Non-admin can only see own logs
    if current_user.role != "admin":
        user_id = current_user.id

    filters = AuditLogFilter(
        user_id=user_id, connection_id=connection_id,
        action_type=action_type,
        sql_type=sql_type, status=status,
        keyword=keyword, start_time=start_time, end_time=end_time,
        page=page, page_size=page_size
    )
    return await AuditService.get_audit_logs(db, filters)


@router.get("/slow-queries")
async def get_slow_queries(
    connection_id: Optional[int] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    return await AuditService.get_slow_queries(db, page, page_size, connection_id)


@router.get("/stats")
async def get_stats(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    return await AuditService.get_stats(db)
