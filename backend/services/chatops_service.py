"""
ChatOps 服务（P3）

让飞书 / 企业微信 / 钉钉里的机器人直接查询平台能力：看状态、看告警、跑诊断、
审批处置动作、执行只读 SQL。

安全模型（三层）
----------------
1. **来源校验**：入站请求必须带正确的 CHATOPS_TOKEN（飞书为 Verification Token /
   header 校验串），否则一律 401——机器人回调地址是公网可达的，不能只靠 URL 保密。
2. **身份绑定**：open_id → 平台用户（chatops_users 表），未绑定的 sender 直接拒绝，
   杜绝"任意飞书用户都能查生产库"。
3. **能力收敛**：SQL 只允许 SELECT/SHOW/DESC/EXPLAIN 单语句；审批类命令要求平台
   管理员身份；所有命令都写审计日志。

支持的指令
----------
    帮助 / help                 查看可用指令
    状态 [实例]                 健康分概览
    告警 [实例]                 近 24h 告警
    库                          我的实例清单
    诊断 <问题>                 触发诊断 Agent（含实例时自动绑定）
    sql <SELECT ...>            只读查询（最多 50 行）
    动作                        待我审批的处置动作
    审批 <动作ID>               通过处置动作（仅 admin）
    工单 [待我审批]             待我审批的 SQL 工单
    工单 <ID>                   工单详情（当前级次 / 剩余审批人）
    审批 WF<ID>                 发起工单审批（二次确认）
    驳回 WF<ID> <意见>          发起工单驳回（二次确认）
    确认审批/确认驳回 WF<ID>    完成二次确认（仅发起人本人，限时有效）
"""
from __future__ import annotations

import hmac
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import select, desc, and_, func
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from models.ai import AIRemediationAction, ChatOpsUser
from models.alert import AlertEvent
from models.instance import DbInstance
from models.user import User
from services.audit_service import AuditService
from services.health_score import compute_health
from services.instance_service import InstanceService
from services.permission_service import PermissionService
from services.remediation_service import RemediationError, RemediationService

logger = logging.getLogger(__name__)

MAX_REPLY = 3500
READONLY_PREFIX = ("SELECT", "SHOW", "DESC", "DESCRIBE", "EXPLAIN", "WITH")

HELP_TEXT = """可用指令：
• 帮助 —— 查看本说明
• 库 —— 列出我可访问的实例
• 状态 [实例名或ID] —— 健康分与扣分原因
• 告警 [实例名或ID] —— 近 24 小时告警
• 诊断 [实例名或ID] <问题> —— 触发 AI 诊断（约 30-60 秒）
• sql <SELECT ...> —— 执行只读查询（最多 50 行）
• 动作 —— 查看待审批的处置动作
• 审批 <动作ID> —— 通过处置动作（仅管理员）
• 工单 —— 待我审批的 SQL 工单（「工单 <ID>」看详情）
• 审批 WF<ID> —— 发起工单审批（需回复「确认审批 WF<ID>」二次确认）
• 驳回 WF<ID> <意见> —— 发起工单驳回（需回复「确认驳回 WF<ID>」二次确认）
"""


class ChatOpsError(Exception):
    pass


def _verify(token: str) -> bool:
    expected = settings.CHATOPS_TOKEN or ""
    if not expected:
        return False
    return hmac.compare_digest(str(token or ""), expected)


def _truncate(text: str, limit: int = MAX_REPLY) -> str:
    return text if len(text) <= limit else text[:limit] + "\n…（内容过长已截断）"


class ChatOpsService:

    # ── 入站解析 ──────────────────────────────────────────────────
    @staticmethod
    def parse(platform: str, payload: Dict[str, Any], raw_body: str = "",
              content_type: str = "") -> Dict[str, Any]:
        """
        统一解析三种平台的回调，返回 {challenge, text, open_id, sender_name, chat_id, is_event}
        """
        platform = (platform or "feishu").lower()

        # 企业微信回调是 XML
        if platform == "wecom" and raw_body.strip().startswith("<"):
            try:
                root = ET.fromstring(raw_body)
                get = lambda tag: (root.findtext(tag) or "").strip()  # noqa: E731
                return {"challenge": "", "text": get("Content"), "open_id": get("FromUserName"),
                        "sender_name": get("FromUserName"), "chat_id": get("ToUserName"),
                        "is_event": False, "msg_type": get("MsgType") or "text"}
            except ET.ParseError as e:
                raise ChatOpsError(f"企业微信消息解析失败: {e}")

        if platform == "feishu":
            if payload.get("challenge"):
                return {"challenge": payload["challenge"], "text": "", "open_id": "",
                        "sender_name": "", "chat_id": "", "is_event": True, "msg_type": ""}
            event = payload.get("event") or {}
            message = event.get("message") or {}
            content = message.get("content") or ""
            text = ""
            if isinstance(content, str):
                try:
                    text = (json.loads(content) or {}).get("text", "")
                except ValueError:
                    text = content
            elif isinstance(content, dict):
                text = content.get("text", "")
            open_id = ((event.get("sender") or {}).get("sender_id") or {}).get("open_id") or ""
            return {"challenge": "", "text": text, "open_id": open_id,
                    "sender_name": open_id, "chat_id": message.get("chat_id") or "",
                    "is_event": False, "msg_type": message.get("message_type") or "text"}

        if platform == "dingtalk":
            text = (payload.get("text") or {}).get("content") or ""
            return {"challenge": "", "text": text,
                    "open_id": payload.get("senderStaffId") or payload.get("senderId") or "",
                    "sender_name": payload.get("senderNick") or "",
                    "chat_id": payload.get("conversationId") or "",
                    "is_event": False, "msg_type": payload.get("msgtype") or "text"}

        # generic：{text, open_id}
        return {"challenge": "", "text": payload.get("text") or "",
                "open_id": payload.get("open_id") or "",
                "sender_name": payload.get("sender_name") or "",
                "chat_id": payload.get("chat_id") or "",
                "is_event": False, "msg_type": "text"}

    # ── 身份 ──────────────────────────────────────────────────────
    @staticmethod
    async def resolve_user(db: AsyncSession, platform: str, open_id: str) -> Optional[Tuple[User, ChatOpsUser]]:
        if not open_id:
            return None
        binding = (await db.execute(
            select(ChatOpsUser).where(and_(
                ChatOpsUser.platform == platform,
                ChatOpsUser.open_id == open_id,
                ChatOpsUser.enabled.is_(True),
            ))
        )).scalar_one_or_none()
        if not binding:
            return None
        user = await db.get(User, binding.user_id)
        if not user:
            return None
        # P0 修复：禁用账号不得通过 IM 通道操作（与 Web 端 get_current_user 对齐）
        if not user.is_active:
            return None
        binding.last_active_at = datetime.now()
        return user, binding

    @staticmethod
    async def bind(db: AsyncSession, platform: str, open_id: str, user_id: int,
                   display_name: str = "") -> ChatOpsUser:
        existing = (await db.execute(
            select(ChatOpsUser).where(and_(
                ChatOpsUser.platform == platform, ChatOpsUser.open_id == open_id
            ))
        )).scalar_one_or_none()
        if existing:
            existing.user_id = user_id
            existing.display_name = display_name or existing.display_name
            existing.enabled = True
            return existing
        row = ChatOpsUser(platform=platform, open_id=open_id, user_id=user_id,
                          display_name=display_name or None, enabled=True)
        db.add(row)
        await db.flush()
        return row

    # ── 命令分发 ──────────────────────────────────────────────────
    @classmethod
    async def handle(cls, db: AsyncSession, platform: str, open_id: str, text: str) -> str:
        text = (text or "").strip()
        # 兼容 @机器人 前缀
        text = re.sub(r"^[@＠]\S+\s*", "", text)
        if not text:
            return "请输入指令，发送「帮助」查看可用能力。"

        user_pair = await cls.resolve_user(db, platform, open_id)
        if not user_pair:
            if settings.CHATOPS_REQUIRE_BINDING:
                return ("你还没有绑定平台账号。请管理员在「AI 运维 → ChatOps」页面"
                        f"把你的 open_id 绑定到平台用户：{open_id or '（未取到 open_id）'}")
            return "身份校验失败。"
        user, binding = user_pair

        parts = text.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        try:
            if cmd in ("帮助", "help", "?", "？"):
                return HELP_TEXT
            if cmd in ("库", "实例", "list", "instances"):
                return await cls._cmd_list_instances(db, user)
            if cmd in ("状态", "status", "健康"):
                return await cls._cmd_status(db, user, arg)
            if cmd in ("告警", "alerts", "alert"):
                return await cls._cmd_alerts(db, user, arg)
            if cmd in ("诊断", "diagnose", "diag"):
                if not arg:
                    return "用法：诊断 [实例名或ID] <问题>，例如「诊断 localmysql 为什么连接数高」"
                return await cls._cmd_diagnose(db, user, arg)
            if cmd in ("sql", "查询"):
                return await cls._cmd_sql(db, user, arg)
            if cmd in ("动作", "actions"):
                return await cls._cmd_actions(db, user)
            if cmd in ("审批", "approve"):
                # 「审批 WF123」是工单审批；「审批 12」仍是 AI 处置动作审批
                from services import chatops_workflow as cw
                if cw.is_prefixed_wf_ref(arg):
                    return await cw.handle_approve_cmd(db, platform, binding.open_id, user, arg)
                return await cls._cmd_approve(db, user, arg)
            if cmd in ("工单", "wf", "workflows"):
                from services import chatops_workflow as cw
                return await cw.handle_workflow_cmd(db, platform, user, arg)
            if cmd in ("驳回", "reject"):
                from services import chatops_workflow as cw
                return await cw.handle_reject_cmd(db, platform, binding.open_id, user, arg)
            if cmd in ("确认审批", "确认通过"):
                from services import chatops_workflow as cw
                return await cw.handle_confirm_cmd(
                    db, platform, binding.open_id, user, arg, "approve")
            if cmd in ("确认驳回",):
                from services import chatops_workflow as cw
                return await cw.handle_confirm_cmd(
                    db, platform, binding.open_id, user, arg, "reject")
            return f"未知指令「{parts[0]}」。发送「帮助」查看可用能力。"
        except Exception as e:  # noqa: BLE001 - 机器人侧永不抛栈给用户
            logger.warning(f"ChatOps 指令失败 [{cmd}]: {e}", exc_info=True)
            return f"执行失败：{str(e)[:200]}"

    # ── 各命令实现 ────────────────────────────────────────────────
    @staticmethod
    async def _cmd_list_instances(db: AsyncSession, user: User) -> str:
        rows = await InstanceService.get_instances(db, user.id, user.role)
        if not rows:
            return "你还没有可访问的实例。"
        lines = ["可访问实例："]
        for r in rows[:20]:
            lines.append(f"• [{r.id}] {r.name}（{r.db_type}）")
        return "\n".join(lines)

    @staticmethod
    async def _find_instance(db: AsyncSession, user: User, keyword: str) -> Optional[DbInstance]:
        if not keyword:
            return None
        rows = await InstanceService.get_instances(db, user.id, user.role)
        kw = keyword.strip().lower()
        for r in rows:
            if str(r.id) == kw:
                return r
        for r in rows:
            if kw in (r.name or "").lower():
                return r
        return None

    @classmethod
    async def _cmd_status(cls, db: AsyncSession, user: User, arg: str) -> str:
        inst = await cls._find_instance(db, user, arg) if arg else None
        if arg and not inst:
            return f"没找到实例「{arg}」。发送「库」查看可访问实例。"
        if not inst:
            rows = await InstanceService.get_instances(db, user.id, user.role)
            if not rows:
                return "没有可访问的实例。"
            from services.health_score import compute_health_batch
            try:
                hs = list((await compute_health_batch(rows[:10])).values())
            except Exception:  # noqa: BLE001
                hs = []
            lines = ["实例健康概览："]
            for h in hs:
                score = h.get("score")
                score_txt = f"{score} 分" if score is not None else "无数据（采集不可用）"
                lines.append(f"• {h.get('instance_name')}：{score_txt}（{h.get('level') or 'unknown'}）")
            if not hs:
                lines.append("暂无健康分数据（采集未运行或指标库不可用）。")
            return "\n".join(lines)

        h = await compute_health(inst.id, inst.name, getattr(inst, "db_type", None))
        covered = h.get("covered_dimensions") or 0
        total = h.get("total_dimensions") or 0
        lines = [
            f"【{inst.name}】健康分 {h.get('score')}（{h.get('level')}）"
            f"，覆盖 {covered}/{total} 维"
        ]
        for d in h.get("dimensions", []):
            if d.get("covered") is False:
                # 未覆盖维度不进分母，不能按 0 分读成「有问题」
                lines.append(f"➖ {d.get('name')}：未覆盖 — {d.get('reason')}")
                continue
            mark = "✅" if (d.get("score") or 0) >= 100 else "⚠️"
            lines.append(f"{mark} {d.get('name')}：{d.get('score')} 分 — {d.get('reason')}")
        return "\n".join(lines)

    @classmethod
    async def _cmd_alerts(cls, db: AsyncSession, user: User, arg: str) -> str:
        since = datetime.now() - timedelta(hours=24)
        q = select(AlertEvent).where(AlertEvent.fired_at >= since)
        if arg:
            inst = await cls._find_instance(db, user, arg)
            if not inst:
                return f"没找到实例「{arg}」。"
            q = q.where(AlertEvent.instance_id == inst.id)
        else:
            rows = await InstanceService.get_instances(db, user.id, user.role)
            ids = [r.id for r in rows]
            if not ids:
                return "没有可访问的实例。"
            q = q.where(AlertEvent.instance_id.in_(ids))
        events = (await db.execute(q.order_by(desc(AlertEvent.fired_at)).limit(10))).scalars().all()
        if not events:
            return "近 24 小时没有告警。"
        lines = [f"近 24 小时告警 {len(events)} 条（最多显示 10 条）："]
        for e in events:
            ts = e.fired_at.strftime("%m-%d %H:%M") if e.fired_at else ""
            lines.append(f"• [{e.level}] {ts} {(e.message or e.metric)[:80]}（{e.status}）")
        return "\n".join(lines)

    @classmethod
    async def _cmd_diagnose(cls, db: AsyncSession, user: User, arg: str) -> str:
        from services.diagnosis_agent import DiagnosisAgent

        inst = None
        question = arg
        first = arg.split(maxsplit=1)[0]
        candidate = await cls._find_instance(db, user, first)
        if candidate:
            inst = candidate
            question = arg[len(first):].strip() or f"{inst.name} 当前有什么异常？"

        report = await DiagnosisAgent.diagnose(
            db, user, question, instance_id=inst.id if inst else None, persist=True
        )
        lines = [
            f"🩺 诊断完成（{report.get('duration_ms', 0) / 1000:.1f}s，调用工具 {len(report.get('tool_calls') or [])} 次）",
            f"结论：{report.get('summary')}",
        ]
        causes = report.get("root_causes") or []
        if causes:
            lines.append("疑似根因：")
            for c in causes[:3]:
                lines.append(f"• {c['cause']}（置信度 {c.get('confidence')}）")
        actions = report.get("actions") or []
        if actions:
            lines.append("建议动作：")
            for a in actions[:3]:
                lines.append(f"• {a['title']}（风险 {a['risk_level']}）")
            lines.append("可在平台「AI 运维 → 处置中心」提交审批。")
        if report.get("report_id"):
            lines.append(f"报告编号 #{report['report_id']}")
        return _truncate("\n".join(lines))

    @classmethod
    async def _cmd_sql(cls, db: AsyncSession, user: User, arg: str) -> str:
        # issue #6：ChatOps 的 sql 指令必须与 /query/execute 走同一条链路 ——
        # 只读校验用 ensure_readonly_sql（挡 INTO OUTFILE / FOR UPDATE / 可写 CTE），
        # 权限走统一数据访问策略（表列范围 / 行过滤改写 / 结果脱敏）。原先只判
        # 「实例级 access + 正则黑名单」，表级授权、行过滤、脱敏全部绕过。
        from core.sql_safety import ensure_readonly_sql, SqlSafetyError
        from services import data_access_policy as dap
        from services import sql_scope

        raw_sql = arg.strip()
        if not raw_sql:
            return "用法：sql SELECT ... （仅支持只读查询）"
        try:
            sql = ensure_readonly_sql(raw_sql, "ChatOps 查询")
        except SqlSafetyError as e:
            return str(e)

        inst = await cls._default_instance(db, user)
        if not inst:
            return "没有可用实例。"
        if user.role != "admin" and not await PermissionService.check_user_access(db, user.id, inst.id):
            return f"你没有 {inst.name} 的访问权限。"

        db_type = (inst.db_type or "").lower()
        if db_type in ("mysql", "tidb", "oceanbase", "mariadb", "doris", "starrocks"):
            target_db = inst.database or "information_schema"
        elif db_type in ("postgresql", "greenplum", "opengauss"):
            target_db = inst.database or "postgres"
        else:
            return f"{inst.db_type} 暂不支持 ChatOps 查询。"

        try:
            policy = await dap.resolve(
                db, inst.id, target_db,
                user_id=user.id, role=user.role, username=user.username,
            )
            decision = policy.check(sql)
        except dap.AccessDenied as e:
            return f"权限不足：{e}"
        except sql_scope.RowFilterError as e:
            return f"该授权上的行过滤配置不可用：{e}"
        if not decision.allowed:
            return f"查询被访问策略拒绝：{decision.reason}"
        exec_sql = decision.sql or sql
        scope_tables = decision.tables

        from services.db_executor import MySQLExecutor, PostgreSQLExecutor
        password = InstanceService.get_decrypted_password(inst)
        started = time.time()
        try:
            if db_type in ("mysql", "tidb", "oceanbase", "mariadb", "doris", "starrocks"):
                res = await MySQLExecutor.execute_query(inst, password, target_db, exec_sql, limit=50)
            else:
                res = await PostgreSQLExecutor.execute_query(inst, password, target_db, exec_sql, limit=50)
        except Exception as e:  # noqa: BLE001
            await AuditService.log_action(db, user_id=user.id, username=user.username,
                                          action_type="chatops_query", status="error",
                                          connection_id=inst.id, connection_name=inst.name,
                                          sql_text=sql[:1000], error_message=str(e)[:300],
                                          execution_time_ms=(time.time() - started) * 1000)
            return "查询失败：请检查 SQL 语法与数据库连接。"

        res = res or {}
        if res.get("columns"):
            try:
                res = policy.mask(res, tables=scope_tables)
            except Exception as e:  # noqa: BLE001 - 脱敏失败必须闭合
                logger.error("ChatOps 脱敏失败 user=%s inst=%s: %s", user.username, inst.id, e)
                return "结果脱敏未能生效，已阻止返回。"
        rows = res.get("rows") or []
        columns = res.get("columns") or []
        await AuditService.log_action(db, user_id=user.id, username=user.username,
                                      action_type="chatops_query", status="success",
                                      connection_id=inst.id, connection_name=inst.name,
                                      sql_text=sql[:1000], affected_rows=len(rows),
                                      execution_time_ms=(time.time() - started) * 1000,
                                      detail=(f"ChatOps 只读查询；策略 {policy.describe()}"
                                              f"；{policy.sensitive_marker(columns, scope_tables)}"))
        if not rows:
            return "查询完成，无数据返回。"
        header = " | ".join(str(c) for c in columns[:8]) if columns else ""
        lines = [f"【{inst.name}】{len(rows)} 行" + (f"（{header}）" if header else "")]
        for r in rows[:20]:
            lines.append(" | ".join(str(v)[:40] for v in (list(r)[:8])))
        if len(rows) > 20:
            lines.append(f"…仅显示前 20 行，共 {len(rows)} 行")
        return _truncate("\n".join(lines))

    @staticmethod
    def _is_readonly(sql: str) -> bool:
        normalized = re.sub(r"\s+", " ", sql).strip()
        if ";" in normalized.rstrip(";"):
            return False
        if re.search(r"\b(INSERT|UPDATE|DELETE|DROP|TRUNCATE|ALTER|CREATE|GRANT|REVOKE|SET|CALL)\b",
                     normalized, re.IGNORECASE):
            return False
        return normalized.upper().startswith(READONLY_PREFIX)

    @staticmethod
    async def _default_instance(db: AsyncSession, user: User) -> Optional[DbInstance]:
        rows = await InstanceService.get_instances(db, user.id, user.role)
        if not rows:
            return None
        return rows[0]

    @classmethod
    async def _cmd_actions(cls, db: AsyncSession, user: User) -> str:
        if user.role != "admin":
            return "只有管理员可以审批处置动作。"
        rows = (await db.execute(
            select(AIRemediationAction).where(AIRemediationAction.status == "pending_approval")
            .order_by(desc(AIRemediationAction.created_at)).limit(10)
        )).scalars().all()
        if not rows:
            return "当前没有待审批的处置动作。"
        lines = ["待审批处置动作："]
        for r in rows:
            lines.append(f"• #{r.id} {r.title}（{r.action_type} / 风险 {r.risk_level}）")
        lines.append("回复「审批 <ID>」通过。")
        return "\n".join(lines)

    @classmethod
    async def _cmd_approve(cls, db: AsyncSession, user: User, arg: str) -> str:
        if user.role != "admin":
            return "只有管理员可以审批处置动作。"
        try:
            action_id = int(arg.strip())
        except (TypeError, ValueError):
            return "用法：审批 <动作ID>，先用「动作」查看待审批列表。"
        try:
            row = await RemediationService.approve(db, action_id, user, comment="ChatOps 审批")
        except RemediationError as e:
            return f"审批失败：{e}"
        return f"已通过动作 #{row.id}：{row.title}\n请到平台「处置中心」点击执行（执行动作不在聊天里做）。"
