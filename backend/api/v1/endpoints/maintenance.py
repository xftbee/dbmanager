"""
维护窗口 API

    GET    /alerts/maintenance-windows          列表（含派生状态与是否可管理）
    POST   /alerts/maintenance-windows          创建
    PUT    /alerts/maintenance-windows/{id}     修改
    DELETE /alerts/maintenance-windows/{id}     删除（历史事件的 silence_reason 快照保留）
    POST   /alerts/maintenance-windows/{id}/end 提前结束
    GET    /alerts/maintenance-windows/active   当前生效（前端横幅）

权限口径
--------
- 列表：管理员看全部；非管理员看「作用范围落在自己权限内」的窗口，
  以及**全实例窗口**（他们正被这个窗口影响着，藏起来只会让人以为告警坏了）。
- 创建/修改/删除：管理员可操作任何窗口；非管理员只能操作「作用实例全部在
  自己权限内且非空」的窗口 —— 全实例窗口影响面最大，不允许普通用户创建。
- 创建时**逐个**校验实例权限，不接受「其中几个有权限就放行」。
"""
import json
import logging
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_user
from db.database import get_db
from models.alert import MaintenanceWindow
from models.user import User
from schemas.maintenance import (
    ActiveWindowResponse, MaintenanceWindowCreate, MaintenanceWindowResponse,
    MaintenanceWindowUpdate,
)
from services import maintenance_service as ms

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/alerts/maintenance-windows", tags=["维护窗口"])


# ── 权限 ────────────────────────────────────────────────────

async def _accessible_ids(db: AsyncSession, user: User) -> Optional[List[int]]:
    """None 表示无限制（管理员）"""
    if user.role == "admin":
        return None
    from services.permission_service import PermissionService
    return await PermissionService.get_accessible_instance_ids(db, user.id)


async def _assert_scope_allowed(db: AsyncSession, user: User, instance_ids: List[int]) -> None:
    """全实例窗口仅管理员；指定实例时必须每一个都有权限"""
    if user.role == "admin":
        return
    if not instance_ids:
        raise HTTPException(status_code=403,
                            detail="仅管理员可创建「全部实例」的维护窗口")
    from services.permission_service import PermissionService
    for iid in instance_ids:
        if not await PermissionService.check_user_access(db, user.id, int(iid)):
            raise HTTPException(status_code=403, detail=f"您没有实例 #{iid} 的权限")


def _can_manage(user: User, win: MaintenanceWindow, accessible: Optional[List[int]]) -> bool:
    if user.role == "admin":
        return True
    ids = ms.parse_int_list(win.instance_ids)
    if not ids:
        return False                       # 全实例窗口只有管理员能动
    allowed = set(accessible or [])
    return all(i in allowed for i in ids)


def _visible(user: User, win: MaintenanceWindow, accessible: Optional[List[int]]) -> bool:
    if user.role == "admin":
        return True
    ids = ms.parse_int_list(win.instance_ids)
    if not ids:
        return True                        # 全实例窗口对自己有影响，必须可见
    allowed = set(accessible or [])
    return bool(set(ids) & allowed)


def _to_response(win: MaintenanceWindow, user: User,
                 accessible: Optional[List[int]]) -> MaintenanceWindowResponse:
    data = ms.to_dict(win)
    data["can_manage"] = _can_manage(user, win, accessible)
    return MaintenanceWindowResponse(**data)


def _dump(values: List) -> str:
    return json.dumps(values)


# ── 列表 ────────────────────────────────────────────────────

@router.get("", response_model=List[MaintenanceWindowResponse])
async def list_windows(
    state: Optional[str] = Query(None, description="active/pending/expired/disabled"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    accessible = await _accessible_ids(db, current_user)
    rows = list((await db.execute(
        select(MaintenanceWindow).order_by(MaintenanceWindow.start_at.desc())
    )).scalars().all())

    now = datetime.now()
    out: List[MaintenanceWindowResponse] = []
    for win in rows:
        if not _visible(current_user, win, accessible):
            continue
        item = _to_response(win, current_user, accessible)
        if state and item.state != state:
            continue
        out.append(item)

    # 正在生效的排前面，其余按开始时间倒序（默认顺序对运维最没用）
    out.sort(key=lambda w: w.start_at or now, reverse=True)
    out.sort(key=lambda w: 0 if w.state == "active" else 1)
    return out


@router.get("/active", response_model=List[ActiveWindowResponse])
async def active_windows(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """当前生效的窗口（顶部横幅）。非管理员也返回全实例窗口 —— 他们正被静默影响。"""
    accessible = await _accessible_ids(db, current_user)
    rows = list((await db.execute(
        select(MaintenanceWindow).where(MaintenanceWindow.enabled.is_(True))
    )).scalars().all())
    rows = [w for w in rows if _visible(current_user, w, accessible)]
    summary = ms.active_summary(rows)
    return [ActiveWindowResponse(**s) for s in summary]


# ── 创建 ────────────────────────────────────────────────────

@router.post("", response_model=MaintenanceWindowResponse, status_code=201)
async def create_window(
    body: MaintenanceWindowCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    err = ms.validate_window(
        body.name, body.start_at, body.end_at, body.recurrence,
        body.recur_weekday, body.recur_until, body.levels,
    )
    if err:
        raise HTTPException(status_code=400, detail=err)
    await _assert_scope_allowed(db, current_user, body.instance_ids)

    # 指标名必须存在：写错一个指标名不会报错，只会让窗口「看起来配了但什么都没压住」
    if body.metrics:
        from services.vm_client import TREND_METRICS
        bad = [m for m in body.metrics if m not in TREND_METRICS]
        if bad:
            raise HTTPException(status_code=400, detail=f"不支持的指标: {bad}")

    win = MaintenanceWindow(
        name=body.name.strip(),
        reason=(body.reason or None),
        instance_ids=_dump(body.instance_ids) if body.instance_ids else None,
        metrics=_dump(body.metrics) if body.metrics else None,
        levels=_dump(body.levels) if body.levels else None,
        start_at=body.start_at.replace(tzinfo=None),
        end_at=body.end_at.replace(tzinfo=None),
        recurrence=(body.recurrence or "none").lower(),
        recur_weekday=body.recur_weekday if body.recurrence == "weekly" else None,
        recur_until=body.recur_until,
        enabled=body.enabled,
        created_by=current_user.id,
    )
    db.add(win)
    await db.commit()
    await db.refresh(win)
    return _to_response(win, current_user, await _accessible_ids(db, current_user))


# ── 修改 ────────────────────────────────────────────────────

@router.put("/{window_id}", response_model=MaintenanceWindowResponse)
async def update_window(
    window_id: int,
    body: MaintenanceWindowUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    win = await db.get(MaintenanceWindow, window_id)
    if not win:
        raise HTTPException(status_code=404, detail="维护窗口不存在")
    accessible = await _accessible_ids(db, current_user)
    if not _can_manage(current_user, win, accessible):
        raise HTTPException(status_code=403, detail="您没有权限修改该维护窗口")

    if body.instance_ids is not None:
        await _assert_scope_allowed(db, current_user, body.instance_ids)
        win.instance_ids = _dump(body.instance_ids) if body.instance_ids else None
    if body.metrics is not None:
        if body.metrics:
            from services.vm_client import TREND_METRICS
            bad = [m for m in body.metrics if m not in TREND_METRICS]
            if bad:
                raise HTTPException(status_code=400, detail=f"不支持的指标: {bad}")
        win.metrics = _dump(body.metrics) if body.metrics else None
    if body.levels is not None:
        win.levels = _dump(body.levels) if body.levels else None
    if body.name is not None:
        win.name = body.name.strip()
    if body.reason is not None:
        win.reason = body.reason or None
    if body.start_at is not None:
        win.start_at = body.start_at.replace(tzinfo=None)
    if body.end_at is not None:
        win.end_at = body.end_at.replace(tzinfo=None)
    if body.recurrence is not None:
        win.recurrence = (body.recurrence or "none").lower()
    if body.recur_weekday is not None:
        win.recur_weekday = body.recur_weekday
    if body.recur_until is not None:
        win.recur_until = body.recur_until
    if body.enabled is not None:
        win.enabled = body.enabled

    # 改完再校验一次：单看某个字段都合法，组合起来可能变成跨零点的每日窗口
    err = ms.validate_window(
        win.name, win.start_at, win.end_at, win.recurrence,
        win.recur_weekday, win.recur_until, ms.parse_str_list(win.levels),
    )
    if err:
        await db.rollback()
        raise HTTPException(status_code=400, detail=err)
    if win.recurrence != "weekly":
        win.recur_weekday = None

    await db.commit()
    await db.refresh(win)
    return _to_response(win, current_user, accessible)


# ── 提前结束 / 删除 ─────────────────────────────────────────

@router.post("/{window_id}/end")
async def end_window(
    window_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """提前结束维护窗口。

    单次窗口：把 end_at 收到当前时刻。
    重复窗口：**停用**（enabled=False），不改 end_at —— 重复窗口的时长由
    start_at/end_at 的差值决定，改 end_at 等于把所有未来场次一起改短，
    那是另一种操作，不该藏在「提前结束」这一个按钮后面。
    """
    win = await db.get(MaintenanceWindow, window_id)
    if not win:
        raise HTTPException(status_code=404, detail="维护窗口不存在")
    if not _can_manage(current_user, win, await _accessible_ids(db, current_user)):
        raise HTTPException(status_code=403, detail="您没有权限结束该维护窗口")

    now = datetime.now()

    if (win.recurrence or "none") != "none":
        # 重复窗口的「结束」是停用未来场次，与当前是否恰好在时段内无关：
        # 早上 10 点想撤掉今晚 23:00 的每日窗口，是正常需求。
        if not win.enabled:
            raise HTTPException(status_code=400, detail="该重复窗口已处于停用状态")
        win.enabled = False
        message = "重复窗口已停用：未来场次不再生效，已发生场次的时长不变"
    else:
        if not ms.is_window_active(win, now):
            raise HTTPException(status_code=400, detail="该窗口当前并未生效，无需结束")
        # 截到整秒：DATETIME 无小数位时 MySQL 会**四舍五入**，
        # 写 11:37:28.8 会变成 11:37:29，于是「提前结束」之后窗口还生效一秒。
        # 向下取整保证 end_at <= now，接口返回即可视为已结束。
        win.end_at = now.replace(microsecond=0)
        message = "窗口已提前结束"
    await db.commit()
    return {"success": True, "message": message}


@router.delete("/{window_id}")
async def delete_window(
    window_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    win = await db.get(MaintenanceWindow, window_id)
    if not win:
        raise HTTPException(status_code=404, detail="维护窗口不存在")
    if not _can_manage(current_user, win, await _accessible_ids(db, current_user)):
        raise HTTPException(status_code=403, detail="您没有权限删除该维护窗口")

    await db.delete(win)
    await db.commit()
    return {"success": True,
            "message": "窗口已删除；已产生的历史告警保留当时的窗口名快照"}
