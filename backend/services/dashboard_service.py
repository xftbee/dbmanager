"""
监控大盘数据采集服务
采集 QPS/TPS/连接数/InnoDB 指标，用于 ECharts 图表展示
"""
import asyncio
import time
from typing import Any, Dict, List, Optional
from datetime import datetime
from models.connection import DbConnection
from schemas.dashboard import (
    DashboardMetrics, SystemMetrics, InnoDBMetrics,
    SlowQueryStats, QpsTpsData, MetricPoint, MetricSeries
)


# 内存中保存最近 60 个指标点（供图表使用）
_metrics_history: Dict[int, List[Dict]] = {}   # instance_id -> list of {ts, qps, tps, conn...}
_MAX_HISTORY = 60  # 保留最近 60 个点


class DashboardService:
    """监控大盘数据采集"""

    @staticmethod
    def _add_history(instance_id: int, data: Dict[str, Any]):
        """追加一条历史记录"""
        if instance_id not in _metrics_history:
            _metrics_history[instance_id] = []
        _metrics_history[instance_id].append(data)
        # 只保留最近 N 条
        if len(_metrics_history[instance_id]) > _MAX_HISTORY:
            _metrics_history[instance_id] = _metrics_history[instance_id][-_MAX_HISTORY:]

    @staticmethod
    def _get_history(instance_id: int) -> List[Dict[str, Any]]:
        return _metrics_history.get(instance_id, [])

    @staticmethod
    async def collect_mysql_metrics(
        conn: DbConnection,
        password: str,
        prev_status: Optional[Dict] = None,
        interval: float = 1.0,
    ) -> Dict[str, Any]:
        """
        采集 MySQL 实时指标
        如果传入 prev_status，则计算 QPS/TPS 等增量指标
        """
        import aiomysql

        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            db="information_schema", connect_timeout=5, charset='utf8mb4',
        )

        collected = {}
        try:
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                # 1. SHOW GLOBAL STATUS
                await cursor.execute("SHOW GLOBAL STATUS")
                status_rows = await cursor.fetchall()
                status = {r["Variable_name"]: r["Value"] for r in status_rows}

                # 2. 计算 QPS/TPS
                ts_now = datetime.now().isoformat()

                def _int(v, default=0):
                    try:
                        return int(v)
                    except Exception:
                        return default

                questions = _int(status.get("Questions", 0))
                com_select = _int(status.get("Com_select", 0))
                com_insert = _int(status.get("Com_insert", 0))
                com_update = _int(status.get("Com_update", 0))
                com_delete = _int(status.get("Com_delete", 0))
                com_commit = _int(status.get("Com_commit", 0))
                com_rollback = _int(status.get("Com_rollback", 0))

                qps = 0
                tps = 0
                if prev_status:
                    dt = interval or 1.0
                    qps = round((questions - prev_status.get("questions", questions)) / dt, 2)
                    tps = round(
                        ((com_commit + com_rollback) - prev_status.get("tps_base", 0)) / dt, 2
                    )

                # 3. 系统指标
                threads_running = _int(status.get("Threads_running", 0))
                threads_connected = _int(status.get("Threads_connected", 0))
                threads_cached = _int(status.get("Threads_cached", 0))
                max_used = _int(status.get("Max_used_connections", 0))
                aborted_connects = _int(status.get("Aborted_connects", 0))
                aborted_clients = _int(status.get("Aborted_clients", 0))
                connection_errors = _int(status.get("Connection_errors_accept", 0))

                # 4. InnoDB 指标
                innodb_buffer_pool_pages_total = _int(status.get("Innodb_buffer_pool_pages_total", 0))
                innodb_buffer_pool_pages_free = _int(status.get("Innodb_buffer_pool_pages_free", 0))
                innodb_buffer_pool_pages_data = _int(status.get("Innodb_buffer_pool_pages_data", 0))
                innodb_buffer_pool_size = _int(status.get("Innodb_buffer_pool_size", 0))
                used_pages = innodb_buffer_pool_pages_total - innodb_buffer_pool_pages_free
                buffer_pool_used = used_pages * (
                    innodb_buffer_pool_size // max(innodb_buffer_pool_pages_total, 1)
                )
                buffer_pool_pct = round(
                    buffer_pool_used / max(innodb_buffer_pool_size, 1) * 100, 2
                )

                innodb_data_read = _int(status.get("Innodb_data_read", 0))
                innodb_data_written = _int(status.get("Innodb_data_written", 0))
                innodb_log_written = _int(status.get("Innodb_log_written", 0))
                innodb_pending_log_writes = _int(status.get("Innodb_os_log_pending_writes", 0))
                innodb_row_lock_waits = _int(status.get("Innodb_row_lock_waits", 0))
                innodb_row_lock_time = _int(status.get("Innodb_row_lock_time", 0))
                innodb_deadlocks = _int(status.get("Innodb_deadlocks", 0))

                uptime = _int(status.get("Uptime", 0))

                # 5. 慢查询统计
                slow_query_count = _int(status.get("Slow_queries", 0))

                # 尝试获取平均查询时间（performance_schema）
                avg_query_time = 0.0
                avg_rows_examined = 0.0
                try:
                    await cursor.execute("""
                        SELECT AVG(timer_wait/1000000000) AS avg_ms,
                               AVG(rows_examined) AS avg_rows
                        FROM performance_schema.events_statements_summary_global_by_event_name
                        WHERE event_name LIKE 'statement/sql/%'
                    """)
                    row = await cursor.fetchone()
                    if row:
                        avg_query_time = float(row.get("avg_ms") or 0)
                        avg_rows_examined = float(row.get("avg_rows") or 0)
                except Exception:
                    pass

                # 组装结果
                collected = {
                    "timestamp": ts_now,
                    "uptime": uptime,
                    "qps": max(qps, 0),
                    "tps": max(tps, 0),
                    "com_select": com_select,
                    "com_insert": com_insert,
                    "com_update": com_update,
                    "com_delete": com_delete,
                    "questions": questions,
                    "system": {
                        "threads_running": threads_running,
                        "threads_connected": threads_connected,
                        "threads_cached": threads_cached,
                        "max_used_connections": max_used,
                        "connections_aborted": aborted_connects + aborted_clients,
                        "connection_errors": connection_errors,
                    },
                    "innodb": {
                        "buffer_pool_size": innodb_buffer_pool_size,
                        "buffer_pool_used": buffer_pool_used,
                        "buffer_pool_usage_pct": buffer_pool_pct,
                        "buffer_pool_pages_total": innodb_buffer_pool_pages_total,
                        "buffer_pool_pages_free": innodb_buffer_pool_pages_free,
                        "buffer_pool_pages_data": innodb_buffer_pool_pages_data,
                        "data_read": innodb_data_read,
                        "data_written": innodb_data_written,
                        "log_written": innodb_log_written,
                        "pending_log_writes": innodb_pending_log_writes,
                        "innodb_row_lock_waits": innodb_row_lock_waits,
                        "innodb_row_lock_time": innodb_row_lock_time,
                        "innodb_deadlocks": innodb_deadlocks,
                    },
                    "slow_stats": {
                        "total_count": slow_query_count,
                        "avg_query_time_ms": avg_query_time,
                        "avg_rows_examined": avg_rows_examined,
                    },
                    # 用于下次计算增量
                    "_prev": {
                        "questions": questions,
                        "tps_base": com_commit + com_rollback,
                    }
                }

                # 保存到历史
                DashboardService._add_history(conn.id, {
                    "timestamp": ts_now,
                    "qps": collected["qps"],
                    "tps": collected["tps"],
                    "threads_connected": threads_connected,
                    "threads_running": threads_running,
                    "slow_queries": slow_query_count,
                })

        finally:
            connection.close()

        return collected

    @staticmethod
    async def get_dashboard_metrics(
        conn: DbConnection,
        password: str,
        prev_status: Optional[Dict] = None,
    ) -> DashboardMetrics:
        """获取完整监控大盘数据"""
        raw = await DashboardService.collect_mysql_metrics(conn, password, prev_status)

        # 获取历史数据构建时间序列
        history = DashboardService._get_history(conn.id)

        def make_series(name: str, unit: str, key: str) -> MetricSeries:
            points = [
                MetricPoint(timestamp=h["timestamp"], value=h.get(key, 0))
                for h in history
            ]
            return MetricSeries(name=name, unit=unit, points=points)

        qps_tps = QpsTpsData(
            connections=make_series("连接数", "个", "threads_connected"),
            queries=make_series("QPS", "次/秒", "qps"),
            com_select=make_series("SELECT/s", "次/秒", "com_select_rate"),
            com_insert=make_series("INSERT/s", "次/秒", "com_insert_rate"),
            com_update=make_series("UPDATE/s", "次/秒", "com_update_rate"),
            com_delete=make_series("DELETE/s", "次/秒", "com_delete_rate"),
        )

        # 如果历史不足，补充空序列
        if not qps_tps.connections.points:
            empty = MetricSeries(name="暂无数据", unit="", points=[])
            qps_tps = QpsTpsData(
                connections=empty, queries=empty,
                com_select=empty, com_insert=empty,
                com_update=empty, com_delete=empty,
            )

        # 告警检查
        alerts = []
        sys = raw.get("system", {})
        innodb = raw.get("innodb", {})
        if sys.get("threads_connected", 0) > 100:
            alerts.append(f"⚠️ 活跃连接数过高: {sys['threads_connected']}")
        if innodb.get("innodb_deadlocks", 0) > 0:
            alerts.append(f"🔴 检测到 {innodb['innodb_deadlocks']} 个死锁！")
        if raw.get("slow_stats", {}).get("total_count", 0) > 1000:
            alerts.append(f"⚠️ 慢查询数量较多: {raw['slow_stats']['total_count']}")

        return DashboardMetrics(
            instance_id=conn.id,
            instance_name=conn.name,
            db_type="mysql",
            mysql_version=await DashboardService._get_version(conn, password),
            uptime_seconds=raw.get("uptime"),
            collected_at=raw.get("timestamp", datetime.now().isoformat()),
            system=SystemMetrics(**raw.get("system", {})),
            innodb=InnoDBMetrics(**raw.get("innodb", {})),
            slow_stats=SlowQueryStats(**raw.get("slow_stats", {})),
            qps_tps=qps_tps,
            alerts=alerts,
        )

    @staticmethod
    async def _get_version(conn: DbConnection, password: str) -> str:
        try:
            import aiomysql
            c = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=3, charset='utf8mb4',
            )
            async with c.cursor() as cursor:
                await cursor.execute("SELECT VERSION()")
                row = await cursor.fetchone()
            c.close()
            return row[0] if row else "unknown"
        except Exception:
            return "unknown"
