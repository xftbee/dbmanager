"""
告警自动初诊 API（Step 27）

5 条路由：
    GET  /aiops/triage                 初诊列表（按实例权限裁剪，支持状态/级别/实例/分页）
    GET  /aiops/triage/stats           今日概览（初诊量 / 成功率 / 平均耗时 / Top 指标）
    GET  /aiops/triage/{id}            详情（结论 / 可疑项 / 证据计数 / 相似案例 / 建议动作）
    POST /aiops/triage/trigger         对某条告警人工补一次初诊
    POST /aiops/triage/{id}/rerun      重跑（自动跑失败了、或证据窗口想换个时间）

设计取舍：
- **人工触发只对「有实例权限」的人开放**：初诊会把该实例的变更、拓扑、宿主机水位
  全部摊开，等于一次完整诊断，权限必须与 RCA 一致。
- **不提供「批量重跑」**：初诊是自动产出的辅助信息，批量重跑等于用接口放大 RCA 负载，
  真需要就说清楚是哪几条。
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_user
from db.database import get_db
from models.user import User
from schemas.triage import TriageTriggerRequest
from services.instance_service import InstanceService
from services.permission_service import PermissionService
from services.triage_service import TriageService

router = APIRouter(prefix="/aiops/triage", tags=["告警自动初诊"])


def _fail(e: Exception) -> HTTPException:
    if isinstance(e, PermissionError):
        return HTTPException(status_code=403, detail=str(e))
    if isinstance(e, LookupError):
        return HTTPException(status_code=404, detail=str(e))
    return HTTPException(status_code=400, detail=str(e))


async def _accessible_ids(db: AsyncSession, user: User) -> Optional[List[int]]:
    """admin 返回 None（不限制），普通用户返回有权限的实例 id 列表"""
    if getattr(user, "role", "") in ("admin", "superadmin"):
        return None
    return await PermissionService.get_accessible_instance_ids(db, user.id)


async def _assert_instance_access(db: AsyncSession, user: User, instance_id: int) -> None:
    if not await InstanceService.get_instance(db, instance_id):
        raise LookupError("实例不存在")
    if getattr(user, "role", "") in ("admin", "superadmin"):
        return
    if not await PermissionService.check_user_access(db, user.id, instance_id):
        raise PermissionError("无权访问该实例")


# ── 列表 / 统计（放在 /{report_id} 之前） ──────────────────────────────
@router.get("")
async def list_triage(
    instance_id: Optional[int] = Query(None, description="限定实例"),
    status: Optional[str] = Query(None, description="pending / running / done / failed / skipped"),
    level: Optional[str] = Query(None, description="critical / warning / info"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    ids = await _accessible_ids(db, current_user)
    return await TriageService.list_reports(
        db, ids, instance_id=instance_id, status=status,
        level=level, page=page, page_size=page_size,
    )


@router.get("/stats")
async def triage_stats(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    ids = await _accessible_ids(db, current_user)
    return await TriageService.stats(db, ids)


@router.get("/{report_id}")
async def get_triage(
    report_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from models.triage import AlertTriageReport

    row = await db.get(AlertTriageReport, report_id)
    if row is None:
        raise HTTPException(status_code=404, detail="初诊报告不存在")
    try:
        await _assert_instance_access(db, current_user, row.instance_id)
    except Exception as e:  # noqa: BLE001
        raise _fail(e)
    return TriageService.serialize(row, full=True)


# ── 人工触发 / 重跑 ───────────────────────────────────────────────────
@router.post("/trigger")
async def trigger_triage(
    payload: TriageTriggerRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from models.alert import AlertEvent

    event = await db.get(AlertEvent, payload.event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="告警事件不存在")
    try:
        await _assert_instance_access(db, current_user, event.instance_id)
        row = await TriageService.trigger(db, current_user, payload.event_id)
        # 显式提交：execute() 内部已 commit 一次，这里再兜底一次，
        # 避免 execute 走到异常分支后残留未提交状态（Step 23/26 的同类坑）
        await db.commit()
        return TriageService.serialize(row, full=True)
    except Exception as e:  # noqa: BLE001
        raise _fail(e)


@router.post("/{report_id}/rerun")
async def rerun_triage(
    report_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from models.triage import AlertTriageReport

    row = await db.get(AlertTriageReport, report_id)
    if row is None:
        raise HTTPException(status_code=404, detail="初诊报告不存在")
    try:
        await _assert_instance_access(db, current_user, row.instance_id)
        row = await TriageService.rerun(db, current_user, report_id)
        await db.commit()
        return TriageService.serialize(row, full=True)
    except Exception as e:  # noqa: BLE001
        raise _fail(e)
