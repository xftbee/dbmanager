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

import asyncio
import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, Tuple

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import delete, func, select, text, update

from models.workflow import (
    InstanceExecutionLease,
    SqlWorkflow,
    WorkflowExecutionAttempt,
    WorkflowRollbackPlan,
)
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


#: 工单自动执行支持的 db_type，按协议族分组：
#: - MySQL 系走 MySQLExecutor
#: - PG 系（PostgreSQL / openGauss / Greenplum）走 PostgreSQL 协议执行器
#: 其他库必须显式拒绝：静默丢给 MySQLExecutor 只会连到错误的协议上报个怪错。
MYSQL_FAMILY_DB_TYPES = {"mysql", "mariadb", "tidb", "oceanbase", "doris", "starrocks"}
PG_FAMILY_DB_TYPES = {"postgresql", "postgres", "opengauss", "greenplum"}
EXECUTABLE_DB_TYPES = MYSQL_FAMILY_DB_TYPES | PG_FAMILY_DB_TYPES


def workflow_executor_for(db_type: Optional[str]):
    """按库类型选工单执行器；不支持的库返回 None。

    显式映射而不是按「有没有 mysql 关键字」猜：opengauss/greenplum 虽然
    名字里没有 postgres，但协议与 asyncpg 驱动完全一致（各自的 Executor
    类只是委托 PostgreSQLExecutor）。
    """
    dt = (db_type or "mysql").lower()
    if dt in MYSQL_FAMILY_DB_TYPES:
        from services.db_executor import MySQLExecutor
        return MySQLExecutor
    if dt in PG_FAMILY_DB_TYPES:
        from services.db_executor import (
            GreenplumExecutor, OpenGaussExecutor, PostgreSQLExecutor,
        )
        return {
            "opengauss": OpenGaussExecutor,
            "greenplum": GreenplumExecutor,
        }.get(dt, PostgreSQLExecutor)
    return None

ATTEMPT_RUNNING = "running"
ATTEMPT_SUCCEEDED = "succeeded"
ATTEMPT_FAILED = "failed"
ATTEMPT_RESULT_UNKNOWN = "result_unknown"


class WorkflowError(ValueError):
    """带 HTTP 状态码的工单错误（端点据此区分 400/403/404/409）。"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def compute_sql_hash(sql_content: str, instance_id: int, database_name: str) -> str:
    """审批/执行共用的内容指纹：覆盖「内容 + 目标实例 + 目标库」三要素。"""
    raw = f"{sql_content}\x00{instance_id}\x00{database_name}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


async def acquire_instance_lease(
    db: AsyncSession, instance_id: int, workflow_id: int, user_id: int,
    token: str, now: datetime, ttl_seconds: int,
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """原子抢占单实例执行租约。

    返回 (是否拿到, 占用者信息)。

    用单条 `INSERT ... ON DUPLICATE KEY UPDATE` 完成，而不是「INSERT IGNORE 再
    UPDATE」：后者两个事务同时撞唯一键时会各持 S 锁再申请 X 锁，直接死锁
    （1213）。赋值顺序有讲究 —— 先改 lease_token 之外、条件里要用的列要在
    条件求值之后才被改；这里条件只看 expires_at 与 workflow_id，所以
    lease_token 先改、workflow_id 后改（它变了以后后续 IF 的条件仍用旧判断会错，
    故每条 IF 都重新写完整条件并在同一表达式里用新值自洽）。
    简化做法：只让「一条语句更新所有列的条件一致」——先用同一个条件判断，
    再把四列都按该条件是否成立赋值。
    """
    exp = now + timedelta(seconds=int(ttl_seconds))
    # MySQL 的 ON DUPLICATE KEY UPDATE 从左到右求值，改过的列后续可用新值；
    # 这里条件里只出现 expires_at / workflow_id，所以先改 lease_token 不会
    # 影响条件；而 workflow_id 一旦在第二行更新成功，第三行的条件
    # `workflow_id = :wid` 会变成真（本身就是抢到的那一方），自洽。
    params = {"iid": instance_id, "tok": token, "wid": workflow_id,
              "uid": user_id, "now": now, "exp": exp}
    await db.execute(text(
        "INSERT INTO instance_execution_leases "
        "(instance_id, lease_token, workflow_id, owner_user_id, acquired_at, expires_at, updated_at) "
        "VALUES (:iid, :tok, :wid, :uid, :now, :exp, :now) "
        "ON DUPLICATE KEY UPDATE "
        "lease_token = IF(expires_at <= :now OR workflow_id = :wid, :tok, lease_token), "
        "workflow_id = IF(expires_at <= :now OR workflow_id = :wid, :wid, workflow_id), "
        "owner_user_id = IF(expires_at <= :now OR workflow_id = :wid, :uid, owner_user_id), "
        "acquired_at = IF(expires_at <= :now OR workflow_id = :wid, :now, acquired_at), "
        "expires_at = IF(expires_at <= :now OR workflow_id = :wid, :exp, expires_at), "
        "updated_at = IF(expires_at <= :now OR workflow_id = :wid, :now, updated_at)"
    ), params)
    row = (await db.execute(text(
        "SELECT lease_token, workflow_id, owner_user_id, expires_at "
        "FROM instance_execution_leases WHERE instance_id = :iid"
    ), {"iid": instance_id})).first()
    if row is None or row[0] != token:
        holder = ({"workflow_id": row[1], "owner_user_id": row[2], "expires_at": row[3]}
                  if row else None)
        return False, holder
    return True, None


async def renew_instance_lease(db: AsyncSession, instance_id: int, token: str,
                               ttl_seconds: int, now: Optional[datetime] = None) -> bool:
    """续租：只续自己的租约（token 不符返回 False）。"""
    now = now or datetime.now()
    exp = now + timedelta(seconds=int(ttl_seconds))
    res = await db.execute(
        update(InstanceExecutionLease)
        .where(InstanceExecutionLease.instance_id == instance_id,
               InstanceExecutionLease.lease_token == token)
        .values(expires_at=exp, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    return (res.rowcount or 0) == 1


async def release_instance_lease(db: AsyncSession, instance_id: int, *,
                                 token: Optional[str] = None,
                                 workflow_id: Optional[int] = None) -> int:
    """释放租约。token / workflow_id 至少给一个，保证只能释放自己持有的那一份。"""
    stmt = delete(InstanceExecutionLease).where(
        InstanceExecutionLease.instance_id == instance_id)
    if token is not None:
        stmt = stmt.where(InstanceExecutionLease.lease_token == token)
    if workflow_id is not None:
        stmt = stmt.where(InstanceExecutionLease.workflow_id == workflow_id)
    res = await db.execute(stmt)
    return int(res.rowcount or 0)


async def _lease_heartbeat(instance_id: int, token: str, interval: float,
                           ttl_seconds: int, stop: asyncio.Event) -> None:
    """执行期间的后台续租。用独立 session，避免和主流程共用连接。

    心跳失败只告警不打断执行：SQL 已经在数据库侧跑，此时打断反而失去结果；
    真丢租约由 TTL 兜底。
    """
    from core.logger import logger
    from db.database import AsyncSessionLocal

    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=max(1.0, float(interval)))
            break
        except asyncio.TimeoutError:
            pass
        try:
            async with AsyncSessionLocal() as s:
                await renew_instance_lease(s, instance_id, token, ttl_seconds)
                await s.commit()
        except Exception as e:  # noqa: BLE001
            logger.warning("执行租约续期失败（instance=%s token=%s）: %s",
                           instance_id, token[:8], e)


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
        from core.config import settings
        stmt_count = rule_engine.count_statements(body.sql_content)
        if stmt_count > int(settings.SQL_MAX_STATEMENTS):
            raise WorkflowError(
                f"SQL 语句数 {stmt_count} 超过上限 {settings.SQL_MAX_STATEMENTS}，"
                "请拆分后分批提交", 400)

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

        # 审核证据快照（4.3）：建单那一刻的规则判定留痕。快照失败不阻断建单 ——
        # 不能因为一份留痕把合法变更挡在系统外；但测试会盯住它必须落库。
        review_snapshot = None
        try:
            from services import review_snapshot as review_snap
            review_snapshot = review_snap.dumps_snapshot(
                review_snap.build_review_snapshot(
                    analysis, db_type=db_type, instance_id=body.instance_id))
        except Exception as e:  # pragma: no cover - 纯内存序列化，失败只记日志
            from core.logger import logger
            logger.warning(f"审核快照生成失败（不阻断建单）：{e}")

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
            sql_hash=compute_sql_hash(body.sql_content, body.instance_id, body.database_name),
            review_snapshot=review_snapshot,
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
        record_change: bool = True,
    ) -> SqlWorkflow:
        """执行已审批通过的工单（CHG-2026-12-18-01 4.1 执行闭环）。

        时序：状态预检 → 原子 CAS 抢单(APPROVED→EXECUTING) → 复核 sql_hash →
        抢实例租约 → 落 running attempt 并提交 → 调执行器（后台心跳续租）→
        终态回写 + 释放租约 + 写变更时间轴。

        不变量：同一张工单只会被一个请求执行；同一实例同一时刻只有一张工单执行；
        执行前 DB 里已有「这次执行开始了」的记录；失败/未知任一分支都不自动重试。
        """
        from core.config import settings
        from core.logger import logger
        from models.instance import DbInstance

        wf = await WorkflowService.get_workflow(db, workflow_id)
        if not wf:
            raise WorkflowError("工单不存在", 404)
        if wf.status == "EXECUTING":
            raise WorkflowError("工单正在执行中，请勿重复执行", 409)
        if wf.status != "APPROVED":
            raise WorkflowError(f"工单未审批通过，当前状态：{wf.status}", 400)

        # 回滚单：原单必须仍处于 SUCCESS（没被别的回滚单翻转）。放在 CAS 之前，
        # 否则两张都批过的回滚单会依次执行，把原变更「回滚两次」。
        is_rollback = (getattr(wf, "kind", None) or "change") == "rollback"
        if is_rollback:
            orig = await db.get(SqlWorkflow, wf.parent_id) if wf.parent_id else None
            if orig is None:
                raise WorkflowError("回滚单对应的原工单不存在，无法执行", 409)
            if orig.status != "SUCCESS":
                raise WorkflowError(
                    f"原工单 #{orig.id} 当前状态为 {orig.status}，只有成功执行的原工单可以被回滚",
                    409)

        now = datetime.now()
        # ① 原子抢单：只有仍处于 APPROVED 的那一次 UPDATE 能拿到 rowcount=1
        res = await db.execute(
            update(SqlWorkflow)
            .where(SqlWorkflow.id == workflow_id, SqlWorkflow.status == "APPROVED")
            .values(status="EXECUTING")
            .execution_options(synchronize_session=False)
        )
        if (res.rowcount or 0) != 1:
            await db.rollback()
            raise WorkflowError("工单已被其他请求接管或状态已变更，请刷新后重试", 409)

        # ② 内容指纹复核：内容/实例/库任一与审批时不一致就作废，不执行任何 SQL。
        #    老工单 sql_hash 为 NULL（2026-12-18 前创建）→ 无基线可比，跳过校验。
        actual_hash = compute_sql_hash(wf.sql_content, wf.instance_id, wf.database_name)
        if wf.sql_hash and wf.sql_hash != actual_hash:
            attempt_no = await WorkflowService._next_attempt_no(db, workflow_id)
            db.add(WorkflowExecutionAttempt(
                workflow_id=workflow_id, attempt_no=attempt_no,
                executor_id=executor_id, sql_hash=actual_hash,
                started_at=now, finished_at=now, outcome=ATTEMPT_FAILED,
                error_message="sql_hash 与审批时不一致，已拒绝执行",
            ))
            msg = "SQL 内容或目标（实例/库）与审批时不一致，已拒绝执行；请重新提交工单"
            await db.execute(
                update(SqlWorkflow)
                .where(SqlWorkflow.id == workflow_id, SqlWorkflow.status == "EXECUTING")
                .values(status="FAILED", execution_result=msg)
                .execution_options(synchronize_session=False)
            )
            await db.commit()
            raise WorkflowError(msg, 409)

        # ③ 实例级执行租约：没拿到就回退工单状态（此刻还没执行任何 SQL）
        token = uuid.uuid4().hex
        ttl = int(settings.EXECUTION_LEASE_TTL_SECONDS)
        acquired, holder = await acquire_instance_lease(
            db, wf.instance_id, wf.id, executor_id, token, now, ttl)
        if not acquired:
            await db.execute(
                update(SqlWorkflow)
                .where(SqlWorkflow.id == workflow_id, SqlWorkflow.status == "EXECUTING")
                .values(status="APPROVED")
                .execution_options(synchronize_session=False)
            )
            await db.commit()
            holder_wf = holder.get("workflow_id") if holder else "?"
            holder_exp = holder.get("expires_at") if holder else "?"
            raise WorkflowError(
                f"实例 #{wf.instance_id} 正在执行工单 #{holder_wf}（租约到期 {holder_exp}），请稍后重试",
                409,
            )

        # ④ 先落 running attempt 并提交 —— 崩溃时 DB 里已有「开始了」的痕迹
        attempt_no = await WorkflowService._next_attempt_no(db, workflow_id)
        attempt = WorkflowExecutionAttempt(
            workflow_id=workflow_id, attempt_no=attempt_no, executor_id=executor_id,
            sql_hash=actual_hash, started_at=now, outcome=ATTEMPT_RUNNING,
        )
        db.add(attempt)
        await db.commit()
        await db.refresh(attempt)

        instance = (await db.execute(
            select(DbInstance).where(DbInstance.id == wf.instance_id)
        )).scalar_one_or_none()

        def _release():
            return release_instance_lease(db, wf.instance_id, token=token)

        if instance is None:
            wf.status = "FAILED"
            wf.execution_result = "实例不存在"
            attempt.outcome = ATTEMPT_FAILED
            attempt.finished_at = datetime.now()
            attempt.error_message = "实例不存在"
            await _release()
            await db.commit()
            raise WorkflowError("实例不存在", 404)

        db_type = (getattr(instance, "db_type", None) or "mysql").lower()
        executor = workflow_executor_for(db_type)
        if executor is None:
            # 其他库只开放查询/采集；静默走 MySQLExecutor 会报出莫名其妙的协议错，
            # 这里明确拒绝并留下 attempt，便于前端解释「为什么没执行」。
            msg = (f"实例 #{wf.instance_id}（{db_type}）暂未开放工单自动执行"
                   f"（当前仅支持 MySQL 兼容协议与 PostgreSQL 协议族）")
            wf.status = "FAILED"
            wf.execution_result = msg
            attempt.outcome = ATTEMPT_FAILED
            attempt.finished_at = datetime.now()
            attempt.error_message = msg
            await _release()
            await db.commit()
            raise WorkflowError(msg, 400)

        # ⑤ 调执行器（期间后台心跳续租）
        stop_hb = asyncio.Event()
        hb_task = asyncio.create_task(_lease_heartbeat(
            wf.instance_id, token,
            float(settings.EXECUTION_LEASE_HEARTBEAT_SECONDS), ttl, stop_hb))
        # 回滚预案证据只对变更单做；回滚单自身不建预案（避免无限递归）
        gen_plan = not is_rollback
        capture: Optional[Dict[str, Any]] = None
        plan_data: Optional[Dict[str, Any]] = None
        try:
            from services.instance_service import InstanceService
            password = InstanceService.get_decrypted_password(instance)
            if gen_plan:
                try:
                    from services import rollback_service
                    capture = await rollback_service.capture_before(
                        instance, password, wf.database_name or "", wf.sql_content)
                except Exception as e:  # noqa: BLE001 - 证据采集失败不影响执行
                    capture = None
                    logger.warning(f"工单 #{wf.id} 回滚证据采集失败（不影响执行）: {e}")
            result = await executor.execute_query(
                instance, password, wf.database_name, wf.sql_content)
            affected_rows = int(result.get("affected_rows", 0) or 0)
            wf.status = "SUCCESS"
            wf.execution_result = f"执行成功，影响行数: {affected_rows}"
            wf.executed_at = datetime.now(timezone.utc)
            attempt.outcome = ATTEMPT_SUCCEEDED
            attempt.affected_rows = affected_rows
            attempt.finished_at = datetime.now()
            if gen_plan:
                # 独立 try：预案生成抛异常绝不能把已成功的执行改成 FAILED
                try:
                    from services import rollback_service
                    plan_data = await rollback_service.build_plan(
                        instance, password, wf.database_name or "", capture,
                        affected_rows=affected_rows)
                except Exception as e:  # noqa: BLE001
                    plan_data = {
                        "state": "unavailable",
                        "reason": f"生成回滚预案时异常：{e}"[:250],
                        "sql_content": None, "sql_hash": None, "evidence": {},
                    }
                    logger.warning(f"工单 #{wf.id} 生成回滚预案失败（不影响执行）: {e}")
        except Exception as e:  # noqa: BLE001 - 执行异常落 FAILED，不向上冒成 500
            wf.status = "FAILED"
            wf.execution_result = f"执行失败: {str(e)}"[:2000]
            attempt.outcome = ATTEMPT_FAILED
            attempt.error_message = str(e)[:2000]
            attempt.finished_at = datetime.now()
        finally:
            stop_hb.set()
            try:
                await asyncio.wait_for(hb_task, timeout=2.0)
            except Exception:  # noqa: BLE001
                hb_task.cancel()

        # ⑥ 终态回写 + 回滚预案 + 回滚收口 + 释放租约（同一事务）
        if plan_data is not None and wf.status == "SUCCESS":
            await WorkflowService._save_rollback_plan(db, wf, plan_data)
        if wf.status == "SUCCESS" and is_rollback:
            await WorkflowService._consume_rollback(db, wf)
        await _release()
        await db.commit()

        # ⑦ 写入统一变更时间轴（RCA 的事实源之一）。埋点失败不影响工单结果
        if record_change:
            try:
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
                        "affected_rows": attempt.affected_rows or 0,
                        "result": wf.execution_result,
                        "attempt_no": attempt.attempt_no,
                    },
                    trace_id=f"workflow#{wf.id}",
                    operator_id=executor_id,
                )
            except Exception as e:  # noqa: BLE001
                logger.warning(f"工单 #{wf.id} 写入变更时间轴失败（不影响执行结果）: {e}")
        return wf

    @staticmethod
    async def _save_rollback_plan(db: AsyncSession, wf: SqlWorkflow,
                                  data: Dict[str, Any]) -> None:
        """写入/覆盖原工单的回滚预案。evidence 落 JSON 文本（TEXT 列，超长截断）。"""
        import json

        plan = (await db.execute(
            select(WorkflowRollbackPlan).where(WorkflowRollbackPlan.workflow_id == wf.id)
        )).scalar_one_or_none()
        if plan is None:
            plan = WorkflowRollbackPlan(workflow_id=wf.id)
            db.add(plan)
        plan.state = data.get("state") or "unavailable"
        plan.reason = (data.get("reason") or None)
        plan.sql_content = data.get("sql_content")
        plan.sql_hash = data.get("sql_hash")
        ev = data.get("evidence")
        try:
            raw = json.dumps(ev, ensure_ascii=False, default=str) if ev is not None else None
        except Exception:  # noqa: BLE001
            raw = None
        plan.evidence = raw[:60000] if raw else None
        await db.flush()

    @staticmethod
    async def _consume_rollback(db: AsyncSession, wf: SqlWorkflow) -> None:
        """回滚单执行成功：原单置 ROLLED_BACK 并指向本单，预案置 consumed。"""
        if not wf.parent_id:
            return
        orig = await db.get(SqlWorkflow, wf.parent_id)
        if orig is None:
            return
        if orig.status == "SUCCESS":
            orig.status = "ROLLED_BACK"
            orig.rollback_workflow_id = wf.id
        plan = (await db.execute(
            select(WorkflowRollbackPlan).where(WorkflowRollbackPlan.workflow_id == orig.id)
        )).scalar_one_or_none()
        if plan is not None:
            plan.state = "consumed"
            plan.consumed_by_workflow_id = wf.id
        await db.flush()

    @staticmethod
    async def create_rollback_workflow(
        db: AsyncSession, workflow_id: int, applicant_id: int,
    ) -> SqlWorkflow:
        """为已成功执行的变更单创建回滚工单（CHG-2026-12-18-01 4.2）。

        回滚单本身走完整审批链（环境取原单、风险按反向 SQL 重新评估），
        不允许绕过审批直接执行。规则判定为 block 时按「回滚特例」放行并标
        `rollback_override`，风险级至少按 HIGH 起算，由审批人兜底。
        """
        from core.logger import logger
        from models.instance import DbInstance
        from services import approval_service, sql_rule_service

        orig = await WorkflowService.get_workflow(db, workflow_id)
        if not orig:
            raise WorkflowError("工单不存在", 404)
        if (getattr(orig, "kind", None) or "change") == "rollback":
            raise WorkflowError("回滚单不能再生成回滚单", 400)
        if orig.status == "ROLLED_BACK":
            raise WorkflowError("该工单已被回滚，不能再次生成回滚单", 409)
        if orig.status != "SUCCESS":
            raise WorkflowError(
                f"只有执行成功（SUCCESS）的工单可以回滚，当前状态：{orig.status}", 409)

        plan = (await db.execute(
            select(WorkflowRollbackPlan).where(WorkflowRollbackPlan.workflow_id == orig.id)
        )).scalar_one_or_none()
        if plan is None or plan.state != "available" or not (plan.sql_content or "").strip():
            reason = getattr(plan, "reason", None) or "没有可用的回滚预案"
            raise WorkflowError(f"该工单无可用的回滚预案：{reason}", 409)

        inflight = (await db.execute(
            select(func.count()).select_from(SqlWorkflow).where(
                SqlWorkflow.kind == "rollback",
                SqlWorkflow.parent_id == orig.id,
                SqlWorkflow.status.in_(["PENDING", "APPROVED", "EXECUTING"]),
            )
        )).scalar()
        if inflight:
            raise WorkflowError(
                f"原工单 #{orig.id} 已有 {inflight} 张在途回滚单，请先处理完再提交", 409)

        from core.config import settings as _settings
        plan_sql = plan.sql_content or ""
        stmt_count = sql_rule_service.count_statements(plan_sql)
        if stmt_count > int(_settings.SQL_MAX_STATEMENTS):
            raise WorkflowError(
                f"回滚 SQL 语句数 {stmt_count} 超过上限 {_settings.SQL_MAX_STATEMENTS}",
                400)

        db_type = None
        try:
            inst = await db.get(DbInstance, orig.instance_id)
            db_type = getattr(inst, "db_type", None)
        except Exception:  # noqa: BLE001 - 取不到库类型时退化为不限库类型
            db_type = None

        analysis = await evaluate_rules(
            db, plan_sql, db_type=db_type, instance_id=orig.instance_id)
        blocked = analysis.get("action") == "block"
        risk = analysis.get("risk_level") or "HIGH"
        if blocked:
            # 回滚语句常是 DROP INDEX / DROP COLUMN 这类会被判 block 的语句：
            # 事故恢复优先，但必须让审批人看到这是特例放行，风险不低。
            rank = sql_rule_service.SEVERITY_RANK
            if rank.get(risk, 0) < rank.get("HIGH", 2):
                risk = "HIGH"

        # 回滚单照常落审核快照（记录的是原始规则判定，risk 特例上提见 rollback_override）
        review_snapshot = None
        try:
            from services import review_snapshot as review_snap
            review_snapshot = review_snap.dumps_snapshot(
                review_snap.build_review_snapshot(
                    analysis, db_type=db_type, instance_id=orig.instance_id))
        except Exception as e:  # pragma: no cover
            logger.warning(f"回滚工单审核快照生成失败（不阻断提交）：{e}")

        wf = SqlWorkflow(
            title=(f"回滚工单：{orig.title}")[:255],
            sql_content=plan.sql_content,
            sql_type=analysis.get("sql_type") or "OTHER",
            risk_level=risk,
            instance_id=orig.instance_id,
            database_name=orig.database_name,
            estimated_affected_rows=0,
            status="PENDING",
            applicant_id=applicant_id,
            env=getattr(orig, "env", None),
            sql_hash=compute_sql_hash(
                plan.sql_content, orig.instance_id, orig.database_name),
            kind="rollback",
            parent_id=orig.id,
            rollback_override=blocked,
            review_snapshot=review_snapshot,
        )
        db.add(wf)
        await db.flush()

        try:
            await approval_service.build_approval_plan(
                db, wf, env=getattr(orig, "env", None), risk=risk)
        except Exception as e:  # pragma: no cover
            logger.warning(f"回滚工单 #{wf.id} 审批链生成失败，需人工介入：{e}")
        return wf

    @staticmethod
    async def _next_attempt_no(db: AsyncSession, workflow_id: int) -> int:
        cur = (await db.execute(
            select(func.coalesce(func.max(WorkflowExecutionAttempt.attempt_no), 0))
            .where(WorkflowExecutionAttempt.workflow_id == workflow_id)
        )).scalar()
        return int(cur or 0) + 1

    @staticmethod
    async def reconcile_workflow(
        db: AsyncSession, workflow_id: int, user: Any,
        outcome: str, note: Optional[str] = None,
    ) -> SqlWorkflow:
        """人工核对 RESULT_UNKNOWN 工单。

        只改工单结论与 attempt 留痕，**不执行任何 SQL**；仅执行人或管理员；
        同一结论重复调用幂等返回。
        """
        from services.audit_service import AuditService

        wf = await WorkflowService.get_workflow(db, workflow_id)
        if not wf:
            raise WorkflowError("工单不存在", 404)
        if outcome not in ("succeeded", "failed"):
            raise WorkflowError("outcome 必须是 succeeded 或 failed", 400)
        target = "SUCCESS" if outcome == "succeeded" else "FAILED"

        if wf.status != "RESULT_UNKNOWN":
            # 幂等：已经核对为同一结论 → 直接返回；其他状态/不同结论 → 409
            if wf.status == target and "人工核对：" in (wf.execution_result or ""):
                return wf
            raise WorkflowError(
                f"工单当前状态为 {wf.status}，只有 RESULT_UNKNOWN 需要人工核对", 409)

        attempt = (await db.execute(
            select(WorkflowExecutionAttempt)
            .where(WorkflowExecutionAttempt.workflow_id == workflow_id)
            .order_by(WorkflowExecutionAttempt.attempt_no.desc()).limit(1)
        )).scalar_one_or_none()
        if getattr(user, "role", None) != "admin" and (
                attempt is None or attempt.executor_id != getattr(user, "id", None)):
            raise WorkflowError("只有执行人或管理员可核对未知态工单", 403)
        note_text = (note or "").strip()[:500]
        if not note_text:
            raise WorkflowError("请填写核对说明（数据库侧实际状态与依据）", 400)

        now = datetime.now()
        wf.status = target
        wf.execution_result = (
            ("执行成功" if outcome == "succeeded" else "执行失败")
            + f"（人工核对：{note_text}；操作人 {getattr(user, 'username', '')}）"
        )[:2000]
        if outcome == "succeeded" and not wf.executed_at:
            wf.executed_at = datetime.now(timezone.utc)
        if attempt is not None:
            attempt.outcome = ATTEMPT_SUCCEEDED if outcome == "succeeded" else ATTEMPT_FAILED
            attempt.finished_at = attempt.finished_at or now
            prefix = f"人工核对：{note_text}"
            attempt.error_message = (
                prefix + (f"；原记录：{attempt.error_message}" if attempt.error_message else "")
            )[:2000]
        # 未知态期间保留的租约，到这里才释放（核对确认数据库侧没有仍在执行的语句）
        await release_instance_lease(db, wf.instance_id, workflow_id=wf.id)
        await db.flush()
        try:
            await AuditService.log_action(
                db=db, user_id=getattr(user, "id", 0),
                username=getattr(user, "username", "") or "",
                action_type="workflow_reconcile", status="success",
                database_name=wf.database_name,
                detail=f"工单 #{wf.id} 人工核对为 {target}：{note_text}",
            )
        except Exception:  # noqa: BLE001 - 审计失败不影响核对结论落库
            pass
        await db.commit()
        return wf

    @staticmethod
    async def scan_stale_executions(session_factory) -> Dict[str, int]:
        """把超时未收尾的 running attempt 与工单转成 RESULT_UNKNOWN。

        不重试、不重放 SQL；保留实例租约直到人工 reconcile。
        """
        from core.config import settings

        now = datetime.now()
        cutoff = now - timedelta(seconds=int(settings.EXECUTION_STALE_SECONDS))
        stats = {"scanned": 0, "marked": 0, "skipped": 0}
        async with session_factory() as db:
            attempts = list((await db.execute(
                select(WorkflowExecutionAttempt)
                .where(WorkflowExecutionAttempt.outcome == ATTEMPT_RUNNING,
                       WorkflowExecutionAttempt.started_at <= cutoff)
                .order_by(WorkflowExecutionAttempt.id).limit(200)
            )).scalars().all())
            stats["scanned"] = len(attempts)
            for a in attempts:
                a.outcome = ATTEMPT_RESULT_UNKNOWN
                a.finished_at = now
                a.error_message = (a.error_message or "执行超时未收尾，扫描器判定结果未知")[:2000]
                wf = await db.get(SqlWorkflow, a.workflow_id)
                if wf is not None and wf.status == "EXECUTING":
                    wf.status = "RESULT_UNKNOWN"
                    wf.execution_result = (
                        f"执行中断或超时未回写结果（attempt #{a.attempt_no}）；"
                        "请人工核对数据库侧实际状态后再确认，系统不会自动重试"
                    )[:2000]
                    stats["marked"] += 1
                else:
                    stats["skipped"] += 1
            await db.commit()
        return stats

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
