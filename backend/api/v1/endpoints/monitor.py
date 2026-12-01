"""
数据库监控 API 端点
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Optional
from db.database import get_db
from schemas.monitor import (
    MonitorStats, MonitorOverviewResponse
)
from services.instance_service import InstanceService
from services.permission_service import PermissionService
from services.monitor_service import MonitorService
from core.security import get_current_user
from models.user import User

router = APIRouter(prefix="/monitor", tags=["数据库监控"])


async def get_instance_and_check_permission(
    instance_id: int,
    db: AsyncSession,
    current_user: User
):
    """获取实例并检查权限"""
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    if current_user.role != "admin":
        if not await PermissionService.check_instance_access(db, current_user.id, instance_id):
            raise HTTPException(status_code=403, detail="您没有权限访问此实例")

    password = InstanceService.get_decrypted_password(instance)
    return instance, password


# ============================
# 进程列表
# ============================

@router.get("/processes")
async def get_processes(
    instance_id: int = Query(..., description="实例ID"),
    keyword: Optional[str] = Query(None, description="过滤关键字"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    获取当前进程/连接列表
    支持 MySQL、PostgreSQL、MongoDB、Redis
    """
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)
    try:
        result = await MonitorService.get_processes(
            instance, password, instance.db_type, keyword=keyword
        )
        return {"items": result, "total": len(result)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ============================
# 活跃会话
# ============================

@router.get("/sessions")
async def get_sessions(
    instance_id: int = Query(..., description="实例ID"),
    keyword: Optional[str] = Query(None, description="过滤关键字"),
    state_filter: Optional[str] = Query(None, description="状态过滤 (Query/Sleep/...)"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    获取活跃会话列表
    MySQL 8.0+ 使用 performance_schema，5.6/5.7 使用 information_schema
    """
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)
    try:
        version_num, _ = await MonitorService._get_mysql_version(instance, password)
        result = await MonitorService.get_sessions(
            instance, password, instance.db_type,
            version_num=version_num, keyword=keyword, state_filter=state_filter
        )
        return {"items": result, "total": len(result)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ============================
# 慢查询
# ============================

@router.get("/slow-queries")
async def get_slow_queries(
    instance_id: int = Query(..., description="实例ID"),
    min_time_sec: float = Query(1.0, description="最小查询耗时（秒）"),
    limit: int = Query(100, description="返回数量"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    获取慢查询列表
    MySQL 8.0+ 使用 performance_schema，5.6/5.7 使用 mysql.slow_log

    Doris / StarRocks 单独一支：这两个库没有 performance_schema，也没有 SQL 层的
    慢日志。历史慢查询取自 FE 审计表（Doris 需开审计插件 / StarRocks 需部署
    audit loader），取不到时退化为「正在运行的查询」并在 `source` 里标明，
    同时给出 `history_reason` —— 让人知道这是「没在记」而不是「没有慢查询」。
    """
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)

    if instance.db_type in ("doris", "starrocks"):
        from services import doris_sr_monitor
        try:
            res = await doris_sr_monitor.slow_queries(
                instance, password, min_time_sec=min_time_sec, limit=limit,
            )
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=str(e))
        return {
            "items": res.get("items") or [],
            "total": len(res.get("items") or []),
            "available": res.get("available"),
            "source": res.get("source"),
            "note": res.get("note"),
            "history_reason": res.get("history_reason"),
            "live": res.get("live"),
        }

    if instance.db_type not in ("mysql", "postgresql"):
        raise HTTPException(status_code=400, detail="该数据库类型暂不支持慢查询监控")

    try:
        version_num, _ = await MonitorService._get_mysql_version(instance, password)
        result = await MonitorService.get_slow_queries(
            instance, password, instance.db_type,
            version_num=version_num, min_time_sec=min_time_sec, limit=limit
        )
        return {"items": result, "total": len(result)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ============================
# 长事务
# ============================

@router.get("/transactions")
async def get_transactions(
    instance_id: int = Query(..., description="实例ID"),
    min_duration_sec: int = Query(10, description="最小持续时长（秒）"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    获取长事务列表
    MySQL 8.0+ 使用 performance_schema.events_transactions
    MySQL 5.6/5.7 使用 information_schema.INNODB_TRX
    """
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)
    if instance.db_type not in ("mysql", "postgresql"):
        raise HTTPException(status_code=400, detail="该数据库类型暂不支持事务监控")

    try:
        version_num, _ = await MonitorService._get_mysql_version(instance, password)
        result = await MonitorService.get_transactions(
            instance, password, instance.db_type,
            version_num=version_num, min_duration_sec=min_duration_sec
        )
        return {"items": result, "total": len(result)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ============================
# 锁信息
# ============================

@router.get("/locks")
async def get_locks(
    instance_id: int = Query(..., description="实例ID"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    获取当前锁信息
    MySQL 8.0+: performance_schema.data_locks + data_lock_waits
    MySQL 5.6/5.7: information_schema.INNODB_LOCKS + INNODB_LOCK_WAITS
    """
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)

    if instance.db_type in ("doris", "starrocks"):
        from services import doris_sr_monitor
        res = await doris_sr_monitor.fe_locks(instance, password)
        return {
            "locks": res.get("items") or [],
            "lock_waits": [],
            "total": len(res.get("items") or []),
            "wait_count": 0,
            "available": res.get("available"),
            "note": res.get("note") or res.get("reason"),
        }

    if instance.db_type not in ("mysql", "postgresql"):
        raise HTTPException(status_code=400, detail="该数据库类型暂不支持锁监控")

    try:
        version_num, _ = await MonitorService._get_mysql_version(instance, password)
        locks, waits = await MonitorService.get_locks(
            instance, password, instance.db_type, version_num=version_num
        )
        return {"locks": locks, "lock_waits": waits, "total": len(locks), "wait_count": len(waits)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ============================
# 死锁
# ============================

@router.get("/deadlocks")
async def get_deadlocks(
    instance_id: int = Query(..., description="实例ID"),
    limit: int = Query(5, description="返回数量"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    获取死锁信息
    基于 SHOW ENGINE INNODB STATUS 的 LATEST DETECTED DEADLOCK 段落解析
    """
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)
    if instance.db_type not in ("mysql",):
        raise HTTPException(status_code=400, detail="死锁监控仅支持 MySQL")

    try:
        version_num, _ = await MonitorService._get_mysql_version(instance, password)
        result = await MonitorService.get_deadlocks(
            instance, password, instance.db_type, version_num=version_num
        )
        return {"items": result[:limit], "total": len(result)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ============================
# 监控概览（汇总 + 快速检查）
# ============================

@router.get("/overview")
async def get_overview(
    instance_id: int = Query(..., description="实例ID"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    监控概览：汇总统计 + 快速检查
    一次性返回核心指标，无需切换 Tab
    """
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)

    version_num, version_str = await MonitorService._get_mysql_version(instance, password)

    stats_data = {}
    long_trans = []
    deadlocks = []

    try:
        if instance.db_type == "mysql":
            # 每个指标独立捕获异常，避免单项失败导致整体不可用
            try:
                stats_data = await MonitorService.get_mysql_stats(instance, password, version_num)
            except Exception as e:
                import logging
                logging.warning(f"获取 MySQL 统计信息失败: {e}")
                stats_data = {}

            try:
                long_trans = await MonitorService.get_mysql_transactions(instance, password, version_num, min_duration_sec=30)
            except Exception as e:
                import logging
                logging.warning(f"获取 MySQL 长事务失败: {e}")
                long_trans = []

            # deadlocks 已在 service 层降级为空列表，不会抛异常
            try:
                deadlocks = await MonitorService.get_mysql_deadlocks(instance, password, version_num)
            except Exception as e:
                import logging
                logging.warning(f"获取 MySQL 死锁信息失败: {e}")
                deadlocks = []

            try:
                processes = await MonitorService.get_mysql_processes(instance, password)
            except Exception as e:
                import logging
                logging.warning(f"获取 MySQL 进程失败: {e}")
                processes = []

            try:
                locks, lock_waits = await MonitorService.get_mysql_locks(instance, password, version_num)
            except Exception as e:
                import logging
                logging.warning(f"获取 MySQL 锁信息失败: {e}")
                locks, lock_waits = [], []

            stats = MonitorStats(
                instance_id=instance.id,
                instance_name=instance.name,
                db_type=instance.db_type,
                mysql_version=version_str,
                uptime_seconds=stats_data.get("uptime_seconds"),
                total_connections=stats_data.get("total_connections", 0),
                active_connections=stats_data.get("threads_connected", 0),
                max_connections=stats_data.get("max_connections", 100),
                threads_connected=stats_data.get("threads_connected", 0),
                threads_running=stats_data.get("threads_running", 0),
                threads_cached=stats_data.get("threads_cached", 0),
                open_tables=stats_data.get("open_tables", 0),
                slow_query_count=stats_data.get("slow_query_count", 0),
                long_transaction_count=len(long_trans),
                lock_count=len(locks),
                deadlock_count=len(deadlocks),
            )
            stats.connection_usage_pct = round(
                stats.active_connections / stats.max_connections * 100, 1
            ) if stats.max_connections > 0 else 0

            return MonitorOverviewResponse(
                stats=stats,
                recent_deadlocks=deadlocks,
                long_transactions=long_trans[:10],
            )

        elif instance.db_type == "postgresql":
            stats_data = await MonitorService.get_pg_processes(instance, password)
            locks, lock_waits = await MonitorService.get_pg_locks(instance, password)
            long_trans = await MonitorService.get_pg_transactions(instance, password, min_duration_sec=30)

            stats = MonitorStats(
                instance_id=instance.id,
                instance_name=instance.name,
                db_type=instance.db_type,
                total_connections=len(stats_data),
                active_connections=len([p for p in stats_data if p.command in ("active", "query")]),
                lock_count=len(locks),
                long_transaction_count=len(long_trans),
            )

            return MonitorOverviewResponse(
                stats=stats,
                recent_deadlocks=[],
                long_transactions=long_trans[:10],
            )

        else:
            return MonitorOverviewResponse(
                stats=MonitorStats(
                    instance_id=instance.id,
                    instance_name=instance.name,
                    db_type=instance.db_type,
                ),
                recent_deadlocks=[],
                long_transactions=[],
            )

    except Exception as e:
        import logging
        import traceback
        logging.error(f"监控概览 API 异常: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/trend")
async def get_trend(
    instance_id: int = Query(..., description="实例ID"),
    metric: str = Query("qps", description="指标语义名 (qps/connections/threads_running/slow_queries_rate/buffer_pool_hit_ratio/lock_waits/disk_used/up/host_cpu/host_iowait/host_mem/host_disk_used/host_disk_read/host_disk_write)"),
    range: str = Query("1h", description="时间范围 (1h/24h/7d)"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    指标历史趋势（数据来自 VictoriaMetrics，由 /metrics 采集链路写入）
    返回 [{timestamp: 秒, value: 数值}]，可直接喂给 ECharts 折线图
    """
    from services.vm_client import (
        VMClient, VMClientError, TREND_METRICS, RANGE_PRESETS, build_trend_promql,
    )
    import time as _time

    # 实例存在性 + 权限校验（复用现有逻辑，但趋势查询无需连接数据库实例）
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")
    if current_user.role != "admin":
        if not await PermissionService.check_instance_access(db, current_user.id, instance_id):
            raise HTTPException(status_code=403, detail="您没有权限访问此实例")

    if metric not in TREND_METRICS:
        raise HTTPException(status_code=400, detail=f"不支持的指标: {metric}，可选: {list(TREND_METRICS)}")
    if range not in RANGE_PRESETS:
        raise HTTPException(status_code=400, detail=f"不支持的时间范围: {range}，可选: {list(RANGE_PRESETS)}")

    offset, step = RANGE_PRESETS[range]
    end = _time.time()
    start = end - offset
    promql = build_trend_promql(metric, instance_id)

    try:
        series = await VMClient.query_range(promql, start=start, end=end, step=step)
    except VMClientError as e:
        # VM 不可用时降级为空曲线而不是 500，前端显示"暂无数据"
        import logging
        logging.warning(f"趋势查询降级（VM 不可用）: {e}")
        return {
            "instance_id": instance_id,
            "metric": metric,
            "range": range,
            "title": TREND_METRICS[metric]["title"],
            "unit": TREND_METRICS[metric]["unit"],
            "points": [],
            "degraded": True,
        }

    # 多 series 场景（理论上单实例单指标只有一条）合并取第一条
    points = []
    if series:
        for ts, val in series[0].get("values", []):
            try:
                points.append({"timestamp": float(ts), "value": float(val)})
            except (TypeError, ValueError):
                continue

    return {
        "instance_id": instance_id,
        "metric": metric,
        "range": range,
        "title": TREND_METRICS[metric]["title"],
        "unit": TREND_METRICS[metric]["unit"],
        "points": points,
        "degraded": False,
    }


@router.get("/vm-status")
async def get_vm_status(
    current_user: User = Depends(get_current_user),
):
    """VictoriaMetrics 采集链路健康状态（供前端提示）"""
    from services.vm_client import VMClient

    return {"available": await VMClient.is_available()}


@router.get("/diagnostics")
async def get_diagnostics(
    instance_id: int,
    current_user = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """MySQL 参数诊断调优"""
    from models.instance import DbInstance as DBInstance
    from services.mysql_diagnostics import MySQLParameterDiagnostics

    instance = await db.get(DBInstance, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")
    if current_user.role != "admin" and not await PermissionService.check_instance_access(
        db, current_user.id, instance_id
    ):
        raise HTTPException(status_code=403, detail="您没有权限访问此实例")

    password = InstanceService.get_decrypted_password(instance)
    if not password:
        raise HTTPException(status_code=400, detail="无法获取实例密码")

    try:
        executor = MySQLExecutor(instance)
        # 查询所有全局变量
        vars_result = await executor.execute_query(instance, password, "", "SHOW GLOBAL VARIABLES", fetch=True)
        rows = vars_result.get("rows", [])
        variables = {row.get("Variable_name", ""): str(row.get("Value", "") or "") for row in rows}

        # 查询关键状态变量
        status_result = await executor.execute_query(instance, password, "", "SHOW GLOBAL STATUS", fetch=True)
        status_rows = status_result.get("rows", [])
        status_vars = {row.get("Variable_name", ""): str(row.get("Value", "") or "") for row in status_rows}

        # 诊断
        diagnostics = MySQLParameterDiagnostics.diagnose(variables)

        # 计算综合评分（100分制）
        total_issues = len(diagnostics)
        critical = sum(1 for d in diagnostics if d.severity == "critical")
        warning = sum(1 for d in diagnostics if d.severity == "warning")
        info = sum(1 for d in diagnostics if d.severity == "info")
        score = max(0, 100 - critical * 15 - warning * 5 - info * 2)

        return {
            "score": score,
            "total_issues": total_issues,
            "critical": critical,
            "warning": warning,
            "info": info,
            "diagnostics": [
                {
                    "parameter": d.parameter,
                    "current_value": d.current_value,
                    "recommended_value": d.recommended_value,
                    "severity": d.severity,
                    "reason": d.reason,
                    "category": d.category,
                }
                for d in diagnostics
            ],
            "variables": variables,
            "status": status_vars,
        }
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"诊断失败: {e}")


