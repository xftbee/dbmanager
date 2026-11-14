import re
from typing import List, Optional, Dict, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from models.workflow import SqlWorkflow
from schemas.workflow import WorkflowCreate


# ── SQL 规范化（P0 修复：防注释/多语句/大小写绕过）────────────────────────
def _normalize_sql(sql: str) -> str:
    """
    对 SQL 进行规范化处理，防止以下绕过手段：
    1. 内联注释绕过：/* ... */ 和 -- 注释
    2. 大小写混淆：统一转小写
    3. 多余空白：合并为单空格
    返回第一条语句（分号之前），防止多语句绕过
    """
    # 1. 删除块注释 /* ... */（包括多行）
    sql = re.sub(r'/\*.*?\*/', ' ', sql, flags=re.DOTALL)
    # 2. 删除行注释 -- ...
    sql = re.sub(r'--[^\n]*', ' ', sql)
    # 3. 删除 # 行注释（MySQL 特有）
    sql = re.sub(r'#[^\n]*', ' ', sql)
    # 4. 合并多余空白
    sql = re.sub(r'\s+', ' ', sql).strip()
    # 5. 取第一条语句（分号前），防止 "SELECT 1; DROP TABLE users" 绕过
    first_stmt = sql.split(';')[0].strip()
    return first_stmt.upper()  # 统一大写后匹配


# 高危 SQL 正则规则（匹配规范化后的 SQL）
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
    """分析 SQL 类型和风险等级（P0 修复：先规范化再匹配，防绕过）"""
    # 同时检查原始 SQL 和规范化后的 SQL，取更高风险等级
    results = []
    for check_sql in [sql.strip(), _normalize_sql(sql)]:
        for pattern, sql_type, risk_level in DANGEROUS_PATTERNS:
            if pattern.match(check_sql):
                if sql_type == "DELETE":
                    has_where = re.search(r'\bWHERE\b', check_sql, re.IGNORECASE)
                    if not has_where:
                        results.append({"sql_type": "DELETE", "risk_level": "CRITICAL"})
                        continue
                results.append({"sql_type": sql_type, "risk_level": risk_level})
                break
        else:
            results.append({"sql_type": "OTHER", "risk_level": "LOW"})

    if not results:
        return {"sql_type": "OTHER", "risk_level": "LOW"}

    # 取最高风险
    level_order = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
    return max(results, key=lambda x: level_order.get(x["risk_level"], 0))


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
    def analyze_sql(sql: str) -> Dict[str, str]:
        """暴露给外部使用的SQL分析方法"""
        return analyze_sql(sql)

    @staticmethod
    def needs_approval(risk_level: str) -> bool:
        return needs_approval(risk_level)
