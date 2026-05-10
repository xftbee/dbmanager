"""
监控大盘 API 端点
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Optional
from db.database import get_db
from schemas.dashboard import DashboardMetrics
from services.instance_service import InstanceService
from services.dashboard_service import DashboardService
from services.monitor_service import MonitorService
from core.security import get_current_user
from models.user import User

router = APIRouter(prefix="/dashboard", tags=["监控大盘"])


async def _get_instance(conn_id: int, db: AsyncSession, current_user: User):
    instance = await InstanceService.get_instance(db, conn_id)
    if not instance:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="实例不存在")
    if current_user.role != "admin":
        from services.permission_service import PermissionService
        if not await PermissionService.check_user_access(db, current_user.id, conn_id):
            from fastapi import HTTPException
            raise HTTPException(status_code=403, detail="无权限访问此实例")
    password = InstanceService.get_decrypted_password(instance)
    return instance, password


@router.get("/metrics")
async def get_metrics(
    instance_id: int = Query(..., description="实例ID"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """获取监控大盘指标（实时快照 + 时序数据）"""
    instance, password = await _get_instance(instance_id, db, current_user)
    try:
        metrics = await DashboardService.get_dashboard_metrics(instance, password)
        return metrics.model_dump()
    except Exception as e:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/qps-tps-series")
async def get_qps_tps_series(
    instance_id: int = Query(..., description="实例ID"),
    points: int = Query(30, description="返回最近 N 个点"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """获取 QPS/TPS 时间序列（用于折线图）"""
    instance, password = await _get_instance(instance_id, db, current_user)
    try:
        from services.dashboard_service import _metrics_history
        history = _metrics_history.get(instance_id, [])[-points:]
        return {
            "timestamps": [h["timestamp"] for h in history],
            "qps": [h.get("qps", 0) for h in history],
            "tps": [h.get("tps", 0) for h in history],
            "connections": [h.get("threads_connected", 0) for h in history],
            "running": [h.get("threads_running", 0) for h in history],
        }
    except Exception as e:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/collect")
async def trigger_collect(
    instance_id: int = Query(..., description="实例ID"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """手动触发一次指标采集（用于实时刷新）"""
    instance, password = await _get_instance(instance_id, db, current_user)
    try:
        result = await DashboardService.collect_mysql_metrics(instance, password)
        return {"ok": True, "collected_at": result.get("timestamp")}
    except Exception as e:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail=str(e))
