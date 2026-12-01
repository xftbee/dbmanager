"""Doris / StarRocks 的运行中查询、历史慢查询与锁视图。

为什么单开一个模块
------------------
这两个库没有 `performance_schema`，也没有 InnoDB 的锁表；慢日志不在 SQL 层：
Doris 的审计表是 FE 审计插件写的内部表（`__internal_schema.audit_log`，默认关闭），
StarRocks 需要单独部署 audit loader 才会建 `starrocks_audit_db__`。

所以这里的原则是**两路取数、缺一路说实话**：

1. 实时：`SHOW PROC '/current_queries'` —— 两个库都有，能拿到正在跑的查询。
   这是「慢查询正在发生」的唯一在库证据，且不需要开任何插件。
2. 历史：Doris 读 `audit_log`，StarRocks 探测审计库。
   拿不到时返回空列表 + `reason`，**绝不静默返回 []** ——
   空列表会被读成「最近没有慢查询」，而真相是「根本没在记」。

单位陷阱（实测，不是猜）
------------------------
- Doris `ExecTime` 是**数字毫秒**（2 秒的查询读到 1902）
- StarRocks 同类字段是**带单位字符串**（`2.015 s`、`3.418 KB`、`700 rows`）

同一列名两种类型，统一走 `parse_duration_ms` / `parse_size_bytes` 解析，
否则排序会把 `9.304 MB` 当成 9。
"""
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from models.connection import DbConnection
from services.db_executor import DorisExecutor, StarRocksExecutor
from services.db_executor import MySQLExecutor

logger = logging.getLogger(__name__)

#: 两个库都支持的运行中查询视图
LIVE_QUERIES_SQL = "SHOW PROC '/current_queries'"

_DURATION_UNITS = {
    "us": 0.001, "µs": 0.001, "μs": 0.001,
    "ms": 1.0,
    "s": 1000.0, "sec": 1000.0, "secs": 1000.0,
    "m": 60_000.0, "min": 60_000.0, "mins": 60_000.0,
    "h": 3_600_000.0,
}

_SIZE_UNITS = {
    "b": 1, "bytes": 1, "byte": 1,
    "kb": 1024, "kib": 1024,
    "mb": 1024 ** 2, "mib": 1024 ** 2,
    "gb": 1024 ** 3, "gib": 1024 ** 3,
    "tb": 1024 ** 4, "tib": 1024 ** 4,
}

#: 「数字 + 可选单位」。单位按长度从长到短排列，否则 `ms` 会被 `m` 先吃掉。
_DUR_PART = re.compile(
    r"(\d+(?:\.\d+)?)\s*(us|µs|μs|ms|secs|sec|mins|min|s|h|m)?",
    re.I,
)


def _num(text: str) -> Optional[float]:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> Optional[int]:
    """行数类字段：`700` / `700 rows` / `0` 都要成整数。

    不转的话 `700 rows` 会让排序与比较拿到 None，`0.0` 又会在前端显示成小数 ——
    「扫描 700.0 行」这种输出会让人怀疑数据是估算的。
    """
    if value is None:
        return None
    first = str(value).strip().split()[0] if str(value).strip() else ""
    n = _num(first)
    return int(n) if n is not None else None


def parse_duration_ms(value: Any) -> Optional[float]:
    """时长 → 毫秒。

    - 数字：按毫秒解释（Doris 口径，实测 2 秒查询读到 1902）
    - 字符串：按单位解释，支持 `2.015 s`、`1s 200ms` 这类写法

    用正则逐个匹配「数字 + 单位」再累加，而不是按分隔符切开 ——
    `2.015 s` 里数字和单位之间是空格，按空格切会把单位丢掉，
    「2.015 秒」被解析成 2.015 毫秒，排序直接错三个数量级。
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    raw = str(value).strip().lower()
    if not raw:
        return None
    direct = _num(raw)
    if direct is not None:
        return direct

    total = 0.0
    matched = False
    for m in _DUR_PART.finditer(raw):
        n = _num(m.group(1))
        if n is None:
            continue
        unit = (m.group(2) or "").lower()
        factor = _DURATION_UNITS.get(unit) if unit else 1.0
        if factor is None:
            continue
        # 裸数字按毫秒：与数字型入参保持一致
        total += n * factor
        matched = True

    # 去掉所有「数字 + 单位」后还有残留 → 这不是时长（例如 `700 rows`）。
    # 不校验的话 `700 rows` 会被解析成 700 毫秒，然后以「0.7 秒的慢查询」进列表。
    if _DUR_PART.sub("", raw).strip(" ,;") != "":
        return None
    return total if matched else None


def parse_size_bytes(value: Any) -> Optional[int]:
    """容量字符串 → 字节。`3.418 KB` / `9.304 MB` / `1.2GB` / 纯数字。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    raw = str(value).strip()
    if not raw:
        return None
    direct = _num(raw)
    if direct is not None:
        return int(direct)
    parts = raw.replace(",", "").split()
    if len(parts) >= 2:
        n = _num(parts[0])
        unit = parts[1].lower().strip(".")
        if n is not None and unit in _SIZE_UNITS:
            return int(n * _SIZE_UNITS[unit])
    # 无空格形态：123MB
    digits = ""
    for ch in raw:
        if ch.isdigit() or ch == ".":
            digits += ch
        else:
            break
    n = _num(digits)
    unit = raw[len(digits):].strip().lower()
    if n is not None and unit in _SIZE_UNITS:
        return int(n * _SIZE_UNITS[unit])
    return None


def _row_dicts(result: Dict[str, Any]) -> List[Dict[str, str]]:
    """把执行器的 (columns, rows) 转成小写键的字典列表。

    键统一小写：Doris 返回 `ExecTime`、StarRocks 返回 `ExecTime`，
    但历史审计表里是 `query_id` / `query_time`，混着写会让取值代码到处分支。
    """
    columns = [str(c).lower() for c in (result.get("columns") or [])]
    out: List[Dict[str, str]] = []
    for row in result.get("rows") or []:
        out.append({columns[i]: row[i] for i in range(min(len(columns), len(row)))})
    return out


async def _run(
    instance: DbConnection, password: str, sql: str, limit: int = 200,
) -> Dict[str, Any]:
    db_type = (getattr(instance, "db_type", "") or "").lower()
    executor = StarRocksExecutor if db_type == "starrocks" else DorisExecutor
    return await executor.execute_query(
        instance, password, "information_schema", sql, limit,
    )


async def _run_mysql_protocol(
    instance: DbConnection, password: str, sql: str, limit: int = 200,
) -> Dict[str, Any]:
    """审计表查询走原始 MySQL 协议执行器（不经过 Doris 执行器的库名兜底）。"""
    return await MySQLExecutor.execute_query(
        instance, password, "information_schema", sql, limit,
    )


# ── 运行中查询 ────────────────────────────────────────────────────


async def live_queries(
    instance: DbConnection,
    password: str,
    min_time_sec: float = 1.0,
    limit: int = 100,
) -> Dict[str, Any]:
    """正在执行的查询，按耗时降序。

    返回结构里带 `source` 与 `note`：这些行是「正在跑」而不是「历史慢查询」，
    调用方必须能把两者区分开 —— 否则用户会以为「慢查询只有 1 条」。
    """
    try:
        raw = await _run(instance, password, LIVE_QUERIES_SQL, limit * 2)
    except Exception as e:  # noqa: BLE001
        return {
            "available": False,
            "source": "current_queries",
            "reason": f"读取运行中查询失败：{str(e)[:200]}",
            "items": [],
        }

    items: List[Dict[str, Any]] = []
    for r in _row_dicts(raw):
        exec_ms = parse_duration_ms(r.get("exectime"))
        if exec_ms is None:
            continue
        if exec_ms < min_time_sec * 1000:
            continue
        items.append({
            "query_id": r.get("queryid") or None,
            "connection_id": r.get("connectionid") or None,
            "db_name": r.get("database") or None,
            "user": r.get("user") or None,
            "sql_text": r.get("statement") or None,
            "query_time_sec": round(exec_ms / 1000.0, 3),
            "rows_examined": _int(r.get("scanrows")),
            "rows_sent": _int(r.get("processrows")),
            "scan_bytes": parse_size_bytes(r.get("scanbytes")),
            "memory_bytes": parse_size_bytes(r.get("memoryusage")),
            "progress": r.get("progress") or r.get("execprogress") or None,
            "state": r.get("execstate") or None,
            "start_time": r.get("starttime") or None,
        })

    items.sort(key=lambda x: x["query_time_sec"], reverse=True)
    note = "运行中查询（SHOW PROC '/current_queries'）：只包含此刻还在跑的语句"
    if items and not any(i.get("sql_text") for i in items):
        note += "；当前版本不返回 SQL 文本，只能看到 query_id 与耗时指标"
    return {
        "available": True,
        "source": "current_queries",
        "note": note,
        "items": items[:limit],
        "scanned": len(items),
    }


# ── 历史慢查询 ────────────────────────────────────────────────────


async def doris_audit_slow(
    instance: DbConnection,
    password: str,
    min_time_sec: float = 1.0,
    limit: int = 100,
) -> Dict[str, Any]:
    """Doris 审计表里的慢查询。

    `audit_log` 是否存在与插件是否开启是两件事：表可能已建好但一行没写。
    两种情况给不同的 `reason` —— 「表不存在」要升级 Doris 或改配置，
    「表为空」只需打开 `enable_audit_plugin` 并重启 FE。
    """
    sql = (
        "SELECT `time`, `query_id`, `user`, `db`, `state`, `query_time`, "
        "`scan_rows`, `return_rows`, `stmt` "
        "FROM `__internal_schema`.`audit_log` "
        f"WHERE `query_time` >= {int(min_time_sec * 1000)} "
        "ORDER BY `time` DESC "
        f"LIMIT {int(limit)}"
    )
    try:
        raw = await _run_mysql_protocol(instance, password, sql, limit)
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if "Unknown" in msg or "doesn't exist" in msg or "not found" in msg.lower():
            reason = (
                "该 Doris 版本的 __internal_schema.audit_log 不可用"
                "（Doris 2.0 起由 FE 审计插件建表）"
            )
        else:
            reason = f"查询审计表失败：{msg[:200]}"
        return {"available": False, "source": "audit_log", "reason": reason, "items": []}

    items: List[Dict[str, Any]] = []
    for r in _row_dicts(raw):
        items.append({
            "query_id": r.get("query_id"),
            "db_name": r.get("db"),
            "user": r.get("user"),
            "sql_text": r.get("stmt"),
            "query_time_sec": round((parse_duration_ms(r.get("query_time")) or 0) / 1000.0, 3),
            "rows_examined": int(_num(r.get("scan_rows")) or 0),
            "rows_sent": int(_num(r.get("return_rows")) or 0),
            "state": r.get("state"),
            "last_seen": r.get("time"),
        })

    if not items:
        return {
            "available": False,
            "source": "audit_log",
            "reason": (
                "审计表存在但没有记录：Doris 默认不开启审计插件，"
                "需在 FE 配置 enable_audit_plugin=true 后重启 FE"
            ),
            "items": [],
        }
    return {"available": True, "source": "audit_log", "items": items}


async def starrocks_audit_slow(
    instance: DbConnection,
    password: str,
    min_time_sec: float = 1.0,
    limit: int = 100,
) -> Dict[str, Any]:
    """StarRocks 审计库里的慢查询（需部署 audit loader）。

    audit loader 是一个独立运行的 FE 侧进程，装好后会建
    `starrocks_audit_db__.starrocks_audit_tbl__`。没装就没有这个库，
    此时返回 `available=False` 并给出部署提示。
    """
    probe = (
        "SELECT TABLE_SCHEMA, TABLE_NAME FROM information_schema.tables "
        "WHERE TABLE_NAME = 'starrocks_audit_tbl__'"
    )
    try:
        found = _row_dicts(await _run(instance, password, probe, 10))
    except Exception as e:  # noqa: BLE001
        return {
            "available": False,
            "source": "audit_loader",
            "reason": f"探测审计库失败：{str(e)[:200]}",
            "items": [],
        }

    if not found:
        return {
            "available": False,
            "source": "audit_loader",
            "reason": (
                "未找到审计表 starrocks_audit_tbl__：需部署 StarRocks audit loader"
                "（FE 侧插件，非 SQL 层配置）"
            ),
            "items": [],
        }

    schema = found[0].get("table_schema") or "starrocks_audit_db__"
    sql = (
        f"SELECT `queryTime`, `queryId`, `user`, `db`, `queryMs`, `scanRows`, "
        f"`returnRows`, `stmt`, `state` "
        f"FROM `{schema}`.`starrocks_audit_tbl__` "
        f"WHERE `queryMs` >= {int(min_time_sec * 1000)} "
        "ORDER BY `queryTime` DESC "
        f"LIMIT {int(limit)}"
    )
    try:
        raw = await _run(instance, password, sql, limit)
    except Exception as e:  # noqa: BLE001
        return {
            "available": False,
            "source": "audit_loader",
            "reason": f"查询审计表失败：{str(e)[:200]}",
            "items": [],
        }

    items = [{
        "query_id": r.get("queryid"),
        "db_name": r.get("db"),
        "user": r.get("user"),
        "sql_text": r.get("stmt"),
        "query_time_sec": round((parse_duration_ms(r.get("queryms")) or 0) / 1000.0, 3),
        "rows_examined": int(_num(r.get("scanrows")) or 0),
        "rows_sent": int(_num(r.get("returnrows")) or 0),
        "state": r.get("state"),
        "last_seen": r.get("querytime"),
    } for r in _row_dicts(raw)]

    if not items:
        return {
            "available": False,
            "source": "audit_loader",
            "reason": "审计表存在但窗口内没有记录（audit loader 可能未运行）",
            "items": [],
        }
    return {"available": True, "source": "audit_loader", "items": items}


# ── 锁 ────────────────────────────────────────────────────────────


async def fe_locks(instance: DbConnection, password: str) -> Dict[str, Any]:
    """FE 锁视图。

    StarRocks 有 `sys.fe_locks`（lock_type / lock_object）；
    Doris 没有等价视图，`SHOW PROC '/transaction_locks'` 不存在 ——
    这时要明确说「看不到」而不是返回 0 把「没有锁」和「看不了」混为一谈。
    """
    db_type = (getattr(instance, "db_type", "") or "").lower()
    if db_type != "starrocks":
        return {
            "available": False,
            "reason": (
                "Doris 未提供 FE 锁视图（无 sys.fe_locks / transaction_locks），"
                "锁相关只能看事务列表与运行中查询"
            ),
            "items": [],
        }
    try:
        raw = _row_dicts(await _run(instance, password, "SELECT lock_type, lock_object FROM sys.fe_locks", 500))
    except Exception as e:  # noqa: BLE001
        return {"available": False, "reason": f"读取 sys.fe_locks 失败：{str(e)[:200]}", "items": []}

    return {
        "available": True,
        "items": [
            {"lock_type": r.get("lock_type"), "lock_object": r.get("lock_object")}
            for r in raw
        ],
        "note": "FE 内存锁快照：0 行表示此刻没有 FE 级锁对象，不等于没有事务在等行锁",
    }


# ── 统一入口 ──────────────────────────────────────────────────────


async def slow_queries(
    instance: DbConnection,
    password: str,
    min_time_sec: float = 1.0,
    limit: int = 100,
) -> Dict[str, Any]:
    """慢查询统一入口：历史优先，历史不可用时退回运行中查询。

    顺序不能反：运行中查询只有几条，历史才有统计意义。但历史需要插件，
    所以两者都要返回 `source`，让前端把「历史」和「正在跑」标清楚。
    """
    db_type = (getattr(instance, "db_type", "") or "").lower()
    history = (
        await starrocks_audit_slow(instance, password, min_time_sec, limit)
        if db_type == "starrocks"
        else await doris_audit_slow(instance, password, min_time_sec, limit)
    )

    live = await live_queries(instance, password, min_time_sec, limit)

    if history.get("available"):
        return {
            "available": True,
            "source": history["source"],
            "note": "来自审计表的历史慢查询",
            "items": history["items"],
            "live": live,
            "history_reason": None,
        }
    return {
        "available": bool(live.get("available")),
        "source": live.get("source"),
        "note": (
            "历史慢查询不可用，这里只是**正在运行**的查询；"
            f"原因：{history.get('reason')}"
        ),
        "items": live.get("items") or [],
        "live": live,
        "history_reason": history.get("reason"),
    }
