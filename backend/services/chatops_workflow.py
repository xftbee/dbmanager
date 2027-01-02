"""ChatOps 内的 SQL 工单查询与审批（issue #14）。

设计要点
--------
1. **判定只走一条路**：真正表态一律调 `WorkflowService.approve_workflow` →
   `approval_service.decide`／单级老逻辑，IM 侧只做解析、二次确认与展示，
   不复制校验规则（复制出来的规则迟早与 Web 端漂移）。
2. **先预检再发确认**：没有资格的人连「确认令牌」都拿不到；确认时再预检
   一次 —— 两步之间别人可能已经推进了级次。
3. **二次确认落库**：`chatops_confirmations` 一条记录、单次消费、带有效期。
   并发「确认」用 `UPDATE ... WHERE status='pending'` 原子占坑，只有一个成功。
4. **审计来源标记 ChatOps**：`workflow_approve` / `workflow_reject`，
   detail 里写清楚平台与级次，失败也记。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, desc, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from models.access import WorkflowApproval
from models.ai import ChatOpsConfirmation
from models.user import User
from models.workflow import SqlWorkflow
from services import approval_service
from services.audit_service import AuditService
from services.workflow_service import WorkflowService

#: `WF123` / `wf 123` / `WF#123`
_WF_PREFIXED = re.compile(r"^wf\s*#?\s*(\d{1,10})$", re.I)
#: 上面这些 + 纯数字 / `#123`
_WF_ANY = re.compile(r"^(?:wf\s*)?#?\s*(\d{1,10})$", re.I)

_STATUS_TEXT = {
    "DRAFT": "草稿",
    "PENDING": "待审批",
    "APPROVED": "已通过（待执行）",
    "REJECTED": "已驳回",
    "EXECUTING": "执行中",
    "SUCCESS": "执行成功",
    "FAILED": "执行失败",
    "RESULT_UNKNOWN": "执行结果未知（需人工核对）",
}


def parse_wf_ref(text: str) -> Optional[int]:
    """解析工单号；接受 `WF123` / `wf 123` / `#123` / `123`。"""
    m = _WF_ANY.match((text or "").strip())
    return int(m.group(1)) if m else None


def is_prefixed_wf_ref(text: str) -> bool:
    """是否显式写了 WF 前缀（用于把「审批 WF12」与「审批 12」区分开）。"""
    return bool(_WF_PREFIXED.match((text or "").strip()))


def _short(text: Optional[str], limit: int = 120) -> str:
    s = (text or "").replace("\r", " ").replace("\n", " ")
    return s if len(s) <= limit else s[:limit] + "…"


async def _load_wf(db: AsyncSession, wf_id: int) -> Optional[SqlWorkflow]:
    return (await db.execute(
        select(SqlWorkflow).where(SqlWorkflow.id == wf_id)
    )).scalar_one_or_none()


async def _user_names(db: AsyncSession, ids: List[int]) -> Dict[int, str]:
    ids = [int(i) for i in set(ids) if i is not None]
    if not ids:
        return {}
    rows = (await db.execute(
        select(User.id, User.username, User.full_name).where(User.id.in_(ids))
    )).all()
    return {int(uid): (fname or uname) for uid, uname, fname in rows}


# ── 预检（与 Web 端口径一致，只为提前给出可读原因）──────────────────────
async def precheck(db: AsyncSession, wf: SqlWorkflow, user: User
                   ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """能否由该用户在 ChatOps 表态。返回 (allowed, reason, 当前级节点)。"""
    status = (wf.status or "").upper()
    if int(wf.applicant_id or 0) == int(user.id):
        return False, "不能审批自己提交的工单", None
    if int(wf.total_levels or 0) > 0:
        if status not in ("PENDING", "APPROVED"):
            return False, f"工单当前状态为 {status}，不可审批（请到平台查看）", None
        level = int(wf.current_level or 1)
        chain = await approval_service.chain_of(db, wf.id)
        node = next((n for n in chain if int(n["level"]) == level), None)
        if node is None:
            return False, f"审批链缺少第 {level} 级记录，请到平台处理", None
        mode = node.get("mode") or "any"
        if mode not in ("any", "all"):
            return False, f"该级审批模式 {mode!r} 暂不支持在 IM 内处理，请到平台操作", node
        mine = any(int(a["approver_id"]) == int(user.id) and a["status"] == "pending"
                   for a in node.get("approvers") or [])
        if not mine:
            acted = next(
                (n for n in chain
                 for a in (n.get("approvers") or [])
                 if int(a["approver_id"]) == int(user.id) and a["status"] != "pending"),
                None,
            )
            if acted is not None:
                a = next(x for x in acted["approvers"]
                         if int(x["approver_id"]) == int(user.id) and x["status"] != "pending")
                return (False,
                        f"你已在第 {acted['level']} 级处理过（{a['status']}），"
                        f"当前待签第 {level} 级，无需重复操作", node)
            return False, f"你不在第 {level} 级审批人名单内", node
        return True, "", node
    # 老工单单级路径：与 /workflow/{id}/approve 一致，仅管理员
    if status != "PENDING":
        return False, f"工单当前状态为 {status}，不可审批", None
    if user.role != "admin":
        return False, "该工单为单级审批（老工单），仅管理员可审批，请到平台处理", None
    return True, "", None


# ── 展示 ───────────────────────────────────────────────────────────────
async def format_detail(db: AsyncSession, wf: SqlWorkflow, user: User) -> str:
    status = (wf.status or "").upper()
    lines = [
        f"【工单 #{wf.id}】{wf.title}",
        f"状态：{_STATUS_TEXT.get(status, status)}（{status}）"
        f"　风险：{wf.risk_level or '-'}　环境：{wf.env or '-'}",
    ]
    if wf.database_name:
        lines.append(f"目标库：{wf.database_name}")
    lines.append(f"SQL：{_short(wf.sql_content, 160)}")

    total = int(wf.total_levels or 0)
    if total > 0:
        chain = await approval_service.chain_of(db, wf.id)
        level = int(wf.current_level or 1)
        names = await _user_names(
            db, [int(a["approver_id"]) for n in chain for a in n.get("approvers") or []])
        lines.append(f"审批进度：第 {level} / {total} 级")
        node = next((n for n in chain if int(n["level"]) == level), None)
        if node:
            mode_txt = "会签（全员通过）" if node.get("mode") == "all" else "或签（任一通过）"
            pending = [names.get(int(a["approver_id"]), f"#{a['approver_id']}")
                       for a in node["approvers"] if a["status"] == "pending"]
            lines.append(f"当前级：{mode_txt}，剩余审批人 {len(pending)} 位"
                         + (f"：{'、'.join(pending)}" if pending else ""))
            for a in node["approvers"]:
                mark = {"pending": "⏳待签", "approved": "✅已通过",
                        "rejected": "❌已驳回", "skipped": "➖已跳过"}.get(a["status"], a["status"])
                lines.append(f"  · {names.get(int(a['approver_id']), '#' + str(a['approver_id']))}：{mark}")
        else:
            lines.append("当前级审批链缺失，请到平台处理")
    else:
        lines.append("审批方式：单级审批（仅管理员）")

    allowed, reason, _ = await precheck(db, wf, user)
    if allowed:
        lines.append(f"你可以审批：发送「审批 WF{wf.id}」或「驳回 WF{wf.id} 意见」")
    else:
        lines.append(f"你当前不可审批：{reason}")
    return "\n".join(lines)


async def list_mine(db: AsyncSession, user: User) -> str:
    """待我审批的工单：多级待办 + 管理员视角下的老单级待审批。"""
    mine_ids = await approval_service.pending_for_user(db, user.id)
    wfs: List[SqlWorkflow] = []
    if mine_ids:
        rows = (await db.execute(
            select(SqlWorkflow).where(
                SqlWorkflow.id.in_(mine_ids),
                SqlWorkflow.status.in_(["PENDING", "APPROVED"]),
                SqlWorkflow.applicant_id != user.id,
            ).order_by(desc(SqlWorkflow.created_at)).limit(10)
        )).scalars().all()
        wfs.extend(rows)
    if user.role == "admin":
        legacy = (await db.execute(
            select(SqlWorkflow).where(
                SqlWorkflow.status == "PENDING",
                (SqlWorkflow.total_levels == 0) | (SqlWorkflow.total_levels.is_(None)),
                SqlWorkflow.applicant_id != user.id,
            ).order_by(desc(SqlWorkflow.created_at)).limit(5)
        )).scalars().all()
        seen = {w.id for w in wfs}
        wfs.extend(w for w in legacy if w.id not in seen)
    if not wfs:
        return "你当前没有待审批的工单。发送「工单 <ID>」查看指定工单。"
    lines = [f"待你审批的工单（{len(wfs)} 张）："]
    for w in wfs:
        lv = f"第 {w.current_level or 1}/{w.total_levels} 级" if (w.total_levels or 0) else "单级"
        lines.append(f"• #{w.id} {w.title}（{w.risk_level or '-'} / {lv}）")
    lines.append("查看详情：发送「工单 <ID>」；审批：发送「审批 WF<ID>」。")
    return "\n".join(lines)


# ── 二次确认 ───────────────────────────────────────────────────────────
async def _invalidate_pending(db: AsyncSession, platform: str, open_id: str,
                              workflow_id: int) -> None:
    await db.execute(
        update(ChatOpsConfirmation).where(
            and_(ChatOpsConfirmation.platform == platform,
                 ChatOpsConfirmation.open_id == open_id,
                 ChatOpsConfirmation.workflow_id == workflow_id,
                 ChatOpsConfirmation.status == "pending"),
        ).values(status="cancelled")
    )


async def start_confirmation(db: AsyncSession, platform: str, open_id: str,
                             user: User, wf_id: int, action: str,
                             comment: Optional[str] = None) -> str:
    wf = await _load_wf(db, wf_id)
    if wf is None:
        return f"工单 #{wf_id} 不存在。"
    verb = "审批" if action == "approve" else "驳回"
    allowed, reason, _ = await precheck(db, wf, user)
    if not allowed:
        return f"无法{verb}工单 #{wf_id}：{reason}"
    if action == "reject" and not (comment or "").strip():
        return f"用法：驳回 WF{wf_id} <驳回意见>（意见不能为空）。"

    # 同一用户同一工单的旧待确认作废：避免「先点审批、又点驳回」两条都还能确认
    await _invalidate_pending(db, platform, open_id, wf_id)
    ttl = max(1, int(getattr(settings, "CHATOPS_CONFIRM_TTL", 120) or 120))
    now = datetime.now()
    db.add(ChatOpsConfirmation(
        platform=platform, open_id=open_id, user_id=user.id,
        action=action, workflow_id=wf_id,
        comment=(comment or "").strip() or None,
        status="pending",
        expires_at=now + timedelta(seconds=ttl),
    ))
    await db.flush()

    cmd = f"确认{'审批' if action == 'approve' else '驳回'} WF{wf_id}"
    lines = [f"请确认：{verb}工单 #{wf_id}「{wf.title}」"]
    if action == "reject" and comment:
        lines.append(f"驳回意见：{_short(comment, 100)}")
    # 会签/多级场景补充当前级次与剩余审批人
    if int(wf.total_levels or 0) > 0:
        chain = await approval_service.chain_of(db, wf.id)
        level = int(wf.current_level or 1)
        node = next((n for n in chain if int(n["level"]) == level), None)
        if node:
            names = await _user_names(
                db, [int(a["approver_id"]) for a in node["approvers"]])
            pending = [names.get(int(a["approver_id"]), f"#{a['approver_id']}")
                       for a in node["approvers"] if a["status"] == "pending"]
            extra = ""
            if node.get("mode") == "all" and pending:
                extra = f"（会签，全员通过才推进；本级还剩 {len(pending)} 人待签：{'、'.join(pending)}）"
            elif pending:
                extra = f"（或签，本级还剩 {len(pending)} 人待签：{'、'.join(pending)}）"
            lines.append(f"当前级次：第 {level}/{int(wf.total_levels)} 级{extra}")
    lines.append(f"回复「{cmd}」完成操作（{ttl} 秒内有效，超时请重新发起）。")
    return "\n".join(lines)


async def confirm(db: AsyncSession, platform: str, open_id: str,
                  user: User, wf_id: int, action: str) -> str:
    verb = "审批" if action == "approve" else "驳回"
    now = datetime.now()
    rows = (await db.execute(
        select(ChatOpsConfirmation).where(
            and_(ChatOpsConfirmation.platform == platform,
                 ChatOpsConfirmation.open_id == open_id,
                 ChatOpsConfirmation.workflow_id == wf_id,
                 ChatOpsConfirmation.action == action)
        ).order_by(desc(ChatOpsConfirmation.id)).limit(1)
    )).scalars().all()
    row = rows[0] if rows else None
    if row is None:
        return (f"没有待确认的{verb}操作。请先发送「{verb} WF{wf_id}」发起确认。")
    if row.status == "consumed":
        return f"工单 #{wf_id} 的{verb}已确认过，请勿重复提交。"
    if row.status == "cancelled":
        return f"上一次{verb}确认已被新的确认替换或已取消，请重新发起。"
    if row.status == "expired" or row.expires_at < now:
        if row.status == "pending":
            row.status = "expired"
            await db.flush()
        ttl = max(1, int(getattr(settings, "CHATOPS_CONFIRM_TTL", 120) or 120))
        return f"确认已超时（超过 {ttl} 秒），请重新发送「{verb} WF{wf_id}」。"

    # 原子占坑：并发确认只有一个能把 pending 改成 consumed
    res = await db.execute(
        update(ChatOpsConfirmation).where(
            and_(ChatOpsConfirmation.id == row.id,
                 ChatOpsConfirmation.status == "pending"),
        ).values(status="consumed", consumed_at=now)
    )
    if getattr(res, "rowcount", 0) != 1:
        return f"该确认已被处理或已失效，请重新发送「{verb} WF{wf_id}」。"
    await db.flush()

    wf = await _load_wf(db, wf_id)
    if wf is None:
        return f"工单 #{wf_id} 不存在。"
    allowed, reason, _ = await precheck(db, wf, user)
    if not allowed:
        await _audit(db, user, action, wf, platform, "error", reason)
        return f"{verb}失败：{reason}"

    comment = row.comment or f"ChatOps {verb}"
    before_level = int(wf.current_level or 1)
    try:
        wf = await WorkflowService.approve_workflow(
            db, wf_id, user.id, action, comment)
        await db.flush()
    except ValueError as e:
        await _audit(db, user, action, wf, platform, "error", str(e))
        return f"{verb}失败：{e}"

    status = (wf.status or "").upper()
    await _audit(db, user, action, wf, platform, "success",
                 f"级次 {before_level} → {wf.current_level}/{wf.total_levels or 1}")

    wf_id_txt = f"#{wf.id}「{wf.title}」"
    if action == "reject" or status == "REJECTED":
        return f"已驳回工单 {wf_id_txt}，状态 REJECTED，流程终止。"
    if status == "APPROVED":
        return (f"✅ 工单 {wf_id_txt} 审批通过（全部级次完成）。"
                f"请到平台「SQL 工单」页执行（执行不在聊天里做）。")
    # 仍有下一级：说明当前所处的级次与剩余审批人
    if int(wf.current_level or 1) == before_level:
        head = f"✅ 已记录你在工单 {wf_id_txt} 第 {before_level} 级的通过（会签尚未完成）。"
    else:
        head = f"✅ 已通过工单 {wf_id_txt} 第 {before_level} 级，流转至第 {wf.current_level} 级。"
    lines = [head]
    if int(wf.total_levels or 0) > 0:
        chain = await approval_service.chain_of(db, wf.id)
        node = next((n for n in chain
                     if int(n["level"]) == int(wf.current_level or 1)), None)
        if node:
            names = await _user_names(
                db, [int(a["approver_id"]) for a in node["approvers"]])
            pending = [names.get(int(a["approver_id"]), f"#{a['approver_id']}")
                       for a in node["approvers"] if a["status"] == "pending"]
            mode_txt = "会签" if node.get("mode") == "all" else "或签"
            lines.append(f"当前级（{mode_txt}）剩余审批人 {len(pending)} 位：{'、'.join(pending)}")
    return "\n".join(lines)


async def _audit(db: AsyncSession, user: User, action: str, wf: SqlWorkflow,
                 platform: str, status: str, detail: str) -> None:
    action_type = "workflow_approve" if action == "approve" else "workflow_reject"
    try:
        await AuditService.log_action(
            db=db, user_id=user.id, username=user.username,
            action_type=action_type, status=status,
            connection_id=wf.instance_id,
            database_name=wf.database_name,
            error_message=None if status == "success" else detail[:300],
            detail=f"来源：ChatOps（{platform}）；工单 #{wf.id} {action}；{detail}"[:900],
        )
    except Exception:  # noqa: BLE001 - 审计失败不阻断回复
        pass


# ── 命令入口 ───────────────────────────────────────────────────────────
async def handle_workflow_cmd(db: AsyncSession, platform: str, user: User, arg: str) -> str:
    arg = (arg or "").strip()
    if not arg or arg in ("待我审批", "待办", "pending", "mine"):
        return await list_mine(db, user)
    wf_id = parse_wf_ref(arg)
    if wf_id is None:
        return "用法：工单（查看待我审批）、工单 <ID>（查看详情）、审批 WF<ID>、驳回 WF<ID> <意见>。"
    wf = await _load_wf(db, wf_id)
    if wf is None:
        return f"工单 #{wf_id} 不存在。"
    # 可见范围：管理员 / 申请人 / 审批链上的人
    visible = user.role == "admin" or int(wf.applicant_id or 0) == int(user.id)
    if not visible:
        rows = (await db.execute(
            select(WorkflowApproval.id).where(
                WorkflowApproval.workflow_id == wf_id,
                WorkflowApproval.approver_id == user.id).limit(1)
        )).first()
        visible = rows is not None
    if not visible:
        return f"无权查看工单 #{wf_id}。"
    return await format_detail(db, wf, user)


async def handle_approve_cmd(db: AsyncSession, platform: str, open_id: str,
                             user: User, arg: str) -> str:
    wf_id = parse_wf_ref(arg)
    if wf_id is None:
        return "用法：审批 WF<ID>"
    return await start_confirmation(db, platform, open_id, user, wf_id, "approve")


async def handle_reject_cmd(db: AsyncSession, platform: str, open_id: str,
                            user: User, arg: str) -> str:
    parts = (arg or "").strip().split(maxsplit=1)
    wf_id = parse_wf_ref(parts[0]) if parts else None
    if wf_id is None:
        return "用法：驳回 WF<ID> <驳回意见>"
    comment = parts[1].strip() if len(parts) > 1 else ""
    if not comment:
        return f"用法：驳回 WF{wf_id} <驳回意见>（意见不能为空）。"
    return await start_confirmation(db, platform, open_id, user, wf_id, "reject", comment)


async def handle_confirm_cmd(db: AsyncSession, platform: str, open_id: str,
                             user: User, arg: str, action: str) -> str:
    wf_id = parse_wf_ref(arg)
    if wf_id is None:
        return f"用法：确认{'审批' if action == 'approve' else '驳回'} WF<ID>"
    return await confirm(db, platform, open_id, user, wf_id, action)
