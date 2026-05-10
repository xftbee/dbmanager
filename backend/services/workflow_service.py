import re
from typing import List, Optional, Dict, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from models.workflow import SqlWorkflow
from schemas.workflow import WorkflowCreate


# 高危 SQL 正则规则
DANGEROUS_PATTERNS = [
    (re.compile(r'^\s*DROP\s+', re.IGNORECASE), "DROP", "CRITICAL"),
    (re.compile(r'^\s*TRUNCATE\s+', re.IGNORECASE), "TRUNCATE", "CRITICAL"),
    (re.compile(r'^\s*DELETE\s+FROM\s+\w+\s*$', re.IGNORECASE | re.DOTALL), "DELETE", "HIGH"),  # 无WHERE
    (re.compile(r'^\s*DELETE\s+FROM\s+\w+\s+WHERE\s+', re.IGNORECASE), "DELETE", "MEDIUM"),
    (re.compile(r'^\s*ALTER\s+TABLE\s+.*\b(DROP|MODIFY|CHANGE|RENAME)\b', re.IGNORECASE), "ALTER", "HIGH"),
    (re.compile(r'^\s*UPDATE\s+', re.IGNORECASE), "UPDATE", "MEDIUM"),
    (re.compile(r'^\s*INSERT\s+', re.IGNORECASE), "INSERT", "LOW"),
    (re.compile(r'^\s*SELECT\s+', re.IGNORECASE), "SELECT", "LOW"),
]

# 需要强制走审批的风险级别
REQUIRE_APPROVAL_LEVELS = {"HIGH", "CRITICAL"}


def analyze_sql(sql: str) -> Dict[str, str]:
    """分析 SQL 类型和风险等级"""
    sql_stripped = sql.strip()
    for pattern, sql_type, risk_level in DANGEROUS_PATTERNS:
        if pattern.match(sql_stripped):
            # DELETE 无 WHERE 子句
            if sql_type == "DELETE":
                has_where = re.search(r'\bWHERE\b', sql_stripped, re.IGNORECASE)
                if not has_where:
                    return {"sql_type": "DELETE", "risk_level": "CRITICAL"}
            return {"sql_type": sql_type, "risk_level": risk_level}
    return {"sql_type": "OTHER", "risk_level": "LOW"}


def needs_approval(risk_level: str) -> bool:
    """判断是否需要审批"""
    return risk_level in REQUIRE_APPROVAL_LEVELS


class WorkflowService:

    @staticmethod
    async def create_workflow(
        db: AsyncSession,
        body: WorkflowCreate,
        applicant_id: int,
        estimated_rows: int = 0,
    ) -> SqlWorkflow:
        """创建工单"""
        analysis = analyze_sql(body.sql_content)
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
        )
        db.add(wf)
        await db.flush()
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
    ) -> Dict[str, Any]:
        q = select(SqlWorkflow)
        if not is_admin:
            q = q.where(SqlWorkflow.applicant_id == user_id)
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
        """审批工单"""
        wf = await WorkflowService.get_workflow(db, workflow_id)
        if not wf:
            raise ValueError("工单不存在")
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

        try:
            from services.instance_service import InstanceService
            from services.db_executor import MySQLExecutor
            password = InstanceService.get_decrypted_password(instance)
            result = await MySQLExecutor.execute_query(instance, password, wf.database_name, wf.sql_content)
            rows = result.get("affected_rows", 0) or 0
            wf.status = "SUCCESS"
            wf.execution_result = f"执行成功，影响行数: {rows}"
            wf.executed_at = datetime.now(timezone.utc)
        except Exception as e:
            wf.status = "FAILED"
            wf.execution_result = f"执行失败: {str(e)}"
        await db.flush()
        return wf

    @staticmethod
    def analyze_sql(sql: str) -> Dict[str, str]:
        """暴露给外部使用的SQL分析方法"""
        return analyze_sql(sql)

    @staticmethod
    def needs_approval(risk_level: str) -> bool:
        return needs_approval(risk_level)
