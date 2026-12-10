"""
值班排班与升级 API

    GET    /alerts/oncall/schedules                    排班列表（含当前值班与未来班次）
    POST   /alerts/oncall/schedules                    创建排班
    PUT    /alerts/oncall/schedules/{id}               修改排班
    DELETE /alerts/oncall/schedules/{id}               删除排班（顶班记录级联删除）
    GET    /alerts/oncall/current?instance_id=         当前值班人（按实例解析）
    GET    /alerts/oncall/schedules/{id}/overrides     顶班列表
    POST   /alerts/oncall/schedules/{id}/overrides     新增顶班
    DELETE /alerts/oncall/schedules/{id}/overrides/{oid} 删除顶班

    GET    /alerts/escalation/policies                 策略列表（含被多少规则引用）
    POST   /alerts/escalation/policies                 创建策略
    PUT    /alerts/escalation/policies/{id}            修改策略
    DELETE /alerts/escalation/policies/{id}            删除策略（规则上的引用置空）

    GET    /alerts/events/{id}/escalations             某事件的升级时间线
    POST   /alerts/events/{id}/escalate                手动升一级

权限口径
--------
- 读：所有登录用户。值班表本来就该人人可查 —— 出了问题第一件事是「今天谁值班」。
- 写：仅管理员。排班与升级策略决定「半夜谁的电话会响」，属于全局配置，
  按实例授权管不到它（一条全局排班影响全部实例）。
"""
import json
import logging
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_user
from db.database import get_db
from models.alert import AlertEvent, AlertRule
from models.oncall import (
    AlertEscalationLog, EscalationPolicy, OncallOverride, OncallSchedule,
)
from models.user import User
from schemas.oncall import (
    CurrentOncallResponse, EscalationLogResponse, EscalationPolicyCreate,
    EscalationPolicyResponse, EscalationPolicyUpdate, EscalationStep,
    EventEscalationResponse, OncallMemberOut, OncallOverrideCreate,
    OncallOverrideResponse, OncallScheduleCreate, OncallScheduleResponse,
    OncallScheduleUpdate, OncallSlotOut,
)
from services import oncall_service as oc
from services.escalation_service import EscalationService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/alerts", tags=["值班与升级"])


# ── 公共 ────────────────────────────────────────────────────────────

def _assert_admin(user: User, action: str) -> None:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail=f"仅管理员可{action}")


async def _user_map(db: AsyncSession, ids: List[int]) -> dict:
    ids = [int(i) for i in ids if i]
    if not ids:
        return {}
    rows = list((await db.execute(select(User).where(User.id.in_(ids)))).scalars().all())
    return {u.id: u for u in rows}


async def _load_overrides(db: AsyncSession, schedule_ids: List[int]) -> dict:
    if not schedule_ids:
        return {}
    rows = list((await db.execute(
        select(OncallOverride).where(OncallOverride.schedule_id.in_(schedule_ids))
    )).scalars().all())
    out: dict = {}
    for o in rows:
        out.setdefault(o.schedule_id, []).append(o)
    return out


def _slot_out(slot: Optional[dict], users: dict) -> Optional[OncallSlotOut]:
    if not slot:
        return None
    uid = slot.get("user_id")
    u = users.get(uid) if uid else None
    return OncallSlotOut(
        user_id=uid,
        username=getattr(u, "username", None),
        full_name=getattr(u, "full_name", None),
        source=slot.get("source") or "rotation",
        start=slot.get("start") or slot.get("slot_start"),
        end=slot.get("end") or slot.get("slot_end"),
        state=slot.get("state") or "current",
    )


def _schedule_response(sched: OncallSchedule, overrides: List[OncallOverride],
                       users: dict, now: datetime, preview: int = 8) -> OncallScheduleResponse:
    members = oc.parse_int_list(sched.members)
    cur = oc.current_member(sched, overrides, now)
    note = None
    if cur is None:
        anchor = oc.as_naive(sched.anchor_at)
        if not sched.enabled:
            note = "排班已停用"
        elif anchor and anchor > now:
            note = f"排班尚未开始（起始 {anchor:%Y-%m-%d %H:%M}）"
        elif not members:
            note = "未配置值班成员"
        else:
            note = "当前算不出值班人"
    detail = []
    for uid in members:
        u = users.get(uid)
        detail.append(OncallMemberOut(
            user_id=uid,
            username=getattr(u, "username", None) or (None if u is None else f"#{uid}"),
            full_name=getattr(u, "full_name", None),
            active=bool(getattr(u, "is_active", False)) if u is not None else False,
        ))
    prev = oc.rotation_preview(sched, overrides, now, preview)
    return OncallScheduleResponse(
        id=sched.id,
        name=sched.name,
        description=sched.description,
        instance_ids=oc.schedule_scope_ids(sched),
        rotation=sched.rotation or "daily",
        anchor_at=oc.as_naive(sched.anchor_at),
        members=members,
        members_detail=detail,
        enabled=bool(sched.enabled),
        current=_slot_out(cur, users) if cur else None,
        current_note=note,
        next_handoff=oc.next_handoff(sched, overrides, now),
        preview=[_slot_out(p, users) for p in prev],
        created_at=oc.as_naive(sched.created_at),
    )


# ── 排班列表 ────────────────────────────────────────────────────────

@router.get("/oncall/schedules", response_model=List[OncallScheduleResponse])
async def list_schedules(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    now = datetime.now()
    rows = list((await db.execute(
        select(OncallSchedule).order_by(OncallSchedule.id.desc())
    )).scalars().all())
    ovs = await _load_overrides(db, [s.id for s in rows])
    uids = set()
    for s in rows:
        uids.update(oc.parse_int_list(s.members))
    users = await _user_map(db, list(uids))
    out = [_schedule_response(s, ovs.get(s.id, []), users, now) for s in rows]
    # 生效中的排前面：打开页面第一眼要看到「现在谁值班」
    out.sort(key=lambda s: (0 if s.current else 1, s.id), reverse=False)
    return out


@router.get("/oncall/current", response_model=CurrentOncallResponse)
async def current_oncall(
    instance_id: Optional[int] = Query(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    now = datetime.now()
    scheds = list((await db.execute(
        select(OncallSchedule).where(OncallSchedule.enabled.is_(True))
    )).scalars().all())
    sched = oc.find_schedule(scheds, instance_id, now)
    if sched is None:
        return CurrentOncallResponse(instance_id=instance_id,
                                     note="该实例没有适用的值班排班")
    ovs = list((await db.execute(
        select(OncallOverride).where(OncallOverride.schedule_id == sched.id)
    )).scalars().all())
    member = oc.current_member(sched, ovs, now)
    if member is None:
        return CurrentOncallResponse(instance_id=instance_id, schedule_id=sched.id,
                                     schedule_name=sched.name,
                                     note="排班当前算不出值班人")
    u = (await _user_map(db, [member["user_id"]])).get(member["user_id"])
    return CurrentOncallResponse(
        instance_id=instance_id,
        schedule_id=sched.id,
        schedule_name=sched.name,
        user_id=member["user_id"],
        username=getattr(u, "username", None),
        full_name=getattr(u, "full_name", None),
        source=member["source"],
        slot_start=member.get("slot_start"),
        slot_end=member.get("slot_end"),
        next_handoff=oc.next_handoff(sched, ovs, now),
        note="顶班中" if member["source"] == "override" else None,
    )


@router.post("/oncall/schedules", response_model=OncallScheduleResponse, status_code=201)
async def create_schedule(
    body: OncallScheduleCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _assert_admin(current_user, "创建值班排班")
    err = oc.validate_schedule(body.name, body.rotation, body.members, body.anchor_at)
    if err:
        raise HTTPException(status_code=400, detail=err)
    # 成员必须是真实存在的用户：排班表里出现一个不存在的 id，
    # 到时候「值班人」解析出来是个空字符串，升级通知就发不出去
    known = await _user_map(db, body.members)
    missing = [u for u in body.members if int(u) not in known]
    if missing:
        raise HTTPException(status_code=400, detail=f"用户不存在: {missing}")

    dup = (await db.execute(
        select(OncallSchedule).where(OncallSchedule.name == body.name.strip())
    )).scalars().first()
    if dup is not None:
        raise HTTPException(status_code=400, detail="排班名称已存在")

    sched = OncallSchedule(
        name=body.name.strip(),
        description=body.description,
        instance_ids=json.dumps(body.instance_ids) if body.instance_ids else None,
        rotation=(body.rotation or "daily").lower(),
        anchor_at=body.anchor_at.replace(tzinfo=None),
        members=json.dumps([int(m) for m in body.members]),
        enabled=body.enabled,
        created_by=current_user.id,
    )
    db.add(sched)
    await db.commit()
    await db.refresh(sched)
    return _schedule_response(sched, [], await _user_map(db, body.members), datetime.now())


@router.put("/oncall/schedules/{schedule_id}", response_model=OncallScheduleResponse)
async def update_schedule(
    schedule_id: int,
    body: OncallScheduleUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _assert_admin(current_user, "修改值班排班")
    sched = await db.get(OncallSchedule, schedule_id)
    if sched is None:
        raise HTTPException(status_code=404, detail="排班不存在")

    if body.instance_ids is not None:
        sched.instance_ids = json.dumps(body.instance_ids) if body.instance_ids else None
    if body.rotation is not None:
        sched.rotation = (body.rotation or "daily").lower()
    if body.anchor_at is not None:
        sched.anchor_at = body.anchor_at.replace(tzinfo=None)
    if body.members is not None:
        known = await _user_map(db, body.members)
        missing = [u for u in body.members if int(u) not in known]
        if missing:
            await db.rollback()
            raise HTTPException(status_code=400, detail=f"用户不存在: {missing}")
        sched.members = json.dumps([int(m) for m in body.members])
    if body.name is not None:
        sched.name = body.name.strip()
    if body.description is not None:
        sched.description = body.description or None
    if body.enabled is not None:
        sched.enabled = body.enabled

    # 改完再整体校验：单字段合法但组合起来可能算不出人（成员清空 / 周期拼错）
    err = oc.validate_schedule(sched.name, sched.rotation,
                               oc.parse_int_list(sched.members), sched.anchor_at)
    if err:
        await db.rollback()
        raise HTTPException(status_code=400, detail=err)

    await db.commit()
    await db.refresh(sched)
    ovs = list((await db.execute(
        select(OncallOverride).where(OncallOverride.schedule_id == sched.id)
    )).scalars().all())
    return _schedule_response(sched, ovs, await _user_map(db, oc.parse_int_list(sched.members)),
                              datetime.now())


@router.delete("/oncall/schedules/{schedule_id}")
async def delete_schedule(
    schedule_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _assert_admin(current_user, "删除值班排班")
    sched = await db.get(OncallSchedule, schedule_id)
    if sched is None:
        raise HTTPException(status_code=404, detail="排班不存在")
    await db.delete(sched)
    await db.commit()
    return {"success": True, "message": "排班已删除（顶班记录一并删除，历史升级记录保留）"}


# ── 顶班 ────────────────────────────────────────────────────────────

@router.get("/oncall/schedules/{schedule_id}/overrides",
            response_model=List[OncallOverrideResponse])
async def list_overrides(
    schedule_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows = list((await db.execute(
        select(OncallOverride).where(OncallOverride.schedule_id == schedule_id)
        .order_by(OncallOverride.start_at.desc())
    )).scalars().all())
    users = await _user_map(db, [o.user_id for o in rows])
    now = datetime.now()
    return [
        OncallOverrideResponse(
            id=o.id, schedule_id=o.schedule_id, user_id=o.user_id,
            username=getattr(users.get(o.user_id), "username", None),
            start_at=oc.as_naive(o.start_at), end_at=oc.as_naive(o.end_at),
            reason=o.reason,
            active_now=bool(oc.as_naive(o.start_at) <= now < oc.as_naive(o.end_at)),
        ) for o in rows
    ]


@router.post("/oncall/schedules/{schedule_id}/overrides",
             response_model=OncallOverrideResponse, status_code=201)
async def create_override(
    schedule_id: int,
    body: OncallOverrideCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _assert_admin(current_user, "设置临时顶班")
    sched = await db.get(OncallSchedule, schedule_id)
    if sched is None:
        raise HTTPException(status_code=404, detail="排班不存在")
    err = oc.validate_override(body.start_at.replace(tzinfo=None),
                               body.end_at.replace(tzinfo=None))
    if err:
        raise HTTPException(status_code=400, detail=err)
    if not await _user_map(db, [body.user_id]):
        raise HTTPException(status_code=400, detail="顶班用户不存在")

    ov = OncallOverride(
        schedule_id=schedule_id,
        user_id=int(body.user_id),
        start_at=body.start_at.replace(tzinfo=None),
        end_at=body.end_at.replace(tzinfo=None),
        reason=(body.reason or None),
        created_by=current_user.id,
    )
    db.add(ov)
    await db.commit()
    await db.refresh(ov)
    now = datetime.now()
    u = (await _user_map(db, [ov.user_id])).get(ov.user_id)
    return OncallOverrideResponse(
        id=ov.id, schedule_id=ov.schedule_id, user_id=ov.user_id,
        username=getattr(u, "username", None),
        start_at=oc.as_naive(ov.start_at), end_at=oc.as_naive(ov.end_at),
        reason=ov.reason,
        active_now=bool(oc.as_naive(ov.start_at) <= now < oc.as_naive(ov.end_at)),
    )


@router.delete("/oncall/schedules/{schedule_id}/overrides/{override_id}")
async def delete_override(
    schedule_id: int,
    override_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _assert_admin(current_user, "删除临时顶班")
    ov = await db.get(OncallOverride, override_id)
    if ov is None or ov.schedule_id != schedule_id:
        raise HTTPException(status_code=404, detail="顶班记录不存在")
    await db.delete(ov)
    await db.commit()
    return {"success": True, "message": "顶班已删除，该时段回到原轮转"}


# ── 升级策略 ────────────────────────────────────────────────────────

@router.get("/escalation/policies", response_model=List[EscalationPolicyResponse])
async def list_policies(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows = list((await db.execute(
        select(EscalationPolicy).order_by(EscalationPolicy.id.desc())
    )).scalars().all())
    counts = dict((await db.execute(
        select(AlertRule.escalation_policy_id, func.count())
        .where(AlertRule.escalation_policy_id.isnot(None))
        .group_by(AlertRule.escalation_policy_id)
    )).all())
    return [
        EscalationPolicyResponse(
            id=p.id, name=p.name, description=p.description,
            steps=[EscalationStep(**s) for s in oc.parse_steps(p.steps)],
            enabled=bool(p.enabled),
            rule_count=int(counts.get(p.id, 0)),
            created_at=oc.as_naive(p.created_at),
        ) for p in rows
    ]


@router.post("/escalation/policies", response_model=EscalationPolicyResponse, status_code=201)
async def create_policy(
    body: EscalationPolicyCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _assert_admin(current_user, "创建升级策略")
    raw = [s.model_dump() for s in body.steps]
    err = oc.validate_steps(raw)
    if err:
        raise HTTPException(status_code=400, detail=err)
    dup = (await db.execute(
        select(EscalationPolicy).where(EscalationPolicy.name == body.name.strip())
    )).scalars().first()
    if dup is not None:
        raise HTTPException(status_code=400, detail="策略名称已存在")

    steps = oc.normalize_steps(raw)
    policy = EscalationPolicy(
        name=body.name.strip(),
        description=body.description,
        steps=json.dumps(steps),
        enabled=body.enabled,
        created_by=current_user.id,
    )
    db.add(policy)
    await db.commit()
    await db.refresh(policy)
    return EscalationPolicyResponse(
        id=policy.id, name=policy.name, description=policy.description,
        steps=[EscalationStep(**s) for s in steps],
        enabled=bool(policy.enabled), rule_count=0,
        created_at=oc.as_naive(policy.created_at),
    )


@router.put("/escalation/policies/{policy_id}", response_model=EscalationPolicyResponse)
async def update_policy(
    policy_id: int,
    body: EscalationPolicyUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _assert_admin(current_user, "修改升级策略")
    policy = await db.get(EscalationPolicy, policy_id)
    if policy is None:
        raise HTTPException(status_code=404, detail="策略不存在")

    if body.steps is not None:
        raw = [s.model_dump() for s in body.steps]
        err = oc.validate_steps(raw)
        if err:
            raise HTTPException(status_code=400, detail=err)
        policy.steps = json.dumps(oc.normalize_steps(raw))
    if body.name is not None:
        policy.name = body.name.strip()
    if body.description is not None:
        policy.description = body.description or None
    if body.enabled is not None:
        policy.enabled = body.enabled

    await db.commit()
    await db.refresh(policy)
    count = (await db.execute(
        select(func.count()).select_from(AlertRule)
        .where(AlertRule.escalation_policy_id == policy.id)
    )).scalar() or 0
    return EscalationPolicyResponse(
        id=policy.id, name=policy.name, description=policy.description,
        steps=[EscalationStep(**s) for s in oc.parse_steps(policy.steps)],
        enabled=bool(policy.enabled), rule_count=int(count),
        created_at=oc.as_naive(policy.created_at),
    )


@router.delete("/escalation/policies/{policy_id}")
async def delete_policy(
    policy_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _assert_admin(current_user, "删除升级策略")
    policy = await db.get(EscalationPolicy, policy_id)
    if policy is None:
        raise HTTPException(status_code=404, detail="策略不存在")
    # 解绑规则，避免删除后规则指向一个不存在的策略（外键虽 SET NULL，
    # 但显式处理能给出准确提示）
    await db.execute(
        AlertRule.__table__.update()
        .where(AlertRule.escalation_policy_id == policy_id)
        .values(escalation_policy_id=None)
    )
    await db.delete(policy)
    await db.commit()
    return {"success": True, "message": "策略已删除，引用它的规则已改为不升级"}


# ── 事件升级时间线 ──────────────────────────────────────────────────

@router.get("/events/{event_id}/escalations", response_model=EventEscalationResponse)
async def event_escalations(
    event_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    ev = await db.get(AlertEvent, event_id)
    if ev is None:
        raise HTTPException(status_code=404, detail="告警事件不存在")
    await _check_instance_access(db, ev.instance_id, current_user)

    policy = await db.get(EscalationPolicy, ev.escalation_policy_id) \
        if ev.escalation_policy_id else None
    steps = oc.parse_steps(policy.steps) if policy else []
    logs = list((await db.execute(
        select(AlertEscalationLog).where(AlertEscalationLog.event_id == event_id)
        .order_by(AlertEscalationLog.id.asc())
    )).scalars().all())
    return EventEscalationResponse(
        event_id=ev.id,
        policy_id=ev.escalation_policy_id,
        policy_name=policy.name if policy else None,
        state=ev.escalation_state,
        step=int(ev.escalation_step or 0),
        total_steps=len(steps),
        started_at=oc.as_naive(ev.escalation_started_at),
        due_at=oc.as_naive(ev.escalation_due_at),
        logs=[
            EscalationLogResponse(
                id=g.id, step_index=g.step_index, target_type=g.target_type,
                target_label=g.target_label, outcome=g.outcome,
                notified_channels=g.notified_channels, note=g.note,
                created_at=oc.as_naive(g.created_at),
            ) for g in logs
        ],
    )


@router.post("/events/{event_id}/escalate")
async def escalate_now(
    event_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """手动升一级：值班人判断「这事我扛不住」时用，不等策略到期"""
    ev = await db.get(AlertEvent, event_id)
    if ev is None:
        raise HTTPException(status_code=404, detail="告警事件不存在")
    await _check_instance_access(db, ev.instance_id, current_user)
    if ev.status == "resolved":
        raise HTTPException(status_code=400, detail="事件已关闭，无需升级")
    if not ev.escalation_policy_id:
        raise HTTPException(status_code=400, detail="该事件没有绑定升级策略")

    policy = await db.get(EscalationPolicy, ev.escalation_policy_id)
    steps = oc.parse_steps(policy.steps) if policy else []
    if int(ev.escalation_step or 0) >= len(steps):
        raise HTTPException(status_code=400, detail="已经是最后一级，没有更高的人可叫")

    acted = await EscalationService._step(db, ev, datetime.now(), manual=True)
    await db.commit()
    return {"success": True,
            "step": int(ev.escalation_step or 0),
            "total_steps": len(steps),
            "outcome": acted.get("outcome")}


async def _check_instance_access(db: AsyncSession, instance_id: int, user: User) -> None:
    if user.role == "admin":
        return
    from services.permission_service import PermissionService
    if not await PermissionService.check_user_access(db, user.id, int(instance_id)):
        raise HTTPException(status_code=403, detail="您没有该实例的权限")
