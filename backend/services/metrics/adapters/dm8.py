"""达梦 DM8 采集适配器（M6）。

驱动是同步的，而且不在 PyPI
--------------------------
`dmPython` 由达梦随安装包分发（`$DM_HOME/drivers/python`），`pip install dmPython`
在公网是找不到的。所以：

- 本模块**不在 import 期导入驱动**；
- `driver_available()` 供注册层判断，缺驱动时 `adapter_for('dm8')` 返回 None，
  实例的 `dbm_up` 保持 1、只是没有业务指标（与 PG / Oracle 缺驱动时的处理一致）。
  不在这里抛异常：那会让一个「驱动没装」的问题表现成「数据库挂了」。

同步驱动整轮丢线程池
--------------------
DM 的查询是阻塞的，一次网络抖动会把事件循环钉住，连带其他实例的采集与 API 请求
一起卡住。所以整个采集过程放进 `run_in_executor`。

列名统一转小写
--------------
DM 的字典视图列名是大写（`STAT_NAME` / `PARA_VALUE`），但不同版本、不同兼容模式
返回的大小写不一致。`_q()` 把结果字典的 key 一律 `lower()`，取值一律用小写 ——
M5 在 Oracle 上踩过 `'DB time'` 这种混合大小写的坑（字典里没这个 key，指标静默消失）。
这里从一开始就只允许小写取值。

视图不可用时逐组降级
--------------------
普通业务账号只被授予了库内对象权限，`V$` / `DBA_` 视图大多读不到（`ORA-00942`
在 DM 上表现为「对象不存在」）。所以每组查询都走 `_try_q`：失败只跳过该组，
能采多少算多少。**只有连不上才向上抛异常。**
"""
import asyncio
import logging
from typing import Any, Dict, List, Optional, Tuple

from services.metrics.adapters.base import BaseAdapter, SeriesKey
# 缺口清单的唯一来源是 specs，adapter 只做转出：两边各写一份必然会漂移
from services.metrics.specs.dm8 import KNOWN_GAPS

logger = logging.getLogger(__name__)


def _driver() -> Any:
    """返回 dmPython 模块；未安装返回 None（不抛异常）。"""
    try:
        import dmPython  # type: ignore

        return dmPython
    except Exception:  # noqa: BLE001  ImportError 之外还可能是动态库加载失败
        return None


def driver_available() -> bool:
    return _driver() is not None


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pct(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return round(max(0.0, min(numerator / denominator * 100.0, 100.0)), 2)


class DM8Adapter(BaseAdapter):
    db_type = "dm8"

    EMITS: Tuple[str, ...] = (
        # 标准层
        "dbm_uptime_seconds",
        "dbm_connections_current",
        "dbm_connections_running",
        "dbm_connections_limit",
        "dbm_questions_total",
        "dbm_lock_waits_current",
        "dbm_disk_used_bytes",
        "dbm_disk_used_pct",
        "dbm_commit_total",
        "dbm_rollback_total",
        "dbm_full_scan_total",
        "dbm_cache_hit_ratio",
        "dbm_sort_disk_pct",
        "dbm_deadlocks_total",
        "dbm_rollback_ratio",
        # 原生层
        "dbm_dm_instance_ok",
        "dbm_dm_arch_mode_on",
        "dbm_dm_tablespace_max_used_pct",
        "dbm_dm_session_waiting",
    )

    @classmethod
    async def collect(
        cls,
        instance: Any,
        password: str,
        instance_id: int = 0,
        disk_ttl: int = 300,
    ) -> Dict[SeriesKey, float]:
        mod = _driver()
        if mod is None:
            # 注册层已经挡过（adapter_for 返回 None），这里是兜底：
            # 真走到这里说明有人绕过了路由，报清楚原因比抛 AttributeError 有用
            raise RuntimeError(
                "未安装达梦驱动 dmPython（随 DM 安装包分发，不在 PyPI）："
                "请把 $DM_HOME/drivers/python 下的 dmPython 安装到后端环境"
            )

        def _run() -> Dict[SeriesKey, float]:
            conn = mod.connect(
                user=getattr(instance, "username", None) or "SYSDBA",
                password=password or "",
                server=getattr(instance, "host", None) or "127.0.0.1",
                port=int(getattr(instance, "port", None) or 5236),
                autoCommit=True,
            )
            try:
                cur = conn.cursor()
                try:
                    return _collect_with_cursor(cur, instance_id=instance_id)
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

        return await asyncio.get_event_loop().run_in_executor(None, _run)


# ── 采集主体（不依赖驱动，便于离线用假游标测试） ────────────────────────
def _collect_with_cursor(cur: Any, instance_id: int = 0) -> Dict[SeriesKey, float]:
    values: Dict[SeriesKey, float] = {}
    _collect_instance(cur, values)
    _collect_sessions(cur, values)
    _collect_limits(cur, values)
    _collect_stats(cur, values)
    _collect_locks(cur, values)
    _collect_tablespace(cur, values)
    return values


def _q(cur: Any, sql: str) -> List[Dict[str, Any]]:
    """执行并返回小写 key 的字典列表。

    列名统一小写是刻意的：DM 返回 `STAT_NAME`，若取值写 `row.get("STAT_NAME")`
    而某版本返回小写，这个指标就静默消失（M5 在 Oracle 的 `'DB time'` 上踩过）。
    """
    cur.execute(sql)
    if not cur.description:
        return []
    cols = [str(d[0]).lower() for d in cur.description]
    rows = cur.fetchall() or []
    return [{c: v for c, v in zip(cols, row)} for row in rows]


def _try_q(cur: Any, sql: str, what: str) -> List[Dict[str, Any]]:
    try:
        return _q(cur, sql)
    except Exception as e:  # noqa: BLE001  视图不可用/权限不足，跳过该组
        logger.debug("DM8 %s 查询失败: %s", what, e)
        return []


def _first(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    return rows[0] if rows else {}


def _stat(stats: Dict[str, float], *aliases: str) -> Optional[float]:
    """按名字取 V$SYSSTAT 项。

    先精确匹配，再按子串匹配：DM 不同版本的统计项名有 `EXECUTE COUNT` /
    `execute_count` 这类差异，用一张别名表比绑定某个版本安全。
    """
    for alias in aliases:
        key = alias.lower()
        if key in stats:
            return stats[key]
    for alias in aliases:
        key = alias.lower()
        for name, value in stats.items():
            if key in name:
                return value
    return None


def _collect_instance(cur: Any, values: Dict[SeriesKey, float]) -> None:
    rows = _try_q(cur, "SELECT STATUS, START_TIME, SYSDATE AS NOW_TS FROM V$INSTANCE",
                  "V$INSTANCE")
    row = _first(rows)
    if not row:
        return
    status = str(row.get("status") or "").upper()
    if status:
        values["dbm_dm_instance_ok"] = 1.0 if status == "OPEN" else 0.0
    start, now = row.get("start_time"), row.get("now_ts")
    try:
        # 两个时间都来自**数据库服务器**（SYSDATE 在服务端求值），
        # 所以不依赖采集机的时钟与时区
        uptime = (now - start).total_seconds()
        if uptime >= 0:
            values["dbm_uptime_seconds"] = float(uptime)
    except (TypeError, AttributeError):
        pass

    arch = _try_q(cur, "SELECT ARCH_MODE FROM V$DATABASE", "V$DATABASE(ARCH_MODE)")
    if not arch:
        arch = _try_q(cur, "SELECT LOG_MODE FROM V$DATABASE", "V$DATABASE(LOG_MODE)")
    raw = str(_first(arch).get("arch_mode") or _first(arch).get("log_mode") or "").upper()
    if raw:
        values["dbm_dm_arch_mode_on"] = 1.0 if raw in ("Y", "ARCHIVELOG", "1") else 0.0


def _collect_sessions(cur: Any, values: Dict[SeriesKey, float]) -> None:
    """会话数 / 活跃 / 等待。

    Oracle 兼容视图里活跃会话在 `STATUS='ACTIVE'`，DM 自己的文档里是
    `STATE='ACTIVE'`。两种都试，先试能一次拿全三档的那种。
    """
    attempts = (
        "SELECT COUNT(*) AS total_sessions, "
        "SUM(CASE WHEN STATE = 'ACTIVE' THEN 1 ELSE 0 END) AS active_sessions, "
        "SUM(CASE WHEN STATE = 'WAITING' THEN 1 ELSE 0 END) AS waiting_sessions "
        "FROM V$SESSION",
        "SELECT COUNT(*) AS total_sessions, "
        "SUM(CASE WHEN STATUS = 'ACTIVE' THEN 1 ELSE 0 END) AS active_sessions "
        "FROM V$SESSION",
        "SELECT COUNT(*) AS total_sessions FROM V$SESSION",
    )
    for sql in attempts:
        rows = _try_q(cur, sql, "V$SESSION")
        row = _first(rows)
        if not row:
            continue
        total = _num(row.get("total_sessions"))
        if total is not None:
            values["dbm_connections_current"] = total
        active = _num(row.get("active_sessions"))
        if active is not None:
            values["dbm_connections_running"] = active
        waiting = _num(row.get("waiting_sessions"))
        if waiting is not None:
            values["dbm_dm_session_waiting"] = waiting
        return


def _collect_limits(cur: Any, values: Dict[SeriesKey, float]) -> None:
    for sql, field in (
        ("SELECT PARA_VALUE FROM V$DM_INI WHERE PARA_NAME = 'MAX_SESSIONS'", "para_value"),
        ("SELECT VALUE FROM V$PARAMETER WHERE NAME = 'MAX_SESSIONS'", "value"),
    ):
        rows = _try_q(cur, sql, "MAX_SESSIONS")
        limit = _num(_first(rows).get(field))
        if limit is not None and limit > 0:
            values["dbm_connections_limit"] = limit
            return


def _collect_stats(cur: Any, values: Dict[SeriesKey, float]) -> None:
    """累计计数器（V$SYSSTAT）。

    列名与统计项名在不同版本有差异，所以先试 `STAT_NAME/STAT_VAL`，
    再试 `NAME/VALUE`；统计项用别名表匹配。
    """
    rows = _try_q(cur, "SELECT STAT_NAME, STAT_VAL FROM V$SYSSTAT", "V$SYSSTAT")
    if not rows:
        rows = _try_q(cur, "SELECT NAME, VALUE FROM V$SYSSTAT", "V$SYSSTAT(NAME/VALUE)")
    stats: Dict[str, float] = {}
    for row in rows:
        name = row.get("stat_name") or row.get("name")
        value = _num(row.get("stat_val") if "stat_val" in row else row.get("value"))
        if name is not None and value is not None:
            stats[str(name).lower()] = value
    if not stats:
        return

    execute = _stat(stats, "execute count", "execute_count", "sql execute count")
    if execute is not None:
        values["dbm_questions_total"] = execute

    commit = _stat(stats, "user commits", "commit count", "user_commits")
    if commit is not None:
        values["dbm_commit_total"] = commit
    rollback = _stat(stats, "user rollbacks", "rollback count", "user_rollbacks")
    if rollback is not None:
        values["dbm_rollback_total"] = rollback
    if commit is not None and rollback is not None and commit + rollback > 0:
        values["dbm_rollback_ratio"] = round(rollback / (commit + rollback), 4)

    deadlocks = _stat(stats, "deadlock")
    if deadlocks is not None:
        values["dbm_deadlocks_total"] = deadlocks

    logical = _stat(stats, "logical reads", "logical read count")
    physical = _stat(stats, "physical reads", "physical read count")
    if logical and physical is not None:
        # 命中率 = 1 - 物理读/逻辑读。逻辑读为 0（实例刚起来）时不输出
        values["dbm_cache_hit_ratio"] = round(max(0.0, 1.0 - physical / logical), 4)

    scans = _stat(stats, "table scans", "full table scans", "table scan count")
    if scans is not None:
        values["dbm_full_scan_total"] = scans

    disk_sorts = _stat(stats, "disk sorts", "sort disk", "disk sort count")
    all_sorts = _stat(stats, "sorts", "sort count", "total sorts")
    if disk_sorts is not None and all_sorts:
        values["dbm_sort_disk_pct"] = _pct(disk_sorts, all_sorts)


def _collect_locks(cur: Any, values: Dict[SeriesKey, float]) -> None:
    for sql in ("SELECT COUNT(*) AS blocked FROM V$LOCK WHERE BLOCKED = 1",
                "SELECT COUNT(*) AS blocked FROM V$LOCK WHERE BLOCK = 1"):
        rows = _try_q(cur, sql, "V$LOCK")
        blocked = _num(_first(rows).get("blocked"))
        if blocked is not None:
            values["dbm_lock_waits_current"] = blocked
            return


def _collect_tablespace(cur: Any, values: Dict[SeriesKey, float]) -> None:
    """容量：DBA_DATA_FILES（总量）与 DBA_FREE_SPACE（空闲）在 Python 侧合并。

    不写成一条带相关子查询的 SQL：不同版本对 `GROUP BY` + 标量子查询的支持不一致，
    一条报错就整组丢。两条简单查询各自降级更耐受。
    """
    total_rows = _try_q(
        cur, "SELECT TABLESPACE_NAME, SUM(BYTES) AS total_bytes FROM DBA_DATA_FILES "
             "GROUP BY TABLESPACE_NAME", "DBA_DATA_FILES")
    if not total_rows:
        return
    free_rows = _try_q(
        cur, "SELECT TABLESPACE_NAME, SUM(BYTES) AS free_bytes FROM DBA_FREE_SPACE "
             "GROUP BY TABLESPACE_NAME", "DBA_FREE_SPACE")

    free_map: Dict[str, float] = {}
    for row in free_rows:
        name = str(row.get("tablespace_name") or "")
        value = _num(row.get("free_bytes"))
        if name and value is not None:
            free_map[name] = value

    used_total = 0.0
    total_total = 0.0
    worst_pct: Optional[float] = None
    for row in total_rows:
        name = str(row.get("tablespace_name") or "")
        total = _num(row.get("total_bytes")) or 0.0
        if total <= 0:
            continue
        free = free_map.get(name, 0.0)
        used = max(0.0, total - free)
        used_total += used
        total_total += total
        pct = _pct(used, total)
        if pct is not None:
            worst_pct = pct if worst_pct is None else max(worst_pct, pct)

    if used_total > 0:
        values["dbm_disk_used_bytes"] = used_total
    overall = _pct(used_total, total_total)
    if overall is not None:
        values["dbm_disk_used_pct"] = overall
    if worst_pct is not None:
        values["dbm_dm_tablespace_max_used_pct"] = worst_pct
