"""MySQL / TiDB / StarRocks / Doris / OceanBase(MySQL 模式) 采集适配器。

M0 是把原 `services/metrics_exporter._collect_mysql()` 原样平移过来的，用来做零变更
验证。M1 在此之上按《METRIC-CATALOG-PLAN.md》第四节对齐阿里云 RDS 补齐了 24 个标准
指标与 12 个原生指标。

为什么要单独建连接而不是复用 SQLAlchemy 池
------------------------------------------
1. 采集是 15~30s 一次的短任务，用池会把长连接挂在元数据库之外的目标库上；
2. 采集超时（METRICS_SCRAPE_TIMEOUT）需要能强制中断，池对象做不到干净丢弃；
3. 采集必须能在目标库不可达时快速失败（connect_timeout=5），不能继承业务池的
   重试与连接生命周期。

「取不到」不等于「等于 0」
-------------------------
M0 的写法是 `_num(status.get("X"))`，缺值补 0。在 MySQL 上所有状态变量都存在，
所以看不出问题；但同一份代码被 StarRocks / Doris / TiDB 复用时，它们的
`SHOW GLOBAL STATUS` 里根本没有 `Innodb_*`，补 0 会让「缓冲池命中率 = 0%」这种
结论进到健康分和告警里 —— 比不显示更糟。

M1 统一改成 `_s()` 返回 Optional：取不到就**不输出该 series**，下游按「无数据」
处理。这是整个 M1 里最重要的一条改动，比多采 30 个指标重要。
"""
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

import aiomysql

from services.metrics.adapters.base import BaseAdapter, SeriesKey, labeled

logger = logging.getLogger(__name__)

# 磁盘用量缓存 {instance_id: (timestamp, bytes)} —— information_schema 扫描较重，需缓存
_disk_cache: Dict[int, Tuple[float, int]] = {}
# 复制延迟缓存（SHOW SLAVE STATUS 在非从库上会报错，失败后短时间内不再重试）
_repl_cache: Dict[int, Tuple[float, Optional[float]]] = {}
# binlog 占用缓存（SHOW BINARY LOGS 在文件多时较慢）
_binlog_cache: Dict[int, Tuple[float, int]] = {}
# 平均响应耗时缓存（performance_schema 汇总表行数多，且该值是累计均值，变化很慢）
_latency_cache: Dict[int, Tuple[float, float]] = {}
_REPL_RETRY_INTERVAL = 300


def _s(status: Dict[str, Any], key: str) -> Optional[float]:
    """从 SHOW GLOBAL STATUS 取一个数值。**缺失返回 None 而不是 0**。

    这是与 M0 的关键区别：0 是「确定了是这个值」，None 是「没测到」。
    前者可以进健康分、可以被告警，后者必须被跳过。
    """
    value = status.get(key)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _ratio(numerator: Optional[float], denominator: Optional[float],
           digits: int = 4) -> Optional[float]:
    """安全算比值。分母为 0 或任一值缺失时返回 None（不输出，而不是输出 0）。"""
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return round(numerator / denominator, digits)


def _pct(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
    """百分比（保留两位小数，上限 100）。"""
    value = _ratio(numerator, denominator, 6)
    if value is None:
        return None
    return round(min(value * 100.0, 100.0), 2)


def _flag(value: Any) -> Optional[float]:
    """把 `SHOW GLOBAL VARIABLES` 里的布尔量转成 0/1。缺失返回 None。

    MySQL 的布尔变量在不同版本/不同变量上可能是 `ON`/`OFF`、`1`/`0`、
    也可能是 `TRUE`/`FALSE`。只认 `ON` 会让 `super_read_only=1` 被误判成关闭 ——
    而这一项正是「游离节点是否可写」的判据，判错就等于把危险状态报成正常。
    """
    if value is None:
        return None
    return 1.0 if str(value).strip().upper() in ("ON", "1", "TRUE") else 0.0


class MySQLAdapter(BaseAdapter):
    db_type = "mysql"

    EMITS: Tuple[str, ...] = (
        # M0 已有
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
        # M1 标准层
        "dbm_conn_errors_total",
        "dbm_threads_cached",
        "dbm_threads_created_total",
        "dbm_commit_total",
        "dbm_rollback_total",
        "dbm_queries_read_total",
        "dbm_queries_write_total",
        "dbm_full_scan_total",
        "dbm_query_latency_avg_seconds",
        "dbm_slow_query_ratio",
        "dbm_cache_hit_ratio",
        "dbm_cache_dirty_pct",
        "dbm_cache_used_bytes",
        "dbm_tmp_disk_pct",
        "dbm_sort_disk_pct",
        "dbm_table_cache_hit_ratio",
        "dbm_lock_wait_seconds_total",
        "dbm_lock_wait_avg_seconds",
        "dbm_deadlocks_total",
        "dbm_log_waits_total",
        "dbm_rollback_ratio",
        "dbm_repl_thread_up",
        "dbm_binlog_bytes",
        "dbm_disk_used_pct",
        # M1 原生层
        "dbm_mysql_innodb_data_read_bytes_total",
        "dbm_mysql_innodb_data_written_bytes_total",
        "dbm_mysql_innodb_buffer_pages_free",
        "dbm_mysql_innodb_buffer_pages_dirty",
        "dbm_mysql_handler_read_rnd_next_total",
        "dbm_mysql_com_select_total",
        "dbm_mysql_com_insert_total",
        "dbm_mysql_com_update_total",
        "dbm_mysql_com_delete_total",
        "dbm_mysql_table_locks_waited_total",
        "dbm_mysql_open_files",
        "dbm_mysql_innodb_history_list_length",
        # MGR 层
        "dbm_mysql_mgr_is_member",
        "dbm_mysql_mgr_members_online",
        "dbm_mysql_mgr_view_size",
        "dbm_mysql_mgr_majority_ok",
        "dbm_mysql_mgr_member_up",
        "dbm_mysql_mgr_queue_transactions",
        "dbm_mysql_mgr_applier_queue",
        "dbm_mysql_mgr_conflicts_total",
        "dbm_mysql_mgr_local_rollback_total",
        "dbm_mysql_mgr_view_id",
        "dbm_mysql_super_read_only",
    )

    @staticmethod
    async def collect(
        conn: Any,
        password: str,
        instance_id: int = 0,
        disk_ttl: int = 300,
    ) -> Dict[SeriesKey, float]:
        """采集一次。instance_id 用于缓存键，缺省 0 时等价于不缓存跨实例。"""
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
            values: Dict[SeriesKey, float] = {}
            async with connection.cursor() as cursor:
                # 1) 全局状态与变量：各取一次全量后在 Python 侧过滤，避免多次往返。
                #    SHOW GLOBAL VARIABLES 全量约 500 行，比原来 IN (...) 多取一些，
                #    但少一次往返，且新增指标不需要再改 SQL。
                await cursor.execute("SHOW GLOBAL STATUS")
                status = {str(r[0]): r[1] for r in await cursor.fetchall() if r and len(r) >= 2}
                await cursor.execute("SHOW GLOBAL VARIABLES")
                variables = {str(r[0]): r[1] for r in await cursor.fetchall() if r and len(r) >= 2}

                db_type = (getattr(conn, "db_type", "") or "").lower()
                _collect_basic(values, status, variables)
                _collect_derived(values, status, variables)
                _collect_native(values, status, db_type)
                await _collect_innodb_metrics(cursor, values, status, db_type)

                await _collect_disk(cursor, values, conn, instance_id, disk_ttl, variables)
                await _collect_replication(cursor, values, instance_id)
                await _collect_binlog(cursor, values, instance_id, disk_ttl)
                await _collect_latency(cursor, values, instance_id, disk_ttl)
                await _collect_mgr(cursor, values, db_type)

                # super_read_only 是所有 MySQL 都有的变量，不属于 MGR 专属；
                # 之所以在这里采，是因为「脱离集群却仍可写」这一最危险的状态
                # 只能由它和 dbm_mysql_mgr_is_member 组合判定。
                if db_type == "mysql":
                    sro = _flag(variables.get("super_read_only"))
                    if sro is not None:
                        values["dbm_mysql_super_read_only"] = sro

            return values
        finally:
            try:
                connection.close()
            except Exception:
                pass


def _collect_basic(values: Dict[SeriesKey, float], status: Dict[str, Any],
                   variables: Dict[str, Any]) -> None:
    """直接映射类指标：状态变量 → 指标，一比一或一比多。"""
    direct = {
        "dbm_uptime_seconds": "Uptime",
        "dbm_connections_current": "Threads_connected",
        "dbm_connections_running": "Threads_running",
        "dbm_connections_max_used": "Max_used_connections",
        "dbm_questions_total": "Questions",
        "dbm_slow_queries_total": "Slow_queries",
        "dbm_lock_waits_current": "Innodb_row_lock_current_waits",
        "dbm_open_tables": "Open_tables",
        "dbm_threads_cached": "Threads_cached",
        "dbm_threads_created_total": "Threads_created",
        "dbm_commit_total": "Com_commit",
        "dbm_rollback_total": "Com_rollback",
        "dbm_queries_read_total": "Com_select",
        "dbm_full_scan_total": "Select_scan",
        "dbm_deadlocks_total": "Innodb_deadlocks",
        "dbm_log_waits_total": "Innodb_log_waits",
    }
    for name, key in direct.items():
        value = _s(status, key)
        if value is not None:
            values[name] = value

    limit = variables.get("max_connections")
    if limit is not None:
        try:
            values["dbm_connections_limit"] = float(limit)
        except (TypeError, ValueError):
            pass

    # 连接失败拆两类：被 max_connections 拒绝 vs 握手阶段断开。
    # 两者混成一个数会让「客户端重试风暴」和「服务端拒绝」无法区分。
    rejected = _s(status, "Connection_errors_max_connections")
    if rejected is not None:
        values[labeled("dbm_conn_errors_total", type="max_connect")] = rejected
    aborted = _s(status, "Aborted_connects")
    if aborted is not None:
        values[labeled("dbm_conn_errors_total", type="aborted")] = aborted

    # 写类语句 = insert + update + delete + replace。replace 单列出来容易被漏。
    parts = [_s(status, "Com_insert"), _s(status, "Com_update"),
             _s(status, "Com_delete"), _s(status, "Com_replace")]
    present = [p for p in parts if p is not None]
    if present:
        values["dbm_queries_write_total"] = sum(present)

    # 行锁累计等待时长：引擎给的是毫秒，统一折算成秒（单位混乱是看板误读的常见来源）
    lock_time_ms = _s(status, "Innodb_row_lock_time")
    if lock_time_ms is not None:
        values["dbm_lock_wait_seconds_total"] = round(lock_time_ms / 1000.0, 3)


def _collect_native(values: Dict[SeriesKey, float], status: Dict[str, Any],
                    db_type: str) -> None:
    """MySQL 原生层 12 项。**只在 db_type == mysql 时输出**。

    同一个 adapter 被 TiDB / StarRocks / Doris / OceanBase 复用（都是 MySQL 协议），
    但它们的状态变量差异很大。这里若不加 gate，StarRocks 上真取到 Com_select 时
    就会输出 `dbm_mysql_com_select_total` —— 指标名里的 mysql 从此不再是事实，
    下游按名字过滤的逻辑全部失效。

    gate 的代价是：StarRocks 的 Com_select 在原生层看不到。这是有意的取舍 ——
    宁可少一个数字，不要一个标签错误的数字。它们走标准层 `dbm_queries_read_total`。
    """
    if db_type != "mysql":
        return
    direct = {
        "dbm_mysql_com_select_total": "Com_select",
        "dbm_mysql_com_insert_total": "Com_insert",
        "dbm_mysql_com_update_total": "Com_update",
        "dbm_mysql_com_delete_total": "Com_delete",
        "dbm_mysql_handler_read_rnd_next_total": "Handler_read_rnd_next",
        "dbm_mysql_table_locks_waited_total": "Table_locks_waited",
        "dbm_mysql_open_files": "Open_files",
        "dbm_mysql_innodb_data_read_bytes_total": "Innodb_data_read",
        "dbm_mysql_innodb_data_written_bytes_total": "Innodb_data_written",
        "dbm_mysql_innodb_buffer_pages_free": "Innodb_buffer_pool_pages_free",
        "dbm_mysql_innodb_buffer_pages_dirty": "Innodb_buffer_pool_pages_dirty",
    }
    for name, key in direct.items():
        value = _s(status, key)
        if value is not None:
            values[name] = value


def _collect_derived(values: Dict[SeriesKey, float], status: Dict[str, Any],
                     variables: Dict[str, Any]) -> None:
    """由原始计数器折算的比率类指标。任何一个输入缺失就整条不输出。"""
    reads = _s(status, "Innodb_buffer_pool_reads")
    requests = _s(status, "Innodb_buffer_pool_read_requests")
    hit = None
    if requests is not None and requests > 0 and reads is not None:
        hit = round(1.0 - reads / requests, 4)
        values["dbm_innodb_buffer_pool_hit_ratio"] = hit
        # 标准名与历史名同值并存一个版本，便于前端逐步迁移
        values["dbm_cache_hit_ratio"] = hit

    pages_total = _s(status, "Innodb_buffer_pool_pages_total")
    pages_dirty = _s(status, "Innodb_buffer_pool_pages_dirty")
    dirty = _pct(pages_dirty, pages_total)
    if dirty is not None:
        values["dbm_cache_dirty_pct"] = dirty

    pages_data = _s(status, "Innodb_buffer_pool_pages_data")
    page_size = variables.get("innodb_page_size")
    try:
        page_bytes = float(page_size) if page_size is not None else 16384.0
    except (TypeError, ValueError):
        page_bytes = 16384.0
    if pages_data is not None:
        values["dbm_cache_used_bytes"] = pages_data * page_bytes

    tmp_disk = _pct(_s(status, "Created_tmp_disk_tables"), _s(status, "Created_tmp_tables"))
    if tmp_disk is not None:
        values["dbm_tmp_disk_pct"] = tmp_disk

    # 磁盘排序占比：MySQL 没有「磁盘排序次数」这个计数器，只能用
    # Sort_merge_passes（每一轮归并意味着落了一次盘）/ (Sort_scan + Sort_range)。
    # 这是近似口径，写进 note 让读者知道别拿它和云厂商的数值逐位对比。
    merge_passes = _s(status, "Sort_merge_passes")
    sort_ops = None
    scan, rng = _s(status, "Sort_scan"), _s(status, "Sort_range")
    if scan is not None or rng is not None:
        sort_ops = (scan or 0.0) + (rng or 0.0)
    if merge_passes is not None and sort_ops:
        values["dbm_sort_disk_pct"] = round(min(merge_passes / sort_ops * 100.0, 100.0), 2)

    hits = _s(status, "Table_open_cache_hits")
    misses = _s(status, "Table_open_cache_misses")
    if hits is not None and misses is not None:
        table_hit = _ratio(hits, hits + misses)
        if table_hit is not None:
            values["dbm_table_cache_hit_ratio"] = table_hit

    slow_ratio = _ratio(_s(status, "Slow_queries"), _s(status, "Questions"))
    if slow_ratio is not None:
        values["dbm_slow_query_ratio"] = slow_ratio

    commit = _s(status, "Com_commit")
    rollback = _s(status, "Com_rollback")
    if commit is not None and rollback is not None:
        ratio = _ratio(rollback, commit + rollback)
        if ratio is not None:
            values["dbm_rollback_ratio"] = ratio

    lock_waits = _s(status, "Innodb_row_lock_waits")
    lock_time = _s(status, "Innodb_row_lock_time")
    # 优先用引擎直接给出的均值（Innodb_row_lock_time_avg，单位毫秒）。
    # 自己算一遍只在这台库没有该变量时才发生，两条路径的口径必须一致。
    avg_ms = _s(status, "Innodb_row_lock_time_avg")
    if avg_ms is not None:
        values["dbm_lock_wait_avg_seconds"] = round(avg_ms / 1000.0, 4)
    elif lock_waits is not None and lock_waits > 0 and lock_time is not None:
        values["dbm_lock_wait_avg_seconds"] = round(lock_time / lock_waits / 1000.0, 4)


async def _collect_innodb_metrics(cursor: Any, values: Dict[SeriesKey, float],
                                  status: Dict[str, Any], db_type: str) -> None:
    """从 information_schema.INNODB_METRICS 补齐 SHOW STATUS 里没有的两项。

    MySQL 8.4 清理掉了大量 InnoDB 状态变量：`Innodb_deadlocks` 与
    `Innodb_history_list_length` 在 8.4 上 SHOW GLOBAL STATUS 已经查不到，
    换成了 `INNODB_METRICS` 的 `lock_deadlocks` / `trx_rseg_history_len`。

    只在 status 缺项时才查（5.7/8.0 有 status 变量，省一次往返）。
    """
    need = []
    if _s(status, "Innodb_deadlocks") is None:
        need.append("lock_deadlocks")
    if _s(status, "Innodb_history_list_length") is None:
        need.append("trx_rseg_history_len")
    if not need:
        return
    placeholders = ",".join(["%s"] * len(need))
    try:
        await cursor.execute(
            f"SELECT NAME, COUNT FROM information_schema.INNODB_METRICS "
            f"WHERE NAME IN ({placeholders})",
            tuple(need),
        )
        for name, count in await cursor.fetchall():
            if name == "lock_deadlocks":
                values.setdefault("dbm_deadlocks_total", float(count))
            elif name == "trx_rseg_history_len" and db_type == "mysql":
                # 原生层，同样只在 MySQL 上输出（见 _collect_native 的说明）
                values.setdefault("dbm_mysql_innodb_history_list_length", float(count))
    except Exception as e:  # noqa: BLE001
        logger.debug("INNODB_METRICS 查询失败: %s", e)


async def _collect_disk(cursor: Any, values: Dict[SeriesKey, float], conn: Any,
                        instance_id: int, disk_ttl: int,
                        variables: Dict[str, Any]) -> None:
    """磁盘用量与使用率。

    两个口径必须分开：
    - `dbm_disk_used_bytes` = 用户库数据量（information_schema 汇总），判「数据增长」；
    - `dbm_disk_used_pct`   = 数据目录所在磁盘的使用率，判「还剩多少空间」。

    M0 只有前者，健康分却拿它当容量分——2GB 的小库永远满分，50GB 但磁盘只剩 10%
    的大库也满分。后者才是云厂商「磁盘使用率」的口径。

    使用率需要本地查看磁盘，所以只在实例与 exporter 同机时输出：远程实例的
    datadir 路径在本机不存在，拿本机磁盘去算会得到完全无关的数字。
    """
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

    from services.host_metrics import is_local_host

    if not is_local_host(getattr(conn, "host", None)):
        return
    try:
        import psutil

        datadir = variables.get("datadir")
        if datadir:
            usage = psutil.disk_usage(str(datadir))
            values["dbm_disk_used_pct"] = round(usage.percent, 2)
    except Exception as e:  # noqa: BLE001
        logger.debug("磁盘使用率采集失败 instance=%s: %s", instance_id, e)


async def _collect_replication(cursor: Any, values: Dict[SeriesKey, float],
                              instance_id: int) -> None:
    """主从延迟与复制线程状态。

    非从库**不输出**任何复制 series（而不是输出 0/1）：主库没有 io/sql 线程，
    输出 `repl_thread_up=0` 会让所有主库永久处于「复制故障」状态。
    """
    now = time.time()
    repl_cached = _repl_cache.get(instance_id)
    if repl_cached and now - repl_cached[0] < _REPL_RETRY_INTERVAL:
        if repl_cached[1] is not None:
            values["dbm_replication_delay_seconds"] = float(repl_cached[1])
        return

    delay: Optional[float] = None
    # MySQL 8.0.22 起 `SHOW SLAVE STATUS` 标为弃用（8.0.42 会回一条 Warning），
    # 9.x 可能直接移除；`SHOW REPLICA STATUS` 是替代写法，但 5.7 与部分分支没有。
    # 两套列名也不同（Replica_IO_Running / Slave_IO_Running），所以逐个试。
    stmts = (
        ("SHOW REPLICA STATUS", ("Replica_IO_Running", "Replica_SQL_Running")),
        ("SHOW SLAVE STATUS", ("Slave_IO_Running", "Slave_SQL_Running")),
    )
    record: Optional[Dict[str, Any]] = None
    thread_fields: Tuple[str, ...] = ()
    for sql, fields in stmts:
        try:
            await cursor.execute(sql)
            row = await cursor.fetchone()
            if row and cursor.description:
                cols = [d[0] for d in cursor.description]
                record = dict(zip(cols, row))
                thread_fields = fields
                break
        except Exception:  # noqa: BLE001  5.7 / MariaDB 不认新语法
            continue

    if record is not None:
        raw = record.get("Seconds_Behind_Master")
        if raw is None:
            raw = record.get("Seconds_Behind_Source")
        if raw is not None:
            delay = float(raw)
        # 线程状态只有在确认是从库（有 IO/SQL 线程字段）时才输出
        for thread, field in zip(("io", "sql"), thread_fields):
            state = record.get(field)
            if state is not None:
                values[labeled("dbm_repl_thread_up", thread=thread)] = (
                    1.0 if str(state).strip().lower() == "yes" else 0.0
                )
    _repl_cache[instance_id] = (now, delay)
    if delay is not None:
        values["dbm_replication_delay_seconds"] = delay


async def _collect_mgr(cursor: Any, values: Dict[SeriesKey, float], db_type: str) -> None:
    """MGR（组复制）成员状态与认证队列。

    为什么不能复用 `_collect_replication`
    ------------------------------------
    MGR 节点上 `SHOW REPLICA STATUS` / `SHOW SLAVE STATUS` 都返回**空集**
    （组复制用的是自己的 applier 通道，不出现在传统主从视图里）。
    实测 3 节点 MGR 集群：传统口径下一项复制指标都采不到，健康分的「复制」
    维度直接无从计算 —— 不是报警失败，是整个维度在平台上不存在。

    如何判断「这台是不是 MGR 节点」
    ------------------------------
    只看 `performance_schema.replication_group_members` 的行数，实测三种形态：

    | 实例 | 返回 |
    |---|---|
    | 普通 MySQL（8.0/8.4，未配组复制） | **0 行** |
    | MGR 节点，组复制已启动 | N 行，MEMBER_HOST 有值 |
    | MGR 节点，组复制未启动（游离） | **1 行，MEMBER_HOST 为 NULL** |

    所以「空集 = 不是 MGR」是安全的：普通 MySQL 不会被画上 MGR 图，
    也不会触发「游离节点」告警。而游离的 MGR 节点有那一行 NULL 占位，
    正好被识别为「是 MGR 但不在组里」—— 这正是最需要告警的状态。

    认证队列只在视图有效（total > 0）时采：游离节点上
    `replication_group_member_stats` 会留着上一次的值，输出它等于用一个陈旧的
    队列深度去描述一台已经不在组里的机器。
    """
    if db_type != "mysql":
        return
    try:
        await cursor.execute(
            "SELECT MEMBER_ID, MEMBER_HOST, MEMBER_STATE, MEMBER_ROLE "
            "FROM performance_schema.replication_group_members"
        )
        members = await cursor.fetchall()
    except Exception:  # noqa: BLE001  5.7 无该表，或账号无 performance_schema 权限
        return
    if not members:
        return  # 不是 MGR 节点：一条都不输出

    online = 0
    total = 0
    my_online = False
    my_uuid = ""
    try:
        await cursor.execute("SELECT @@server_uuid")
        row = await cursor.fetchone()
        my_uuid = str(row[0]) if row else ""
    except Exception:  # noqa: BLE001
        pass

    for row in members:
        member_id = str(row[0] or "")
        host = row[1]
        state = str(row[2] or "").strip().upper()
        role = str(row[3] or "").strip().upper() or "UNKNOWN"
        if not host:
            # 游离节点的 NULL 占位行：不是真实成员，不计入 total
            continue
        total += 1
        is_up = state == "ONLINE"
        if is_up:
            online += 1
            if my_uuid and member_id == my_uuid:
                my_online = True
        values[labeled("dbm_mysql_mgr_member_up", member=str(host), role=role)] = (
            1.0 if is_up else 0.0
        )

    # 多数派：floor(total/2) + 1。total==1 时 1 票即多数派 —— 对应 force_members
    # 之后「单成员组」的真实语义，MGR 此时确实允许写入。
    quorum = total // 2 + 1 if total else 1
    values["dbm_mysql_mgr_view_size"] = float(total)
    values["dbm_mysql_mgr_members_online"] = float(online)
    values["dbm_mysql_mgr_is_member"] = 1.0 if my_online else 0.0
    values["dbm_mysql_mgr_majority_ok"] = 1.0 if total and online >= quorum else 0.0

    if not total:
        return  # 视图里没有真实成员 → 不采认证队列（避免用到陈旧值）

    try:
        await cursor.execute(
            "SELECT VIEW_ID, COUNT_TRANSACTIONS_IN_QUEUE, COUNT_CONFLICTS_DETECTED, "
            "COUNT_TRANSACTIONS_REMOTE_IN_APPLIER_QUEUE, "
            "COUNT_TRANSACTIONS_LOCAL_ROLLBACK "
            "FROM performance_schema.replication_group_member_stats "
            "WHERE CHANNEL_NAME='group_replication_applier'"
        )
        stats = await cursor.fetchone()
    except Exception:  # noqa: BLE001
        stats = None
    if stats and len(stats) >= 5:
        for name, raw in (
            ("dbm_mysql_mgr_view_id", stats[0]),
            ("dbm_mysql_mgr_queue_transactions", stats[1]),
            ("dbm_mysql_mgr_conflicts_total", stats[2]),
            ("dbm_mysql_mgr_applier_queue", stats[3]),
            ("dbm_mysql_mgr_local_rollback_total", stats[4]),
        ):
            if raw is None:
                continue
            try:
                values[name] = float(raw)
            except (TypeError, ValueError):
                continue


async def _collect_binlog(cursor: Any, values: Dict[SeriesKey, float],
                          instance_id: int, disk_ttl: int) -> None:
    """binlog 磁盘占用。

    没有提供「生成量」counter：MySQL 不暴露 binlog 写入字节的累计量，
    用文件总量差分估算会被 purge 打断（总量会下降），算出来的 rate 是负的。
    与其编一个会跳变的值，不如只给占用，生成量在查询侧用 delta 加 clamp 处理。
    """
    now = time.time()
    cached = _binlog_cache.get(instance_id)
    if cached and now - cached[0] < disk_ttl:
        values["dbm_binlog_bytes"] = float(cached[1])
        return
    try:
        await cursor.execute("SHOW BINARY LOGS")
        rows = await cursor.fetchall()
        total = 0
        for row in rows:
            if row and len(row) >= 2 and row[1] is not None:
                total += int(row[1])
        values["dbm_binlog_bytes"] = float(total)
        _binlog_cache[instance_id] = (now, total)
    except Exception as e:
        # 未开 binlog / 账号无 REPLICATION CLIENT 权限都会走到这里
        logger.debug("binlog 占用查询失败 instance=%s: %s", instance_id, e)


async def _collect_latency(cursor: Any, values: Dict[SeriesKey, float],
                           instance_id: int, disk_ttl: int) -> None:
    """语句平均响应耗时（performance_schema 累计平均）。

    不用分位数：MySQL 8.0 的 histogram 表在生产上开销明显，而且 5.7 没有。
    P_S 未开启时（performance_schema=OFF）整条跳过。
    """
    now = time.time()
    cached = _latency_cache.get(instance_id)
    if cached and now - cached[0] < disk_ttl:
        values["dbm_query_latency_avg_seconds"] = cached[1]
        return
    try:
        await cursor.execute(
            """
            SELECT SUM(SUM_TIMER_WAIT) / NULLIF(SUM(COUNT_STAR), 0) / 1000000000000
            FROM performance_schema.events_statements_summary_global_by_event_name
            WHERE EVENT_NAME LIKE 'statement/sql/%'
            """
        )
        row = await cursor.fetchone()
        if row and row[0] is not None:
            avg = round(float(row[0]), 6)
            values["dbm_query_latency_avg_seconds"] = avg
            _latency_cache[instance_id] = (now, avg)
    except Exception as e:
        logger.debug("平均响应耗时查询失败 instance=%s: %s", instance_id, e)


def reset_caches() -> None:
    """清空进程内缓存（测试用）"""
    _disk_cache.clear()
    _repl_cache.clear()
    _binlog_cache.clear()
    _latency_cache.clear()
