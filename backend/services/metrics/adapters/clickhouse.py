"""ClickHouse 采集适配器（M6）。

走 HTTP 接口（8123 / TLS 8443），不引第三方驱动
-----------------------------------------------
平台其余 ClickHouse 链路（`ClickHouseExecutor`）也是走 HTTP，这里保持一致：
`aiohttp` 已经是依赖，加一个 `clickhouse-connect` 只会多一份连接池与版本兼容负担。

实例端口可能填的是原生协议端口
------------------------------
很多人按习惯把实例端口填成 9000（原生 TCP）或 9440（原生 TLS）。HTTP 接口在
8123 / 8443，**同一台机器上并不通用**。所以这里做端口映射：9000→8123、
9440→8443（后者用 https），其它端口原样使用。这样「填了 9000 也能采到」，
比让用户自己去查文档更容易对上。

三个源的语义不能混
------------------
- `system.metrics`：瞬时值（Query = 正在跑的查询数）
- `system.events`：累计计数器（Query / SelectQuery / InsertQuery / QueryTimeMicroseconds）
- `system.asynchronous_metrics`：后台定期算出的值（Uptime / MemoryTracking）

把 `system.metrics.Query` 当 counter 算 rate 会得到负值；把 `system.events.Query`
当瞬时值画图会画出一条永远上涨的线。所以 `dbm_questions_total` 只从 events 取。

`system.query_log` 可关闭
------------------------
慢查询数与错误率只能从这个表的时间窗口里数。它默认可能没开（`<query_log>` 未配置），
此时整组指标**不输出**，而不是输出 0 —— 0 会被读成「一切正常」。
"""
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from services.metrics.adapters.base import BaseAdapter, SeriesKey

logger = logging.getLogger(__name__)

#: 慢查询窗口（秒）与阈值（毫秒），与 specs/clickhouse.py 保持一致
QUERY_LOG_WINDOW_SECONDS = 300
SLOW_QUERY_MS = 1000

_METRIC_NAMES = (
    "Query",
    "Merge",
    "PartMutation",
    "OpenTable",
    # CH 25 起 `OpenTable` 被移除，改成 `AttachedTable`（已挂载到内存的表对象数）。
    # 26.11 实测：system.metrics 里已没有 OpenTable，只有 AttachedTable。
    "AttachedTable",
    "ContextLockWait",
    "DelayedInserts",
    # 25 起 MemoryTracking 从 asynchronous_metrics 挪到了 metrics
    "MemoryTracking",
    "TCPConnection",
    "HTTPConnection",
    "MySQLConnection",
    "PostgreSQLConnection",
    "InterserverConnection",
)

_EVENT_NAMES = (
    "Query",
    "SelectQuery",
    "InsertQuery",
    "FailedQuery",
    "QueryTimeMicroseconds",
    "MarkCacheHits",
    "MarkCacheMisses",
)


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _ratio(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def _http_base(instance: Any) -> Tuple[str, str]:
    """返回 (base_url, database)。端口按 9000→8123 / 9440→8443 映射。"""
    host = getattr(instance, "host", None) or "127.0.0.1"
    port = int(getattr(instance, "port", None) or 8123)
    scheme = "http"
    if port == 9000:
        port = 8123
    elif port == 9440:
        port, scheme = 8443, "https"
    elif port == 8443:
        scheme = "https"
    return f"{scheme}://{host}:{port}", (getattr(instance, "database", None) or "default")


class ClickHouseAdapter(BaseAdapter):
    db_type = "clickhouse"

    EMITS: Tuple[str, ...] = (
        # 标准层
        "dbm_uptime_seconds",
        "dbm_connections_current",
        "dbm_connections_running",
        "dbm_questions_total",
        "dbm_lock_waits_current",
        "dbm_open_tables",
        "dbm_disk_used_bytes",
        "dbm_disk_used_pct",
        "dbm_replication_delay_seconds",
        "dbm_queries_read_total",
        "dbm_queries_write_total",
        "dbm_query_latency_avg_seconds",
        # 原生层
        "dbm_ck_memory_used_bytes",
        "dbm_ck_data_size_bytes",
        "dbm_ck_rows",
        "dbm_ck_parts_count",
        "dbm_ck_merges_running",
        "dbm_ck_mutations_running",
        "dbm_ck_replicas_readonly",
        "dbm_ck_replicas_queue",
        "dbm_ck_mark_cache_hit_ratio",
        "dbm_ck_failed_queries_total",
        "dbm_ck_slow_queries_recent",
        "dbm_ck_query_error_ratio",
        "dbm_ck_longest_query_seconds",
        "dbm_ck_delayed_inserts",
    )

    #: 语义适用但**这一版没有数据源**的指标。
    #: `dbm_ck_uncompressed_cache_hit_ratio`：CH 25 起未压缩缓存被废弃，
    #: `system.events` 里的 UncompressedCacheHits/Misses 一并移除
    #: （26.11 实测只剩 `use_uncompressed_cache` 这个设置，没有计数器），
    #: 所以不是「这次没采到」，而是再也采不到。
    KNOWN_GAPS: Tuple[str, ...] = ("dbm_ck_uncompressed_cache_hit_ratio",)

    @classmethod
    async def collect(
        cls,
        instance: Any,
        password: str,
        instance_id: int = 0,
        disk_ttl: int = 300,
    ) -> Dict[SeriesKey, float]:
        import aiohttp

        base, database = _http_base(instance)
        auth = aiohttp.BasicAuth(
            str(getattr(instance, "username", None) or "default"), password or ""
        )
        timeout = aiohttp.ClientTimeout(total=10, connect=5)
        async with aiohttp.ClientSession(auth=auth, timeout=timeout) as session:
            # 先探活：只在这里允许向上抛异常，后面的查询失败一律降级
            async with session.get(base + "/", params={"query": "SELECT 1"}) as resp:
                if resp.status != 200:
                    raise RuntimeError(
                        f"ClickHouse HTTP {resp.status}: {(await resp.text())[:200]}"
                    )
                await resp.text()

            values: Dict[SeriesKey, float] = {}
            await _collect_system_metrics(session, base, database, values)
            await _collect_events(session, base, database, values)
            await _collect_errors(session, base, database, values)
            await _collect_async_metrics(session, base, database, values)
            await _collect_disks(session, base, database, values)
            await _collect_parts(session, base, database, values)
            await _collect_replicas(session, base, database, values)
            await _collect_processes(session, base, database, values)
            await _collect_query_log(session, base, database, values)
            return values


# ── 底层查询 ────────────────────────────────────────────────────────────
async def _q(session: Any, base: str, database: str, sql: str) -> List[Dict[str, Any]]:
    params = {
        "database": database,
        # 让 ClickHouse 直接用 JSON 回，省掉自己解析 TSV 的转义坑
        "default_format": "JSON",
        # UInt64 默认会被加引号（JS 安全整数考虑），关掉后是数字，解析统一
        "output_format_json_quote_64bit_integers": "0",
    }
    async with session.post(base + "/", params=params, data=sql.encode()) as resp:
        text = await resp.text()
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}: {text[:200]}")
    if not text.strip():
        return []
    data = json.loads(text).get("data")
    return data if isinstance(data, list) else []


async def _try(session: Any, base: str, database: str, sql: str, what: str) -> List[Dict[str, Any]]:
    try:
        return await _q(session, base, database, sql)
    except Exception as e:  # noqa: BLE001  单条查询失败只跳过该组
        logger.debug("ClickHouse %s 查询失败: %s", what, e)
        return []


def _first(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    return rows[0] if rows else {}


def _pairs(rows: List[Dict[str, Any]], key_field: str, value_field: str) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for row in rows:
        key = row.get(key_field)
        val = _num(row.get(value_field))
        if key is not None and val is not None:
            out[str(key)] = val
    return out


# ── 各组采集 ────────────────────────────────────────────────────────────
async def _collect_system_metrics(session: Any, base: str, database: str,
                                  values: Dict[SeriesKey, float]) -> None:
    names = ",".join(f"'{n}'" for n in _METRIC_NAMES)
    rows = await _try(session, base, database,
                      f"SELECT metric, value FROM system.metrics WHERE metric IN ({names})",
                      "system.metrics")
    if not rows:
        return
    got = _pairs(rows, "metric", "value")

    query_running = got.get("Query")
    if query_running is not None:
        values["dbm_connections_running"] = query_running

    # 连接数：几个协议端口分别计数，相加才是「当前连接总数」
    conn_keys = ("TCPConnection", "HTTPConnection", "MySQLConnection",
                 "PostgreSQLConnection", "InterserverConnection")
    parts = [got[k] for k in conn_keys if k in got]
    if parts:
        values["dbm_connections_current"] = float(sum(parts))

    for src, dst in (("ContextLockWait", "dbm_lock_waits_current"),
                     ("Merge", "dbm_ck_merges_running"),
                     ("PartMutation", "dbm_ck_mutations_running"),
                     ("DelayedInserts", "dbm_ck_delayed_inserts")):
        if src in got:
            values[dst] = got[src]

    # 打开表数：优先老版本的 OpenTable，26.x 回落到 AttachedTable。
    # 两者不是同一个计数器，但都表达「当前驻留在内存里的表对象数」，
    # 在「表很多而只有少数被打开」的场景会有差异 —— 这条口径差异写在
    # docs/REAL-ENV-VERIFY-2026-11-28.md，不在这里悄悄拍平。
    open_tables = got.get("OpenTable")
    if open_tables is None:
        open_tables = got.get("AttachedTable")
    if open_tables is not None:
        values["dbm_open_tables"] = open_tables

    if "MemoryTracking" in got:
        values["dbm_ck_memory_used_bytes"] = got["MemoryTracking"]


async def _collect_events(session: Any, base: str, database: str,
                          values: Dict[SeriesKey, float]) -> None:
    names = ",".join(f"'{n}'" for n in _EVENT_NAMES)
    rows = await _try(session, base, database,
                      f"SELECT event, value FROM system.events WHERE event IN ({names})",
                      "system.events")
    if not rows:
        return
    ev = _pairs(rows, "event", "value")

    total = ev.get("Query")
    if total is not None:
        values["dbm_questions_total"] = total
    if "SelectQuery" in ev:
        values["dbm_queries_read_total"] = ev["SelectQuery"]
    if "InsertQuery" in ev:
        values["dbm_queries_write_total"] = ev["InsertQuery"]
    if "FailedQuery" in ev:
        values["dbm_ck_failed_queries_total"] = ev["FailedQuery"]
    # 总耗时（微秒）/ 查询数 = 平均耗时（秒）
    us = ev.get("QueryTimeMicroseconds")
    if us is not None and total:
        values["dbm_query_latency_avg_seconds"] = round(us / total / 1e6, 6)

    mark_hits = ev.get("MarkCacheHits")
    mark_misses = ev.get("MarkCacheMisses")
    if mark_hits is not None and mark_misses is not None and mark_hits + mark_misses > 0:
        values["dbm_ck_mark_cache_hit_ratio"] = round(mark_hits / (mark_hits + mark_misses), 4)

    # 未压缩缓存的 Hits/Misses 在 CH 25 起已从 system.events 移除（该缓存本身被废弃），
    # 所以 `dbm_ck_uncompressed_cache_hit_ratio` 不再是 EMITS 的一部分，见 KNOWN_GAPS。


async def _collect_errors(session: Any, base: str, database: str,
                          values: Dict[SeriesKey, float]) -> None:
    """失败累计数：老版本读 `system.events.FailedQuery`，26.x 读 `system.errors`。

    CH 26.11 实测 `system.events` 里**一个 Failed* 事件都没有**（`LIKE '%Fail%'`
    返回空集，不报错），失败计数整体搬到了 `system.errors`（按错误码分组、带
    value 累计值）。两者口径不完全相同：`system.errors` 还包含后台合并、复制、
    磁盘等非查询类异常，所以只作为 `FailedQuery` 缺失时的来源，并在 spec 的
    help 里写清。
    """
    if "dbm_ck_failed_queries_total" in values:
        return
    rows = await _try(session, base, database,
                      "SELECT sum(value) AS total FROM system.errors", "system.errors")
    row = _first(rows)
    total = _num(row.get("total")) if row else None
    if total is not None:
        values["dbm_ck_failed_queries_total"] = total


async def _collect_async_metrics(session: Any, base: str, database: str,
                                 values: Dict[SeriesKey, float]) -> None:
    rows = await _try(session, base, database,
                      "SELECT metric, value FROM system.asynchronous_metrics "
                      "WHERE metric IN ('Uptime', 'MemoryTracking')",
                      "system.asynchronous_metrics")
    if not rows:
        return
    got = _pairs(rows, "metric", "value")
    if "Uptime" in got:
        values["dbm_uptime_seconds"] = got["Uptime"]
    # 25 之前 MemoryTracking 在这里；26.x 已挪到 system.metrics，主路径先取过，
    # 这里只作老版本兜底（setdefault 语义：已有值不覆盖）
    if "MemoryTracking" in got and "dbm_ck_memory_used_bytes" not in values:
        values["dbm_ck_memory_used_bytes"] = got["MemoryTracking"]


async def _collect_disks(session: Any, base: str, database: str,
                         values: Dict[SeriesKey, float]) -> None:
    rows = await _try(session, base, database,
                      "SELECT name, path, free_space, total_space FROM system.disks",
                      "system.disks")
    if not rows:
        return
    worst_pct: Optional[float] = None
    seen_paths = set()
    for row in rows:
        # 多块 disk 配置可能指向同一个 path（如 default 与 cold），
        # 按 path 去重，否则同一块盘会被重复计入「最满」
        path = str(row.get("path") or row.get("name") or "")
        if path in seen_paths:
            continue
        seen_paths.add(path)
        free = _num(row.get("free_space"))
        total = _num(row.get("total_space"))
        if free is None or total is None or total <= 0:
            continue
        pct = round(max(0.0, min((total - free) / total * 100.0, 100.0)), 2)
        worst_pct = pct if worst_pct is None else max(worst_pct, pct)
    if worst_pct is not None:
        values["dbm_disk_used_pct"] = worst_pct


async def _collect_parts(session: Any, base: str, database: str,
                         values: Dict[SeriesKey, float]) -> None:
    rows = await _try(session, base, database,
                      "SELECT countIf(active) AS parts, "
                      "sumIf(bytes_on_disk, active) AS bytes, "
                      "sumIf(rows, active) AS rows FROM system.parts",
                      "system.parts")
    row = _first(rows)
    if not row:
        return
    parts = _num(row.get("parts"))
    size = _num(row.get("bytes"))
    total_rows = _num(row.get("rows"))
    if parts is not None:
        values["dbm_ck_parts_count"] = parts
    if size is not None and size > 0:
        values["dbm_ck_data_size_bytes"] = size
        values["dbm_disk_used_bytes"] = size
    if total_rows is not None:
        values["dbm_ck_rows"] = total_rows


async def _collect_replicas(session: Any, base: str, database: str,
                            values: Dict[SeriesKey, float]) -> None:
    rows = await _try(session, base, database,
                      "SELECT count() AS total, countIf(is_readonly) AS readonly, "
                      "max(absolute_delay) AS delay, max(queue_size) AS queue "
                      "FROM system.replicas",
                      "system.replicas")
    row = _first(rows)
    if not row:
        return
    total = _num(row.get("total")) or 0.0
    if total <= 0:  # 单机（无副本表）时不输出，避免给出「只读 0 / 延迟 0」的假信号
        return
    readonly = _num(row.get("readonly"))
    if readonly is not None:
        values["dbm_ck_replicas_readonly"] = readonly
    delay = _num(row.get("delay"))
    if delay is not None:
        values["dbm_replication_delay_seconds"] = max(0.0, delay)
    queue = _num(row.get("queue"))
    if queue is not None:
        values["dbm_ck_replicas_queue"] = queue


async def _collect_processes(session: Any, base: str, database: str,
                             values: Dict[SeriesKey, float]) -> None:
    rows = await _try(session, base, database,
                      "SELECT count() AS running, max(elapsed) AS longest FROM system.processes",
                      "system.processes")
    row = _first(rows)
    longest = _num(row.get("longest")) if row else None
    if longest is not None and longest > 0:
        values["dbm_ck_longest_query_seconds"] = longest


async def _collect_query_log(session: Any, base: str, database: str,
                             values: Dict[SeriesKey, float]) -> None:
    sql = (
        "SELECT countIf(query_duration_ms > {slow}) AS slow, "
        "countIf(exception_code != 0) AS err, count() AS total "
        "FROM system.query_log "
        "WHERE event_time > now() - INTERVAL {win} SECOND AND type = 'QueryFinish'"
    ).format(slow=SLOW_QUERY_MS, win=QUERY_LOG_WINDOW_SECONDS)
    rows = await _try(session, base, database, sql, "system.query_log")
    row = _first(rows)
    if not row:
        return
    total = _num(row.get("total")) or 0.0
    if total <= 0:
        # 窗口内没有完成的查询：既不输出慢查询数，也不输出错误率。
        # 输出 0% 会被下游读成「一切正常」，而真相是「没有数据」
        return
    slow = _num(row.get("slow"))
    err = _num(row.get("err"))
    if slow is not None:
        values["dbm_ck_slow_queries_recent"] = slow
    if err is not None:
        values["dbm_ck_query_error_ratio"] = round(err / total, 4)
