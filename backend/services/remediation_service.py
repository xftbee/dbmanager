"""
智能处置服务（P3 核心）

把「诊断报告里的建议」变成「可审计、需审批的动作」：

    suggested ──submit──▶ pending_approval ──approve(admin)──▶ approved
                                    │                            │
                                    └──reject──▶ rejected        └──execute(admin)──▶ executing ─▶ succeeded/failed

安全边界
--------
1. **AI 只产建议，永不自动执行**：诊断 Agent 写出的 action 一律落在 suggested，
   必须由人 submit + admin approve 才可能被执行。
2. **SQL 类动作双闸门**：create_index / custom_sql 还会额外生成 SQL 工单
   （复用既有 sql_workflows 审批流），执行前要求工单状态为 APPROVED。
3. **动作白名单**：只允许 kill_session / create_index / analyze_table /
   collect_stats / update_param / archive_data / custom_sql 七类，
   且 SQL 必须以 CREATE INDEX / ALTER TABLE / ANALYZE TABLE / OPTIMIZE TABLE 开头。
4. **全量审计**：提交、审批、拒绝、执行都写 audit_logs，含操作人与结果。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import select, func, desc
from sqlalchemy.ext.asyncio import AsyncSession

from models.ai import AIRemediationAction, AIDiagnosisReport
from models.user import User
from models.workflow import SqlWorkflow
from services.audit_service import AuditService
from services.instance_service import InstanceService
from services.permission_service import PermissionService

logger = logging.getLogger(__name__)


class RemediationError(Exception):
    """处置动作非法/前置条件不满足"""


# SQL 类动作（需要工单）
SQL_ACTIONS = {"create_index", "custom_sql"}
# 允许的 DDL 前缀（白名单，宁可拒绝也不放宽）
SAFE_DDL_PREFIXES = ("CREATE INDEX", "CREATE UNIQUE INDEX", "ALTER TABLE",
                     "ANALYZE TABLE", "OPTIMIZE TABLE", "CREATE TABLE")


class RemediationService:

    ACTION_TYPES = {
        "kill_session", "create_index", "analyze_table", "collect_stats",
        "update_param", "archive_data", "custom_sql",
    }
    # 无法在平台内自动执行的动作（需人工在变更窗口操作）
    MANUAL_ONLY = {"update_param", "archive_data"}

    RISK_BY_TYPE = {
        "kill_session": "high",
        "create_index": "high",
        "analyze_table": "low",
        "collect_stats": "low",
        "update_param": "medium",
        "archive_data": "high",
        "custom_sql": "critical",
    }

    # ── 基础 ──────────────────────────────────────────────────────
    @classmethod
    def default_risk(cls, action_type: str) -> str:
        return cls.RISK_BY_TYPE.get(action_type, "medium")

    @staticmethod
    def _dumps(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False)

    @staticmethod
    def _loads(value: Optional[str], default: Any) -> Any:
        if not value:
            return default
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return default

    @classmethod
    def to_dict(cls, row: AIRemediationAction) -> Dict[str, Any]:
        # 注意：created_at 是 server_default，刚 INSERT 完还没回填时访问会触发
        # 懒加载，在 async 上下文会抛 MissingGreenlet。这里统一走安全读取。
        def _dt(value: Any) -> Optional[str]:
            try:
                return value.strftime("%Y-%m-%d %H:%M:%S") if value else None
            except Exception:  # noqa: BLE001
                return None

        return {
            "id": row.id,
            "report_id": row.report_id,
            "instance_id": row.instance_id,
            "title": row.title,
            "action_type": row.action_type,
            "risk_level": row.risk_level,
            "command": row.command,
            "params": cls._loads(row.params, {}),
            "rationale": row.rationale,
            "status": row.status,
            "workflow_id": row.workflow_id,
            "approved_by": row.approved_by,
            "approved_at": _dt(row.__dict__.get("approved_at")),
            "executed_at": _dt(row.__dict__.get("executed_at")),
            "result": row.result,
            "error": row.error,
            "created_at": _dt(row.__dict__.get("created_at")),
            "manual_only": row.action_type in cls.MANUAL_ONLY,
        }

    # ── 从诊断报告生成建议 ────────────────────────────────────────
    @classmethod
    async def create_from_report(
        cls, db: AsyncSession, report_id: int, user: User
    ) -> List[AIRemediationAction]:
        report = await db.get(AIDiagnosisReport, report_id)
        if not report:
            raise RemediationError("诊断报告不存在")
        if not report.instance_id:
            raise RemediationError("该报告未绑定实例，无法生成处置动作")
        if user.role != "admin":
            ok = await PermissionService.check_user_access(db, user.id, report.instance_id)
            if not ok:
                raise RemediationError("无权访问该实例")

        actions = cls._loads(report.actions, [])
        if not actions:
            raise RemediationError("该报告没有可执行建议")

        # 去重：同报告同标题同类型只生成一次
        existing = (await db.execute(
            select(AIRemediationAction.title, AIRemediationAction.action_type)
            .where(AIRemediationAction.report_id == report_id)
        )).all()
        seen = {(t, a) for t, a in existing}

        created: List[AIRemediationAction] = []
        for item in actions[:3]:
            title = str(item.get("title") or "")[:200]
            action_type = item.get("action_type") or "custom_sql"
            if not title or (title, action_type) in seen:
                continue
            risk = item.get("risk_level") or cls.default_risk(action_type)
            row = AIRemediationAction(
                report_id=report_id,
                instance_id=report.instance_id,
                title=title,
                action_type=action_type,
                risk_level=risk,
                command=(item.get("command") or "")[:4000],
                params=cls._dumps(item.get("params") or {}),
                rationale=(item.get("rationale") or "")[:1000],
                status="suggested",
                created_by=user.id,
            )
            db.add(row)
            created.append(row)
        await db.flush()
        # created_at 是 server_default，flush 后未回填，接口层 to_dict 需要它
        for row in created:
            try:
                await db.refresh(row)
            except Exception:  # noqa: BLE001 - 回填失败不影响主流程
                pass
        return created

    # ── 查询 ──────────────────────────────────────────────────────
    @classmethod
    async def list_actions(
        cls,
        db: AsyncSession,
        user: User,
        instance_id: Optional[int] = None,
        status: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        cond = []
        if instance_id:
            cond.append(AIRemediationAction.instance_id == instance_id)
        if status:
            cond.append(AIRemediationAction.status == status)
        q = select(AIRemediationAction)
        cq = select(func.count()).select_from(AIRemediationAction)
        for c in cond:
            q = q.where(c)
            cq = cq.where(c)
        total = (await db.execute(cq)).scalar() or 0
        rows = (await db.execute(
            q.order_by(desc(AIRemediationAction.created_at))
            .offset(max(0, (page - 1) * page_size)).limit(page_size)
        )).scalars().all()
        allowed = [r for r in rows if user.role == "admin" or await PermissionService.check_user_access(db, user.id, r.instance_id)]
        return {"total": total, "items": [cls.to_dict(r) for r in allowed]}

    @staticmethod
    async def get_action(db: AsyncSession, action_id: int) -> AIRemediationAction:
        row = await db.get(AIRemediationAction, action_id)
        if not row:
            raise RemediationError("处置动作不存在")
        return row

    # ── 状态机 ────────────────────────────────────────────────────
    @classmethod
    async def submit(cls, db: AsyncSession, action_id: int, user: User) -> AIRemediationAction:
        row = await cls.get_action(db, action_id)
        if row.status not in ("suggested", "rejected"):
            raise RemediationError(f"当前状态 {row.status} 不能提交审批")
        if user.role != "admin" and not await PermissionService.check_user_access(db, user.id, row.instance_id):
            raise RemediationError("无权访问该实例")

        # SQL 类动作额外生成工单，复用既有审批流
        if row.action_type in SQL_ACTIONS:
            sql = (row.command or "").strip()
            if not sql:
                raise RemediationError("SQL 类动作缺少 command 内容")
            cls.validate_sql(sql)
            if not row.workflow_id:
                from services.workflow_service import compute_sql_hash
                wf_db = (cls._loads(row.params, {}) or {}).get("database") or "unknown"
                wf = SqlWorkflow(
                    title=f"[AI处置] {row.title}"[:250],
                    sql_content=sql,
                    sql_type="OTHER",
                    risk_level="HIGH" if row.risk_level in ("high", "critical") else "MEDIUM",
                    instance_id=row.instance_id,
                    database_name=wf_db,
                    estimated_affected_rows=0,
                    status="PENDING",
                    applicant_id=user.id,
                    sql_hash=compute_sql_hash(sql, row.instance_id, wf_db),
                )
                db.add(wf)
                await db.flush()
                row.workflow_id = wf.id
        row.status = "pending_approval"
        await db.flush()
        await cls._audit(db, user, "aiops_action_submit", row, "success",
                         f"提交处置动作审批：{row.title}")
        return row

    @classmethod
    async def approve(cls, db: AsyncSession, action_id: int, user: User, comment: str = "") -> AIRemediationAction:
        if user.role != "admin":
            raise RemediationError("仅管理员可审批处置动作")
        row = await cls.get_action(db, action_id)
        if row.status != "pending_approval":
            raise RemediationError(f"当前状态 {row.status} 不能审批")
        # P0 修复：禁止自审批（提交人与审批人不能是同一人，即使是管理员）
        if row.created_by and int(row.created_by) == int(user.id):
            raise RemediationError("不能审批自己提交的处置动作")
        row.status = "approved"
        row.approved_by = user.id
        row.approved_at = datetime.now()
        if row.workflow_id:
            wf = await db.get(SqlWorkflow, row.workflow_id)
            if wf:
                wf.status = "APPROVED"
                wf.approver_id = user.id
                wf.approve_comment = comment or "AI 处置动作审批通过"
        await db.flush()
        await cls._audit(db, user, "aiops_action_approve", row, "success",
                         f"审批通过：{row.title}")
        return row

    @classmethod
    async def reject(cls, db: AsyncSession, action_id: int, user: User, comment: str = "") -> AIRemediationAction:
        if user.role != "admin":
            raise RemediationError("仅管理员可审批处置动作")
        row = await cls.get_action(db, action_id)
        # suggested 也允许拒绝：用户在看到建议时就判断"不做"，不必先提交再驳回
        if row.status not in ("suggested", "pending_approval", "approved"):
            raise RemediationError(f"当前状态 {row.status} 不能拒绝")
        row.status = "rejected"
        row.result = (comment or "已拒绝")[:500]
        if row.workflow_id:
            wf = await db.get(SqlWorkflow, row.workflow_id)
            if wf:
                wf.status = "REJECTED"
                wf.approver_id = user.id
                wf.approve_comment = comment or "AI 处置动作被拒绝"
        await db.flush()
        await cls._audit(db, user, "aiops_action_reject", row, "success",
                         f"拒绝执行：{row.title} {comment}".strip())
        return row

    # ── 执行 ──────────────────────────────────────────────────────
    @classmethod
    async def execute(cls, db: AsyncSession, action_id: int, user: User) -> Dict[str, Any]:
        if user.role != "admin":
            raise RemediationError("仅管理员可执行处置动作")
        row = await cls.get_action(db, action_id)
        if row.status != "approved":
            raise RemediationError(f"当前状态 {row.status}，必须先审批通过才能执行")
        if row.action_type in cls.MANUAL_ONLY:
            row.result = "该动作需人工在变更窗口执行（平台不代执行）"
            await db.flush()
            return {"executed": False, "message": row.result, "action": cls.to_dict(row)}

        inst = await InstanceService.get_instance(db, row.instance_id)
        if not inst:
            raise RemediationError("实例不存在")
        password = InstanceService.get_decrypted_password(inst)
        params = cls._loads(row.params, {}) or {}
        row.status = "executing"
        await db.flush()

        started = datetime.now()
        try:
            detail = await cls._run(row, inst, password, params, db, user)
            row.status = "succeeded"
            row.result = cls._dumps(detail)[:4000]
            row.executed_at = datetime.now()
            await db.flush()
            await cls._audit(db, user, "aiops_action_execute", row, "success",
                             f"执行成功：{row.title}", sql_text=row.command)
            await cls._record_change(row, inst, "succeeded", detail, user)
            # 排一条处置后验证：执行成功只代表 SQL 没报错，问题有没有解决要回采才知道。
            # 排期失败绝不能影响「执行成功」这个事实，所以单独兜底。
            try:
                from services.verification_service import VerificationService

                await VerificationService.schedule_for_action(
                    db, row, instance_name=getattr(inst, "name", None))
            except Exception as e:  # noqa: BLE001
                logger.warning(f"处置验证排期失败（不影响执行结果）: {e}")
            return {"executed": True, "detail": detail, "action": cls.to_dict(row)}
        except Exception as e:  # noqa: BLE001
            logger.warning(f"处置动作执行失败 {action_id}: {e}")
            row.status = "failed"
            row.error = str(e)[:500]
            row.executed_at = datetime.now()
            await db.flush()
            await cls._audit(db, user, "aiops_action_execute", row, "error",
                             f"执行失败：{e}", sql_text=row.command)
            await cls._record_change(row, inst, "failed", {"error": str(e)[:500]}, user)
            return {"executed": False, "error": str(e)[:500], "action": cls.to_dict(row),
                    "elapsed_ms": int((datetime.now() - started).total_seconds() * 1000)}

    @classmethod
    async def _record_change(cls, row: AIRemediationAction, inst: Any, status: str,
                             detail: Dict[str, Any], user: User) -> None:
        """处置动作写入统一变更时间轴（失败只记日志）"""
        from services.change_service import ChangeService
        await ChangeService.record_change(
            source="remediation",
            title=f"处置动作 #{row.id} {row.title}（{status}）",
            instance_id=row.instance_id,
            instance_name=getattr(inst, "name", None),
            detail={
                "action_type": row.action_type,
                "command": row.command,
                "status": status,
                "result": detail,
            },
            trace_id=f"remediation#{row.id}",
            operator_id=getattr(user, "id", None),
            operator_name=getattr(user, "username", None),
        )

    @classmethod
    async def _run(cls, row: AIRemediationAction, inst: Any, password: Optional[str],
                   params: Dict[str, Any], db: AsyncSession, user: Any = None) -> Dict[str, Any]:
        action_type = row.action_type

        if action_type == "kill_session":
            from services.lock_service import LockService
            pid = params.get("process_id") or params.get("session_id")
            if pid is None:
                m = re.search(r"KILL\s+(\d+)", row.command or "", re.IGNORECASE)
                pid = m.group(1) if m else None
            if pid is None:
                raise RemediationError("kill_session 缺少 process_id")
            try:
                pid = int(pid)
            except (TypeError, ValueError):
                raise RemediationError("process_id 非法")
            if pid <= 0:
                raise RemediationError("process_id 非法")
            res = await LockService.kill_session(inst, password, pid)
            if not res.get("success"):
                raise RemediationError(res.get("error") or "KILL 失败")
            return {"killed_process_id": pid}

        if action_type in ("analyze_table", "collect_stats"):
            database = str(params.get("database") or "").strip()
            table = str(params.get("table") or "").strip()
            # LLM 往往只给出 command（ANALYZE TABLE `db`.`t`），params 是空的。
            # 这里从 command 反解，避免"模型给了正确 SQL 却因缺参数执行失败"。
            if not database or not table:
                m = re.search(
                    r"ANALYZE\s+(?:TABLE|TABLES)\s+`?([A-Za-z0-9_$]+)`?\s*(?:\.\s*`?([A-Za-z0-9_$]+)`?)?",
                    row.command or "", re.IGNORECASE,
                )
                if m:
                    if m.group(2):
                        database, table = database or m.group(1), table or m.group(2)
                    else:
                        table = table or m.group(1)
            if not database:
                # 兜底：用实例的默认连接库（实例配置里的 database 字段）
                database = str(getattr(inst, "database", "") or "").strip()
            if not database:
                raise RemediationError("缺少 database 参数：ANALYZE 需要连接具体库，请为该实例配置默认库或在动作参数中指定库名")
            if not table:
                raise RemediationError("缺少 table 参数（command 中也未解析到 ANALYZE TABLE <表>）")
            for ident in (database, table):
                if not re.match(r"^[A-Za-z0-9_$]+$", ident):
                    raise RemediationError(f"标识符非法: {ident}")
            sql = f"ANALYZE TABLE `{database}`.`{table}`"
            await cls._exec_sql(inst, password, database, sql)
            return {"sql": sql}

        if action_type in SQL_ACTIONS:
            # 收口到统一执行入口（CHG-2026-12-18-01 4.1）：
            # 这里不再直接调执行器改状态 —— 否则 CAS、sql_hash、实例租约、
            # attempt 留痕全部可被处置动作绕过。
            if not row.workflow_id:
                raise RemediationError("SQL 类动作缺少关联工单")
            wf = await db.get(SqlWorkflow, row.workflow_id)
            if not wf:
                raise RemediationError("关联工单不存在")
            if wf.status == "SUCCESS":
                # 已成功执行过：不再重跑 SQL（旧逻辑会再执行一遍）
                return {"sql": wf.sql_content, "result": wf.execution_result}
            if wf.status != "APPROVED":
                raise RemediationError(f"关联工单未审批通过（当前 {wf.status}）")
            cls.validate_sql(row.command or "")
            from services.workflow_service import WorkflowService
            executor_id = getattr(user, "id", None) or row.approved_by or row.created_by or 1
            wf = await WorkflowService.execute_workflow(
                db, wf.id, int(executor_id), record_change=False)
            if wf.status != "SUCCESS":
                raise RemediationError(f"工单执行失败：{wf.execution_result}")
            return {"sql": wf.sql_content, "result": wf.execution_result,
                    "workflow_id": wf.id}

        raise RemediationError(f"不支持的动作类型: {action_type}")

    @staticmethod
    async def _exec_sql(inst: Any, password: Optional[str], database: str, sql: str) -> Dict[str, Any]:
        from services.db_executor import MySQLExecutor, PostgreSQLExecutor
        db_type = (inst.db_type or "mysql").lower()
        if db_type in ("mysql", "tidb", "oceanbase", "mariadb", "doris", "starrocks"):
            return await MySQLExecutor.execute_query(inst, password, database, sql, limit=10)
        if db_type in ("postgresql", "greenplum", "opengauss"):
            return await PostgreSQLExecutor.execute_query(inst, password, database, sql, limit=10)
        raise RemediationError(f"{inst.db_type} 暂不支持自动执行 SQL")

    @staticmethod
    def validate_sql(sql: str) -> None:
        """DDL 白名单校验，防止模型给出 DROP/TRUNCATE 之类破坏性语句"""
        normalized = re.sub(r"\s+", " ", (sql or "").strip()).upper()
        if not normalized:
            raise RemediationError("SQL 为空")
        if normalized.startswith(("DROP", "TRUNCATE", "DELETE", "UPDATE", "INSERT", "GRANT", "REVOKE")):
            raise RemediationError("该语句类型不在 AI 处置白名单内，请走标准工单")
        if not normalized.startswith(SAFE_DDL_PREFIXES):
            raise RemediationError(
                "只允许 CREATE INDEX / ALTER TABLE / ANALYZE TABLE / OPTIMIZE TABLE / CREATE TABLE 开头"
            )
        if ";" in normalized.rstrip(";"):
            raise RemediationError("不允许多语句执行")

    # ── 审计 ──────────────────────────────────────────────────────
    @staticmethod
    async def _audit(db: AsyncSession, user: User, action_type: str, row: AIRemediationAction,
                     status: str, detail: str, sql_text: Optional[str] = None) -> None:
        try:
            await AuditService.log_action(
                db,
                user_id=user.id,
                username=user.username,
                action_type=action_type,
                status=status,
                connection_id=row.instance_id,
                connection_name=f"instance:{row.instance_id}",
                sql_text=sql_text,
                detail=detail[:1000],
            )
        except Exception as e:  # noqa: BLE001 - 审计失败不阻断业务
            logger.warning(f"处置审计写入失败: {e}")
