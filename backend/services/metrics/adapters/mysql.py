"""MySQL / TiDB / StarRocks / Doris 采集适配器。

M0 是把原 `services/metrics_exporter._collect_mysql()` 原样平移过来的：指标名、
取值口径、缓存策略、异常处理全部保持不变，只把「值写进 dict」这一步换成
「按 adapter EMITS 返回 dict」，便于 `/metrics` 输出逐行对比验证零行为变更。

为什么要单独建连接而不是复用 SQLAlchemy 池
------------------------------------------
1. 采集是 15~30s 一次的短任务，用池会把长连接挂在元数据库之外的目标库上；
2. 采集超时（METRICS_SCRAPE_TIMEOUT）需要能强制中断，池对象做不到干净丢弃；
3. 采集必须能在目标库不可达时快速失败（connect_timeout=5），不能继承业务池的
   重试与连接生命周期。
"""
import logging
import time
from typing import Any, Dict, Optional, Tuple

import aiomysql

from services.metrics.adapters.base import BaseAdapter

logger = logging.getLogger(__name__)

# 磁盘用量缓存 {instance_id: (timestamp, bytes)} —— information_schema 扫描较重，需缓存
_disk_cache: Dict[int, Tuple[float, int]] = {}
# 复制延迟缓存（SHOW SLAVE STATUS 在非从库上会报错，失败后短时间内不再重试）
_repl_cache: Dict[int, Tuple[float, Optional[float]]] = {}
_REPL_RETRY_INTERVAL = 300


def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


class MySQLAdapter(BaseAdapter):
    db_type = "mysql"

    EMITS: Tuple[str, ...] = (
        "dbm_uptime_seconds",
        "dbm_connections_current",
        "dbm_connections_running",
        "dbm_connections_max_used",
        "dbm_connections_limit",
        "dbm_questions_total",
        "dbm_slow_queries_total",
        "dbm_lock_waits_current",
        "dbm_open_tables",
        "dbm_innodb_buffer_pool_hit_ratio",
        "dbm_disk_used_bytes",
        "dbm_replication_delay_seconds",
    )

    @staticmethod
    async def collect(
        conn: Any,
        password: str,
        instance_id: int = 0,
        disk_ttl: int = 300,
    ) -> Dict[str, float]:
        """采集一次。instance_id 用于缓存键，缺省 0 时等价于不缓存跨实例。

        注意签名与基类不同（多两个可选参数）：缓存需要 instance_id 和 TTL，
        由 exporter 传入；基类约定的是「取到什么返回什么」，这里不冲突。
        """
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


def reset_caches() -> None:
    """清空进程内缓存（测试用）"""
    _disk_cache.clear()
    _repl_cache.clear()
