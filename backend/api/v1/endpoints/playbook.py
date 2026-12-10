"""
Playbook 多步编排 API

    GET    /playbooks                          剧本列表
    GET    /playbooks/step-types               步骤类型与失败策略枚举（前端下拉用）
    POST   /playbooks                          创建剧本（整体校验步骤）
    GET    /playbooks/{id}                     剧本详情
    PUT    /playbooks/{id}                     修改剧本
    DELETE /playbooks/{id}                     删除剧本（历史运行记录保留，playbook_id 置空）
    POST   /playbooks/{id}/dry-run             干跑预览（展开步骤与风险，不执行）
    POST   /playbooks/validate                 校验一组步骤（编辑器保存前用）

    POST   /playbooks/{id}/runs                对某个告警事件执行剧本
    GET    /playbooks/runs                     运行记录列表
    GET    /playbooks/runs/{run_id}            运行详情（含每步留痕）
    POST   /playbooks/runs/{run_id}/resume     从失败步继续
    POST   /playbooks/runs/{run_id}/cancel     取消
    GET    /playbooks/by-event/{event_id}/runs 某事件的剧本运行记录

权限口径
--------
- 读：所有登录用户（剧本定义是「怎么处理这类故障」的团队知识，藏着没有意义）。
- 写与执行：仅管理员。执行会真实触发诊断、生成处置动作并提交审批，
  这不是「查一眼」，而是产生新的待办与审批单。
- 运行记录：管理员看全量；普通用户只看自己触发的（别人的处置上下文不该外泄）。
"""
import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_user
from db.database import get_db
from models.alert import AlertEvent
from models.playbook import Playbook, PlaybookRun, PlaybookStepRun
from models.user import User
from schemas.playbook import (
    PlaybookCreate, PlaybookDryRunResponse, PlaybookResponse, PlaybookRunCreate,
    PlaybookRunListResponse, PlaybookRunResponse, PlaybookUpdate,
    PlaybookValidateResponse,
)
from services import playbook_service as pb

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/playbooks", tags=["剧本编排"])


def _assert_admin(user: User, action: str) -> None:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail=f"仅管理员可{action}")


async def _get_playbook(db: AsyncSession, playbook_id: int) -> Playbook:
    row = await db.get(Playbook, playbook_id)
    if row is None:
        raise HTTPException(status_code=404, detail="剧本不存在")
    return row


async def _get_run(db: AsyncSession, run_id: int, user: User) -> PlaybookRun:
    row = await db.get(PlaybookRun, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="运行记录不存在")
    if user.role != "admin" and row.triggered_by != user.id:
        raise HTTPException(status_code=403, detail="无权查看他人触发的剧本运行")
    return row


# ── 枚举与校验（放在 /{id} 之前，避免被动态段吃掉）──────────────────────

@router.get("/step-types")
async def step_types(user: User = Depends(get_current_user)):
    """步骤类型与失败策略枚举 —— 前端下拉与文案统一从后端取，避免两处各写一套"""
    return {
        "step_types": [{"value": k, "label": v} for k, v in pb.STEP_TYPES.items()],
        "on_fail": [{"value": k, "label": v} for k, v in pb.ON_FAIL.items()],
        "max_steps": pb.MAX_STEPS,
    }


@router.post("/validate", response_model=PlaybookValidateResponse)
async def validate_steps(payload: dict, user: User = Depends(get_current_user)):
    steps = payload.get("steps")
    ok, errs = pb.validate_steps(steps)
    return {"ok": ok, "errors": errs}


# ── 执行与运行记录 ───────────────────────────────────────────────────

@router.post("/{playbook_id}/runs", response_model=PlaybookRunResponse)
async def start_run(
    playbook_id: int,
    payload: PlaybookRunCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _assert_admin(user, "执行剧本")
    playbook = await _get_playbook(db, playbook_id)

    event = await db.get(AlertEvent, payload.event_id) if payload.event_id else None
    if payload.event_id and event is None:
        raise HTTPException(status_code=404, detail="告警事件不存在")

    try:
        run = await pb.create_run(db, playbook, event, user)
    except pb.PlaybookError as e:
        raise HTTPException(status_code=400, detail=str(e))

    await db.flush()
    # 立刻推进一次：让「点一下就能看到结果」的步骤（诊断/等待）当下就有反馈，
    # 而不是等下一次 10s 扫描。等待型步骤会在 advance 内直接返回 waiting。
    run = await pb.advance(db, run)
    await db.commit()
    await db.refresh(run)

    steps = list((await db.execute(
        select(PlaybookStepRun).where(PlaybookStepRun.run_id == run.id)
    )).scalars().all())
    return pb.serialize_run(run, steps)


@router.get("/runs", response_model=PlaybookRunListResponse)
async def list_runs(
    playbook_id: Optional[int] = Query(None),
    event_id: Optional[int] = Query(None),
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    cond = []
    if playbook_id:
        cond.append(PlaybookRun.playbook_id == playbook_id)
    if event_id:
        cond.append(PlaybookRun.event_id == event_id)
    if status:
        cond.append(PlaybookRun.status == status)
    if user.role != "admin":
        cond.append(PlaybookRun.triggered_by == user.id)

    total = (await db.execute(
        select(func.count(PlaybookRun.id)).where(*cond)
    )).scalar() or 0
    rows = list((await db.execute(
        select(PlaybookRun).where(*cond)
        .order_by(PlaybookRun.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all())
    return {"total": total, "items": [pb.serialize_run_brief(r) for r in rows]}


@router.get("/runs/{run_id}", response_model=PlaybookRunResponse)
async def get_run(
    run_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    run = await _get_run(db, run_id, user)
    steps = list((await db.execute(
        select(PlaybookStepRun).where(PlaybookStepRun.run_id == run.id)
    )).scalars().all())
    return pb.serialize_run(run, steps)


@router.post("/runs/{run_id}/resume", response_model=PlaybookRunResponse)
async def resume_run(
    run_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _assert_admin(user, "续跑剧本")
    run = await _get_run(db, run_id, user)
    try:
        await pb.resume(db, run, user)
    except pb.PlaybookError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await db.commit()
    await db.refresh(run)
    steps = list((await db.execute(
        select(PlaybookStepRun).where(PlaybookStepRun.run_id == run.id)
    )).scalars().all())
    return pb.serialize_run(run, steps)


@router.post("/runs/{run_id}/cancel", response_model=PlaybookRunResponse)
async def cancel_run(
    run_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _assert_admin(user, "取消剧本")
    run = await _get_run(db, run_id, user)
    try:
        await pb.cancel(db, run, user)
    except pb.PlaybookError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await db.commit()
    await db.refresh(run)
    return pb.serialize_run(run, None)


@router.get("/by-event/{event_id}/runs", response_model=List[PlaybookRunResponse])
async def runs_of_event(
    event_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    cond = [PlaybookRun.event_id == event_id]
    if user.role != "admin":
        cond.append(PlaybookRun.triggered_by == user.id)
    rows = list((await db.execute(
        select(PlaybookRun).where(*cond).order_by(PlaybookRun.id.desc()).limit(50)
    )).scalars().all())
    return [pb.serialize_run_brief(r) for r in rows]

# ── 剧本 CRUD ───────────────────────────────────────────────────────

@router.get("", response_model=List[PlaybookResponse])
async def list_playbooks(
    keyword: Optional[str] = Query(None, description="按名称/描述模糊匹配"),
    enabled: Optional[bool] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stmt = select(Playbook).order_by(Playbook.id.desc())
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(Playbook.name.like(like) | Playbook.description.like(like))
    if enabled is not None:
        stmt = stmt.where(Playbook.enabled.is_(enabled))
    rows = list((await db.execute(stmt)).scalars().all())
    return [pb.serialize_playbook(r) for r in rows]


@router.post("", response_model=PlaybookResponse, status_code=201)
async def create_playbook(
    payload: PlaybookCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _assert_admin(user, "创建剧本")

    ok, errs = pb.validate_steps(payload.steps)
    if not ok:
        raise HTTPException(status_code=400, detail="步骤不合法：" + "；".join(errs[:5]))

    exists = (await db.execute(
        select(Playbook).where(Playbook.name == payload.name)
    )).scalars().first()
    if exists is not None:
        raise HTTPException(status_code=400, detail="剧本名已存在")

    row = Playbook(
        name=payload.name,
        description=payload.description,
        steps=pb._dumps(payload.steps),
        instance_ids=pb._dumps(payload.instance_ids or []),
        enabled=payload.enabled,
        created_by=user.id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return pb.serialize_playbook(row)


@router.get("/{playbook_id}", response_model=PlaybookResponse)
async def get_playbook(
    playbook_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return pb.serialize_playbook(await _get_playbook(db, playbook_id))


@router.put("/{playbook_id}", response_model=PlaybookResponse)
async def update_playbook(
    playbook_id: int,
    payload: PlaybookUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _assert_admin(user, "修改剧本")
    row = await _get_playbook(db, playbook_id)

    if payload.name and payload.name != row.name:
        exists = (await db.execute(
            select(Playbook).where(Playbook.name == payload.name,
                                   Playbook.id != playbook_id)
        )).scalars().first()
        if exists is not None:
            raise HTTPException(status_code=400, detail="剧本名已存在")
        row.name = payload.name

    if payload.description is not None:
        row.description = payload.description
    if payload.steps is not None:
        ok, errs = pb.validate_steps(payload.steps)
        if not ok:
            raise HTTPException(status_code=400, detail="步骤不合法：" + "；".join(errs[:5]))
        row.steps = pb._dumps(payload.steps)
    if payload.instance_ids is not None:
        row.instance_ids = pb._dumps(payload.instance_ids)
    if payload.enabled is not None:
        row.enabled = payload.enabled

    await db.commit()
    await db.refresh(row)
    return pb.serialize_playbook(row)


@router.delete("/{playbook_id}")
async def delete_playbook(
    playbook_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _assert_admin(user, "删除剧本")
    row = await _get_playbook(db, playbook_id)
    running = (await db.execute(
        select(func.count(PlaybookRun.id)).where(
            PlaybookRun.playbook_id == playbook_id,
            PlaybookRun.status.in_(pb.RUN_ACTIVE))
    )).scalar() or 0
    if running:
        raise HTTPException(status_code=400,
                            detail=f"仍有 {running} 次运行未结束，先取消后再删除")
    await db.delete(row)
    await db.commit()
    return {"deleted": playbook_id}


@router.post("/{playbook_id}/dry-run", response_model=PlaybookDryRunResponse)
async def dry_run(
    playbook_id: int,
    event_id: Optional[int] = Query(None, description="给定时带上事件上下文"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    row = await _get_playbook(db, playbook_id)
    event = await db.get(AlertEvent, event_id) if event_id else None
    return pb.preview(row, event)

