"""工单执行加固回归（CHG-2026-12-18-01 批次①②）

守的是「以为修好了，其实并发下还是能双跑 / 进程死了永远卡 EXECUTING」：

A. 内容指纹（纯函数）：sql / 实例 / 库任一变化指纹都变
B. 建单：sql_hash 落库
C. 正常执行：CAS 成功 → attempt 落库 → 终态 → 释放租约 → 响应带 attempts
D. 状态机与并发：非 APPROVED 拒绝；EXECUTING 409；两请求并发只跑一次
E. 哈希不一致：直接作废、不执行、留 failed attempt
F. 实例租约：被占 409 且状态回退 APPROVED；过期可抢占；结束释放；
   只能续/释放自己的 token；并发抢租约只有一个成功
G. 非 MySQL 实例：明确拒绝并留痕（不再静默丢给 MySQLExecutor）
H. 超时扫描 + 人工对账：转 RESULT_UNKNOWN、保留租约；对账权限/非空说明/
   幂等/状态离开 RESULT_UNKNOWN；核对后释放租约
I. 老工单（sql_hash=NULL）兼容：跳过哈希校验仍可执行
J. 处置动作 SQL_ACTIONS 收口：走统一执行入口（有 attempt、不再直接调执行器）
K. 多 worker 选主：抢/续/抢过期租约/释放；双 LeaderGuard 只有一个成为 leader
L. 回滚预案与回滚单（4.2）：解析口径 / 反向语句逆序·转义·排除生成列 /
   DDL 与 DML 真库端到端 / 回滚单走审批 / 幂等消费与 409 面 / block override
M. 审核证据快照（4.3）：字段完整 / 超 200 条截断且保留 hit_total 与结论 /
   单字段截断 500 / ruleset_digest 顺序无关且随规则改动变化 / 建单落库与
   详情返回 / 列表不返回快照 / 老单 NULL 不补造 / 超语句上限 400 不落库

测试数据统一 `__wh_` 前缀，跑完自清理（含 lease 与 attempt；审计日志保留不删）。

运行：
    cd backend && source venv/bin/activate && python tests/workflow_hardening_regression.py
"""
import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.disable(logging.CRITICAL)

import httpx  # noqa: E402
from httpx import ASGITransport  # noqa: E402
from sqlalchemy import delete, func, select, text  # noqa: E402

import main  # noqa: E402
from core.config import settings  # noqa: E402
from db.database import AsyncSessionLocal  # noqa: E402
from models import (  # noqa: E402, F401
    access, ai, alert, audit_log, case as case_model, change, connection,
    instance, knowledge, lease as lease_model, masking_rule, oncall, permission,
    playbook, query_favorite, slow_query, slo, topology, triage, user, verification,
    workflow as workflow_model,
)
from models.access import WorkflowApproval  # noqa: E402
from models.instance import DbInstance  # noqa: E402
from models.lease import SchedulerLease  # noqa: E402
from models.user import User  # noqa: E402
from models.workflow import (  # noqa: E402
    InstanceExecutionLease, SqlWorkflow, WorkflowExecutionAttempt,
    WorkflowRollbackPlan,
)
from services import leader_service as leader  # noqa: E402
from services import workflow_service as wf_svc  # noqa: E402
from services.db_executor import MySQLExecutor  # noqa: E402
from services.remediation_service import RemediationService  # noqa: E402

TAG = "__wh_"
RB_DB = "__wh_rb__"
PASS, FAIL = [], []
ADMIN = None          # type: User
INST_MYSQL = None     # type: DbInstance
INST_PG = None        # type: DbInstance
INST_CH = None        # type: DbInstance
CLIENT = None         # type: httpx.AsyncClient
AUTH = None           # type: dict


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:58s} {str(detail)[:70]}")


def eq(name: str, got, expect) -> None:
    check(name, got == expect, f"got={got} expect={expect}")


class _PatchExecutor:
    """替换 MySQLExecutor.execute_query：记账 / 可注入延迟，退出还原。"""

    def __init__(self, result=None, delay: float = 0.0):
        self.calls = 0
        self.delay = delay
        self.result = result if result is not None else {"affected_rows": 1}
        self._orig = None

    async def __aenter__(self):
        self._orig = MySQLExecutor.execute_query
        outer = self

        async def fake(conn, password, database, sql, limit=1000):
            outer.calls += 1
            if outer.delay:
                await asyncio.sleep(outer.delay)
            return dict(outer.result)

        MySQLExecutor.execute_query = fake
        return self

    async def __aexit__(self, *exc):
        MySQLExecutor.execute_query = self._orig


class _PatchPGExecutor:
    """替换 PostgreSQLExecutor.execute_query：记账 / 可注入异常 / 退出还原。"""

    def __init__(self, result=None, error=None):
        self.calls = 0
        self.databases = []
        self.sqls = []
        self.result = result if result is not None else {"affected_rows": 1}
        self.error = error
        self._orig = None

    async def __aenter__(self):
        from services.db_executor import PostgreSQLExecutor
        self._orig = PostgreSQLExecutor.execute_query
        outer = self

        async def fake(conn, password, database, sql, limit=1000):
            outer.calls += 1
            outer.databases.append(database)
            outer.sqls.append(sql)
            if outer.error:
                raise Exception(outer.error)
            return dict(outer.result)

        PostgreSQLExecutor.execute_query = staticmethod(fake)
        return self

    async def __aexit__(self, *exc):
        from services.db_executor import PostgreSQLExecutor
        PostgreSQLExecutor.execute_query = staticmethod(self._orig)


# ── 数据准备与清理 ────────────────────────────────────────────────────────

async def _cleanup() -> None:
    async with AsyncSessionLocal() as db:
        wf_ids = [r[0] for r in (await db.execute(
            select(SqlWorkflow.id).where(
                SqlWorkflow.title.like(TAG + "%")
                | SqlWorkflow.title.like("回滚工单：" + TAG + "%")))).all()]
        if wf_ids:
            # 回滚单的子单也一并处理（防上次异常退出残留）
            child_ids = [r[0] for r in (await db.execute(
                select(SqlWorkflow.id).where(SqlWorkflow.parent_id.in_(wf_ids)))).all()]
            wf_ids = list(set(wf_ids + child_ids))
        inst_ids = [r[0] for r in (await db.execute(
            select(DbInstance.id).where(DbInstance.name.like(TAG + "%")))).all()]
        if wf_ids:
            await db.execute(delete(WorkflowRollbackPlan).where(
                WorkflowRollbackPlan.workflow_id.in_(wf_ids)))
            await db.execute(delete(WorkflowExecutionAttempt).where(
                WorkflowExecutionAttempt.workflow_id.in_(wf_ids)))
            await db.execute(delete(WorkflowApproval).where(
                WorkflowApproval.workflow_id.in_(wf_ids)))
            await db.execute(delete(InstanceExecutionLease).where(
                InstanceExecutionLease.workflow_id.in_(wf_ids)))
            await db.execute(delete(SqlWorkflow).where(SqlWorkflow.id.in_(wf_ids)))
        if inst_ids:
            await db.execute(delete(InstanceExecutionLease).where(
                InstanceExecutionLease.instance_id.in_(inst_ids)))
            await db.execute(delete(DbInstance).where(DbInstance.id.in_(inst_ids)))
        await db.execute(delete(SchedulerLease).where(
            SchedulerLease.name == leader.LEASE_NAME))
        await db.commit()
    try:
        await _rb_sql(f"DROP DATABASE IF EXISTS {RB_DB}")
    except Exception:  # noqa: BLE001 - 清理失败不阻断
        pass


async def _rb_sql(query: str, args=None):
    """直连本机 MySQL 执行测试辅助语句（建/删临时库与表）。"""
    import aiomysql
    conn = await aiomysql.connect(
        host="127.0.0.1", port=3306, user="root", password="",
        connect_timeout=8, charset="utf8mb4", autocommit=True)
    try:
        async with conn.cursor() as cur:
            await cur.execute(query, args)
            return await cur.fetchall()
    finally:
        conn.close()


async def _mk_inst(db, name: str, db_type: str) -> DbInstance:
    inst = DbInstance(
        name=f"{TAG}{name}", db_type=db_type, host="127.0.0.1",
        port=3306 if db_type == "mysql" else 5432,
        username="root", password_encrypted="", database="dbmanager",
        env="dev", created_by=ADMIN.id, limit=200,
    )
    db.add(inst)
    await db.commit()
    await db.refresh(inst)
    return inst


async def _mk_wf(inst, *, sql: str = "SELECT 1", status: str = "APPROVED",
                 sql_hash="auto", database: str = "dbmanager",
                 title: str = None) -> int:
    if sql_hash == "auto":
        sql_hash = wf_svc.compute_sql_hash(sql, inst.id, database)
    async with AsyncSessionLocal() as db:
        wf = SqlWorkflow(
            title=title or f"{TAG}wf", sql_content=sql, sql_type="SELECT",
            risk_level="LOW", instance_id=inst.id, database_name=database,
            status=status, applicant_id=ADMIN.id, env="dev", sql_hash=sql_hash,
        )
        db.add(wf)
        await db.commit()
        await db.refresh(wf)
        return wf.id


async def _load_wf(wf_id: int) -> SqlWorkflow:
    async with AsyncSessionLocal() as db:
        wf = await db.get(SqlWorkflow, wf_id)
        await db.refresh(wf)
        return wf


async def _attempts(wf_id: int):
    async with AsyncSessionLocal() as db:
        return list((await db.execute(
            select(WorkflowExecutionAttempt)
            .where(WorkflowExecutionAttempt.workflow_id == wf_id)
            .order_by(WorkflowExecutionAttempt.attempt_no)
        )).scalars().all())


async def _leases(instance_id: int):
    async with AsyncSessionLocal() as db:
        return list((await db.execute(
            select(InstanceExecutionLease)
            .where(InstanceExecutionLease.instance_id == instance_id)
        )).scalars().all())


# ── A. 内容指纹 ──────────────────────────────────────────────────────────

def test_hash():
    h1 = wf_svc.compute_sql_hash("SELECT 1", 1, "db1")
    h2 = wf_svc.compute_sql_hash("SELECT 1", 1, "db1")
    eq("指纹确定性", h1, h2)
    check("指纹为 64 位 hex", len(h1) == 64 and all(c in "0123456789abcdef" for c in h1), h1[:12])
    check("SQL 变化指纹变化", h1 != wf_svc.compute_sql_hash("SELECT 2", 1, "db1"))
    check("实例变化指纹变化", h1 != wf_svc.compute_sql_hash("SELECT 1", 2, "db1"))
    check("库名变化指纹变化", h1 != wf_svc.compute_sql_hash("SELECT 1", 1, "db2"))


# ── B. 建单落 hash ───────────────────────────────────────────────────────

async def test_create():
    from schemas.workflow import WorkflowCreate
    async with AsyncSessionLocal() as db:
        body = WorkflowCreate(title=f"{TAG}create", sql_content="SELECT 1",
                              instance_id=INST_MYSQL.id, database_name="dbmanager")
        wf = await wf_svc.WorkflowService.create_workflow(db, body, ADMIN.id)
        await db.commit()
        await db.refresh(wf)
        eq("建单落 sql_hash", wf.sql_hash,
           wf_svc.compute_sql_hash("SELECT 1", INST_MYSQL.id, "dbmanager"))
        eq("建单状态 PENDING", wf.status, "PENDING")


# ── C. 正常执行链路 ──────────────────────────────────────────────────────

async def test_execute_ok():
    wf_id = await _mk_wf(INST_MYSQL, sql="SELECT 1")
    async with _PatchExecutor({"affected_rows": 2}) as ex:
        r = await CLIENT.post(f"/api/v1/workflow/{wf_id}/execute", headers=AUTH)
    eq("执行成功返回 200", r.status_code, 200)
    body = r.json()
    eq("响应状态 SUCCESS", body.get("status"), "SUCCESS")
    eq("执行器只调用一次", ex.calls, 1)
    wf = await _load_wf(wf_id)
    eq("落库状态 SUCCESS", wf.status, "SUCCESS")
    check("结果记录影响行数", "影响行数: 2" in (wf.execution_result or ""), wf.execution_result)
    ats = await _attempts(wf_id)
    eq("只有 1 条 attempt", len(ats), 1)
    if ats:
        eq("attempt outcome=succeeded", ats[0].outcome, "succeeded")
        eq("attempt 记影响行数", ats[0].affected_rows, 2)
        eq("attempt 执行人", ats[0].executor_id, ADMIN.id)
        eq("attempt 带哈希", ats[0].sql_hash, wf.sql_hash)
        check("attempt 有 started/finished", ats[0].started_at is not None and ats[0].finished_at is not None)
    eq("执行结束释放租约", len(await _leases(INST_MYSQL.id)), 0)
    r2 = await CLIENT.get(f"/api/v1/workflow/{wf_id}", headers=AUTH)
    det = r2.json()
    eq("详情返回 sql_hash", det.get("sql_hash"), wf.sql_hash)
    eq("详情返回 attempts", len(det.get("attempts") or []), 1)
    eq("详情 attempts[0] 状态", (det.get("attempts") or [{}])[0].get("outcome"), "succeeded")


# ── D. 状态机与并发 ───────────────────────────────────────────────────────

async def test_state_and_concurrency():
    pending_id = await _mk_wf(INST_MYSQL, status="PENDING")
    async with _PatchExecutor() as ex:
        r = await CLIENT.post(f"/api/v1/workflow/{pending_id}/execute", headers=AUTH)
    eq("PENDING 工单执行返回 400", r.status_code, 400)
    eq("PENDING 工单未调用执行器", ex.calls, 0)

    executing_id = await _mk_wf(INST_MYSQL, status="EXECUTING")
    async with _PatchExecutor() as ex:
        r = await CLIENT.post(f"/api/v1/workflow/{executing_id}/execute", headers=AUTH)
    eq("EXECUTING 工单执行返回 409", r.status_code, 409)
    eq("EXECUTING 工单未调用执行器", ex.calls, 0)

    wf_id = await _mk_wf(INST_MYSQL)
    async with _PatchExecutor(delay=0.4) as ex:
        r1, r2 = await asyncio.gather(
            CLIENT.post(f"/api/v1/workflow/{wf_id}/execute", headers=AUTH),
            CLIENT.post(f"/api/v1/workflow/{wf_id}/execute", headers=AUTH),
        )
    codes = sorted([r1.status_code, r2.status_code])
    eq("并发两请求：一个 200 一个 409", codes, [200, 409])
    eq("并发下执行器只跑一次", ex.calls, 1)
    eq("并发下只有 1 条 attempt", len(await _attempts(wf_id)), 1)
    eq("并发后终态 SUCCESS", (await _load_wf(wf_id)).status, "SUCCESS")


# ── E. 哈希不一致 ─────────────────────────────────────────────────────────

async def test_hash_mismatch():
    wf_id = await _mk_wf(INST_MYSQL, sql="SELECT 1")
    async with AsyncSessionLocal() as db:
        await db.execute(text("UPDATE sql_workflows SET sql_content='SELECT 2' WHERE id=:i"),
                         {"i": wf_id})
        await db.commit()
    async with _PatchExecutor() as ex:
        r = await CLIENT.post(f"/api/v1/workflow/{wf_id}/execute", headers=AUTH)
    eq("哈希不一致返回 409", r.status_code, 409)
    check("错误文案说明不一致", "不一致" in str(r.json().get("detail")), str(r.json())[:60])
    eq("哈希不一致不执行 SQL", ex.calls, 0)
    wf = await _load_wf(wf_id)
    eq("哈希不一致工单作废 FAILED", wf.status, "FAILED")
    ats = await _attempts(wf_id)
    check("哈希不一致留 failed attempt", len(ats) == 1 and ats[0].outcome == "failed",
          [(a.attempt_no, a.outcome) for a in ats])
    eq("哈希不一致不留租约", len(await _leases(INST_MYSQL.id)), 0)


# ── F. 实例租约 ──────────────────────────────────────────────────────────

async def test_instance_lease():
    # 1) 被占 → 409 + 状态回退 APPROVED
    holder_wf = await _mk_wf(INST_MYSQL, status="SUCCESS")
    wf_id = await _mk_wf(INST_MYSQL)
    async with AsyncSessionLocal() as db:
        db.add(InstanceExecutionLease(
            instance_id=INST_MYSQL.id, lease_token="other-token", workflow_id=holder_wf,
            owner_user_id=ADMIN.id, acquired_at=datetime.now(),
            expires_at=datetime.now() + timedelta(minutes=10),
        ))
        await db.commit()
    async with _PatchExecutor() as ex:
        r = await CLIENT.post(f"/api/v1/workflow/{wf_id}/execute", headers=AUTH)
    eq("租约被占返回 409", r.status_code, 409)
    check("409 文案带占用工单号", f"#{holder_wf}" in str(r.json().get("detail")),
          str(r.json().get("detail"))[:70])
    eq("租约被占不执行 SQL", ex.calls, 0)
    eq("租约被占状态回退 APPROVED", (await _load_wf(wf_id)).status, "APPROVED")
    eq("租约被占不产生 attempt", len(await _attempts(wf_id)), 0)

    # 2) 租约过期 → 可抢占并完成
    async with AsyncSessionLocal() as db:
        await db.execute(text(
            "UPDATE instance_execution_leases SET expires_at=:t WHERE instance_id=:i"),
            {"t": datetime.now() - timedelta(seconds=5), "i": INST_MYSQL.id})
        await db.commit()
    async with _PatchExecutor() as ex:
        r = await CLIENT.post(f"/api/v1/workflow/{wf_id}/execute", headers=AUTH)
    eq("过期租约可被抢占执行", r.status_code, 200)
    eq("抢占后执行器被调用", ex.calls, 1)
    eq("执行完释放占用者的旧租约", len(await _leases(INST_MYSQL.id)), 0)

    # 3) 租约原语：只能续/释放自己的 token
    async with AsyncSessionLocal() as db:
        ok, holder = await wf_svc.acquire_instance_lease(
            db, INST_MYSQL.id, 9001, ADMIN.id, "tok-a", datetime.now(), 300)
        await db.commit()
        eq("空租约首次获取成功", ok, True)
        check("首次获取无 holder", holder is None)
        ok2, h2 = await wf_svc.acquire_instance_lease(
            db, INST_MYSQL.id, 9002, ADMIN.id, "tok-b", datetime.now(), 300)
        await db.commit()
        eq("被占后获取失败", ok2, False)
        eq("返回占用工单号", (h2 or {}).get("workflow_id"), 9001)
        eq("错误 token 不能续租",
           await wf_svc.renew_instance_lease(db, INST_MYSQL.id, "tok-b", 300), False)
        eq("正确 token 可续租",
           await wf_svc.renew_instance_lease(db, INST_MYSQL.id, "tok-a", 300), True)
        eq("错误 token 不能释放",
           await wf_svc.release_instance_lease(db, INST_MYSQL.id, token="tok-b"), 0)
        eq("正确 token 可释放",
           await wf_svc.release_instance_lease(db, INST_MYSQL.id, token="tok-a"), 1)
        await db.commit()
        eq("释放后租约为空", len(await _leases(INST_MYSQL.id)), 0)

        # 4) 并发抢同一实例：只有一个拿得到
        async def _grab(owner: str, wid: int):
            async with AsyncSessionLocal() as s:
                ok, _ = await wf_svc.acquire_instance_lease(
                    s, INST_MYSQL.id, wid, ADMIN.id, owner, datetime.now(), 300)
                await s.commit()
                return ok
        # 不同工单并发抢同一实例：只能有一个成功（同工单允许重入是设计内）
        res = await asyncio.gather(_grab("tok-c1", 9100), _grab("tok-c2", 9101))
        eq("并发抢租约只有一个成功", sum(1 for x in res if x), 1)
        await db.execute(delete(InstanceExecutionLease).where(
            InstanceExecutionLease.workflow_id.in_([9100, 9101])))
        await db.commit()


# ── G. 未支持的库类型明确拒绝（MySQL 系与 PG 系之外）────────────────────

async def test_unsupported_type_rejected():
    wf_id = await _mk_wf(INST_CH, sql="SELECT 1")
    async with _PatchExecutor() as ex, _PatchPGExecutor() as pex:
        r = await CLIENT.post(f"/api/v1/workflow/{wf_id}/execute", headers=AUTH)
    eq("不支持的库类型执行返回 400", r.status_code, 400)
    check("文案明确未开放自动执行", "暂未开放工单自动执行" in str(r.json().get("detail")),
          str(r.json().get("detail"))[:70])
    eq("不支持类型不调 MySQL 执行器", ex.calls, 0)
    eq("不支持类型不调 PG 执行器", pex.calls, 0)
    wf = await _load_wf(wf_id)
    eq("不支持类型工单 FAILED", wf.status, "FAILED")
    ats = await _attempts(wf_id)
    check("不支持类型留 failed attempt", len(ats) == 1 and ats[0].outcome == "failed",
          [(a.attempt_no, a.outcome) for a in ats])
    eq("不支持类型失败后释放租约", len(await _leases(INST_CH.id)), 0)


# ── H. 超时扫描 + 人工对账 ────────────────────────────────────────────────

async def test_stale_and_reconcile():
    wf_id = await _mk_wf(INST_MYSQL, status="EXECUTING")
    old = datetime.now() - timedelta(seconds=settings.EXECUTION_STALE_SECONDS + 120)
    async with AsyncSessionLocal() as db:
        db.add(WorkflowExecutionAttempt(
            workflow_id=wf_id, attempt_no=1, executor_id=ADMIN.id,
            sql_hash=wf_svc.compute_sql_hash("SELECT 1", INST_MYSQL.id, "dbmanager"),
            started_at=old, outcome="running",
        ))
        db.add(InstanceExecutionLease(
            instance_id=INST_MYSQL.id, lease_token="crashed-token", workflow_id=wf_id,
            owner_user_id=ADMIN.id, acquired_at=old, expires_at=old + timedelta(hours=1),
        ))
        await db.commit()

    stats = await wf_svc.WorkflowService.scan_stale_executions(AsyncSessionLocal)
    check("扫描器发现超时 attempt", stats.get("scanned", 0) >= 1, stats)
    check("扫描器标记 RESULT_UNKNOWN", stats.get("marked", 0) >= 1, stats)
    wf = await _load_wf(wf_id)
    eq("超时工单变 RESULT_UNKNOWN", wf.status, "RESULT_UNKNOWN")
    ats = await _attempts(wf_id)
    eq("超时 attempt 变 result_unknown", ats[0].outcome if ats else None, "result_unknown")
    eq("未知态保留租约", len(await _leases(INST_MYSQL.id)), 1)

    # 未超时的 running attempt 不该被扫
    fresh_id = await _mk_wf(INST_MYSQL, status="EXECUTING")
    async with AsyncSessionLocal() as db:
        db.add(WorkflowExecutionAttempt(
            workflow_id=fresh_id, attempt_no=1, executor_id=ADMIN.id,
            sql_hash=wf_svc.compute_sql_hash("SELECT 1", INST_MYSQL.id, "dbmanager"),
            started_at=datetime.now(), outcome="running",
        ))
        await db.commit()
    await wf_svc.WorkflowService.scan_stale_executions(AsyncSessionLocal)
    eq("未超时 attempt 不被误转", (await _load_wf(fresh_id)).status, "EXECUTING")
    # 清理 fresh 的 running 状态避免影响后续
    async with AsyncSessionLocal() as db:
        await db.execute(update_status(stmt_wf(fresh_id), "FAILED"))
        await db.execute(delete(WorkflowExecutionAttempt).where(
            WorkflowExecutionAttempt.workflow_id == fresh_id))
        await db.commit()

    # 对账：非执行人且非管理员 → 403
    async with AsyncSessionLocal() as db:
        other = SimpleNamespace(id=99999999, role="user", username="other")
        try:
            await wf_svc.WorkflowService.reconcile_workflow(db, wf_id, other, "succeeded", "x")
            check("非执行人非管理员对账被拒", False, "未抛异常")
        except wf_svc.WorkflowError as e:
            eq("非执行人非管理员对账 403", e.status_code, 403)

    # 空说明 → 400
    async with AsyncSessionLocal() as db:
        try:
            await wf_svc.WorkflowService.reconcile_workflow(db, wf_id, ADMIN, "succeeded", "   ")
            check("对账空说明被拒", False, "未抛异常")
        except wf_svc.WorkflowError as e:
            eq("对账空说明 400", e.status_code, 400)

    # 非法 outcome → 400
    async with AsyncSessionLocal() as db:
        try:
            await wf_svc.WorkflowService.reconcile_workflow(db, wf_id, ADMIN, "ok", "x")
            check("对账非法 outcome 被拒", False, "未抛异常")
        except wf_svc.WorkflowError as e:
            eq("对账非法 outcome 400", e.status_code, 400)

    # 正常对账成功
    r = await CLIENT.post(f"/api/v1/workflow/{wf_id}/reconcile", headers=AUTH,
                          json={"outcome": "succeeded", "note": "已查 binlog 确认执行成功"})
    eq("对账接口返回 200", r.status_code, 200)
    wf = await _load_wf(wf_id)
    eq("对账后状态 SUCCESS", wf.status, "SUCCESS")
    check("对账结果带人工核对标记", "人工核对：" in (wf.execution_result or ""), wf.execution_result)
    ats = await _attempts(wf_id)
    eq("对账后 attempt=succeeded", ats[0].outcome, "succeeded")
    eq("对账后释放租约", len(await _leases(INST_MYSQL.id)), 0)

    # 幂等：同结论再调一次仍 200
    r2 = await CLIENT.post(f"/api/v1/workflow/{wf_id}/reconcile", headers=AUTH,
                           json={"outcome": "succeeded", "note": "重复核对"})
    eq("同结论重复对账幂等 200", r2.status_code, 200)
    # 不同结论再调 → 409
    r3 = await CLIENT.post(f"/api/v1/workflow/{wf_id}/reconcile", headers=AUTH,
                           json={"outcome": "failed", "note": "改判"})
    eq("不同结论重复对账 409", r3.status_code, 409)
    # 非未知态工单对账 → 409
    r4 = await CLIENT.post(f"/api/v1/workflow/{fresh_id}/reconcile", headers=AUTH,
                           json={"outcome": "succeeded", "note": "x"})
    check("非 RESULT_UNKNOWN 工单对账被拒", r4.status_code in (400, 409), r4.status_code)


def update_status(stmt, status):
    """构造 UPDATE status 的简易包装（避免在测试里重复 import update）。"""
    from sqlalchemy import update
    return stmt.values(status=status)


def stmt_wf(wf_id: int):
    from sqlalchemy import update
    return update(SqlWorkflow).where(SqlWorkflow.id == wf_id).execution_options(
        synchronize_session=False)


# ── I. 老工单兼容 ─────────────────────────────────────────────────────────

async def test_legacy_null_hash():
    wf_id = await _mk_wf(INST_MYSQL, sql="SELECT 1", sql_hash=None)
    async with _PatchExecutor({"affected_rows": 0}) as ex:
        r = await CLIENT.post(f"/api/v1/workflow/{wf_id}/execute", headers=AUTH)
    eq("老工单 sql_hash=NULL 仍可执行", r.status_code, 200)
    eq("老工单执行器被调用", ex.calls, 1)
    wf = await _load_wf(wf_id)
    eq("老工单执行成功", wf.status, "SUCCESS")
    eq("老工单 hash 不被补造", wf.sql_hash, None)


# ── J. 处置动作 SQL_ACTIONS 收口 ──────────────────────────────────────────

async def test_remediation_routes_through_workflow():
    ddl = "ANALYZE TABLE `db_instances`"
    wf_id = await _mk_wf(INST_MYSQL, sql=ddl)
    action = SimpleNamespace(
        action_type="custom_sql", command=ddl, workflow_id=wf_id,
        approved_by=ADMIN.id, created_by=ADMIN.id, title=f"{TAG}act",
        instance_id=INST_MYSQL.id,
    )
    orig_exec = RemediationService._exec_sql
    async def _boom(*a, **k):
        raise AssertionError("SQL_ACTIONS 不应再直接调 _exec_sql")
    RemediationService._exec_sql = staticmethod(_boom)
    try:
        async with AsyncSessionLocal() as db:
            async with _PatchExecutor({"affected_rows": 1}) as ex:
                res = await RemediationService._run(
                    action, INST_MYSQL, None, {}, db, ADMIN)
        eq("处置动作走统一执行入口", ex.calls, 1)
        eq("处置结果带 workflow_id", res.get("workflow_id"), wf_id)
        eq("工单状态回写 SUCCESS", (await _load_wf(wf_id)).status, "SUCCESS")
        eq("处置动作也留 attempt", len(await _attempts(wf_id)), 1)
    except AssertionError as e:
        check("处置动作收口到统一执行入口", False, str(e))
    finally:
        RemediationService._exec_sql = orig_exec


# ── K. 多 worker 选主 ────────────────────────────────────────────────────

async def test_leader_election():
    # 用独立租约名：运行中的后端进程同样持有 background_jobs 租约，共用一行时
    # follower 接管的 2s 窗口内可能被后端下一次续租抢先拿走，用例变成看运气。
    orig_name = leader.LEASE_NAME
    test_name = "__wh_test_lease"
    leader.LEASE_NAME = test_name
    try:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(SchedulerLease).where(SchedulerLease.name == test_name))
            await db.commit()
        await _leader_election_body()
    finally:
        leader.LEASE_NAME = orig_name
        try:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(SchedulerLease).where(SchedulerLease.name == test_name))
                await db.commit()
        except Exception:  # noqa: BLE001
            pass


async def _leader_election_body():
    await leader.release(AsyncSessionLocal, "wh-owner-a")
    eq("抢到空租约", await leader.try_acquire(AsyncSessionLocal, "wh-owner-a"), True)
    eq("他人不能抢", await leader.try_acquire(AsyncSessionLocal, "wh-owner-b"), False)
    eq("持有者续租成功", await leader.try_acquire(AsyncSessionLocal, "wh-owner-a"), True)
    await leader.release(AsyncSessionLocal, "wh-owner-b")
    eq("非持有者释放无效", await leader.try_acquire(AsyncSessionLocal, "wh-owner-b"), False)
    await leader.release(AsyncSessionLocal, "wh-owner-a")
    eq("释放后他人可抢", await leader.try_acquire(AsyncSessionLocal, "wh-owner-b"), True)
    await leader.release(AsyncSessionLocal, "wh-owner-b")

    # 过期租约可被接管
    t0 = datetime.now()
    eq("先租给 A", await leader.try_acquire(AsyncSessionLocal, "wh-owner-a", t0, 10), True)
    eq("未过期 B 抢不到", await leader.try_acquire(AsyncSessionLocal, "wh-owner-b", t0, 10), False)
    eq("过期后 B 可接管",
       await leader.try_acquire(AsyncSessionLocal, "wh-owner-b", t0 + timedelta(seconds=11), 10), True)
    eq("被接管后 A 不再是持有者",
       await leader.try_acquire(AsyncSessionLocal, "wh-owner-a", t0 + timedelta(seconds=12), 10), False)
    await leader.release(AsyncSessionLocal, "wh-owner-b")

    # 并发抢：只有一个成功
    res = await asyncio.gather(
        leader.try_acquire(AsyncSessionLocal, "wh-owner-c"),
        leader.try_acquire(AsyncSessionLocal, "wh-owner-d"),
    )
    eq("并发抢主只有一个成功", sum(1 for x in res if x), 1)
    await leader.release(AsyncSessionLocal, "wh-owner-c")
    await leader.release(AsyncSessionLocal, "wh-owner-d")

    # 两个 LeaderGuard：只有 leader 启动任务；leader 退出后 follower 接管
    called = {"a": 0, "b": 0}

    async def cb_a():
        called["a"] += 1

    async def cb_b():
        called["b"] += 1

    old_renew = settings.LEADER_RENEW_SECONDS
    settings.LEADER_RENEW_SECONDS = 2
    ga = leader.LeaderGuard(AsyncSessionLocal, cb_a, owner="wh-guard-a")
    gb = leader.LeaderGuard(AsyncSessionLocal, cb_b, owner="wh-guard-b")
    try:
        await ga.start()
        await gb.start()
        check("先启动者成为 leader", ga.is_leader and not gb.is_leader,
              f"a={ga.is_leader} b={gb.is_leader}")
        eq("leader 启动任务一次", called["a"], 1)
        eq("follower 不启动任务", called["b"], 0)
        await ga.stop()
        eq("leader 停止后释放租约", await leader.try_acquire(AsyncSessionLocal, "wh-probe"),
           True)
        await leader.release(AsyncSessionLocal, "wh-probe")
        # 等 follower 下一轮续租周期（2s）抢到
        for _ in range(12):
            await asyncio.sleep(0.5)
            if gb.is_leader and called["b"] >= 1:
                break
        check("leader 退出后 follower 接管", gb.is_leader and called["b"] == 1,
              f"leader={gb.is_leader} called={called['b']}")
    finally:
        settings.LEADER_RENEW_SECONDS = old_renew
        await ga.stop()
        await gb.stop()


# ── L. 回滚预案与回滚单（4.2）─────────────────────────────────────────────

def test_rollback_parse():
    from services import rollback_service as rb

    def mode(sql, db="d"):
        return rb.parse_plan(sql, db)

    p = mode("UPDATE t SET a = 1 WHERE id = 2")
    eq("单表 UPDATE 识别为 dml", (p["mode"], p["tables"]), ("dml", ["t"]))
    p = mode("DELETE FROM `t` WHERE id=1 AND note='a;b'")
    eq("带分号字面量的 DELETE 仍为单表 dml", (p["mode"], p["tables"]), ("dml", ["t"]))
    p = mode("INSERT INTO db.t (id) VALUES (1)", db="db")
    eq("同库限定名可识别", (p["mode"], p["tables"]), ("dml", ["t"]))
    p = mode("UPDATE other.t SET a=1", db="db")
    eq("跨库引用拒绝", p["mode"], "unsupported")
    check("跨库拒绝带原因", "跨库" in (p["reason"] or ""), p["reason"])
    p = mode("UPDATE a JOIN b ON a.id=b.id SET a.x=1")
    eq("多表 UPDATE 拒绝", p["mode"], "unsupported")
    p = mode("UPDATE a SET x=1; ALTER TABLE a ADD c INT")
    eq("DDL+DML 混合拒绝", p["mode"], "unsupported")
    p = mode("ALTER TABLE t ADD COLUMN x INT")
    eq("ALTER 识别为 ddl", (p["mode"], p["tables"]), ("ddl", ["t"]))
    p = mode("CREATE UNIQUE INDEX ix ON t (x)")
    eq("CREATE INDEX 识别为 ddl", (p["mode"], p["tables"]), ("ddl", ["t"]))
    p = mode("DROP INDEX ix ON t")
    eq("DROP INDEX 识别为 ddl", (p["mode"], p["tables"]), ("ddl", ["t"]))
    p = mode("CREATE TABLE t2 (id INT PRIMARY KEY)")
    check("CREATE TABLE 可回滚但带警示", p["mode"] == "ddl" and bool(p["warnings"]), p)
    for sql, kw in [
        ("DROP TABLE t", "无法通过回滚"),
        ("TRUNCATE TABLE t", "无法通过回滚"),
        ("RENAME TABLE a TO b", "不做自动回滚"),
        ("ALTER TABLE a RENAME TO b", "不做自动回滚"),
        ("CREATE VIEW v AS SELECT 1", "不支持的 DDL"),
        ("SELECT 1", "仅包含查询"),
    ]:
        p = mode(sql)
        check(f"拒绝/不可用：{sql[:24]}", p["mode"] == "unsupported" and kw in (p["reason"] or ""),
              p.get("reason"))
    p = mode("-- 注释\nDELETE FROM t WHERE id=1")
    eq("注释不影响识别", (p["mode"], p["tables"]), ("dml", ["t"]))

    # 反向语句生成：逆序、生成列排除、NULL/引号转义
    cols = [{"name": "id", "generated": False},
            {"name": "name", "generated": False},
            {"name": "g", "generated": True}]
    pks = {"t": ["id"]}
    events = [
        {"action": "insert", "table": "t", "values": {"id": 1, "name": "a'b", "g": 2}},
        {"action": "update", "table": "t",
         "before": {"id": 1, "name": "a'b", "g": 2},
         "after": {"id": 1, "name": None, "g": 2}},
        {"action": "delete", "table": "t", "values": {"id": 1, "name": None, "g": 2}},
    ]
    sql, err = rb._reverse_statements(events, {"t": cols}, pks)
    eq("反向语句生成无错误", err, None)
    lines = (sql or "").splitlines()
    eq("生成 3 条反向语句", len(lines), 3)
    check("逆序：先恢复被删行（INSERT）", lines and lines[0].startswith("INSERT INTO `t`"),
          lines[0] if lines else None)
    check("UPDATE 排除生成列", lines and "`g`" not in lines[1] and "'a''b'" in lines[1],
          lines[1] if len(lines) > 1 else None)
    check("最后撤销插入（DELETE）", len(lines) > 2 and lines[2].startswith("DELETE FROM `t`"),
          lines[2] if len(lines) > 2 else None)

    sql2, err2 = rb._reverse_statements(
        [{"action": "insert", "table": "t", "values": {"id": 1, "name": "x"}}],
        {"t": [{"name": "id", "generated": False}, {"name": "name", "generated": False}]},
        {"t": []})
    check("无主键不生成反向语句", sql2 is None and "主键" in (err2 or ""), err2)


async def _plan_of(wf_id: int):
    r = await CLIENT.get(f"/api/v1/workflow/{wf_id}", headers=AUTH)
    return (r.json() or {}).get("rollback_plan")


async def _force_status(wf_id: int, status: str):
    async with AsyncSessionLocal() as db:
        await db.execute(text("UPDATE sql_workflows SET status=:s WHERE id=:i"),
                         {"s": status, "i": wf_id})
        await db.commit()


async def test_rollback_e2e():
    await _rb_sql(f"DROP DATABASE IF EXISTS {RB_DB}")
    await _rb_sql(f"CREATE DATABASE {RB_DB}")
    await _rb_sql(f"CREATE TABLE {RB_DB}.t_ddl (id INT PRIMARY KEY, name VARCHAR(20))")
    await _rb_sql(
        f"CREATE TABLE {RB_DB}.t_dml (id INT PRIMARY KEY, name VARCHAR(20), "
        "g INT GENERATED ALWAYS AS (id * 2) STORED)")
    await _rb_sql(f"INSERT INTO {RB_DB}.t_dml (id, name) VALUES (1, 'before')")

    async def _cols(table):
        rows = await _rb_sql(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (RB_DB, table))
        return [r[0] for r in rows]

    # ── DDL：执行后生成反向 DROP COLUMN ──
    wf_ddl = await _mk_wf(
        INST_MYSQL, sql="ALTER TABLE t_ddl ADD COLUMN note VARCHAR(20) NULL",
        database=RB_DB, title=f"{TAG}ddl")
    r = await CLIENT.post(f"/api/v1/workflow/{wf_ddl}/execute", headers=AUTH)
    eq("DDL 工单真实执行成功", r.status_code, 200)
    plan = await _plan_of(wf_ddl)
    check("DDL 预案 available", bool(plan) and plan.get("state") == "available", plan)
    check("DDL 反向语句为 DROP COLUMN",
          "DROP COLUMN `note`" in ((plan or {}).get("sql_content") or ""),
          (plan or {}).get("sql_content"))
    eq("DDL 证据 mode=ddl", ((plan or {}).get("evidence") or {}).get("mode"), "ddl")
    check("DDL 已生效", "note" in await _cols("t_ddl"), await _cols("t_ddl"))

    pending_id = await _mk_wf(INST_MYSQL, status="PENDING", database=RB_DB,
                              title=f"{TAG}pending")
    rp = await CLIENT.post(f"/api/v1/workflow/{pending_id}/rollback", headers=AUTH)
    eq("非 SUCCESS 工单申请回滚 409", rp.status_code, 409)

    rp = await CLIENT.post(f"/api/v1/workflow/{wf_ddl}/rollback", headers=AUTH)
    eq("DDL 工单申请回滚 201", rp.status_code, 201)
    rb_wf = rp.json() if rp.status_code == 201 else {}
    eq("回滚单 kind=rollback", rb_wf.get("kind"), "rollback")
    eq("回滚单 parent_id 指向原单", rb_wf.get("parent_id"), wf_ddl)
    eq("回滚单 SQL 即预案 SQL", rb_wf.get("sql_content"), (plan or {}).get("sql_content"))
    eq("回滚单状态 PENDING", rb_wf.get("status"), "PENDING")
    eq("回滚单 sql_hash", rb_wf.get("sql_hash"),
       wf_svc.compute_sql_hash((plan or {}).get("sql_content") or "", INST_MYSQL.id, RB_DB))
    eq("回滚单不自建预案", rb_wf.get("rollback_plan"), None)
    eq("回滚单响应带 review_snapshot", (rb_wf.get("review_snapshot") or {}).get("version"), 1)

    rp2 = await CLIENT.post(f"/api/v1/workflow/{wf_ddl}/rollback", headers=AUTH)
    eq("已有在途回滚单时再申请 409", rp2.status_code, 409)
    rp_bad = await CLIENT.post(f"/api/v1/workflow/{rb_wf.get('id', 0)}/rollback", headers=AUTH)
    check("回滚单不能再申请回滚", rp_bad.status_code in (400, 409), rp_bad.status_code)

    if rb_wf.get("id"):
        await _force_status(rb_wf["id"], "APPROVED")
        rr = await CLIENT.post(f"/api/v1/workflow/{rb_wf['id']}/execute", headers=AUTH)
        eq("回滚单执行成功", rr.status_code, 200)
        check("回滚后新增列已删除", "note" not in await _cols("t_ddl"), await _cols("t_ddl"))
        orig = await _load_wf(wf_ddl)
        eq("原单变 ROLLED_BACK", orig.status, "ROLLED_BACK")
        eq("原单记录回滚单号", orig.rollback_workflow_id, rb_wf["id"])
        plan_after = await _plan_of(wf_ddl)
        eq("预案置 consumed", (plan_after or {}).get("state"), "consumed")
        eq("预案记录消费方", (plan_after or {}).get("consumed_by_workflow_id"), rb_wf["id"])
        eq("回滚单自身不生成预案", await _plan_of(rb_wf["id"]), None)
    rp3 = await CLIENT.post(f"/api/v1/workflow/{wf_ddl}/rollback", headers=AUTH)
    eq("已回滚工单再申请 409", rp3.status_code, 409)

    # ── DML：binlog 反向恢复旧值 ──
    wf_dml = await _mk_wf(
        INST_MYSQL, sql="UPDATE t_dml SET name = 'after' WHERE id = 1",
        database=RB_DB, title=f"{TAG}dml")
    r = await CLIENT.post(f"/api/v1/workflow/{wf_dml}/execute", headers=AUTH)
    eq("DML 工单真实执行成功", r.status_code, 200)
    plan = await _plan_of(wf_dml)
    check("DML 预案 available", bool(plan) and plan.get("state") == "available", plan)
    sqlc = (plan or {}).get("sql_content") or ""
    check("DML 反向语句恢复旧值", "'before'" in sqlc and "`name`" in sqlc, sqlc)
    check("生成列不出现在反向语句", "`g`" not in sqlc, sqlc)
    eq("DML 证据 mode=dml", ((plan or {}).get("evidence") or {}).get("mode"), "dml")
    eq("DML 证据 event_count=1", ((plan or {}).get("evidence") or {}).get("event_count"), 1)
    eq("DML 证据 affected_rows=1",
       ((plan or {}).get("evidence") or {}).get("affected_rows"), 1)
    rows = await _rb_sql(f"SELECT name FROM {RB_DB}.t_dml WHERE id=1")
    eq("DML 已生效", rows[0][0], "after")

    rp = await CLIENT.post(f"/api/v1/workflow/{wf_dml}/rollback", headers=AUTH)
    eq("DML 工单申请回滚 201", rp.status_code, 201)
    rb2 = rp.json() if rp.status_code == 201 else {}
    if rb2.get("id"):
        await _force_status(rb2["id"], "APPROVED")
        rr = await CLIENT.post(f"/api/v1/workflow/{rb2['id']}/execute", headers=AUTH)
        eq("DML 回滚单执行成功", rr.status_code, 200)
        rows = await _rb_sql(f"SELECT name FROM {RB_DB}.t_dml WHERE id=1")
        eq("回滚后数据恢复 before", rows[0][0], "before")
        eq("DML 原单变 ROLLED_BACK", (await _load_wf(wf_dml)).status, "ROLLED_BACK")

    # ── 查询工单：预案不可用且带原因 ──
    wf_sel = await _mk_wf(INST_MYSQL, sql="SELECT 1", database=RB_DB, title=f"{TAG}sel")
    async with _PatchExecutor({"affected_rows": 0}):
        r = await CLIENT.post(f"/api/v1/workflow/{wf_sel}/execute", headers=AUTH)
    eq("查询工单执行成功", r.status_code, 200)
    plan = await _plan_of(wf_sel)
    check("查询工单预案 unavailable", bool(plan) and plan.get("state") == "unavailable", plan)
    check("不可用预案带原因", bool((plan or {}).get("reason")), (plan or {}).get("reason"))
    rp = await CLIENT.post(f"/api/v1/workflow/{wf_sel}/rollback", headers=AUTH)
    eq("无可用预案申请回滚 409", rp.status_code, 409)

    # ── 回滚单执行前原单被翻转 → 409（防止回滚两次）──
    await _rb_sql(f"UPDATE {RB_DB}.t_dml SET name='x2' WHERE id=1")
    wf_x = await _mk_wf(INST_MYSQL, sql="UPDATE t_dml SET name = 'x3' WHERE id = 1",
                        database=RB_DB, title=f"{TAG}x")
    r = await CLIENT.post(f"/api/v1/workflow/{wf_x}/execute", headers=AUTH)
    eq("x 工单执行成功", r.status_code, 200)
    rp = await CLIENT.post(f"/api/v1/workflow/{wf_x}/rollback", headers=AUTH)
    eq("x 工单申请回滚 201", rp.status_code, 201)
    rb_x = rp.json() if rp.status_code == 201 else {}
    if rb_x.get("id"):
        await _force_status(rb_x["id"], "APPROVED")
        await _force_status(wf_x, "ROLLED_BACK")
        async with _PatchExecutor() as ex:
            rr = await CLIENT.post(f"/api/v1/workflow/{rb_x['id']}/execute", headers=AUTH)
        eq("原单非 SUCCESS 时执行回滚单 409", rr.status_code, 409)
        eq("回滚单被拒未执行 SQL", ex.calls, 0)
        eq("回滚单被拒后仍 APPROVED", (await _load_wf(rb_x["id"])).status, "APPROVED")

    # ── 规则 block：可提交但标 override 且风险至少 HIGH ──
    import schemas.workflow as wf_schema
    async with AsyncSessionLocal() as db:
        body = wf_schema.WorkflowCreate(
            title=f"{TAG}ovr", sql_content="UPDATE t_dml SET name='ovr' WHERE id=1",
            instance_id=INST_MYSQL.id, database_name=RB_DB)
        wf_o = await wf_svc.WorkflowService.create_workflow(db, body, ADMIN.id)
        await db.commit()
        await db.refresh(wf_o)
    oid = wf_o.id
    await _force_status(oid, "APPROVED")
    r = await CLIENT.post(f"/api/v1/workflow/{oid}/execute", headers=AUTH)
    eq("override 用例原单执行成功", r.status_code, 200)

    orig_eval = wf_svc.evaluate_rules

    async def _fake_block(db, sql, db_type=None, instance_id=None):
        return {"sql_type": "UPDATE", "risk_level": "LOW", "action": "block",
                "needs_approval": True, "blocked": True, "hits": [], "fallback_used": False}

    wf_svc.evaluate_rules = _fake_block
    try:
        async with AsyncSessionLocal() as db:
            rb_div = await wf_svc.WorkflowService.create_rollback_workflow(db, oid, ADMIN.id)
            await db.commit()
            await db.refresh(rb_div)
            eq("规则 block 时仍可提交回滚单", rb_div.kind, "rollback")
            eq("规则 block 标 rollback_override", bool(rb_div.rollback_override), True)
            eq("规则 block 时风险至少 HIGH", rb_div.risk_level, "HIGH")
    finally:
        wf_svc.evaluate_rules = orig_eval


# ── M. 审核证据快照（4.3）─────────────────────────────────────────────────

def _fake_rule(code: str, action: str, severity: str, pattern: str = "x"):
    import re
    from services.sql_rule_service import CompiledRule
    return CompiledRule(
        id=1, code=code, name=code, match_type="regex", action=action,
        severity=severity, statement_type="UPDATE", scope_type="global",
        scope_value="", priority=100, description="d", suggestion="s",
        applies_to_type="", regex=re.compile(pattern), is_builtin=False)


def test_review_snapshot_pure():
    from services import review_snapshot as rs
    from services import sql_rule_service as rules

    analysis = rules.evaluate_sync("UPDATE orders SET status='x' WHERE id=1")
    snap = rs.build_review_snapshot(analysis, db_type="mysql", instance_id=7)
    eq("快照 version=1", snap.get("version"), 1)
    eq("快照 action 与评估一致", snap.get("action"), analysis.get("action"))
    eq("快照 risk_level 与评估一致", snap.get("risk_level"), analysis.get("risk_level"))
    eq("快照 statement_count", snap.get("statement_count"), analysis.get("statement_count"))
    eq("快照 hit_total=命中数", snap.get("hit_total"), len(analysis.get("hits") or []))
    check("快照带 ruleset_digest",
          str(snap.get("ruleset_digest") or "").startswith("sha256:"),
          snap.get("ruleset_digest"))
    check("快照不存 SQL 原文",
          "UPDATE orders" not in json.dumps(snap, ensure_ascii=False))
    eq("未截断 hits_truncated=false", snap.get("hits_truncated"), False)
    eq("快照带 db_type/instance_id", (snap.get("db_type"), snap.get("instance_id")), ("mysql", 7))
    check("快照带判定时间", bool(snap.get("evaluated_at")))
    if snap.get("hits"):
        h = snap["hits"][0]
        for k in ("rule_id", "code", "name", "action", "severity",
                  "statement_index", "matched_type", "scope_type",
                  "description", "suggestion"):
            check(f"命中字段含 {k}", k in h)

    # 截断：hits 只留前 N 条，hit_total 保留原值，risk/action 不被改变
    many = {
        "action": "block", "risk_level": "CRITICAL", "statement_count": 3,
        "fallback_used": False, "ruleset_digest": "sha256:abc", "rules_count": 9,
        "hits": [{
            "rule_id": i, "code": f"R{i}", "name": "n" * 600,
            "action": "block", "severity": "HIGH", "statement_index": i,
            "matched_type": "UPDATE", "scope_type": "global",
            "description": "d" * 600, "suggestion": "s" * 600,
        } for i in range(5)],
    }
    s2 = rs.build_review_snapshot(many, max_hits=2)
    eq("截断后 hits 只留 2 条", len(s2.get("hits") or []), 2)
    eq("截断后 hit_total 保留 5", s2.get("hit_total"), 5)
    eq("截断标记 true", s2.get("hits_truncated"), True)
    eq("截断不改 action", s2.get("action"), "block")
    eq("截断不改 risk_level", s2.get("risk_level"), "CRITICAL")
    eq("name 截断到 500", len(s2["hits"][0]["name"]), 500)
    eq("description 截断到 500", len(s2["hits"][0]["description"]), 500)
    eq("suggestion 截断到 500", len(s2["hits"][0]["suggestion"]), 500)

    # digest：顺序无关；规则动作/等级/模式改动都会变
    r1 = _fake_rule("A", "block", "HIGH")
    r2 = _fake_rule("B", "warn", "MEDIUM")
    d1 = rs.build_ruleset_digest([r1, r2])
    check("digest 带 sha256: 前缀", d1.startswith("sha256:"), d1[:24])
    eq("digest 与规则顺序无关", rs.build_ruleset_digest([r2, r1]), d1)
    check("规则动作变更 digest 变化",
          rs.build_ruleset_digest([r1, _fake_rule("B", "block", "MEDIUM")]) != d1)
    check("规则等级变更 digest 变化",
          rs.build_ruleset_digest([r1, _fake_rule("B", "warn", "CRITICAL")]) != d1)
    check("规则模式变更 digest 变化",
          rs.build_ruleset_digest([r1, _fake_rule("B", "warn", "MEDIUM", "y")]) != d1)
    check("规则集增删 digest 变化",
          rs.build_ruleset_digest([r1]) != d1 and rs.build_ruleset_digest([r1, r2, r1]) != d1)

    # evaluate_sync 输出带 digest / rules_count，且与独立计算一致
    an = rules.evaluate_sync("UPDATE t SET a=1", rules=[r1, r2], fallback_used=False)
    eq("评估结果 digest 与独立计算一致", an.get("ruleset_digest"), d1)
    eq("评估结果 rules_count", an.get("rules_count"), 2)

    # dumps/parse 往返与坏数据容忍
    eq("快照 dumps/parse 往返",
       (rs.parse_snapshot(rs.dumps_snapshot(snap)) or {}).get("ruleset_digest"),
       snap.get("ruleset_digest"))
    eq("坏 JSON 解析为 None", rs.parse_snapshot("{bad"), None)
    eq("NULL 解析为 None", rs.parse_snapshot(None), None)


async def test_review_snapshot_db():
    from schemas.workflow import WorkflowCreate
    from services import review_snapshot as rs

    # 1) 建单落快照，详情返回，列表不返回（体积控制）
    async with AsyncSessionLocal() as db:
        body = WorkflowCreate(
            title=f"{TAG}snap",
            sql_content="UPDATE orders SET status='x' WHERE id=1",
            instance_id=INST_MYSQL.id, database_name="dbmanager")
        wf = await wf_svc.WorkflowService.create_workflow(db, body, ADMIN.id)
        await db.commit()
        await db.refresh(wf)
        wf_id = wf.id
        snap_raw = wf.review_snapshot
        eq("建单落 review_snapshot risk 与工单一致",
           rs.parse_snapshot(snap_raw).get("risk_level"), wf.risk_level)
    check("建单落 review_snapshot 非空", bool(snap_raw))
    stored = rs.parse_snapshot(snap_raw) or {}
    eq("库内快照 version=1", stored.get("version"), 1)
    eq("库内快照 statement_count=1", stored.get("statement_count"), 1)
    eq("库内快照 instance_id", stored.get("instance_id"), INST_MYSQL.id)
    check("库内快照 ruleset_digest 非空",
          str(stored.get("ruleset_digest") or "").startswith("sha256:"))

    r = await CLIENT.get(f"/api/v1/workflow/{wf_id}", headers=AUTH)
    eq("详情返回 200", r.status_code, 200)
    det = r.json()
    eq("详情返回 review_snapshot", (det.get("review_snapshot") or {}).get("version"), 1)
    eq("详情快照 digest 与库一致",
       (det.get("review_snapshot") or {}).get("ruleset_digest"),
       stored.get("ruleset_digest"))

    rl = await CLIENT.get("/api/v1/workflow?page=1&page_size=100", headers=AUTH)
    items = rl.json().get("items") or []
    item = next((x for x in items if x.get("id") == wf_id), None)
    check("列表不含 review_snapshot（避免响应过大）",
          item is not None and item.get("review_snapshot") is None)

    # 2) 老工单 NULL 不补造（执行也不补）
    old_id = await _mk_wf(INST_MYSQL, sql="SELECT 1")
    r = await CLIENT.get(f"/api/v1/workflow/{old_id}", headers=AUTH)
    eq("老单详情 review_snapshot=null", r.json().get("review_snapshot"), None)
    eq("老单库内仍为 NULL", (await _load_wf(old_id)).review_snapshot, None)
    async with _PatchExecutor({"affected_rows": 0}):
        r = await CLIENT.post(f"/api/v1/workflow/{old_id}/execute", headers=AUTH)
    eq("老单执行成功", r.status_code, 200)
    eq("执行后仍不补造快照", (await _load_wf(old_id)).review_snapshot, None)

    # 3) 语句上限：超限 400 且不落库；正好等于上限可提交
    orig_limit = settings.SQL_MAX_STATEMENTS
    try:
        settings.SQL_MAX_STATEMENTS = 3
        over_sql = "SELECT 1; SELECT 2; SELECT 3; SELECT 4"
        r = await CLIENT.post("/api/v1/workflow", headers=AUTH, json={
            "title": f"{TAG}too_many", "sql_content": over_sql,
            "instance_id": INST_MYSQL.id, "database_name": "dbmanager"})
        eq("超语句上限返回 400", r.status_code, 400)
        check("拒绝信息说明上限", "上限" in json.dumps(r.json(), ensure_ascii=False),
              r.text[:100])
        async with AsyncSessionLocal() as db:
            cnt = (await db.execute(
                select(func.count()).select_from(SqlWorkflow)
                .where(SqlWorkflow.title == f"{TAG}too_many"))).scalar()
        eq("超限工单未落库", cnt, 0)

        try:
            async with AsyncSessionLocal() as db:
                await wf_svc.WorkflowService.create_workflow(
                    db, WorkflowCreate(
                        title=f"{TAG}too_many2", sql_content=over_sql,
                        instance_id=INST_MYSQL.id, database_name="dbmanager"),
                    ADMIN.id)
            check("服务层超限抛 WorkflowError", False, "未抛异常")
        except wf_svc.WorkflowError as e:
            eq("服务层超限状态码 400", e.status_code, 400)

        r = await CLIENT.post("/api/v1/workflow", headers=AUTH, json={
            "title": f"{TAG}at_limit",
            "sql_content": "SELECT 1; SELECT 2; SELECT 3",
            "instance_id": INST_MYSQL.id, "database_name": "dbmanager"})
        eq("正好等于语句上限可提交 201", r.status_code, 201)
        eq("上限内工单也带快照",
           (r.json().get("review_snapshot") or {}).get("statement_count"), 3)
    finally:
        settings.SQL_MAX_STATEMENTS = orig_limit


# ── N. PG 协议族（PostgreSQL / openGauss / Greenplum）工单执行 ────────────

async def test_pg_workflow():
    from services import rollback_service as rb
    from services.db_executor import (
        GreenplumExecutor, MySQLExecutor, OpenGaussExecutor, PostgreSQLExecutor,
    )
    from services.schema_snapshot import ColumnSnap, SchemaSnap, TableSnap
    from services import schema_snapshot as ss
    from services.workflow_service import (
        EXECUTABLE_DB_TYPES, MYSQL_FAMILY_DB_TYPES, PG_FAMILY_DB_TYPES,
        workflow_executor_for,
    )

    # 1) 协议族分发
    eq("分发：postgresql → PostgreSQLExecutor",
       workflow_executor_for("postgresql"), PostgreSQLExecutor)
    eq("分发：postgres → PostgreSQLExecutor",
       workflow_executor_for("postgres"), PostgreSQLExecutor)
    eq("分发：opengauss → OpenGaussExecutor",
       workflow_executor_for("opengauss"), OpenGaussExecutor)
    eq("分发：greenplum → GreenplumExecutor",
       workflow_executor_for("greenplum"), GreenplumExecutor)
    eq("分发：mysql → MySQLExecutor", workflow_executor_for("mysql"), MySQLExecutor)
    eq("分发：clickhouse 不支持", workflow_executor_for("clickhouse"), None)
    eq("分发：oracle 不支持", workflow_executor_for("oracle"), None)
    check("EXECUTABLE 含 MySQL 族与 PG 族",
          EXECUTABLE_DB_TYPES == (MYSQL_FAMILY_DB_TYPES | PG_FAMILY_DB_TYPES))

    # 2) PG 方言解析（仅影响回滚预案解析，不改变工单判定）
    p = rb.parse_plan('ALTER TABLE "public"."t" ADD COLUMN c INT', "pgdb", pg=True)
    eq("PG 双引号 schema.table ALTER", (p["mode"], p["tables"]), ("ddl", ["t"]))
    p = rb.parse_plan("ALTER TABLE ONLY public.t ADD COLUMN c INT", "pgdb", pg=True)
    eq("PG ONLY 修饰的 ALTER", (p["mode"], p["tables"]), ("ddl", ["t"]))
    p = rb.parse_plan("CREATE INDEX IF NOT EXISTS ix ON public.t (a)", "pgdb", pg=True)
    eq("PG CREATE INDEX IF NOT EXISTS", (p["mode"], p["tables"]), ("ddl", ["t"]))
    p = rb.parse_plan("DROP INDEX ix ON public.t", "pgdb", pg=True)
    eq("PG DROP INDEX ... ON", (p["mode"], p["tables"]), ("ddl", ["t"]))
    p = rb.parse_plan('INSERT INTO "public"."t" (id) VALUES (1)', "pgdb", pg=True)
    eq("PG DML 识别", (p["mode"], p["tables"]), ("dml", ["t"]))
    p = rb.parse_plan("UPDATE other.t SET a=1", "pgdb", pg=True)
    eq("PG 非 public schema 拒绝", p["mode"], "unsupported")
    check("非 public 拒绝带原因", "跨 schema" in (p["reason"] or ""), p["reason"])

    # 3) PG DML 执行成功：状态机/attempt/租约与 MySQL 一致；回滚预案 unavailable
    wf_dml = await _mk_wf(
        INST_PG, sql="UPDATE t SET name = 'after' WHERE id = 1",
        database="postgres", title=f"{TAG}pg_dml")
    async with _PatchPGExecutor({"affected_rows": 1}) as pex:
        r = await CLIENT.post(f"/api/v1/workflow/{wf_dml}/execute", headers=AUTH)
    eq("PG DML 工单执行 200", r.status_code, 200)
    eq("PG 执行器被调用一次", pex.calls, 1)
    check("执行器收到 PG 目标库", pex.databases == ["postgres"], pex.databases)
    check("执行器收到原始 SQL", pex.sqls and "UPDATE t" in pex.sqls[0], pex.sqls)
    wf = await _load_wf(wf_dml)
    eq("PG DML 工单 SUCCESS", wf.status, "SUCCESS")
    ats = await _attempts(wf_dml)
    check("PG DML attempt succeeded",
          len(ats) == 1 and ats[0].outcome == "succeeded", [(a.attempt_no, a.outcome) for a in ats])
    eq("PG DML affected_rows 落库", ats[0].affected_rows if ats else None, 1)
    eq("PG DML 执行后释放租约", len(await _leases(INST_PG.id)), 0)
    plan = await _plan_of(wf_dml)
    eq("PG DML 回滚预案 unavailable", (plan or {}).get("state"), "unavailable")
    reason = str((plan or {}).get("reason") or "")
    check("原因说明 PG 无 binlog 等价物", "PostgreSQL" in reason and "binlog" in reason, reason[:80])
    rp = await CLIENT.post(f"/api/v1/workflow/{wf_dml}/rollback", headers=AUTH)
    eq("PG DML 无可用预案申请回滚 409", rp.status_code, 409)

    # 4) PG 执行失败：FAILED + failed attempt + 释放租约（不自动重试）
    wf_fail = await _mk_wf(
        INST_PG, sql="UPDATE t SET name = 'x' WHERE id = 2",
        database="postgres", title=f"{TAG}pg_fail")
    async with _PatchPGExecutor(error="permission denied for table t") as pex:
        r = await CLIENT.post(f"/api/v1/workflow/{wf_fail}/execute", headers=AUTH)
    eq("PG 执行失败仍返回 200（工单落 FAILED）", r.status_code, 200)
    eq("PG 执行失败调用一次执行器", pex.calls, 1)
    wf = await _load_wf(wf_fail)
    eq("PG 执行失败工单 FAILED", wf.status, "FAILED")
    check("失败原因透传", "permission denied" in (wf.execution_result or ""), wf.execution_result)
    ats = await _attempts(wf_fail)
    check("PG 失败 attempt failed",
          len(ats) == 1 and ats[0].outcome == "failed", [(a.attempt_no, a.outcome) for a in ats])
    eq("PG 失败后释放租约", len(await _leases(INST_PG.id)), 0)
    r2 = await CLIENT.post(f"/api/v1/workflow/{wf_fail}/execute", headers=AUTH)
    eq("PG 失败后不可重复执行 400", r2.status_code, 400)

    # 5) PG 完全失败库类型（如 oracle）仍显式拒绝：OpenGauss 走同一执行器
    #    这里只验证分发，不连真实库。

    # 6) PG DDL 回滚预案：结构快照反向，DDL 限定 public schema
    before = SchemaSnap(database="postgres", db_type="postgresql",
                        instance_id=INST_PG.id, instance_name=INST_PG.name)
    before.tables["t"] = TableSnap(
        database="postgres", table="t",
        columns=[ColumnSnap(name="id", position=1, data_type="integer", nullable=False)])
    after = SchemaSnap(database="postgres", db_type="postgresql",
                       instance_id=INST_PG.id, instance_name=INST_PG.name)
    after.tables["t"] = TableSnap(
        database="postgres", table="t",
        columns=[
            ColumnSnap(name="id", position=1, data_type="integer", nullable=False),
            ColumnSnap(name="note", position=2, data_type="text", nullable=True),
        ])
    capture = {
        "mode": "ddl", "reason": None, "error": None,
        "plan": {"mode": "ddl", "tables": ["t"], "warnings": [], "statement_count": 1},
        "_snap_before": before,
    }
    orig_collect = ss.collect_snapshot

    async def _fake_collect(*args, **kwargs):
        return after

    ss.collect_snapshot = _fake_collect
    try:
        plan_ddl = await rb.build_plan(INST_PG, "", "postgres", capture, affected_rows=0)
    finally:
        ss.collect_snapshot = orig_collect
    eq("PG DDL 预案 available", plan_ddl.get("state"), "available")
    sql_ddl = plan_ddl.get("sql_content") or ""
    check("PG DDL 反向为 DROP COLUMN",
          'ALTER TABLE "public"."t" DROP COLUMN "note"' in sql_ddl, sql_ddl)
    check("PG DDL 不再把库名当 schema", '"postgres"."t' not in sql_ddl, sql_ddl)

    # 7) capture_before 自身对 PG DML 明确 unavailable（不尝试连库）
    cap = await rb.capture_before(INST_PG, "", "postgres", "DELETE FROM t WHERE id=1")
    eq("PG DML 采集返回 error", bool(cap.get("error")), True)
    plan_u = await rb.build_plan(INST_PG, "", "postgres", cap, affected_rows=1)
    eq("PG DML build_plan unavailable", plan_u.get("state"), "unavailable")


# ── 主流程 ───────────────────────────────────────────────────────────────

async def main_async():
    global ADMIN, INST_MYSQL, INST_PG, INST_CH, CLIENT, AUTH
    print("═" * 78)
    print("工单执行加固回归（CHG-2026-12-18-01）")
    print("═" * 78)

    async with AsyncSessionLocal() as db:
        ADMIN = (await db.execute(
            select(User).where(User.role == "admin").limit(1))).scalars().first()
    if ADMIN is None:
        check("找到管理员账号", False, "users 表无 admin")
        return 1

    await _cleanup()
    async with AsyncSessionLocal() as db:
        INST_MYSQL = await _mk_inst(db, "inst_mysql", "mysql")
        INST_PG = await _mk_inst(db, "inst_pg", "postgresql")
        INST_CH = await _mk_inst(db, "inst_ch", "clickhouse")

    CLIENT = httpx.AsyncClient(transport=ASGITransport(app=main.app),
                               base_url="http://test", timeout=60.0)
    try:
        lr = await CLIENT.post("/api/v1/auth/login", json={
            "username": "admin", "password": "Admin@123456"})
        tok = lr.json().get("access_token")
        AUTH = {"Authorization": f"Bearer {tok}"}
        check("管理员登录拿到 token", bool(tok), f"HTTP {lr.status_code}")

        test_hash()
        await test_create()
        await test_execute_ok()
        await test_state_and_concurrency()
        await test_hash_mismatch()
        await test_instance_lease()
        await test_unsupported_type_rejected()
        await test_pg_workflow()
        await test_stale_and_reconcile()
        await test_legacy_null_hash()
        await test_remediation_routes_through_workflow()
        await test_leader_election()
        test_rollback_parse()
        await test_rollback_e2e()
        test_review_snapshot_pure()
        await test_review_snapshot_db()
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("套件执行未抛未捕获异常", False, f"{type(e).__name__}: {e}")
    finally:
        try:
            await CLIENT.aclose()
        except Exception:  # noqa: BLE001
            pass
        await _cleanup()
        try:
            from db.database import engine
            await engine.dispose()
        except Exception:  # noqa: BLE001
            pass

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
