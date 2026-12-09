"""
变更事件 API

    GET  /changes     时间轴查询（实例 / 来源 / 时间窗 / 分页）
    POST /changes     人工登记变更（发版、扩容、主从切换等平台外动作）

安全约束（对齐项目既有规范）：
- 全部接口需登录
- 非 admin 只能看到自己有权限实例的变更 + 平台级变更（instance_id 为空）
- 人工登记需写该实例的权限，operator 取当前登录用户（不接受前端传入，防伪造）
"""
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_user
from db.database import get_db
from models.user import User
from schemas.change import ChangeCreate, ChangeListResponse, ChangeResponse
from services.change_service import ChangeService, SOURCE_LABELS, VALID_SOURCES
from services.instance_service import InstanceService
from services.permission_service import PermissionService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/changes", tags=["变更时间轴"])


@router.get("/sources", summary="变更来源枚举（前端下拉用）")
async def list_sources(current_user: User = Depends(get_current_user)):
    return [{"value": k, "label": v} for k, v in SOURCE_LABELS.items()]


@router.get("", response_model=ChangeListResponse, summary="变更时间轴")
async def list_changes(
    instance_id: Optional[int] = Query(None, description="只看某实例"),
    source: Optional[str] = Query(None, description="来源过滤：workflow/remediation/backup/config/manual..."),
    hours: int = Query(24, ge=1, le=720, description="回溯小时数"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    include_alerts: bool = Query(
        False, description="同时返回同窗口告警，并标注每条变更之后的关联告警"
    ),
    alert_window_minutes: int = Query(
        30, ge=1, le=720, description="因果观察窗：变更后多少分钟内的同实例告警算关联"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if instance_id is not None and current_user.role != "admin":
        if not await PermissionService.check_instance_access(db, current_user.id, instance_id):
            raise HTTPException(status_code=403, detail="您没有权限查看此实例的变更")

    accessible = None
    if current_user.role != "admin":
        accessible = await PermissionService.get_accessible_instance_ids(db, current_user.id)

    return await ChangeService.list_changes(
        db,
        accessible_instance_ids=accessible,
        instance_id=instance_id,
        source=source,
        hours=hours,
        page=page,
        page_size=page_size,
        include_alerts=include_alerts,
        alert_window_minutes=alert_window_minutes,
    )


@router.post("", response_model=ChangeResponse, summary="人工登记变更")
async def create_change(
    body: ChangeCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if body.source not in VALID_SOURCES:
        raise HTTPException(status_code=400, detail=f"不支持的变更来源：{body.source}")

    instance_name = None
    if body.instance_id is not None:
        inst = await InstanceService.get_instance(db, body.instance_id)
        if not inst:
            raise HTTPException(status_code=404, detail="实例不存在")
        if current_user.role != "admin":
            if not await PermissionService.check_instance_access(db, current_user.id, body.instance_id):
                raise HTTPException(status_code=403, detail="您没有权限登记此实例的变更")
        instance_name = inst.name

    change = await ChangeService.record_change(
        source=body.source,
        title=body.title,
        instance_id=body.instance_id,
        instance_name=instance_name,
        detail=body.detail,
        trace_id=body.trace_id,
        operator_id=current_user.id,
        operator_name=current_user.username,
        occurred_at=body.occurred_at,
    )
    if change is None:
        raise HTTPException(status_code=500, detail="变更事件写入失败")

    # 直接用写入结果回显：不要用本请求的 session 回读，
    # MySQL REPEATABLE READ 下该事务快照看不到另一个 session 刚提交的行
    return change
