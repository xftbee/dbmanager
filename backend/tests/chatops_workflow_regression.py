"""ChatOps SQL 工单审批回归（issue #14）

覆盖：
    A 查询：工单详情展示级次/剩余审批人/会签模式与本人可否审批；
      「工单」列出待我审批；不可见工单拒绝查看
    B 越权面：非当前级审批人、第 2 级审批人在第 1 级未决时、申请人本人、
      非管理员操作老单级工单、已终止状态 —— 全部拒绝且有明确原因，
      且不产生确认记录
    C 二次确认：审批需「确认审批 WF<ID>」才生效；驳回需带意见且需确认；
      确认前工单状态不变；重复确认、旧确认被新确认替换
    D 确认超时：过期确认被拒绝并提示重新发起
    E 并发确认：两个并发「确认审批」只有一个成功，工单只推进一次
    F 生效结果：状态机/审批记录/审计与 Web 一致；审计带「来源：ChatOps」；
      会签未完成提示剩余审批人；全部通过后提示去平台执行
    G 老工单：管理员可用 ChatOps 审批，普通用户被拒

测试数据统一 `__cw_` 前缀，跑完自清理（审计日志保留不删）。

运行：
    cd backend && source venv/bin/activate && python tests/chatops_workflow_regression.py
"""
import asyncio
import logging
import os
import sys
from datetime import datetime, timedelta

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.disable(logging.CRITICAL)

from sqlalchemy import delete, select, update  # noqa: E402

from core.security import get_password_hash  # noqa: E402
from db.database import AsyncSessionLocal  # noqa: E402
from models import ai, audit_log, access, user, workflow  # noqa: E402, F401
from models.access import WorkflowApproval  # noqa: E402
from models.ai import ChatOpsConfirmation, ChatOpsUser  # noqa: E402
from models.audit_log import AuditLog  # noqa: E402
from models.user import User  # noqa: E402
from models.workflow import SqlWorkflow  # noqa: E402
from services.chatops_service import ChatOpsService  # noqa: E402

TAG = "__cw_"
PASS, FAIL = [], []


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:58s} {str(detail)[:70]}")


def eq(name: str, got, expect) -> None:
    check(name, got == expect, f"got={got} expect={expect}")


USER_IDS = []


async def _cleanup() -> None:
    async with AsyncSessionLocal() as db:
        uids = [r[0] for r in (await db.execute(
            select(User.id).where(User.username.like(TAG + "%")))).all()]
        if uids:
            await db.execute(delete(ChatOpsUser).where(ChatOpsUser.user_id.in_(uids)))
            await db.execute(delete(ChatOpsConfirmation).where(
                ChatOpsConfirmation.user_id.in_(uids)))
        wf_ids = [r[0] for r in (await db.execute(
            select(SqlWorkflow.id).where(SqlWorkflow.title.like(TAG + "%")))).all()]
        if wf_ids:
            await db.execute(delete(WorkflowApproval).where(
                WorkflowApproval.workflow_id.in_(wf_ids)))
            await db.execute(delete(SqlWorkflow).where(SqlWorkflow.id.in_(wf_ids)))
        if uids:
            # 测试临时账号的审计行随账号一起清理（正式审计走真实账号，不会被删）
            await db.execute(delete(AuditLog).where(AuditLog.user_id.in_(uids)))
            await db.execute(delete(User).where(User.id.in_(uids)))
        await db.commit()


async def _mk_user(db, name: str, role: str = "user") -> User:
    u = User(
        username=f"{TAG}{name}", email=f"{TAG}{name}@test.local",
        hashed_password=get_password_hash("Test@123456"), full_name=f"{TAG}{name}",
        role=role, is_active=True, auth_source="local",
    )
    db.add(u)
    await db.flush()
    b = ChatOpsUser(platform="feishu", open_id=f"ou_{TAG}{name}",
                    user_id=u.id, enabled=True)
    db.add(b)
    return u


def oid(u: User) -> str:
    return f"ou_{TAG}{u.username[len(TAG):]}"


async def _mk_wf(db, *, applicant_id: int, status: str = "PENDING",
                 total_levels: int = 2, current_level: int = 1,
                 levels=None) -> SqlWorkflow:
    """直接构造工单与审批链，精确控制级次/会签/名单。"""
    wf = SqlWorkflow(
        title=f"{TAG}wf_{datetime.now().timestamp():.3f}", sql_content="ALTER TABLE t ADD c INT",
        sql_type="ALTER", risk_level="HIGH", instance_id=1, database_name="demo",
        status=status, applicant_id=applicant_id, env="prod",
        total_levels=total_levels, current_level=current_level,
    )
    db.add(wf)
    await db.flush()
    for lv in levels or []:
        for uid in lv["users"]:
            db.add(WorkflowApproval(
                workflow_id=wf.id, level=lv["level"], mode=lv.get("mode", "any"),
                approver_id=uid, status="pending"))
    await db.flush()
    return wf


async def chat(u: User, text: str, platform: str = "feishu") -> str:
    async with AsyncSessionLocal() as db:
        reply = await ChatOpsService.handle(db, platform, oid(u), text)
        await db.commit()
        return reply


async def _load_wf(wf_id: int) -> SqlWorkflow:
    async with AsyncSessionLocal() as db:
        wf = await db.get(SqlWorkflow, wf_id)
        await db.refresh(wf)
        return wf


async def _approval_rows(wf_id: int):
    async with AsyncSessionLocal() as db:
        return list((await db.execute(
            select(WorkflowApproval).where(WorkflowApproval.workflow_id == wf_id)
            .order_by(WorkflowApproval.level, WorkflowApproval.id))).scalars().all())


async def _confirm_rows(wf_id: int):
    async with AsyncSessionLocal() as db:
        return list((await db.execute(
            select(ChatOpsConfirmation).where(
                ChatOpsConfirmation.workflow_id == wf_id)
            .order_by(ChatOpsConfirmation.id))).scalars().all())


async def _audits(user_id: int, since_id: int = 0):
    async with AsyncSessionLocal() as db:
        return list((await db.execute(
            select(AuditLog).where(AuditLog.user_id == user_id,
                                   AuditLog.id > since_id,
                                   AuditLog.action_type.in_(
                                       ["workflow_approve", "workflow_reject"]))
            .order_by(AuditLog.id))).scalars().all())


async def _max_audit_id() -> int:
    async with AsyncSessionLocal() as db:
        row = (await db.execute(
            select(AuditLog.id).order_by(AuditLog.id.desc()).limit(1))).first()
        return int(row[0]) if row else 0


async def main_async():
    print("═" * 78)
    print("ChatOps SQL 工单审批回归（issue #14）")
    print("═" * 78)
    await _cleanup()
    try:
        async with AsyncSessionLocal() as db:
            applicant = await _mk_user(db, "applicant")
            u1 = await _mk_user(db, "u1")
            u2 = await _mk_user(db, "u2")
            u3 = await _mk_user(db, "u3")
            other = await _mk_user(db, "other")
            admin = await _mk_user(db, "admin", role="admin")
            await db.commit()
        ids = {u.id for u in ()}  # noqa

        # ── A. 查询与展示 ──────────────────────────────────────────────
        async with AsyncSessionLocal() as db:
            wf = await _mk_wf(db, applicant_id=applicant.id, current_level=1, levels=[
                {"level": 1, "mode": "all", "users": [u1.id, u2.id]},
                {"level": 2, "mode": "any", "users": [u3.id]},
            ])
            wf_id = wf.id
            await db.commit()

        reply = await chat(u1, f"工单 {wf_id}")
        check("详情展示级次", "第 1 / 2 级" in reply, reply[:100])
        check("详情展示会签与剩余审批人",
              "会签" in reply and "剩余审批人 2 位" in reply and u1.username in reply
              and u2.username in reply, reply[:220])
        check("详情告知可审批", "你可以审批" in reply, reply[:160])
        reply = await chat(u3, f"工单 WF{wf_id}")
        check("第 2 级审批人看详情提示不可审批",
              "你不在第 1 级审批人名单内" in reply, reply[:160])
        reply = await chat(other, f"工单 {wf_id}")
        check("无关用户无权查看", "无权查看" in reply, reply[:120])
        reply = await chat(other, "工单")
        check("无关用户无待办", "没有待审批" in reply, reply[:120])
        reply = await chat(u1, "工单")
        check("待我审批列出工单", f"#{wf_id}" in reply and "待你审批" in reply, reply[:120])

        # ── B. 越权面 ─────────────────────────────────────────────────
        before = await _max_audit_id()
        reply = await chat(other, f"审批 WF{wf_id}")
        check("非审批人发起审批被拒", "无法审批" in reply and "不在第 1 级" in reply, reply[:160])
        reply = await chat(applicant, f"审批 WF{wf_id}")
        check("申请人发起审批被拒", "不能审批自己提交的工单" in reply, reply[:160])
        reply = await chat(u3, f"审批 WF{wf_id}")
        check("非当前级发起审批被拒", "不在第 1 级" in reply, reply[:160])
        reply = await chat(u1, f"驳回 WF{wf_id}")
        check("驳回缺意见被拒", "意见不能为空" in reply, reply[:160])
        eq("越权尝试不产生确认记录", len(await _confirm_rows(wf_id)), 0)
        eq("越权尝试不产生审计", len(await _audits(other.id, before)), 0)
        eq("越权尝试未改工单状态", (await _load_wf(wf_id)).status, "PENDING")
        eq("越权尝试未改审批记录", [r.status for r in await _approval_rows(wf_id)],
           ["pending", "pending", "pending"])

        # 老工单（单级）非管理员拒绝
        async with AsyncSessionLocal() as db:
            legacy = await _mk_wf(db, applicant_id=applicant.id, total_levels=0,
                                  current_level=1, levels=[])
            legacy_id = legacy.id
            await db.commit()
        reply = await chat(u1, f"审批 WF{legacy_id}")
        check("老工单非管理员被拒", "仅管理员可审批" in reply or "单级审批" in reply, reply[:160])

        # ── C. 二次确认流程（会签） ─────────────────────────────────────
        before = await _max_audit_id()
        reply = await chat(u1, f"审批 WF{wf_id}")
        check("发起审批要求二次确认", "请确认" in reply and f"确认审批 WF{wf_id}" in reply,
              reply[:180])
        check("确认提示带会签剩余人数", "会签" in reply and "还剩 2 人" in reply, reply[:220])
        eq("未确认不改变工单状态", (await _load_wf(wf_id)).status, "PENDING")
        rows = await _approval_rows(wf_id)
        eq("未确认不改变审批记录", [r.status for r in rows][:2], ["pending", "pending"])

        # 旧确认被新确认替换
        reply2 = await chat(u1, f"审批 WF{wf_id}")
        check("重复发起会给出新确认", "请确认" in reply2, reply2[:80])
        confs = await _confirm_rows(wf_id)
        eq("旧确认被置 cancelled", [c.status for c in confs], ["cancelled", "pending"])

        reply = await chat(u1, f"确认审批 WF{wf_id}")
        check("确认后生效并提示会签未完成",
              "已记录" in reply and "会签尚未完成" in reply and "剩余审批人 1 位" in reply,
              reply[:220])
        wf_now = await _load_wf(wf_id)
        eq("会签未完成工单仍 PENDING", (wf_now.status, wf_now.current_level), ("PENDING", 1))
        rows = await _approval_rows(wf_id)
        eq("u1 审批记录 approved", rows[0].status, "approved")
        eq("u2 仍 pending", rows[1].status, "pending")
        eq("确认已标记 consumed", [c.status for c in await _confirm_rows(wf_id)],
           ["cancelled", "consumed"])
        audits = await _audits(u1.id, before)
        eq("审批写入审计 1 条", len(audits), 1)
        if audits:
            eq("审计 action_type", audits[0].action_type, "workflow_approve")
            check("审计 detail 标记 ChatOps 来源",
                  "来源：ChatOps" in (audits[0].detail or ""), audits[0].detail)
        # 重复确认
        reply = await chat(u1, f"确认审批 WF{wf_id}")
        check("已消费确认再次确认被拒", "已确认过" in reply or "请勿重复" in reply, reply[:120])

        # u2 确认 → 第 1 级会签完成 → 流转第 2 级
        reply = await chat(u2, f"审批 WF{wf_id}")
        check("u2 发起审批成功", "请确认" in reply, reply[:100])
        reply = await chat(u2, f"确认审批 WF{wf_id}")
        check("u2 确认后流转第 2 级",
              "流转至第 2 级" in reply and u3.username in reply, reply[:200])
        wf_now = await _load_wf(wf_id)
        eq("工单进入第 2 级待签", (wf_now.status, wf_now.current_level), ("PENDING", 2))
        rows = await _approval_rows(wf_id)
        eq("第 1 级全员通过", [r.status for r in rows[:2]], ["approved", "approved"])

        # 已签过的 u1 再次操作被提示已在第 1 级处理
        reply = await chat(u1, f"审批 WF{wf_id}")
        check("已签过的人提示已处理", "已在第 1 级处理过" in reply, reply[:160])

        # ── D. 驳回（带意见 + 确认） ────────────────────────────────────
        before = await _max_audit_id()
        reply = await chat(u3, f"驳回 WF{wf_id} 变更窗口未到")
        check("驳回发起需确认且展示意见",
              "请确认" in reply and "变更窗口未到" in reply and "确认驳回" in reply,
              reply[:220])
        eq("驳回未确认前仍 PENDING", (await _load_wf(wf_id)).status, "PENDING")
        reply = await chat(u3, f"确认驳回 WF{wf_id}")
        check("确认驳回生效", "已驳回" in reply and "REJECTED" in reply, reply[:160])
        wf_now = await _load_wf(wf_id)
        eq("工单 REJECTED", wf_now.status, "REJECTED")
        check("驳回意见落库", wf_now.approve_comment == "变更窗口未到", wf_now.approve_comment)
        audits = await _audits(u3.id, before)
        check("驳回写审计 workflow_reject",
              len(audits) == 1 and audits[0].action_type == "workflow_reject"
              and "来源：ChatOps" in (audits[0].detail or ""),
              [(a.action_type, a.detail) for a in audits])
        reply = await chat(u3, f"审批 WF{wf_id}")
        check("已终止工单再审批提示去平台", "不可审批" in reply and "平台" in reply, reply[:160])

        # ── E. 全部通过（或签）→ 提示去平台执行 ─────────────────────────
        async with AsyncSessionLocal() as db:
            wf2 = await _mk_wf(db, applicant_id=applicant.id, current_level=1, levels=[
                {"level": 1, "mode": "any", "users": [u1.id, u2.id]},
                {"level": 2, "mode": "any", "users": [u3.id]},
            ])
            wf2_id = wf2.id
            await db.commit()
        reply = await chat(u1, f"审批 WF{wf2_id}")
        check("或签审批提示剩余人数", "或签" in reply and "还剩 2 人" in reply, reply[:220])
        reply = await chat(u1, f"确认审批 WF{wf2_id}")
        check("或签通过自动流转第 2 级", "流转至第 2 级" in reply, reply[:160])
        rows = await _approval_rows(wf2_id)
        eq("或签同级他人置 skipped", [r.status for r in rows[:2]], ["approved", "skipped"])

        # 前级流转后另一同级人应被提示不能重复（不在当前级 + 已处理记录）
        reply = await chat(u2, f"审批 WF{wf2_id}")
        check("或签被跳过的人不能继续签", "不可审批" in reply or "不在第 2 级" in reply
              or "已在第 1 级处理过" in reply, reply[:160])
        reply = await chat(u3, f"审批 WF{wf2_id}")
        check("第 2 级发起成功", "请确认" in reply, reply[:80])
        reply = await chat(u3, f"确认审批 WF{wf2_id}")
        check("全部通过后提示去平台执行",
              "审批通过" in reply and "执行" in reply, reply[:180])
        eq("工单 APPROVED", (await _load_wf(wf2_id)).status, "APPROVED")

        # ── F. 确认超时 ────────────────────────────────────────────────
        async with AsyncSessionLocal() as db:
            wf3 = await _mk_wf(db, applicant_id=applicant.id, current_level=1, levels=[
                {"level": 1, "mode": "any", "users": [u1.id]},
            ])
            wf3_id = wf3.id
            await db.commit()
        reply = await chat(u1, f"审批 WF{wf3_id}")
        check("超时用例发起成功", "请确认" in reply, reply[:80])
        async with AsyncSessionLocal() as db:
            await db.execute(
                update(ChatOpsConfirmation).where(
                    ChatOpsConfirmation.workflow_id == wf3_id,
                    ChatOpsConfirmation.status == "pending",
                ).values(expires_at=datetime.now() - timedelta(seconds=5)))
            await db.commit()
        reply = await chat(u1, f"确认审批 WF{wf3_id}")
        check("过期确认被拒并提示重新发起", "超时" in reply and "重新" in reply, reply[:160])
        eq("超时后工单未变更", (await _load_wf(wf3_id)).status, "PENDING")
        confs = await _confirm_rows(wf3_id)
        eq("超时确认标记 expired", [c.status for c in confs], ["expired"])
        # 重新发起后可正常完成
        reply = await chat(u1, f"审批 WF{wf3_id}")
        check("超时后可重新发起", "请确认" in reply, reply[:80])
        reply = await chat(u1, f"确认审批 WF{wf3_id}")
        check("重新发起后确认成功", "审批通过" in reply, reply[:120])

        # ── G. 并发确认只有一个成功 ─────────────────────────────────────
        async with AsyncSessionLocal() as db:
            wf4 = await _mk_wf(db, applicant_id=applicant.id, current_level=1, levels=[
                {"level": 1, "mode": "any", "users": [u1.id]},
            ])
            wf4_id = wf4.id
            await db.commit()
        await chat(u1, f"审批 WF{wf4_id}")
        before = await _max_audit_id()

        async def _do_confirm():
            async with AsyncSessionLocal() as db:
                r = await ChatOpsService.handle(db, "feishu", oid(u1), f"确认审批 WF{wf4_id}")
                await db.commit()
                return r

        r1, r2 = await asyncio.gather(_do_confirm(), _do_confirm())
        ok_cnt = sum(1 for r in (r1, r2) if "审批通过" in r or "已记录" in r)
        eq("并发确认只有一个成功", ok_cnt, 1)
        check("另一个并发确认提示已处理",
              any(("已处理" in r or "已失效" in r or "已确认过" in r or "不可审批" in r
                   or "无法" in r) for r in (r1, r2)), [r[:60] for r in (r1, r2)])
        rows = await _approval_rows(wf4_id)
        eq("并发下只有一条 approved 记录", [r.status for r in rows], ["approved"])
        audits = await _audits(u1.id, before)
        eq("并发下只写一条成功审计", len([a for a in audits if a.status == "success"]), 1)

        # ── H. 老工单管理员可审批 ────────────────────────────────────────
        reply = await chat(admin, f"工单 {legacy_id}")
        check("管理员可看老工单详情", "单级审批" in reply and "可以审批" in reply, reply[:160])
        reply = await chat(admin, f"审批 WF{legacy_id}")
        check("管理员发起老工单审批", "请确认" in reply, reply[:80])
        reply = await chat(admin, f"确认审批 WF{legacy_id}")
        check("管理员确认老工单通过", "审批通过" in reply, reply[:120])
        eq("老工单 APPROVED", (await _load_wf(legacy_id)).status, "APPROVED")

        # 申请人自己看老工单仍不可审批
        reply = await chat(applicant, f"工单 {legacy_id}")
        check("申请人看详情提示不可审批", "不可审批" in reply and "不能审批自己" in reply,
              reply[:160])
        # 管理员审批自己提的老工单被拒
        async with AsyncSessionLocal() as db:
            wf5 = await _mk_wf(db, applicant_id=admin.id, total_levels=0,
                               current_level=1, levels=[])
            wf5_id = wf5.id
            await db.commit()
        reply = await chat(admin, f"审批 WF{wf5_id}")
        check("管理员不能审批自己的老工单", "不能审批自己提交的工单" in reply, reply[:160])

        # ── I. 帮助与未知指令 ────────────────────────────────────────────
        reply = await chat(u1, "帮助")
        check("帮助包含新指令", "工单" in reply and "驳回 WF" in reply, reply[:160])
        reply = await chat(u1, "审批 WF99999999")
        check("不存在的工单提示不存在", "不存在" in reply, reply[:100])
        reply = await chat(u1, f"工单 {wf_id} extra")
        check("工单参数格式错误给用法", "用法" in reply, reply[:100])
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("套件执行未抛未捕获异常", False, f"{type(e).__name__}: {e}")
    finally:
        await _cleanup()

    print("\n" + "═" * 78)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("\n失败明细：")
        for f in FAIL:
            print(f"  ✗ {f}")
    print("═" * 78)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async()))
