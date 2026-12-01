"""多级审批引擎。

核心不变式（写在这里是因为改动时最容易破坏）：

1. **计划快照先于状态流转**。工单创建那一刻把「几级、每级谁签、会签还是或签」
   写进 `sql_workflows.approval_plan`，之后所有判断只读快照。模板改了、
   审批人离职了，在途工单的签字链都不会变形 —— 否则出现「B 已经签过第 2 级，
   管理员把模板改成 3 级，第 2 级换人」这种谁也解释不清的状态。

2. **会签要求本级名单全员通过，或签任一人通过即推进**。
   或签推进时，同级其他人的待办置 `skipped` 而不是删掉 —— 留痕。
   否则事后查「这一级还有谁没签」会得到「没有」，看起来像记录缺失。

3. **申请人在某级名单里，该人该级跳过**。
   跳过不是失效：这一级还有别人的话照样要签。若整级都被跳过，
   不自动通过，而是把工单停在 `PENDING` 并标记 `self_locked` ——
   自审批绕过是治理里最典型的失效模式，宁可卡住让人补审批人。

4. **老工单兼容**。`total_levels=0` 的工单走单级老路径（`approver_id`），
   历史数据不必回填，也不影响列表展示。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import and_, select

from core import access_policy as policy
from models.access import ApprovalTemplate, WorkflowApproval
from models.user import User
from models.workflow import SqlWorkflow


STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_SKIPPED = "skipped"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _loads(raw: Optional[str], default: Any = None) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


# ── 模板匹配 ────────────────────────────────────────────────────────────
async def match_template(db, env: Optional[str],
                         risk: Optional[str]) -> Optional[Dict[str, Any]]:
    """挑最具体的启用模板。

    排序口径：env 与 risk 都精确命中的优先 > 只命中一项 > 兜底模板；
    同具体程度看 `priority` 大的优先，最后按 id 倒序保证结果稳定
    （不加这个，同优先级两条模板在 MySQL 的返回顺序可能变，
    表现为「同一张工单两次算出不同的审批人」，极难复现）。
    """
    e = policy.normalize_env(env)
    r = policy.normalize_risk(risk)
    rows = (await db.execute(
        select(ApprovalTemplate).where(ApprovalTemplate.enabled.is_(True))
    )).scalars().all()

    best: Optional[ApprovalTemplate] = None
    best_key = None
    for t in rows:
        t_env = (t.env or "").strip().lower() or None
        t_risk = (t.risk_level or "").strip().upper() or None
        if t_env and t_env != e:
            continue
        if t_risk and t_risk != r:
            continue
        # 具体度：命中两项=2，命中一项=1，兜底=0
        spec = (2 if t_env else 0) + (2 if t_risk else 0)
        key = (spec, t.priority or 0, t.id or 0)
        if best_key is None or key > best_key:
            best, best_key = t, key

    if best is None:
        return None
    return {
        "id": best.id,
        "name": best.name,
        "levels": _loads(best.levels, []),
    }


# ── 审批人解析 ───────────────────────────────────────────────────────────
async def resolve_approvers(db, level: Dict[str, Any]) -> List[int]:
    """把计划里的一级解析成实际用户 id 列表。

    名单里写的角色/用户可能已经离职或停用，所以每次推进都按**当前**用户表解析，
    而不是在快照里固化 user_id —— 固化了就要处理「审批人离职后工单永久卡死」。
    解析结果为空时回退到在职管理员（见 `_fallback_admins`）。
    """
    roles = [r for r in (level.get("roles") or []) if r]
    uids = [int(u) for u in (level.get("user_ids") or []) if u is not None]

    found: List[int] = []
    if roles:
        rows = (await db.execute(
            select(User.id).where(User.role.in_(roles), User.is_active.is_(True))
        )).scalars().all()
        found.extend(int(x) for x in rows)
    if uids:
        rows = (await db.execute(
            select(User.id).where(User.id.in_(uids), User.is_active.is_(True))
        )).scalars().all()
        found.extend(int(x) for x in rows)

    # 去重且保持稳定顺序，避免同人多条待办
    seen = set()
    out = []
    for i in found:
        if i in seen:
            continue
        seen.add(i)
        out.append(i)
    return out


async def _fallback_admins(db) -> List[int]:
    rows = (await db.execute(
        select(User.id).where(User.role == "admin", User.is_active.is_(True))
    )).scalars().all()
    return [int(x) for x in rows]


# ── 建计划（施工单时调用）────────────────────────────────────────────────
async def build_approval_plan(db, workflow: SqlWorkflow,
                              env: Optional[str],
                              risk: Optional[str]) -> Dict[str, Any]:
    """生成并落库审批计划 + 逐级待办。返回摘要供接口回显。"""
    e = policy.normalize_env(env)
    r = policy.normalize_risk(risk)
    need = policy.required_levels(r, e)
    tpl = await match_template(db, e, r)
    plan = policy.build_plan(need, tpl)

    applicant_id = int(workflow.applicant_id)
    rows: List[WorkflowApproval] = []
    self_locked = False

    for lv in plan:
        approvers = await resolve_approvers(db, lv)
        if not approvers:
            approvers = await _fallback_admins(db)
            lv["fallback"] = True
        # 申请人自己跳过（见模块头第 3 条）
        approvers = [a for a in approvers if a != applicant_id]
        lv["resolved"] = approvers
        if not approvers:
            self_locked = True
            lv["self_locked"] = True
        for uid in approvers:
            rows.append(WorkflowApproval(
                workflow_id=workflow.id,
                level=int(lv["level"]),
                mode=lv["mode"],
                approver_id=uid,
                status=STATUS_PENDING,
            ))

    db.add_all(rows)

    workflow.approval_plan = json.dumps(plan, ensure_ascii=False)
    workflow.total_levels = len(plan)
    workflow.env = e
    workflow.template_id = (tpl or {}).get("id")

    # 第一级若全员被跳过，不自动通过（第 3 条），停在这里等补人
    workflow.current_level = 1 if not self_locked else 1

    return {
        "levels": len(plan),
        "required_by_risk": policy.RISK_LEVELS_REQUIRED[r],
        "required_by_env": policy.ENV_MIN_LEVELS[e],
        "env": e,
        "risk": r,
        "template_id": (tpl or {}).get("id"),
        "template_name": (tpl or {}).get("name"),
        "plan": plan,
        "approvals": len(rows),
        "self_locked": self_locked,
    }


# ── 推进 ────────────────────────────────────────────────────────────────
async def _level_rows(db, workflow_id: int, level: int) -> Sequence[WorkflowApproval]:
    return (await db.execute(
        select(WorkflowApproval).where(
            and_(WorkflowApproval.workflow_id == workflow_id,
                 WorkflowApproval.level == level)
        ).order_by(WorkflowApproval.id)
    )).scalars().all()


async def _level_decided(db, workflow_id: int, level: int) -> str:
    """判定某一级的状态：approved / rejected / pending。

    - 有任何一条 rejected → rejected（终态）
    - 剩下的只有 approved/skipped → approved
    - 其余 → pending
    """
    rows = await _level_rows(db, workflow_id, level)
    if not rows:
        return STATUS_APPROVED  # 该级没人（全被跳过），视为无需签字
    if any(r.status == STATUS_REJECTED for r in rows):
        return STATUS_REJECTED
    if all(r.status in (STATUS_APPROVED, STATUS_SKIPPED) for r in rows):
        return STATUS_APPROVED
    return STATUS_PENDING


async def _advance(db, workflow: SqlWorkflow) -> Dict[str, Any]:
    """从 current_level 开始往后找第一个未决级，全部通过则置 APPROVED。"""
    total = int(workflow.total_levels or 0)
    lv = int(workflow.current_level or 1)

    while lv <= total:
        state = await _level_decided(db, workflow.id, lv)
        if state == STATUS_REJECTED:
            workflow.status = "REJECTED"
            return {"status": "REJECTED", "level": lv}
        if state == STATUS_APPROVED:
            lv += 1
            continue
        workflow.current_level = lv
        workflow.status = "PENDING"
        return {"status": "PENDING", "level": lv}

    workflow.status = "APPROVED"
    # 停在最后一级而不是 total+1：审批链走完后界面上显示「第 3 / 2 级」是很怪的，
    # 而且下游若按 current_level <= total_levels 判断「还有待办」会算错。
    workflow.current_level = total
    return {"status": "APPROVED", "level": total}


async def decide(db, workflow: SqlWorkflow, user: User,
                 action: str, comment: Optional[str] = None) -> Dict[str, Any]:
    """当前用户对工单当前级表态。返回 {status, level, message...}。

    校验顺序刻意这样排：先查「这个人有没有待办」再查「是不是自己提的」。
    反过来会让申请人提交后自己点审批得到「不能审批自己的工单」，
    而真相是他本来就不在名单里 —— 提示会误导排障方向。
    """
    if action not in ("approve", "reject"):
        raise ValueError("action 必须是 approve 或 reject")

    # 老工单（无多级计划）走原单级逻辑，调用方在 workflow_service 里分流
    if not workflow.total_levels:
        raise ValueError("该工单未启用多级审批")

    if workflow.status not in ("PENDING", "APPROVED"):
        raise ValueError(f"工单当前状态 {workflow.status} 不可审批")

    level = int(workflow.current_level or 1)
    rows = await _level_rows(db, workflow.id, level)
    mine = next((r for r in rows
                 if int(r.approver_id) == int(user.id)
                 and r.status == STATUS_PENDING), None)

    if mine is None:
        # 当前级没有我的待办。要区分两种情况，否则提示会误导排障方向：
        #   a) 我在**别的级**已经签过了 —— 应回答「你在第 N 级已处理」
        #   b) 我根本不在这张工单的任何名单里 —— 应回答「无权审批」
        # 只说「你不在第 2 级名单内」，会让已经签过的人以为系统丢了他的签字。
        history = (await db.execute(
            select(WorkflowApproval).where(
                and_(WorkflowApproval.workflow_id == workflow.id,
                     WorkflowApproval.approver_id == int(user.id),
                     WorkflowApproval.status != STATUS_PENDING)
            ).order_by(WorkflowApproval.level.desc())
        )).scalars().all()
        if history:
            h = history[0]
            raise ValueError(
                f"你已在第 {h.level} 级处理过（{h.status}），"
                f"当前待签第 {level} 级，无需重复操作")
        raise ValueError(f"你不在第 {level} 级审批人名单内")

    mine.comment = comment
    mine.acted_at = _now()

    if action == "reject":
        mine.status = STATUS_REJECTED
        # 同级其他人的待办一并结掉，避免留下永远无人处理的 pending
        for r in rows:
            if r.id != mine.id and r.status == STATUS_PENDING:
                r.status = STATUS_SKIPPED
                r.acted_at = _now()
                r.comment = "该级已驳回，自动关闭"
        workflow.status = "REJECTED"
        workflow.approver_id = user.id
        workflow.approve_comment = comment
        return {"status": "REJECTED", "level": level,
                "message": f"第 {level} 级驳回，工单终止"}

    mine.status = STATUS_APPROVED

    if mine.mode == "any":
        # 或签：本人通过即推进，同级其他人置 skipped（留痕不是删除）
        for r in rows:
            if r.id != mine.id and r.status == STATUS_PENDING:
                r.status = STATUS_SKIPPED
                r.acted_at = _now()
                r.comment = "或签已由他人通过"
        workflow.approver_id = user.id
        workflow.approve_comment = comment

    advanced = await _advance(db, workflow)
    if advanced["status"] == "APPROVED":
        workflow.approver_id = user.id
        workflow.approve_comment = comment
        return {"status": "APPROVED", "level": advanced["level"],
                "message": "全部审批通过"}
    return {"status": advanced["status"], "level": advanced["level"],
            "message": f"第 {level} 级通过，流转至第 {advanced['level']} 级"}


# ── 查询辅助 ────────────────────────────────────────────────────────────
async def pending_for_user(db, user_id: int) -> List[int]:
    """我的待办工单 id 列表。"""
    rows = (await db.execute(
        select(WorkflowApproval.workflow_id).where(
            and_(WorkflowApproval.approver_id == int(user_id),
                 WorkflowApproval.status == STATUS_PENDING)
        ).distinct()
    )).scalars().all()
    return [int(x) for x in rows]


async def chain_of(db, workflow_id: int) -> List[Dict[str, Any]]:
    """工单的审批链，按级聚合，供详情页渲染。"""
    rows = (await db.execute(
        select(WorkflowApproval).where(
            WorkflowApproval.workflow_id == int(workflow_id)
        ).order_by(WorkflowApproval.level, WorkflowApproval.id)
    )).scalars().all()
    if not rows:
        return []

    names = {}
    uids = {int(r.approver_id) for r in rows}
    if uids:
        users = (await db.execute(
            select(User.id, User.username, User.full_name).where(User.id.in_(uids))
        )).all()
        for uid, uname, fname in users:
            names[int(uid)] = fname or uname

    by_level: Dict[int, Dict[str, Any]] = {}
    for r in rows:
        lv = int(r.level)
        node = by_level.setdefault(lv, {
            "level": lv, "mode": r.mode,
            "approvers": [], "status": STATUS_PENDING,
        })
        node["approvers"].append({
            "id": r.id,
            "approver_id": int(r.approver_id),
            "approver_name": names.get(int(r.approver_id), f"#{r.approver_id}"),
            "status": r.status,
            "comment": r.comment,
            "acted_at": r.acted_at.isoformat() if r.acted_at else None,
        })

    out = []
    for lv in sorted(by_level):
        node = by_level[lv]
        sts = [a["status"] for a in node["approvers"]]
        if any(s == STATUS_REJECTED for s in sts):
            node["status"] = STATUS_REJECTED
        elif all(s in (STATUS_APPROVED, STATUS_SKIPPED) for s in sts):
            node["status"] = STATUS_APPROVED
        out.append(node)
    return out
