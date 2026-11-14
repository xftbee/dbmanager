"""
Prometheus 指标导出器（multi-target 模式）

设计要点
--------
1. DBManager 自身作为 exporter，而不是给每种数据库部署官方 exporter ——
   达梦 DM8 / OceanBase / StarRocks 等没有官方 exporter，自建可一次覆盖全部数据库类型，
   且复用已有的连接与适配逻辑。
2. 单次采集只建一次连接、批量查询，整体受 METRICS_SCRAPE_TIMEOUT 限制。
3. **采集失败绝不抛异常**：输出 `dbm_up 0` 并累加 `dbm_exporter_errors_total`，
   保证抓取端每次都能拿到合法响应，否则整批指标都会丢失。
4. 输出内容只含指标名与数值，严禁包含表名、SQL、实例密码等业务信息。
"""
import asyncio
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

import aiomysql

from models.connection import DbConnection
from services.host_metrics import HOST_HELP, is_local_host, sample_host_metrics

logger = logging.getLogger(__name__)

# 采集失败累计计数（进程内，重启归零，符合 counter 语义）
_error_counter: Dict[int, int] = {}
# 磁盘用量缓存 {instance_id: (timestamp, bytes)} —— information_schema 扫描较重，需缓存
_disk_cache: Dict[int, Tuple[float, int]] = {}
# 复制延迟缓存（SHOW SLAVE STATUS 在非从库上会报错，失败后短时间内不再重试）
_repl_cache: Dict[int, Tuple[float, Optional[float]]] = {}
_REPL_RETRY_INTERVAL = 300

# 指标说明（HELP 文本）
_HELP: Dict[str, str] = {
    "dbm_uptime_seconds": "数据库已运行时长（秒）",
    "dbm_connections_current": "当前连接数",
    "dbm_connections_running": "当前活跃（执行中）线程数",
    "dbm_connections_max_used": "历史最大同时连接数",
    "dbm_connections_limit": "最大允许连接数",
    "dbm_questions_total": "累计查询请求数",
    "dbm_slow_queries_total": "累计慢查询数",
    "dbm_lock_waits_current": "当前行锁等待数",
    "dbm_innodb_buffer_pool_hit_ratio": "InnoDB 缓冲池命中率（0-1）",
    "dbm_open_tables": "当前打开的表数量",
    "dbm_disk_used_bytes": "用户库数据+索引占用字节数",
    "dbm_replication_delay_seconds": "主从复制延迟（秒）",
}


def _escape_label(value: Any) -> str:
    """转义 Prometheus 标签值中的特殊字符"""
    s = str(value)
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


class MetricsExporter:
    """把各数据库实例的运行时指标渲染为 Prometheus 文本格式"""

    # ── MySQL 采集 ──────────────────────────────────────────────────

    @staticmethod
    async def _collect_mysql(
        conn: DbConnection,
        password: str,
        instance_id: int,
        disk_ttl: int,
    ) -> Dict[str, float]:
        connection = await aiomysql.connect(
            host=conn.host,
            port=conn.port,
            user=conn.username,
            password=password or "",
            connect_timeout=5,
            charset="utf8mb4",
            autocommit=True,
        )
        try:
            values: Dict[str, float] = {}
            async with connection.cursor() as cursor:
                # 1) 全局状态：一次性取全量后在 Python 侧过滤，避免多次往返
                await cursor.execute("SHOW GLOBAL STATUS")
                status_rows = await cursor.fetchall()
                status = {str(r[0]): r[1] for r in status_rows if r and len(r) >= 2}

                # 2) 全局变量（连接上限）
                await cursor.execute(
                    "SHOW GLOBAL VARIABLES WHERE Variable_name IN ('max_connections')"
                )
                var_rows = await cursor.fetchall()
                variables = {str(r[0]): r[1] for r in var_rows if r and len(r) >= 2}

                values["dbm_uptime_seconds"] = _num(status.get("Uptime"))
                values["dbm_connections_current"] = _num(status.get("Threads_connected"))
                values["dbm_connections_running"] = _num(status.get("Threads_running"))
                values["dbm_connections_max_used"] = _num(status.get("Max_used_connections"))
                values["dbm_connections_limit"] = _num(variables.get("max_connections"), 100.0)
                values["dbm_questions_total"] = _num(status.get("Questions"))
                values["dbm_slow_queries_total"] = _num(status.get("Slow_queries"))
                values["dbm_lock_waits_current"] = _num(
                    status.get("Innodb_row_lock_current_waits")
                )
                values["dbm_open_tables"] = _num(status.get("Open_tables"))

                # 3) 缓冲池命中率 = 1 - 物理读 / 逻辑读
                reads = _num(status.get("Innodb_buffer_pool_reads"))
                requests = _num(status.get("Innodb_buffer_pool_read_requests"))
                values["dbm_innodb_buffer_pool_hit_ratio"] = (
                    round(1.0 - reads / requests, 4) if requests > 0 else 1.0
                )

                # 4) 磁盘用量（带缓存，避免每次扫 information_schema）
                now = time.time()
                cached = _disk_cache.get(instance_id)
                if cached and now - cached[0] < disk_ttl:
                    values["dbm_disk_used_bytes"] = float(cached[1])
                else:
                    try:
                        await cursor.execute(
                            """
                            SELECT COALESCE(SUM(data_length + index_length), 0)
                            FROM information_schema.TABLES
                            WHERE table_schema NOT IN
                                  ('information_schema', 'performance_schema', 'mysql', 'sys')
                            """
                        )
                        row = await cursor.fetchone()
                        disk_bytes = int(row[0]) if row and row[0] is not None else 0
                        values["dbm_disk_used_bytes"] = float(disk_bytes)
                        _disk_cache[instance_id] = (now, disk_bytes)
                    except Exception as e:
                        logger.debug("磁盘用量查询失败 instance=%s: %s", instance_id, e)
                        if cached:
                            values["dbm_disk_used_bytes"] = float(cached[1])

                # 5) 主从延迟（非从库会报错，失败后 5 分钟内不再重试）
                now = time.time()
                repl_cached = _repl_cache.get(instance_id)
                if repl_cached and now - repl_cached[0] < _REPL_RETRY_INTERVAL:
                    if repl_cached[1] is not None:
                        values["dbm_replication_delay_seconds"] = float(repl_cached[1])
                else:
                    delay: Optional[float] = None
                    try:
                        await cursor.execute("SHOW SLAVE STATUS")
                        slave_row = await cursor.fetchone()
                        if slave_row and cursor.description:
                            cols = [d[0] for d in cursor.description]
                            if "Seconds_Behind_Master" in cols:
                                raw = slave_row[cols.index("Seconds_Behind_Master")]
                                if raw is not None:
                                    delay = float(raw)
                    except Exception:
                        delay = None
                    _repl_cache[instance_id] = (now, delay)
                    if delay is not None:
                        values["dbm_replication_delay_seconds"] = delay

            return values
        finally:
            try:
                connection.close()
            except Exception:
                pass

    # ── 渲染 ────────────────────────────────────────────────────────

    @staticmethod
    async def render(
        instance: DbConnection,
        password: str,
        instance_id: int,
        scrape_timeout: int = 5,
        disk_ttl: int = 300,
    ) -> str:
        """
        渲染为 Prometheus 文本格式（text/plain; version=0.0.4）。

        无论内部发生什么异常，本方法都会返回合法响应。
        """
        started = time.perf_counter()
        labels = (
            f'instance_id="{instance_id}",'
            f'instance_name="{_escape_label(instance.name)}",'
            f'db_type="{_escape_label(instance.db_type)}"'
        )

        values: Dict[str, float] = {}
        up = 1
        try:
            db_type = (instance.db_type or "").lower()
            if db_type == "mysql":
                values = await asyncio.wait_for(
                    MetricsExporter._collect_mysql(instance, password, instance_id, disk_ttl),
                    timeout=scrape_timeout,
                )
            elif db_type in ("tidb", "starrocks", "doris", "oceanbase"):
                # 后续扩展：均复用 MySQL 协议采集逻辑
                values = await asyncio.wait_for(
                    MetricsExporter._collect_mysql(instance, password, instance_id, disk_ttl),
                    timeout=scrape_timeout,
                )
            else:
                logger.debug("实例 %s 类型 %s 暂未实现指标采集", instance_id, db_type)
        except Exception as e:
            up = 0
            _error_counter[instance_id] = _error_counter.get(instance_id, 0) + 1
            logger.warning("实例 %s 采集失败: %s", instance_id, e)

        lines: List[str] = []

        def emit(name: str, mtype: str, help_text: str, value: Any) -> None:
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} {mtype}")
            lines.append(f"{name}{{{labels}}} {value}")

        emit("dbm_up", "gauge", "实例连通性，1=正常 0=不可达", up)
        emit(
            "dbm_scrape_duration_seconds",
            "gauge",
            "单次采集耗时（秒）",
            round(time.perf_counter() - started, 4),
        )
        emit(
            "dbm_exporter_errors_total",
            "counter",
            "采集失败累计次数",
            _error_counter.get(instance_id, 0),
        )

        for name, value in values.items():
            mtype = "counter" if name.endswith("_total") else "gauge"
            emit(name, mtype, _HELP.get(name, name), value)

        # ── 宿主机层指标（仅与 exporter 同机的实例）─────────────────
        # 远程实例不输出 dbm_host_*：没有 agent 就采不到，编一个 0 会污染基线告警。
        # 单独 try 包裹，主机采集失败绝不影响已经渲染好的 DB 指标。
        if is_local_host(getattr(instance, "host", None)):
            try:
                for name, value in sample_host_metrics().items():
                    emit(name, "gauge", HOST_HELP.get(name, name), value)
            except Exception as e:  # noqa: BLE001
                logger.debug("宿主机指标渲染失败 instance=%s: %s", instance_id, e)

        return "\n".join(lines) + "\n"
