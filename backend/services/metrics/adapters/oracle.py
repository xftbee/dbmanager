"""Oracle 采集适配器（M5）

三个与前面几个库都不同的现实约束
--------------------------------
1. **驱动是同步的**。`python-oracledb` 2.x 没有 async API，整轮采集丢进
   `asyncio.to_thread` 执行。不能在每个查询点各套一层线程 —— oracledb 的
   connection/cursor 不是线程安全的，跨线程复用会随机报 DPY-1005。
2. **视图权限差异极大**。`V$SESSION` / `V$SYSSTAT` / `V$INSTANCE` 有
   SELECT_CATALOG_ROLE 或 DBA 就能读；但 `DBA_TABLESPACE_USAGE_METRICS`、
   `DBA_OUTSTANDING_ALERTS` 这类要更细的授权，云上托管实例（ADB/自治库）
   甚至直接不给。**读不到就不输出**，不用别的量顶替 —— 用它顶替的结果是
   同一张图在自建库与云上库里是两个量纲。
3. **时间/间隔是 Oracle 自己的类型**。`V$DATAGUARD_STATS.value` 是
   `+00 00:00:12` 这样的字符串，`startup_time` 是服务器时区的 DATE。
   前者要专门解析，后者**必须让数据库自己算差值**（`SYSDATE - startup_time`），
   拿 Python 的本地时间去减会因时区差算出负数或虚高的 uptime。

关于 `V$SYSMETRIC` 与降级
-------------------------
AAS / DB CPU 占比 / buffer cache 命中率都优先取 `V$SYSMETRIC`（Oracle 自己按
60 秒窗口算好的，口径最正）。但这个视图在部分版本/权限下读不到，此时：
  - 命中率用 `V$SYSSTAT` 的 logical reads / physical reads 折算；
  - AAS 无法降级（需要两次采样，单次采集拿不到速率），**不输出**；
  - DB CPU 占比用 `CPU used by this session` / `DB time` 折算（两者单位不同，
    前者 1/100 秒、后者微秒，差 10000 倍）。
宁可少一个点，也不要给一条口径错误的曲线 —— 告警会按它算错阈值。
"""
import asyncio
import logging
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from services.metrics.adapters.base import BaseAdapter, SeriesKey

logger = logging.getLogger(__name__)

#: 表空间容量（DBA_TABLESPACE_USAGE_METRICS 要遍历全部表空间的数据字典查询）
#: 值：(采样时间, 已用字节, 总字节, 最满表空间使用率, UNDO 使用率或 None)
_tablespace_cache: Dict[int, Tuple[float, float, float, float, Optional[float]]] = {}
_CACHE_TTL = 300.0
_CONNECT_TIMEOUT = 5
#: 采集会话的应用名，便于 DBA 在 V$SESSION 里认出这些连接
_CLIENT_INFO = "dbmanager-metrics"


# ── 小工具 ──────────────────────────────────────────────────────────────
def _flt(value: Any) -> Optional[float]:
    """转 float，失败返回 None（不补 0：0 是「确定是 0」，None 是「没测到」）。"""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _ratio(num: Optional[float], den: Optional[float], digits: int = 4) -> Optional[float]:
    if num is None or den is None or den <= 0:
        return None
    return round(num / den, digits)


def _pct(num: Optional[float], den: Optional[float]) -> Optional[float]:
    r = _ratio(num, den, 6)
    return None if r is None else round(min(r * 100.0, 100.0), 2)


def _q(cur: Any, sql: str) -> List[Dict[str, Any]]:
    """执行查询并把列名统一小写（Oracle 默认返回大写列名）。"""
    cur.execute(sql)
    cols = [d[0].lower() for d in (cur.description or ())]
    return [dict(zip(cols, row)) for row in (cur.fetchall() or ())]


def _try_q(cur: Any, sql: str) -> Optional[List[Dict[str, Any]]]:
    """单条查询失败只记 debug 并返回 None。

    权限不足（ORA-00942 / ORA-01031）是**正常状态**而不是故障：业务账号本来就读不到
    DBA_ 视图。每周期打一条 warning 会把日志淹掉，让真正的故障看不见。
    """
    try:
        return _q(cur, sql)
    except Exception as e:  # noqa: BLE001
        logger.debug("Oracle 查询失败（%s）：%s", sql.split("\n")[0][:60], e)
        return None


def _interval_seconds(value: Any) -> Optional[float]:
    """把 DataGuard 的间隔值转成秒。

    `V$DATAGUARD_STATS.value` 在不同版本/场景下会给：
      - `'+00 00:00:12'`（INTERVAL DAY TO SECOND 的字符串形式）
      - `datetime.timedelta`（驱动已解析）
      - `'12'`（纯秒数，apply lag 有时是这样）
      - `None`（备库没启动 MRP，行存在但值为空）
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    m = re.match(r"^([+-])?(\d+)\s+(\d+):(\d+):(\d+(?:\.\d+)?)$", text)
    if m:
        sign = -1.0 if m.group(1) == "-" else 1.0
        days, hours, mins, secs = (float(m.group(i)) for i in (2, 3, 4, 5))
        return sign * (days * 86400 + hours * 3600 + mins * 60 + secs)
    if hasattr(value, "total_seconds"):
        try:
            return float(value.total_seconds())
        except Exception:  # noqa: BLE001
            return None
    return None


def _block_size(cur: Any) -> Optional[float]:
    rows = _try_q(cur, "SELECT value FROM v$parameter WHERE name = 'db_block_size'")
    if rows:
        return _flt(rows[0].get("value"))
    return None


class OracleAdapter(BaseAdapter):
    db_type = "oracle"

    EMITS: Tuple[str, ...] = (
        # ── 标准层（跨库可比）──
        "dbm_uptime_seconds",
        "dbm_connections_current",
        "dbm_connections_running",
        "dbm_connections_max_used",
        "dbm_connections_limit",
        "dbm_questions_total",
        "dbm_lock_waits_current",
        "dbm_commit_total",
        "dbm_rollback_total",
        "dbm_rollback_ratio",
        "dbm_deadlocks_total",
        "dbm_lock_wait_seconds_total",
        "dbm_lock_wait_avg_seconds",
        "dbm_cache_hit_ratio",
        "dbm_cache_used_bytes",
        "dbm_query_latency_avg_seconds",
        "dbm_full_scan_total",
        "dbm_sort_disk_pct",
        "dbm_disk_used_bytes",
        "dbm_disk_used_pct",
        "dbm_replication_delay_seconds",
        # ── Oracle 原生层 ──
        "dbm_ora_instance_open",
        "dbm_ora_open_cursors_used_pct",
        "dbm_ora_process_usage_pct",
        "dbm_ora_blocked_sessions",
        "dbm_ora_max_block_seconds",
        "dbm_ora_hard_parse_ratio",
        "dbm_ora_redo_bytes_total",
        "dbm_ora_aas",
        "dbm_ora_db_cpu_pct",
        "dbm_ora_sga_bytes",
        "dbm_ora_pga_allocated_bytes",
        "dbm_ora_library_cache_hit_ratio",
        "dbm_ora_undo_used_pct",
        "dbm_ora_tablespace_max_used_pct",
        "dbm_ora_dg_transport_lag_seconds",
        "dbm_ora_invalid_objects",
        "dbm_ora_outstanding_alerts",
    )

    #: 缺口为空 —— 但**不等于每项都能在每台实例上采到**。
    #:
    #: 这里只记「代码没实现」的项。2026-11-28 在 19.3 的 PDB 上真机跑，
    #: 有三项代码是好的、当前实例给不出数据，它们属于「条件性缺失」而不是缺口：
    #:   - `dbm_ora_aas`：`V$SYSMETRIC` 在 PDB + 非 DBA 账号下返回 0 行（不报错），
    #:     AAS 需要两次采样折算，单次采集拿不到，宁可不输出也不给错口径；
    #:   - `dbm_connections_max_used`：来源 `V$RESOURCE_LIMIT.max_utilization`，
    #:     该视图在 PDB 里 0 行，CDB 或具 DBA 权限时正常；
    #:   - `dbm_ora_undo_used_pct`：UNDO 表空间归 CDB 管理，PDB 的
    #:     `DBA_TABLESPACE_USAGE_METRICS` 里没有 UNDO 行。
    #: 把它们写进 KNOWN_GAPS 会让「能力覆盖率」从 100% 掉到 92%，但那是在
    #: 谎报能力 —— 实现是有的，只是这台实例不给。两种情况分开记，
    #: 详见 docs/REAL-ENV-VERIFY-2026-11-28.md 的「能力口径 vs 实采口径」。
    KNOWN_GAPS: Tuple[str, ...] = ()

    @classmethod
    async def collect(
        cls,
        instance: Any,
        password: str,
        instance_id: int = 0,
        disk_ttl: int = 300,
    ) -> Dict[SeriesKey, float]:
        """整轮采集丢进线程池：oracledb 是同步驱动，connection 不能跨线程。"""
        return await asyncio.to_thread(
            _collect_sync, instance, password, instance_id, disk_ttl
        )


def _dsn(instance: Any) -> str:
    host = getattr(instance, "host", None) or "127.0.0.1"
    port = int(getattr(instance, "port", None) or 1521)
    service = (getattr(instance, "database", None) or "").strip()
    return f"{host}:{port}/{service}" if service else f"{host}:{port}"


def _collect_with_cursor(cur: Any, instance_id: int = 0,
                         disk_ttl: int = 300) -> Dict[SeriesKey, float]:
    """采集主体：只依赖一个 cursor，不碰连接。

    单独拆出来的理由是**可测性**：真机验证能发现「视图列名写错」，但发现不了
    「权限不足时整个采集崩掉」这类降级问题 —— 那些必须用假游标精确构造。
    采集逻辑与建连分离后，回归套件可以直接喂一个「只有 V$SESSION、其余视图都报
    ORA-00942」的假 cursor，断言剩余指标仍然出数。
    """
    values: Dict[SeriesKey, float] = {}
    _collect_instance(cur, values)
    _collect_sessions(cur, values)
    params = _fetch_params(cur)
    _collect_limits(cur, values, params)
    stats = _fetch_sysstat(cur)
    _collect_stats(values, stats, params)
    _collect_lock_wait(cur, values)
    _collect_sysmetric(cur, values, stats)
    _collect_memory(cur, values)
    _collect_tablespace(cur, values, instance_id, disk_ttl)
    _collect_library_cache(cur, values)
    _collect_dataguard(cur, values)
    _collect_health(cur, values)
    return values


def _collect_sync(instance: Any, password: str, instance_id: int, disk_ttl: int) -> Dict[SeriesKey, float]:
    import oracledb

    kwargs = dict(
        user=getattr(instance, "username", None) or "system",
        password=password or "",
        dsn=_dsn(instance),
    )
    try:
        conn = oracledb.connect(tcp_connect_timeout=_CONNECT_TIMEOUT, **kwargs)
    except TypeError:  # 2.x 早期版本没有该参数
        conn = oracledb.connect(**kwargs)

    try:
        # 让 DBA 在 V$SESSION 里能一眼认出采集连接（PROGRAM/CLIENT_INFO）
        try:
            conn.clientinfo = _CLIENT_INFO
        except Exception:  # noqa: BLE001
            pass
        cur = conn.cursor()
        try:
            return _collect_with_cursor(cur, instance_id, disk_ttl)
        finally:
            try:
                cur.close()
            except Exception:  # noqa: BLE001
                pass
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


# ── V$INSTANCE：状态与运行时长 ──────────────────────────────────────────
def _collect_instance(cur: Any, values: Dict[SeriesKey, float]) -> None:
    """uptime 必须由数据库自己算差值。

    `startup_time` 是**服务器时区**的时间，用本机当前时间去减，
    在跨时区（或容器里 UTC、库在东八区）的部署上会得到负数或少 8 小时。
    `SYSDATE - startup_time` 在库内相减，永远是同一时钟。

    **`V$INSTANCE` 不一定有 `OPEN_MODE` 列**。19c 的 PDB 里
    `select open_mode from v$instance` 直接报 `ORA-00904: "OPEN_MODE":
    invalid identifier`（2026-11-28 真机），整条 SQL 失败会连带把 uptime 一起
    拖没。open_mode 改从 `V$DATABASE` 取（那里一定有，值是 `READ WRITE`），
    并且单独查询、单独失败；`V$INSTANCE.STATUS` 才是判定实例是否 OPEN 的依据。
    """
    rows = _try_q(
        cur,
        "SELECT status, (SYSDATE - startup_time) * 86400 AS uptime_seconds "
        "FROM v$instance",
    )
    if not rows:
        return
    row = rows[0]
    uptime = _flt(row.get("uptime_seconds"))
    if uptime is not None and uptime >= 0:
        values["dbm_uptime_seconds"] = round(uptime, 1)
    status = str(row.get("status") or "").upper()
    if status:
        values["dbm_ora_instance_open"] = 1.0 if status == "OPEN" else 0.0

    # 只读备库也会 STATUS='OPEN'，但 OPEN_MODE='READ ONLY' 才对得上「不可写」。
    # 这个指标名表达的是「实例开着」，所以以 STATUS 为准；OPEN_MODE 用于补充：
    # 读不到不改变结论，只记 debug。
    db = _try_q(cur, "SELECT open_mode FROM v$database")
    mode = str(db[0].get("open_mode") or "").upper() if db else ""
    if mode.startswith("MOUNTED"):
        values["dbm_ora_instance_open"] = 0.0


# ── V$SESSION：连接数 / 活跃数 / 阻塞链 ─────────────────────────────────
def _collect_sessions(cur: Any, values: Dict[SeriesKey, float]) -> None:
    rows = _try_q(
        cur,
        "SELECT COUNT(*) AS total_cnt, "
        "       SUM(CASE WHEN status = 'ACTIVE' THEN 1 ELSE 0 END) AS active_cnt, "
        "       SUM(CASE WHEN blocking_session IS NOT NULL THEN 1 ELSE 0 END) AS blocked_cnt, "
        "       MAX(CASE WHEN blocking_session IS NOT NULL THEN seconds_in_wait ELSE 0 END) AS max_block "
        "FROM v$session",
    )
    if not rows:
        return
    row = rows[0]
    total = _flt(row.get("total_cnt"))
    if total is not None:
        values["dbm_connections_current"] = total
    active = _flt(row.get("active_cnt"))
    if active is not None:
        values["dbm_connections_running"] = active
    blocked = _flt(row.get("blocked_cnt"))
    if blocked is not None:
        values["dbm_ora_blocked_sessions"] = blocked
        # 标准层同义项：InnoDB 的「当前行锁等待次数」在 Oracle 里就是被阻塞会话数
        values["dbm_lock_waits_current"] = blocked
    max_block = _flt(row.get("max_block"))
    if max_block is not None and blocked:
        values["dbm_ora_max_block_seconds"] = max_block


# ── V$PARAMETER：上限类配置 ─────────────────────────────────────────────
def _fetch_params(cur: Any) -> Dict[str, float]:
    """取 sessions / processes / open_cursors / db_block_size。

    `V$PARAMETER.value` 是 VARCHAR2，可能带单位后缀（如 `'300 '`）或 `'UNLIMITED'`，
    所以在 `_flt` 之前统一 strip；解析不出来的直接不放进结果（不用 0 顶替）。
    """
    out: Dict[str, float] = {}
    rows = _try_q(
        cur,
        "SELECT name, value FROM v$parameter "
        "WHERE name IN ('sessions','processes','open_cursors','db_block_size')",
    )
    for row in rows or ():
        name = str(row.get("name") or "").lower()
        val = _flt(str(row.get("value") or "").strip())
        if name and val is not None and val > 0:
            out[name] = val
    return out


def _collect_limits(cur: Any, values: Dict[SeriesKey, float], params: Dict[str, float]) -> None:
    """V$RESOURCE_LIMIT 给出「当前/历史峰值/上限」，比参数文件更贴近实际。"""
    rows = _try_q(
        cur,
        "SELECT resource_name, current_utilization, max_utilization, limit_value "
        "FROM v$resource_limit WHERE resource_name IN ('sessions','processes')",
    )
    limits: Dict[str, Dict[str, Optional[float]]] = {}
    for row in rows or ():
        name = str(row.get("resource_name") or "").lower()
        if not name:
            continue
        # limit_value 是 VARCHAR2：可能是 'UNLIMITED'
        limits[name] = {
            "current": _flt(row.get("current_utilization")),
            "max": _flt(row.get("max_utilization")),
            "limit": _flt(str(row.get("limit_value") or "").strip()),
        }

    sess = limits.get("sessions", {})
    limit = sess.get("limit") or params.get("sessions")
    if limit:
        values["dbm_connections_limit"] = limit
    if sess.get("max") is not None:
        values["dbm_connections_max_used"] = sess["max"]

    proc = limits.get("processes", {})
    p_limit = proc.get("limit") or params.get("processes")
    current = proc.get("current")
    if current is None:
        # 19c 的 PDB 里 `V$RESOURCE_LIMIT` 可能一行都不返回（真机实测 0 行，
        # 不报错），此时进程数改用 V$PROCESS 现数，上限仍取 V$PARAMETER.processes。
        # 少了这一层降级，`process_usage_pct` 在 PDB 上永远不出现。
        prows = _try_q(cur, "SELECT COUNT(*) AS cnt FROM v$process")
        current = _flt(prows[0].get("cnt")) if prows else None
    if current is not None and p_limit:
        pct = _pct(current, p_limit)
        if pct is not None:
            values["dbm_ora_process_usage_pct"] = pct


# ── V$SYSSTAT：一次取全量计数器 ─────────────────────────────────────────
#: 需要的统计项。名字与 V$SYSSTAT.NAME 完全一致（小写），改一个字母就取不到，
#: 所以集中放在这里便于核对。
_SYSSTAT_NAMES = (
    "execute count",
    "user commits",
    "user rollbacks",
    "enqueue deadlocks",
    "enqueue time",
    "enqueue waits",
    "table scans (long tables)",
    "sorts (disk)",
    "sorts (memory)",
    "parse count (hard)",
    "parse count (total)",
    "redo size",
    "DB time",
    "user calls",
    "session logical reads",
    "physical reads",
    "CPU used by this session",
    "opened cursors current",
)


def _fetch_sysstat(cur: Any) -> Dict[str, float]:
    quoted = ",".join(f"'{n}'" for n in _SYSSTAT_NAMES)
    rows = _try_q(cur, f"SELECT name, value FROM v$sysstat WHERE name IN ({quoted})")
    out: Dict[str, float] = {}
    for row in rows or ():
        name = str(row.get("name") or "").lower()
        val = _flt(row.get("value"))
        if name and val is not None:
            out[name] = val
    if not out:
        logger.debug("Oracle V$SYSSTAT 未返回任何统计项（可能无 SELECT_CATALOG_ROLE）")
    return out


def _collect_stats(values: Dict[SeriesKey, float], stats: Dict[str, float],
                   params: Dict[str, float]) -> None:
    if not stats:
        return

    def s(name: str) -> Optional[float]:
        # `_fetch_sysstat` 把 name 统一转成小写（Oracle 里实际是 'DB time' 这种
        # 混合大小写），所以这里必须一起转 —— 否则 `stats.get("DB time")` 永远
        # 取不到，平均响应时间与 CPU 占比会在生产上静默消失（离线假连接测不出来）
        return stats.get(name.lower())

    # 吞吐
    executes = s("execute count")
    if executes is not None:
        values["dbm_questions_total"] = executes
    redo = s("redo size")
    if redo is not None:
        values["dbm_ora_redo_bytes_total"] = redo
    full_scan = s("table scans (long tables)")
    if full_scan is not None:
        values["dbm_full_scan_total"] = full_scan

    # 事务
    commits = s("user commits")
    rollbacks = s("user rollbacks")
    if commits is not None:
        values["dbm_commit_total"] = commits
    if rollbacks is not None:
        values["dbm_rollback_total"] = rollbacks
    ratio = _ratio(rollbacks, (commits or 0) + (rollbacks or 0))
    if commits is not None and rollbacks is not None and ratio is not None:
        # 与 PostgreSQL 同一个坑：unit="ratio" 是 0~1，promql 里才 *100
        values["dbm_rollback_ratio"] = round(ratio, 6)

    # 锁：enqueue time 单位是 1/100 秒
    deadlocks = s("enqueue deadlocks")
    if deadlocks is not None:
        values["dbm_deadlocks_total"] = deadlocks

    # 解析
    hard = s("parse count (hard)")
    total_parse = s("parse count (total)")
    hp = _ratio(hard, total_parse)
    if hp is not None:
        values["dbm_ora_hard_parse_ratio"] = hp

    # 排序落盘
    disk = s("sorts (disk)")
    mem = s("sorts (memory)")
    sort_pct = _pct(disk, (disk or 0) + (mem or 0)) if (disk is not None or mem is not None) else None
    if sort_pct is not None:
        values["dbm_sort_disk_pct"] = sort_pct

    # 平均响应时间：DB time 单位微秒，user calls 是次数
    db_time_us = s("DB time")
    calls = s("user calls")
    if db_time_us is not None and calls:
        values["dbm_query_latency_avg_seconds"] = round(db_time_us / 1e6 / calls, 6)

    # 游标使用率
    open_cur = s("opened cursors current")
    limit = params.get("open_cursors")
    if open_cur is not None and limit:
        pct = _pct(open_cur, limit)
        if pct is not None:
            values["dbm_ora_open_cursors_used_pct"] = pct


# ── 锁等待：V$SYSTEM_EVENT 的 Concurrency 等待类 ────────────────────────
def _collect_lock_wait(cur: Any, values: Dict[SeriesKey, float]) -> None:
    """锁等待时间来自 `V$SYSTEM_EVENT` 的 `Concurrency` 等待类。

    原先读 `V$SYSSTAT` 的 `enqueue time` —— **19c 没有这个统计项**
    （真机：只有 `enqueue requests/waits/deadlocks/conversions/releases/timeouts`，
    没有累计时间；`V$SYSTEM_EVENT` 里也没有独立的 `enqueue` 事件行）。
    Oracle 自己把 enqueue 等待归在 `wait_class='Concurrency'` 之下，
    `time_waited_micro` 是微秒，除以 1e6 才是秒。
    """
    rows = _try_q(
        cur,
        "SELECT SUM(total_waits) AS waits, SUM(time_waited_micro) AS micro "
        "FROM v$system_event WHERE wait_class = 'Concurrency'",
    )
    if not rows:
        return
    row = rows[0]
    micro = _flt(row.get("micro"))
    waits = _flt(row.get("waits"))
    if micro is None:
        return
    seconds = round(micro / 1e6, 3)
    values["dbm_lock_wait_seconds_total"] = seconds
    if waits:
        values["dbm_lock_wait_avg_seconds"] = round(seconds / waits, 6)


# ── V$SYSMETRIC：AAS / CPU 占比 / 命中率（读不到时降级） ────────────────
def _collect_sysmetric(cur: Any, values: Dict[SeriesKey, float],
                       stats: Dict[str, float]) -> None:
    rows = _try_q(
        cur,
        "SELECT metric_name, value FROM v$sysmetric WHERE group_id = 2 "
        "AND metric_name IN ('Average Active Sessions','Database CPU Time Ratio',"
        "'Buffer Cache Hit Ratio')",
    )
    seen = False
    for row in rows or ():
        name = str(row.get("metric_name") or "").strip().lower()
        val = _flt(row.get("value"))
        if val is None:
            continue
        seen = True
        if name == "average active sessions":
            values["dbm_ora_aas"] = round(val, 3)
        elif name == "database cpu time ratio":
            # Oracle 这个 metric 直接给百分比数值（如 98.7），不再 ×100
            values["dbm_ora_db_cpu_pct"] = round(min(max(val, 0.0), 100.0), 2)
        elif name == "buffer cache hit ratio":
            # 这个却给 0~100 的百分比，标准层要 0~1 的比例
            values["dbm_cache_hit_ratio"] = round(min(max(val / 100.0, 0.0), 1.0), 4)

    # 降级：命中率可以从 V$SYSSTAT 折算（1 - physical/logical）
    if "dbm_cache_hit_ratio" not in values:
        logical = stats.get("session logical reads")
        physical = stats.get("physical reads")
        ratio = _ratio(physical, logical)
        if ratio is not None:
            values["dbm_cache_hit_ratio"] = round(max(0.0, 1.0 - ratio), 4)

    # 降级：DB CPU 占比 = DB CPU / DB time，两者都从 V$SYS_TIME_MODEL 取。
    #
    # 不能用 `CPU used by this session`：那是**本采集会话**的 CPU（单位 1/100 秒），
    # 除以实例级 DB time 得到的既不是比例也不是同一时间窗。真机上这么算会稳定
    # 得到「100%」（被 _pct 的 min 截断），告警天天响、曲线恒定 —— 比缺失更糟。
    # V$SYS_TIME_MODEL 的 'DB time' / 'DB CPU' 同为微秒，是 AWR 里的标准口径。
    if "dbm_ora_db_cpu_pct" not in values:
        rows = _try_q(
            cur,
            "SELECT stat_name, value FROM v$sys_time_model "
            "WHERE stat_name IN ('DB time','DB CPU')",
        )
        tm: Dict[str, float] = {}
        for row in rows or ():
            name = str(row.get("stat_name") or "").strip().lower()
            val = _flt(row.get("value"))
            if name and val is not None:
                tm[name] = val
        pct = _pct(tm.get("db cpu"), tm.get("db time"))
        if pct is not None:
            values["dbm_ora_db_cpu_pct"] = pct

    if not seen:
        logger.debug("Oracle V$SYSMETRIC 不可读，AAS 本周期不输出（需两次采样才能折算）")


# ── SGA / PGA ───────────────────────────────────────────────────────────
def _collect_memory(cur: Any, values: Dict[SeriesKey, float]) -> None:
    rows = _try_q(cur, "SELECT name, value FROM v$sga")
    total: Optional[float] = None
    for row in rows or ():
        v = _flt(row.get("value"))
        if v is not None:
            total = (total or 0.0) + v
    if total:
        values["dbm_ora_sga_bytes"] = total

    # buffer cache 只算数据缓冲那一段（pool IS NULL 排除 shared pool 的子分配）
    # 列名是 **BYTES**，不是 VALUE（真机：`select value from v$sgastat` →
    # ORA-00904: "VALUE": invalid identifier，整条失败 = 缓存大小永久缺失）
    bc = _try_q(cur, "SELECT bytes FROM v$sgastat WHERE pool IS NULL AND name = 'buffer_cache'")
    if not bc:
        bc = _try_q(cur, "SELECT value FROM v$sgastat WHERE pool IS NULL AND name = 'buffer_cache'")
    bc_val = _flt(bc[0].get("bytes") or bc[0].get("value")) if bc else None
    if bc_val:
        values["dbm_cache_used_bytes"] = bc_val

    pga = _try_q(cur, "SELECT value FROM v$pgastat WHERE name = 'total PGA allocated'")
    pga_val = _flt(pga[0].get("value")) if pga else None
    if pga_val:
        values["dbm_ora_pga_allocated_bytes"] = pga_val


# ── 表空间：容量与使用率 ────────────────────────────────────────────────
def _collect_tablespace(cur: Any, values: Dict[SeriesKey, float],
                        instance_id: int, disk_ttl: int) -> None:
    """DBA_TABLESPACE_USAGE_METRICS 是数据字典查询，按 disk_ttl 缓存。

    该视图**不含 TEMP 表空间**（12c+ 用 DBA_TEMP_FREE_SPACE），所以 TEMP 撑满
    不会体现在这里 —— 这一点写进 note 与文档，不用别的视图硬凑：
    TEMP 用满的表现是 SQL 报 ORA-01652，与数据表空间满的处理方式完全不同。

    used_space / tablespace_size 单位是**块**，要乘 db_block_size 才是字节。
    """
    cached = _tablespace_cache.get(instance_id)
    if cached and time.time() - cached[0] < disk_ttl:
        _apply_tablespace(values, *cached[1:])
        return

    rows = _try_q(
        cur,
        "SELECT tablespace_name, used_percent, used_space, tablespace_size "
        "FROM dba_tablespace_usage_metrics",
    )
    if not rows:
        return
    block = _block_size(cur) or 8192.0

    used_blocks = 0.0
    total_blocks = 0.0
    max_pct = 0.0
    undo_pct: Optional[float] = None
    for row in rows:
        u = _flt(row.get("used_space")) or 0.0
        t = _flt(row.get("tablespace_size")) or 0.0
        used_blocks += u
        total_blocks += t
        p = _flt(row.get("used_percent"))
        if p is not None and p > max_pct:
            max_pct = p
        name = str(row.get("tablespace_name") or "").upper()
        if p is not None and name.startswith("UNDO"):
            undo_pct = p if undo_pct is None else max(undo_pct, p)

    used_bytes = used_blocks * block
    # 分母用 **DBA_DATA_FILES 实际已分配的字节**，不用 tablespace_size。
    #
    # `DBA_TABLESPACE_USAGE_METRICS.TABLESPACE_SIZE` 是「autoextend 能涨到的
    # 上限」—— 真机上 SYSTEM/SYSAUX/USERS 各 32GB、合计 128GB，实际只分配了 715MB，
    # 于是 `used/tablespace_size` 算出 0.45%，图上永远是绿的，盘真满那天也没人知道。
    # 已分配口径才是 DBA 判断「要不要扩数据文件」的依据。
    total_bytes = 0.0
    files = _try_q(cur, "SELECT SUM(bytes) AS total_bytes FROM dba_data_files")
    if files:
        total_bytes = _flt(files[0].get("total_bytes")) or 0.0
    if total_bytes <= 0:
        total_bytes = total_blocks * block
    if used_bytes > 0 and total_bytes > 0:
        _tablespace_cache[instance_id] = (
            time.time(), used_bytes, total_bytes, round(max_pct, 2), undo_pct,
        )
    _apply_tablespace(values, used_bytes, total_bytes, max_pct, undo_pct)


def _apply_tablespace(values: Dict[SeriesKey, float], used_bytes: float,
                      total_bytes: float, max_pct: float,
                      undo_pct: Optional[float]) -> None:
    if used_bytes > 0:
        values["dbm_disk_used_bytes"] = used_bytes
        pct = _pct(used_bytes, total_bytes)
        if pct is not None:
            values["dbm_disk_used_pct"] = pct
    if max_pct and max_pct > 0:
        values["dbm_ora_tablespace_max_used_pct"] = round(max_pct, 2)
    if undo_pct is not None:
        values["dbm_ora_undo_used_pct"] = round(undo_pct, 2)


# ── Library Cache ───────────────────────────────────────────────────────
def _collect_library_cache(cur: Any, values: Dict[SeriesKey, float]) -> None:
    rows = _try_q(cur, "SELECT SUM(gethits) AS hits, SUM(gets) AS gets FROM v$librarycache")
    if not rows:
        return
    ratio = _ratio(_flt(rows[0].get("hits")), _flt(rows[0].get("gets")))
    if ratio is not None:
        values["dbm_ora_library_cache_hit_ratio"] = round(min(ratio, 1.0), 4)


# ── DataGuard：apply lag 进标准层，transport lag 进原生层 ──────────────
def _collect_dataguard(cur: Any, values: Dict[SeriesKey, float]) -> None:
    """非 DG 环境 `V$DATAGUARD_STATS` 返回 0 行 → 什么都不输出。

    主库上这个视图也可能有行（值是 `+00 00:00:00`），此时 apply lag=0 是有意义的
    「没有备库需要追」，与「查不到」要分开 —— 前者输出 0，后者不输出。
    """
    rows = _try_q(cur, "SELECT name, value FROM v$dataguard_stats")
    if not rows:
        return
    for row in rows:
        name = str(row.get("name") or "").strip().lower()
        secs = _interval_seconds(row.get("value"))
        if secs is None:
            continue
        secs = max(secs, 0.0)
        if name == "apply lag":
            values["dbm_replication_delay_seconds"] = round(secs, 1)
        elif name == "transport lag":
            values["dbm_ora_dg_transport_lag_seconds"] = round(secs, 1)


# ── 失效对象 / 自身告警 ────────────────────────────────────────────────
def _collect_health(cur: Any, values: Dict[SeriesKey, float]) -> None:
    """两个都是「巡检型」指标，读不到是常态（云上常不给 DBA_ 视图权限）。"""
    rows = _try_q(
        cur,
        "SELECT COUNT(*) AS cnt FROM dba_objects WHERE status = 'INVALID' "
        "AND owner NOT IN (SELECT username FROM dba_users WHERE oracle_maintained = 'Y')",
    )
    if rows:
        cnt = _flt(rows[0].get("cnt"))
        if cnt is not None:
            values["dbm_ora_invalid_objects"] = cnt

    alerts = _try_q(cur, "SELECT COUNT(*) AS cnt FROM dba_outstanding_alerts")
    if alerts:
        cnt = _flt(alerts[0].get("cnt"))
        if cnt is not None:
            values["dbm_ora_outstanding_alerts"] = cnt
