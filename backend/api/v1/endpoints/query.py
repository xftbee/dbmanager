import io
import csv
import json
import logging
import re
import time
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, BackgroundTasks, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Optional, Union
from db.database import get_db
from schemas.query import QueryExecuteRequest, QueryFavoriteCreate, QueryFavoriteUpdate, QueryFavoriteResponse
from services.connection_service import ConnectionService
from services.instance_service import InstanceService
from services.permission_service import PermissionService
from services.db_executor import (
    MySQLExecutor, PostgreSQLExecutor, MongoDBExecutor, RedisExecutor,
    TiDBExecutor, OceanBaseExecutor, OpenGaussExecutor,
    ClickHouseExecutor, StarRocksExecutor, DorisExecutor, GreenplumExecutor, DM8Executor,
    OracleExecutor
)
from services.audit_service import AuditService
from services.favorite_service import FavoriteService
from services.workflow_service import WorkflowService, approval_detail
from services.sql_rule_service import bump_hits
from services import data_access_policy as dap
from core.security import get_current_user
from core.sql_safety import (
    ensure_readonly_sql, strip_sql_comments, validate_identifier, SqlSafetyError,
)
from models.user import User
from models.connection import DbConnection
from models.instance import DbInstance

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/query", tags=["查询执行"])


# ── P1 修复：Redis 危险命令黑名单 ──────────────────────────────────────
REDIS_DANGEROUS_COMMANDS = {
    "FLUSHDB", "FLUSHALL", "CONFIG", "DEBUG", "SHUTDOWN",
    "SLAVEOF", "REPLICAOF", "KEYS", "SCAN", "HSCAN", "SSCAN", "ZSCAN",
    "EVAL", "EVALSHA", "SCRIPT",  # 可执行任意 Lua
    "ACL", "AUTH", "CLIENT", "MONITOR", "SYNC", "PSYNC",
}


def _check_redis_command_safety(sql: str):
    """P1 修复：检查 Redis 命令是否安全"""
    cmd = sql.strip().split()[0].upper() if sql.strip() else ""
    if cmd in REDIS_DANGEROUS_COMMANDS:
        raise HTTPException(
            status_code=400,
            detail=f"危险 Redis 命令 '{cmd}' 已被禁止执行"
        )
    # KEYS * 也禁止（全量扫描风险）
    if cmd == "KEYS" and "*" in sql:
        raise HTTPException(status_code=400, detail="禁止使用 KEYS * 命令，请使用 SCAN 替代")
    # 防止多命令
    if "\n" in sql and any(line.strip() for line in sql.split("\n")[1:]):
        raise HTTPException(status_code=400, detail="Redis 不支持一次执行多条命令")


# ── 写语句判定（P0-3：read 权限只读）──────────────────────────────
_READONLY_FIRST = ("select", "show", "describe", "desc", "explain", "with", "use")

# Redis 只读命令白名单：不在其中的命令一律视为写操作
_REDIS_READONLY = {
    "GET", "MGET", "STRLEN", "EXISTS", "TTL", "PTTL", "TYPE", "DBSIZE", "INFO", "PING",
    "HGET", "HGETALL", "HMGET", "HKEYS", "HVALS", "HLEN", "HEXISTS",
    "LRANGE", "LLEN", "LINDEX", "SMEMBERS", "SCARD", "SISMEMBER",
    "ZRANGE", "ZRANGEBYSCORE", "ZSCORE", "ZCARD", "ZCOUNT",
    "SCAN", "SSCAN", "HSCAN", "ZSCAN",
}


def _is_write_sql(sql: str) -> bool:
    """去注释后首关键字不是只读前缀 → 视为写语句（INSERT/UPDATE/DDL 等）"""
    text = strip_sql_comments(sql).strip()
    return not text.lower().startswith(_READONLY_FIRST)


# ── 统一数据访问策略的接入点 ──────────────────────────────────────
# 查询、导出、生效策略查询都从这里拿策略对象，避免三处各自拼判定。
# 一个对象同时回答：能不能读、能写吗、能碰哪些表列、哪些行、哪些列要打码。

def _deny(exc: "dap.AccessDenied") -> HTTPException:
    return HTTPException(
        status_code=403,
        detail={"code": exc.code, "message": exc.reason,
                "tables": exc.tables},
    )


async def _resolve_policy(db, current_user: User, instance, database: str):
    """解析策略（一次查库）。配置写坏时 403 而不是 500 —— 这是权限问题。"""
    from services import sql_scope
    try:
        return await dap.resolve(
            db, instance.id, database,
            user_id=current_user.id, role=current_user.role,
            username=current_user.username,
        )
    except sql_scope.RowFilterError as e:
        raise HTTPException(
            status_code=403,
            detail={"code": "ROW_FILTER_CONFIG",
                    "message": f"该授权上的行过滤配置不可用：{e}"},
        )


def _check_sql(policy, sql: str) -> "dap.sql_scope.ScopeDecision":
    """按策略判定并返回应执行的 SQL；不允许 → 403。"""
    try:
        decision = policy.check(sql)
    except dap.AccessDenied as e:
        raise _deny(e)
    except dap.sql_scope.RowFilterError as e:
        raise HTTPException(
            status_code=403,
            detail={"code": "ROW_FILTER_CONFIG",
                    "message": f"该授权上的行过滤配置不可用：{e}"},
        )
    if not decision.allowed:
        raise HTTPException(
            status_code=403,
            detail={"code": decision.code, "message": decision.reason,
                    "tables": sorted(decision.tables)},
        )
    return decision


def _apply_masking(policy, result, tables):
    """脱敏。失败必须整次失败 —— 降级成明文比不脱敏更危险。"""
    try:
        return policy.mask(result, tables=tables)
    except dap.MaskingUnavailable as e:
        raise HTTPException(
            status_code=500,
            detail={"code": "MASKING_UNAVAILABLE",
                    "message": f"脱敏未能生效，已阻止返回结果：{e}"},
        )


def _verify_export(policy, result, tables):
    """L3+ 导出必须脱敏（issue #15）：脱敏后仍有 L3/L4 明文列则拒绝导出。"""
    if policy is None:
        return
    try:
        policy.verify_export(result, tables=tables)
    except dap.SensitiveExportBlocked as e:
        raise HTTPException(
            status_code=403,
            detail={"code": "SENSITIVE_EXPORT_BLOCKED", "message": str(e)},
        )


def _audit_detail(policy, result, tables):
    """审计 detail：策略描述 + 结果列的敏感级别标记。"""
    if policy is None:
        return None
    base = policy.describe()
    cols = (result or {}).get("columns") or []
    if cols:
        return f"{base}；{policy.sensitive_marker(cols, tables)}"
    return base


def _is_write_command(sql: str, db_type: str) -> bool:
    """按数据库类型判定是否为写操作（Redis 用命令白名单，其余用 SQL 首关键字）"""
    if (db_type or "").lower() == "redis":
        cmd = (sql or "").strip().split()[0].upper() if (sql or "").strip() else ""
        return cmd not in _REDIS_READONLY
    return _is_write_sql(sql)


async def _guard_write_permission(
    db, current_user: User, conn, instance, database: str, policy=None,
):
    """
    写操作统一防护：
    - readonly 角色一律拒绝
    - 实例路径：按统一策略判可写（管理员 / write / admin 类型授权）
    - 旧连接路径：仅创建者或管理员（旧连接无权限体系）
    """
    if current_user.role == "readonly":
        raise HTTPException(status_code=403, detail="只读角色不允许执行写操作")
    if instance is not None:
        if policy is not None:
            try:
                policy.require_write()
            except dap.AccessDenied as e:
                raise _deny(e)
        elif not await PermissionService.check_user_write_access(db, current_user.id, instance.id, database):
            raise HTTPException(status_code=403, detail="您对该数据库只有只读权限，写操作需申请 write 权限")
    elif current_user.role != "admin":
        if getattr(conn, "created_by", None) != current_user.id:
            raise HTTPException(status_code=403, detail="您没有权限对此连接执行写操作")


def get_executor_by_type(db_type: str):
    return {
        "mysql": MySQLExecutor,
        "postgresql": PostgreSQLExecutor,
        "mongodb": MongoDBExecutor,
        "redis": RedisExecutor,
        "tidb": TiDBExecutor,
        "oceanbase": OceanBaseExecutor,
        "opengauss": OpenGaussExecutor,
        "clickhouse": ClickHouseExecutor,
        "starrocks": StarRocksExecutor,
        "doris": DorisExecutor,
        "greenplum": GreenplumExecutor,
        "dm8": DM8Executor,
        "oracle": OracleExecutor,
    }.get(db_type.lower())


@router.post("/execute")
async def execute_query(
    request: Request,
    body: QueryExecuteRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    # 支持两种模式：基于连接（旧版）或基于实例（新版，带权限检查）
    # 优先尝试按实例查找，如果找不到再按连接查找
    instance = await InstanceService.get_instance(db, body.connection_id)
    conn = None
    exec_sql = body.sql
    applied_filters: list = []
    policy = None
    scope_tables: set = set()

    if instance:
        # 统一访问策略：库访问 / 读写 / 表列范围 / 行过滤 / 脱敏，一个对象答完。
        # 管理员也走这条路（策略里 level=admin，判定成本近乎为零），
        # 少一个 if 就少一条「管理员这条分支忘了改」的路。
        policy = await _resolve_policy(
            db, current_user, instance, body.database or instance.database)
        # 执行必须用 decision.sql —— 行过滤是把 WHERE 谓词注进去的，
        # 用 body.sql 跑等于把过滤当摆设，而且不会报错、只会静默漏数据。
        decision = _check_sql(policy, body.sql)
        exec_sql = decision.sql or body.sql
        scope_tables = decision.tables
        if decision.applied:
            applied_filters = [{"table": t, "expr": e} for t, e in decision.applied]
        password = InstanceService.get_decrypted_password(instance)
        conn = instance
        conn_type = "instance"
    else:
        # 旧版：基于连接的查询（兼容性）——仅创建者或管理员可用（IDOR 防护）
        conn = await ConnectionService.get_connection(db, body.connection_id)
        if not conn:
            raise HTTPException(status_code=404, detail="实例或连接不存在")
        if current_user.role != "admin" and getattr(conn, "created_by", None) != current_user.id:
            raise HTTPException(status_code=403, detail="您没有权限使用此连接")
        password = ConnectionService.get_decrypted_password(conn)
        conn_type = "connection"
        exec_sql = body.sql

    # P0-3：写语句需要 write 权限（readonly 角色全局禁写）
    if _is_write_command(body.sql, getattr(conn, "db_type", "")):
        await _guard_write_permission(db, current_user, conn, instance,
                                      body.database or conn.database, policy)

    # ── API Token 的 scope 约束（2026-12-01）─────────────────────────────
    # 只在 token 认证时生效：JWT 请求的写权限已经由 `_guard_write_permission`
    # 那套角色/实例授权管住了，这里再判一次会出现第三种结果，没人能解释清楚。
    from services import token_service
    if token_service.get_context(db) is not None:
        if _is_write_command(body.sql, getattr(conn, "db_type", "")):
            if not token_service.allows_write(db):
                raise HTTPException(
                    status_code=403,
                    detail={"code": "TOKEN_READONLY",
                            "message": "该 API Token 仅有读取范围，不能执行写操作"},
                )
        target_iid = getattr(instance, "id", None) if instance is not None else None
        if not token_service.allowed_instance(db, target_iid):
            raise HTTPException(
                status_code=403,
                detail={"code": "TOKEN_INSTANCE_SCOPE",
                        "message": "该 API Token 未被授权访问此实例"},
            )

    client_ip = request.client.host if request.client else None

    # ── 高危SQL检测（规则可配，见 services/sql_rule_service.py）──────────
    # 走异步版而不是同步版：异步版会按 TTL 重载规则快照，管理员改完规则不用重启
    # 就能在查询链路上生效。判定要带上库类型与实例 id，否则按实例/按库类型收敛的
    # 规则永远命中不了。
    sql_analysis = await WorkflowService.evaluate_rules(
        db, body.sql, db_type=getattr(conn, "db_type", None),
        instance_id=getattr(instance, "id", None),
    )
    if sql_analysis["blocked"]:
        raise HTTPException(
            status_code=403,
            detail=approval_detail(sql_analysis, "block"),
        )
    if sql_analysis["needs_approval"]:
        await bump_hits(db, sql_analysis.get("hits", []))
        raise HTTPException(
            status_code=400,
            detail=approval_detail(sql_analysis, "require_approval"),
        )
    # 命中但仍放行（warn / pass）的规则也计数：没有命中统计的规则库没人敢清理
    if sql_analysis.get("hits"):
        await bump_hits(db, sql_analysis["hits"])

    # ── 环境门禁（2026-12-01）──────────────────────────────────────────
    # staging / prod 上一切写操作必须走工单，不接受「我就在这儿执行一下」。
    #
    # 为什么连管理员也拦：留一个「管理员可以直连」的口子，实际使用中会退化成
    # 所有紧急变更都走这个口子，而紧急时刻恰恰是最该有人复核的时刻。
    # 真需要临时放开，把实例环境改成 dev —— 这个动作本身会进变更时间轴，
    # 事后查得到是谁改的、什么时候改的。有痕的降级 > 无痕的例外。
    #
    # 工单执行路径（workflow_service.execute_workflow）不经过本端点是刻意的：
    # 那里已经校验过 status == APPROVED，再套一层环境门禁会变成「工单审批
    # 通过了但执行被自己拦住」的死循环。
    if instance is not None:
        # 别名不能叫 policy —— 会覆盖上面那个访问策略对象，
        # 症状是 `policy.mask` 变成「模块没有 mask 属性」，而报错信息
        # 只说「请检查 SQL 语法」，查起来毫无线索。
        from core import access_policy as env_policy
        inst_env = getattr(instance, "env", None)
        if (env_policy.require_workflow(inst_env)
                and env_policy.is_write_sql(sql_analysis.get("sql_type"))):
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "ENV_REQUIRE_WORKFLOW",
                    "message": (f"该实例环境为「{env_policy.ENV_LABELS[env_policy.normalize_env(inst_env)]}」，"
                                f"写操作必须提交工单审批后执行"),
                    "env": env_policy.normalize_env(inst_env),
                    "sql_type": sql_analysis.get("sql_type"),
                    "risk_level": sql_analysis.get("risk_level"),
                    "suggestion": "提交 SQL 工单，审批通过后由工单入口执行",
                },
            )

    try:
        start_time = time.time()
        # 如果没有传 limit，使用连接/实例的默认 limit
        effective_limit = body.limit if body.limit is not None else (conn.limit or 200)

        if conn.db_type in ("mysql", "tidb", "oceanbase", "starrocks", "doris"):
            result = await MySQLExecutor.execute_query(conn, password, body.database or conn.database, exec_sql, effective_limit)
        elif conn.db_type in ("postgresql", "opengauss", "greenplum"):
            result = await PostgreSQLExecutor.execute_query(conn, password, body.database or conn.database, exec_sql, effective_limit)
        elif conn.db_type == "clickhouse":
            result = await ClickHouseExecutor.execute_query(conn, password, body.database or conn.database, exec_sql, effective_limit)
        elif conn.db_type == "dm8":
            result = await DM8Executor.execute_query(conn, password, body.database or conn.database, exec_sql, effective_limit)
        elif conn.db_type == "mongodb":
            result = await MongoDBExecutor.execute_query(conn, password, body.database or conn.database, exec_sql, effective_limit)
        elif conn.db_type == "redis":
            # P1 修复：Redis 危险命令过滤
            _check_redis_command_safety(body.sql)
            result = await RedisExecutor.execute_command(conn, password, body.sql)
        else:
            raise HTTPException(status_code=400, detail=f"不支持的数据库类型: {conn.db_type}")

        exec_time = result.get("execution_time_ms", (time.time() - start_time) * 1000)

        # ── 查询结果脱敏（统一策略）────────────────────────────
        # 原来这里 `except Exception: pass`，含义是「脱敏出错就把明文给出去」，
        # 而调用方看到的是一次成功查询。现在改成失败即整次失败。
        if result.get("columns") and policy is not None:
            result = _apply_masking(policy, result, scope_tables)

        # ── 行级过滤提示 ──────────────────────────────────────
        # 过滤必须是「看得见」的：静默过滤会让人拿这份结果去做汇总，
        # 还以为自己拿到的是全量。宁可多一行提示，不要一次错口径。
        if applied_filters:
            result["row_filters"] = applied_filters
            result["row_filter_note"] = (
                "已按行级权限过滤，结果不包含未授权行；"
                "COUNT/SUM 等聚合也只覆盖授权范围内的行"
            )

        # BackgroundTask 传 db=None，让 log_query 自己开独立 session 写入
        background_tasks.add_task(
            AuditService.log_query, None,
            user_id=current_user.id, username=current_user.username,
            sql_text=body.sql, execution_time_ms=exec_time,
            connection_id=conn.id, connection_name=conn.name,
            db_type=conn.db_type, database_name=body.database,
            affected_rows=result.get("affected_rows"),
            status="success", client_ip=client_ip,
            detail=_audit_detail(policy, result, scope_tables),
        )
        return result
    except HTTPException:
        # 脱敏失败等已经是明确的 HTTP 语义，不能再被下面的兜底改写成
        # 「查询失败，请检查 SQL 语法」—— 那会把人引到完全错误的方向。
        raise
    except Exception as e:
        # 只回一句「请检查 SQL 语法」而不留日志时，真正的故障现场就没了 ——
        # 脱敏、权限、执行器哪一环出错都长成同一句话。日志里必须有原始异常。
        logger.exception("查询执行失败 user=%s conn=%s sql=%.200s",
                         current_user.username, getattr(conn, "id", None), body.sql)
        background_tasks.add_task(
            AuditService.log_query, None,
            user_id=current_user.id, username=current_user.username,
            sql_text=body.sql, execution_time_ms=0,
            connection_id=conn.id, connection_name=conn.name,
            db_type=conn.db_type, database_name=body.database,
            status="error", error_message=str(e), client_ip=client_ip
        )
        # P2 修复：不向用户暴露内部错误细节
        raise HTTPException(status_code=400, detail="查询执行失败，请检查 SQL 语法和数据库连接")


@router.post("/explain")
async def explain_sql(
    body: dict,   # {connection_id, database, sql}
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """获取 SQL 执行计划"""
    conn_id = body.get("connection_id")
    database = body.get("database", "")
    sql = body.get("sql", "").strip()
    if not conn_id or not sql:
        raise HTTPException(status_code=400, detail="缺少 connection_id 或 sql")

    instance = await InstanceService.get_instance(db, conn_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    from services import token_service
    if (token_service.get_context(db) is not None
            and not token_service.allowed_instance(db, instance.id)):
        raise HTTPException(
            status_code=403,
            detail={"code": "TOKEN_INSTANCE_SCOPE",
                    "message": "该 API Token 未被授权访问此实例"},
        )

    # 执行计划也走统一策略：原来只判了「有没有这个库」，任何授权的用户
    # 都能 EXPLAIN 任意表 —— 计划里的表名、索引、行数估算本身就是信息。
    # 行过滤一并注入，保证计划与实际执行的是同一个语句。
    policy = await _resolve_policy(db, current_user, instance, database)
    sql = _check_sql(policy, sql).sql or sql

    password = InstanceService.get_decrypted_password(instance)
    try:
        from services.explain_service import ExplainService
        result = await ExplainService.get_explain(instance, password, database, sql)
        return result.model_dump()
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/export")
async def export_data(
    request: Request,
    body: QueryExecuteRequest,
    background_tasks: BackgroundTasks,
    format: str = "csv",
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    client_ip = request.client.host if request.client else None

    # P1 修复：严格限制导出格式
    if format not in ("csv", "json"):
        raise HTTPException(status_code=400, detail="仅支持 csv 和 json 导出格式")

    # P0 修复（2026-11-03）：导出仅允许只读语句，堵住绕过工单审批执行 DML/DDL 的通道
    #
    # 顺序很关键：先只读校验（它会剥注释、去尾分号，等于重写一遍语句），
    # 再做行过滤注入。反过来先注入、后剥注释的话，注入位置是拿带注释的
    # 原文算的，剥完注释位置全偏移，切出来的就是半截语句。
    try:
        body.sql = ensure_readonly_sql(body.sql, "导出 SQL")
    except SqlSafetyError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # P0 修复：导出接口添加权限校验
    instance = await InstanceService.get_instance(db, body.connection_id)
    conn = None
    exec_sql = body.sql
    policy = None
    scope_tables: set = set()
    if instance:
        # 导出必须与查询**同一个策略对象**：两处各写一遍迟早分叉，
        # 而分叉的表现是「查询被拦、导出能拿」。
        policy = await _resolve_policy(
            db, current_user, instance, body.database or instance.database)
        decision = _check_sql(policy, body.sql)
        exec_sql = decision.sql or body.sql
        scope_tables = decision.tables
        password = InstanceService.get_decrypted_password(instance)
        conn = instance
    else:
        conn = await ConnectionService.get_connection(db, body.connection_id)
        if not conn:
            raise HTTPException(status_code=404, detail="连接不存在")
        # 旧连接仅创建者或管理员可用（IDOR 防护）
        if current_user.role != "admin" and getattr(conn, "created_by", None) != current_user.id:
            raise HTTPException(status_code=403, detail="您没有权限使用此连接")
        password = ConnectionService.get_decrypted_password(conn)

    from services import token_service
    if token_service.get_context(db) is not None:
        target_iid = getattr(instance, "id", None) if instance is not None else None
        if not token_service.allowed_instance(db, target_iid):
            raise HTTPException(
                status_code=403,
                detail={"code": "TOKEN_INSTANCE_SCOPE",
                        "message": "该 API Token 未被授权访问此实例"},
            )

    try:
        if conn.db_type in ("mysql", "tidb", "oceanbase", "starrocks", "doris"):
            result = await MySQLExecutor.execute_query(conn, password, body.database or conn.database, exec_sql, 50000)
        elif conn.db_type in ("postgresql", "opengauss", "greenplum"):
            result = await PostgreSQLExecutor.execute_query(conn, password, body.database or conn.database, exec_sql, 50000)
        elif conn.db_type == "clickhouse":
            result = await ClickHouseExecutor.execute_query(conn, password, body.database or conn.database, exec_sql, 50000)
        elif conn.db_type == "dm8":
            result = await DM8Executor.execute_query(conn, password, body.database or conn.database, exec_sql, 50000)
        else:
            raise HTTPException(status_code=400, detail="该数据库类型暂不支持导出")

        # 导出结果同样过策略脱敏（失败闭合，不返回明文）
        if result.get("columns") and policy is not None:
            result = _apply_masking(policy, result, scope_tables)
            # 分级模板：L3+（含未分级列）在导出里必须是密文，否则拒绝导出
            _verify_export(policy, result, scope_tables)

        columns = result["columns"]
        rows = result["rows"]
        row_count = len(rows)

        # 记录导出审计日志
        background_tasks.add_task(
            AuditService.log_action, None,
            user_id=current_user.id, username=current_user.username,
            action_type="export", status="success",
            connection_id=conn.id, connection_name=conn.name,
            db_type=conn.db_type, database_name=body.database or conn.database,
            sql_text=body.sql, rows_exported=row_count, export_format=format,
            client_ip=client_ip,
            detail=(f"导出 {row_count} 行，格式：{format.upper()}"
                    + (f"；策略 {policy.describe()}" if policy is not None else "")
                    + (f"；{policy.sensitive_marker(columns, scope_tables)}"
                       if policy is not None else ""))
        )

        if format == "csv":
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow(columns)
            writer.writerows(rows)
            content = output.getvalue().encode("utf-8-sig")
            return StreamingResponse(
                io.BytesIO(content),
                media_type="text/csv",
                headers={"Content-Disposition": f"attachment; filename=export.csv"}
            )
        elif format == "json":
            data = [dict(zip(columns, row)) for row in rows]
            content = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            return StreamingResponse(
                io.BytesIO(content),
                media_type="application/json",
                headers={"Content-Disposition": f"attachment; filename=export.json"}
            )
        else:
            raise HTTPException(status_code=400, detail="不支持的导出格式")
    except HTTPException:
        raise
    except Exception as e:
        background_tasks.add_task(
            AuditService.log_action, None,
            user_id=current_user.id, username=current_user.username,
            action_type="export", status="error",
            connection_id=conn.id if conn else None,
            connection_name=conn.name if conn else None,
            sql_text=body.sql, client_ip=client_ip,
            error_message=str(e)
        )
        # P2 修复：不向用户暴露内部错误细节
        raise HTTPException(status_code=400, detail="导出失败，请检查 SQL 和数据库连接")


# --- SQL Favorites ---
@router.get("/favorites")
async def list_favorites(
    keyword: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    items = await FavoriteService.get_favorites(db, current_user.id, keyword)
    return {"items": items, "total": len(items)}


@router.post("/favorites", status_code=201)
async def create_favorite(
    body: QueryFavoriteCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    return await FavoriteService.create_favorite(db, body, current_user.id)


@router.put("/favorites/{fav_id}")
async def update_favorite(
    fav_id: int,
    body: QueryFavoriteUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    fav = await FavoriteService.update_favorite(db, fav_id, current_user.id, body)
    if not fav:
        raise HTTPException(status_code=404, detail="收藏不存在")
    return fav


@router.delete("/favorites/{fav_id}")
async def delete_favorite(
    fav_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    success = await FavoriteService.delete_favorite(db, fav_id, current_user.id)
    if not success:
        raise HTTPException(status_code=404, detail="收藏不存在")
    return {"message": "删除成功"}


# ---------- 数据导入接口 ----------

@router.post("/import")
async def import_data(
    request: Request,
    background_tasks: BackgroundTasks,
    connection_id: int = Form(...),
    database: str = Form(...),
    table: str = Form(...),
    file: UploadFile = File(...),
    mode: str = Form("append"),   # append / replace
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    从 CSV / JSON 文件导入数据到指定表。
    - mode=append：追加（INSERT）
    - mode=replace：先 TRUNCATE 再插入
    """
    client_ip = request.client.host if request.client else None

    # 查找连接（支持 db_instances / db_connections）
    instance = await InstanceService.get_instance(db, connection_id)
    conn = None
    if instance:
        password = InstanceService.get_decrypted_password(instance)
        conn = instance
    else:
        conn = await ConnectionService.get_connection(db, connection_id)
        if not conn:
            raise HTTPException(status_code=404, detail="连接不存在")
        # 旧连接仅创建者或管理员可用（IDOR 防护）
        if current_user.role != "admin" and getattr(conn, "created_by", None) != current_user.id:
            raise HTTPException(status_code=403, detail="您没有权限使用此连接")
        password = ConnectionService.get_decrypted_password(conn)

    if conn.db_type not in ("mysql", "postgresql", "tidb", "oceanbase", "opengauss"):
        raise HTTPException(status_code=400, detail="当前仅支持 MySQL / PostgreSQL / TiDB / OceanBase / OpenGauss 导入")

    # 检查权限（非管理员）
    if current_user.role != "admin" and instance:
        if not await PermissionService.check_user_access(db, current_user.id, instance.id, database):
            raise HTTPException(status_code=403, detail="无权访问此数据库")

    # P0-3：导入是写操作，统一走写权限防护
    await _guard_write_permission(db, current_user, conn, instance, database)

    # P1 修复：表名/数据库名白名单校验（防 SQL 注入）
    import re as _re
    if not _re.match(r'^[a-zA-Z0-9_]+$', table):
        raise HTTPException(status_code=400, detail="表名只能包含字母、数字和下划线")
    if not _re.match(r'^[a-zA-Z0-9_]+$', database):
        raise HTTPException(status_code=400, detail="数据库名只能包含字母、数字和下划线")

    # P0 修复：先看 Content-Length，超限直接拒绝（避免先读 10MB+ 进内存）
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > 10 * 1024 * 1024 + 4096:
        raise HTTPException(status_code=413, detail="文件大小不能超过 10MB")

    # 读取文件内容
    content_bytes = await file.read()
    filename = file.filename or ""

    # P2 修复：限制上传文件大小（10MB）
    if len(content_bytes) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="文件大小不能超过 10MB")

    try:
        if filename.lower().endswith(".csv") or file.content_type in ("text/csv", "application/vnd.ms-excel"):
            # 解析 CSV
            text = content_bytes.decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(text))
            rows = list(reader)
            columns = reader.fieldnames or []
        elif filename.lower().endswith(".json") or "json" in (file.content_type or ""):
            data = json.loads(content_bytes.decode("utf-8"))
            if isinstance(data, list) and data:
                rows = data
                columns = list(rows[0].keys())
            else:
                raise ValueError("JSON 文件需为对象数组格式")
        else:
            raise ValueError("仅支持 CSV 和 JSON 格式")

        if not rows:
            raise ValueError("文件内容为空")

        # P1 修复：列名白名单校验（列名会拼进 INSERT/\"col\"，防注入）
        for c in columns:
            if not c or not re.fullmatch(r"[A-Za-z0-9_$]+", str(c)):
                raise ValueError(f"列名不合法：{c!r}（只允许字母、数字、下划线）")

        # 构建批量 INSERT SQL 并执行
        import aiomysql
        import aiomysql.cursors

        col_names = ", ".join(f"`{c}`" for c in columns)
        placeholders = ", ".join(["%s"] * len(columns))
        insert_sql = f"INSERT INTO `{table}` ({col_names}) VALUES ({placeholders})"

        values_list = [tuple(row.get(c, None) for c in columns) for row in rows]

        if conn.db_type in ("mysql", "tidb", "oceanbase"):
            mysql_conn = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                db=database, charset="utf8mb4",
                connect_timeout=10
            )
            try:
                async with mysql_conn.cursor() as cur:
                    if mode == "replace":
                        await cur.execute(f"TRUNCATE TABLE `{table}`")
                    await cur.executemany(insert_sql, values_list)
                    affected = cur.rowcount
                await mysql_conn.commit()
            finally:
                mysql_conn.close()
        else:
            # PostgreSQL / OpenGauss
            import asyncpg
            pg_conn = await asyncpg.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                database=database, timeout=10
            )
            try:
                pg_col_names = ", ".join(f'"{c}"' for c in columns)
                pg_placeholders = ", ".join([f"${i+1}" for i in range(len(columns))])
                pg_insert = f'INSERT INTO "{table}" ({pg_col_names}) VALUES ({pg_placeholders})'
                pg_values = [tuple(row.get(c, None) for c in columns) for row in rows]
                if mode == "replace":
                    await pg_conn.execute(f'TRUNCATE TABLE "{table}"')
                await pg_conn.executemany(pg_insert, pg_values)
                affected = len(pg_values)
            finally:
                await pg_conn.close()

        # 记录导入审计日志
        background_tasks.add_task(
            AuditService.log_action, None,
            user_id=current_user.id, username=current_user.username,
            action_type="import", status="success",
            connection_id=conn.id, connection_name=conn.name,
            db_type=conn.db_type, database_name=database,
            client_ip=client_ip,
            detail=f"导入文件 {filename}，目标表 {table}，写入 {len(rows)} 行，模式：{mode}"
        )

        return {
            "success": True,
            "message": f"成功导入 {len(rows)} 行到 `{table}`",
            "rows_imported": len(rows),
            "table": table
        }

    except Exception as e:
        background_tasks.add_task(
            AuditService.log_action, None,
            user_id=current_user.id, username=current_user.username,
            action_type="import", status="error",
            connection_id=conn.id if conn else None,
            connection_name=conn.name if conn else None,
            db_type=conn.db_type if conn else None, database_name=database,
            client_ip=client_ip,
            error_message=str(e),
            detail=f"导入文件 {filename} 失败"
        )
        # P2 修复：不向用户暴露内部错误细节
        raise HTTPException(status_code=400, detail=f"导入失败，请检查文件格式和目标表结构")
