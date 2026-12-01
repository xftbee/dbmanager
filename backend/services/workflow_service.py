"""SQL 工单与风险判定

## 风险判定已经搬到规则引擎

早先这里有一份写着 `DANGEROUS_PATTERNS` 的 8 条正则，口径写死在代码里 ——
想调整「哪种 SQL 必须走工单」就得改代码发版。现在判定逻辑归
`services/sql_rule_service.py`，规则存库、可配、可试跑，本模块只保留调用入口。

`analyze_sql()` 的签名和返回字段保持向后兼容（仍能取到 `sql_type` 与
`risk_level`），额外多返回 `action` / `hits` / `fallback_used`。旧调用方
（`WorkflowService.needs_approval` 传 risk_level 的那种写法）行为不变。

**注意 `analyze_sql` 是同步的**：它读进程内规则快照，不查库。热路径（每次执行
SQL 前）不能为了判定规则加一次 DB 往返。代价是规则变更最多滞后
`sql_rule_service.TTL_SECONDS`；需要立即生效的调用方用 `evaluate_rules()`。
"""

from typing import Optional, Dict, Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func

from models.workflow import SqlWorkflow
from schemas.workflow import WorkflowCreate
from services import sql_rule_service as rule_engine


#: 需要强制走审批的风险级别（保留给旧调用方；新代码请判 `action == "require_approval"`）
REQUIRE_APPROVAL_LEVELS = {"HIGH", "CRITICAL"}


def analyze_sql(sql: str, db_type: Optional[str] = None,
                instance_id: Optional[int] = None) -> Dict[str, Any]:
    """分析 SQL 类型、风险等级与处置动作。

    返回字段：
        sql_type / risk_level / action / needs_approval / blocked / hits /
        fallback_used / normalized / statement_count
    """
    return rule_engine.evaluate_sync(sql, db_type=db_type, instance_id=instance_id)


async def evaluate_rules(db: AsyncSession, sql: str, db_type: Optional[str] = None,
                         instance_id: Optional[int] = None) -> Dict[str, Any]:
    """异步版：会按 TTL 重载规则快照，规则改完最迟 TTL 秒内对所有请求生效。"""
    return await rule_engine.evaluate(db, sql, db_type=db_type, instance_id=instance_id)


def needs_approval(risk_level: str) -> bool:
    """判断风险级别是否需要审批。

    ⚠️ 新代码请用 `analyze_sql(...)["needs_approval"]`。按 risk_level 推断只在
    「默认规则」下与 action 一致；如果有人把某条规则的 action 改成 pass 而 severity
    仍是 CRITICAL（例如「记录等级但不拦」），这里就会与真实动作相反。
    """
    return risk_level in REQUIRE_APPROVAL_LEVELS


def approval_detail(analysis: Dict[str, Any], action: str = "require_approval") -> Dict[str, Any]:
    """把判定结果整理成前端可直接展示的结构（拦截原因 + 整改建议）。"""
    hits = [h for h in analysis.get("hits", []) if h.get("action") == action] or analysis.get("hits", [])
    return {
        "code": "BLOCKED_BY_RULE" if action == "block" else "REQUIRES_APPROVAL",
        "message": (f"该 SQL 命中规则「{hits[0]['name']}」" if hits
                    else f"该SQL为高风险操作（{analysis.get('sql_type')}）")
                   + ("，已被禁止执行" if action == "block" else "，需提交工单审批后执行"),
        "sql_type": analysis.get("sql_type"),
        "risk_level": analysis.get("risk_level"),
        "action": action,
        "rules": [
            {
                "name": h.get("name"),
                "code": h.get("code"),
                "severity": h.get("severity"),
                "description": h.get("description"),
                "suggestion": h.get("suggestion"),
            }
            for h in hits
        ],
    }


class WorkflowService:

    @staticmethod
    async def create_workflow(
        db: AsyncSession,
        body: WorkflowCreate,
        applicant_id: int,
        estimated_rows: int = 0,
    ) -> SqlWorkflow:
        """创建工单

        判定走库类型/实例作用域的规则：只按 statement 判断的话，管理员为某个
        MySQL 实例配的「禁止 DELETE」在他提工单时不会被评估到。这里补一次实例
        查询拿 db_type —— 提工单不是热路径，多一次查询换判定准确是值得的。
        """
        db_type = None
        env = None
        try:
            from models.instance import DbInstance
            inst = (await db.execute(
                select(DbInstance).where(DbInstance.id == body.instance_id)
            )).scalar_one_or_none()
            db_type = getattr(inst, "db_type", None)
            # 环境是审批级数的判据之一，必须在施工单时一起取到并快照进工单。
            # 取不到时留 None，approval_service 会按 prod 处理（见 access_policy）。
            env = getattr(inst, "env", None)
        except Exception:  # pragma: no cover - 取不到就退化为不限库类型
            db_type = None

        analysis = await evaluate_rules(db, body.sql_content,
                                        db_type=db_type, instance_id=body.instance_id)
        wf = SqlWorkflow(
            title=body.title,
            sql_content=body.sql_content,
            sql_type=analysis["sql_type"],
            risk_level=analysis["risk_level"],
            instance_id=body.instance_id,
            database_name=body.database_name,
            estimated_affected_rows=estimated_rows,
            status="PENDING",
            applicant_id=applicant_id,
            env=env,
        )
        db.add(wf)
        await db.flush()

        # 施工单这一刻生成审批链（级数 = max(风险级数, 环境最低级数)）。
        # 失败不阻断建单：宁可让工单落在「无审批链」状态由管理员手工补，
        # 也不能因为审批模板配错就让人无法提交变更 —— 那会直接把变更逼到系统外。
        try:
            from services import approval_service
            await approval_service.build_approval_plan(
                db, wf, env=env, risk=analysis["risk_level"])
        except Exception as e:  # pragma: no cover
            from core.logger import logger
            logger.warning(f"工单 #{wf.id} 审批链生成失败，需人工介入：{e}")

        return wf

    @staticmethod
    async def get_workflow(db: AsyncSession, workflow_id: int) -> Optional[SqlWorkflow]:
        result = await db.execute(select(SqlWorkflow).where(SqlWorkflow.id == workflow_id))
        return result.scalar_one_or_none()

    @staticmethod
    async def list_workflows(
        db: AsyncSession,
        user_id: int,
        is_admin: bool,
        status: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        only_pending_mine: bool = False,
    ) -> Dict[str, Any]:
        """工单列表。

        非管理员的可见范围从「只看自己提的」放宽为「自己提的 + 需要我签的」。
        多级审批上线后，审批人可能不是管理员，若仍按申请人过滤，他会**看不到
        自己该签的工单** —— 工单停在 PENDING 而审批人说「我这儿没有待办」，
        这类现象极难归因（当年单级审批只让 admin 签，所以没暴露）。
        """
        from models.access import WorkflowApproval

        q = select(SqlWorkflow)
        if not is_admin:
            mine = select(WorkflowApproval.workflow_id).where(
                WorkflowApproval.approver_id == user_id,
                WorkflowApproval.status == "pending",
            )
            q = q.where(
                (SqlWorkflow.applicant_id == user_id)
                | (SqlWorkflow.id.in_(mine))
            )
        if only_pending_mine:
            mine = select(WorkflowApproval.workflow_id).where(
                WorkflowApproval.approver_id == user_id,
                WorkflowApproval.status == "pending",
            )
            q = q.where(SqlWorkflow.id.in_(mine),
                        SqlWorkflow.status.in_(["PENDING", "APPROVED"]))
        if status:
            q = q.where(SqlWorkflow.status == status)
        q = q.order_by(SqlWorkflow.created_at.desc())

        count_q = select(func.count()).select_from(q.subquery())
        total_result = await db.execute(count_q)
        total = total_result.scalar()

        q = q.offset((page - 1) * page_size).limit(page_size)
        result = await db.execute(q)
        items = result.scalars().all()
        return {"total": total, "items": items}

    @staticmethod
    async def approve_workflow(
        db: AsyncSession,
        workflow_id: int,
        approver_id: int,
        action: str,  # "approve" | "reject"
        comment: Optional[str] = None,
    ) -> SqlWorkflow:
        """审批工单。

        按 `total_levels` 分流：>0 走多级引擎（会签/或签/逐级推进），
        =0 是 2026-12-01 之前建的工单，保持单级逻辑不动 ——
        回填历史工单的审批链需要人工判断「当年谁该签」，程序猜不出来。
        """
        wf = await WorkflowService.get_workflow(db, workflow_id)
        if not wf:
            raise ValueError("工单不存在")

        if wf.total_levels:
            from models.user import User
            from services import approval_service
            user = (await db.execute(
                select(User).where(User.id == approver_id)
            )).scalar_one_or_none()
            if user is None:
                raise ValueError("审批人不存在")
            if wf.status not in ("PENDING", "APPROVED"):
                raise ValueError(f"工单状态为 {wf.status}，无法审批")
            await approval_service.decide(db, wf, user, action, comment)
            await db.flush()
            return wf

        if wf.status != "PENDING":
            raise ValueError(f"工单状态为 {wf.status}，无法审批")
        wf.approver_id = approver_id
        wf.approve_comment = comment
        if action == "approve":
            wf.status = "APPROVED"
        else:
            wf.status = "REJECTED"
        await db.flush()
        return wf

    @staticmethod
    async def execute_workflow(
        db: AsyncSession,
        workflow_id: int,
        executor_id: int,
    ) -> SqlWorkflow:
        """执行已审批通过的工单"""
        from datetime import datetime, timezone

        wf = await WorkflowService.get_workflow(db, workflow_id)
        if not wf:
            raise ValueError("工单不存在")
        if wf.status != "APPROVED":
            raise ValueError(f"工单未审批通过，当前状态：{wf.status}")

        wf.status = "EXECUTING"
        await db.flush()

        # 获取实例信息
        from models.instance import DbInstance
        inst_result = await db.execute(
            select(DbInstance).where(DbInstance.id == wf.instance_id)
        )
        instance = inst_result.scalar_one_or_none()
        if not instance:
            wf.status = "FAILED"
            wf.execution_result = "实例不存在"
            await db.flush()
            raise ValueError("实例不存在")

        affected_rows = 0
        try:
            from services.instance_service import InstanceService
            from services.db_executor import MySQLExecutor
            password = InstanceService.get_decrypted_password(instance)
            result = await MySQLExecutor.execute_query(instance, password, wf.database_name, wf.sql_content)
            rows = result.get("affected_rows", 0) or 0
            affected_rows = rows
            wf.status = "SUCCESS"
            wf.execution_result = f"执行成功，影响行数: {rows}"
            wf.executed_at = datetime.now(timezone.utc)
        except Exception as e:
            wf.status = "FAILED"
            wf.execution_result = f"执行失败: {str(e)}"
        await db.flush()

        # 写入统一变更时间轴（RCA 的事实源之一）。埋点失败不影响工单结果
        from services.change_service import ChangeService
        await ChangeService.record_change(
            source="workflow",
            title=f"{wf.sql_type} 工单 #{wf.id} {wf.title}",
            instance_id=wf.instance_id,
            instance_name=getattr(instance, "name", None),
            detail={
                "sql": wf.sql_content,
                "sql_type": wf.sql_type,
                "risk_level": wf.risk_level,
                "status": wf.status,
                "database": wf.database_name,
                "affected_rows": affected_rows,
                "result": wf.execution_result,
            },
            trace_id=f"workflow#{wf.id}",
            operator_id=executor_id,
        )
        return wf

    @staticmethod
    def analyze_sql(sql: str, db_type: Optional[str] = None,
                    instance_id: Optional[int] = None) -> Dict[str, Any]:
        """暴露给外部使用的 SQL 分析方法（同步，读规则快照）"""
        return analyze_sql(sql, db_type=db_type, instance_id=instance_id)

    @staticmethod
    async def evaluate_rules(db: AsyncSession, sql: str, db_type: Optional[str] = None,
                             instance_id: Optional[int] = None) -> Dict[str, Any]:
        """异步版：先按 TTL 重载规则快照再判定（主链路推荐用这个）"""
        return await evaluate_rules(db, sql, db_type=db_type, instance_id=instance_id)

    @staticmethod
    def needs_approval(risk_level: str) -> bool:
        return needs_approval(risk_level)
