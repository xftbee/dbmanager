"""sqlglot 影子解析：与现有解析并行跑，只记账、不参与放行/拒绝判定。

契约（issue #12）
-----------------
1. **影子模式不影响任何现有判定结果**：调用方只用现有 `sql_scope` / 规则引擎的
   结论；本模块返回的差异只进日志与内存统计。
2. **可用且解析成功才采用其结构**：`extract_refs()` 在 sqlglot 缺失或解析失败时
   返回 `unparsed=True`（调用方仍须拒绝），绝不把「解析失败」当成「没有风险」。
3. **缺依赖/解析异常行为与现在完全一致**：整个模块惰性导入 sqlglot，任何异常
   都被吞掉并记入统计，不会把异常抛给业务主链路或改变响应。
4. **有界统计**：按语句类型 / 差异原因累计计数，最近差异只保留固定条数，
   通过 `/sql-rules/shadow-stats` 查看，避免长期运行内存增长。

当前覆盖范围：SQL 审核规则分类（`/sql-rules/test` 与 `/sql-rules/audit`）。
列权限 / 行过滤 / 导出链路暂不接入，等影子数据积累后再评估。
"""
from __future__ import annotations

import logging
import threading
from collections import Counter, deque
from typing import Any, Deque, Dict, List, Optional, Set

from services.sql_scope import SqlRefs

logger = logging.getLogger(__name__)

try:  # 可选依赖：缺失时整个模块降级为「只记 unavailable」
    import sqlglot
    from sqlglot import exp as _exp

    _HAS_SQLGLOT = True
    _IMPORT_ERROR = ""
    _SQLGLOT_VERSION = str(getattr(sqlglot, "__version__", ""))
except Exception as e:  # pragma: no cover - 取决于部署是否安装 sqlglot
    sqlglot = None  # type: ignore[assignment]
    _exp = None  # type: ignore[assignment]
    _HAS_SQLGLOT = False
    _IMPORT_ERROR = str(e)
    _SQLGLOT_VERSION = ""

#: 平台 db_type → sqlglot 方言名
_DIALECT_BY_DB_TYPE = {
    "mysql": "mysql", "mariadb": "mysql", "tidb": "mysql",
    "oceanbase": "mysql", "doris": "mysql", "starrocks": "mysql",
    "postgresql": "postgres", "postgres": "postgres",
    "opengauss": "postgres", "greenplum": "postgres",
    "oracle": "oracle", "dm8": "oracle", "dameng": "oracle",
    "clickhouse": "clickhouse",
}

_MAX_RECENT_DIFFS = 50
_PREVIEW_CHARS = 160

_lock = threading.Lock()
_STATS: Dict[str, Any] = {
    "evaluated": 0,
    "compared": 0,
    "diff_total": 0,
    "shadow_unavailable": 0,
    "shadow_parse_error": 0,
    "by_statement_type": Counter(),
    "by_diff_reason": Counter(),
    "by_type_transition": Counter(),
}
_RECENT_DIFFS: Deque[Dict[str, Any]] = deque(maxlen=_MAX_RECENT_DIFFS)


def available() -> bool:
    return bool(_HAS_SQLGLOT)


def status() -> Dict[str, Any]:
    return {
        "available": available(),
        "version": _SQLGLOT_VERSION,
        "import_error": _IMPORT_ERROR if not available() else "",
        "recent_capacity": _MAX_RECENT_DIFFS,
    }


def reset_stats() -> None:
    """清空内存统计（测试用；线上查看走 shadow_stats）。"""
    with _lock:
        _STATS["evaluated"] = 0
        _STATS["compared"] = 0
        _STATS["diff_total"] = 0
        _STATS["shadow_unavailable"] = 0
        _STATS["shadow_parse_error"] = 0
        _STATS["by_statement_type"].clear()
        _STATS["by_diff_reason"].clear()
        _STATS["by_type_transition"].clear()
        _RECENT_DIFFS.clear()


def _dialect_for(db_type: Optional[str]) -> Optional[str]:
    if not db_type:
        return None
    return _DIALECT_BY_DB_TYPE.get(str(db_type).lower())


def _kind_of(node: Any) -> str:
    """sqlglot AST 节点 → 平台语句类型（与 sql_rule_service.classify 口径对齐）。"""
    if node is None:
        return "OTHER"
    exp = _exp
    # EXPLAIN / DESCRIBE SELECT ... 这类取内部真正语句的类型
    for cls_name in ("Describe", "Explain"):
        cls = getattr(exp, cls_name, None)
        if cls is not None and isinstance(node, cls) and getattr(node, "this", None) is not None:
            return _kind_of(node.this)
    mapping = (
        (getattr(exp, "Union", None), "SELECT"),
        (getattr(exp, "Select", None), "SELECT"),
        (getattr(exp, "Insert", None), "INSERT"),
        (getattr(exp, "Update", None), "UPDATE"),
        (getattr(exp, "Delete", None), "DELETE"),
        (getattr(exp, "Drop", None), "DROP"),
        (getattr(exp, "TruncateTable", None), "TRUNCATE"),
        (getattr(exp, "Alter", None), "ALTER"),
        (getattr(exp, "Create", None), "CREATE"),
    )
    for cls, kind in mapping:
        if cls is not None and isinstance(node, cls):
            return kind
    return "OTHER"


def _collect_node(node: Any) -> Dict[str, Any]:
    exp = _exp
    ctes: Set[str] = set()
    for c in node.find_all(exp.CTE):
        name = getattr(c, "alias_or_name", "") or ""
        if name:
            ctes.add(str(name).lower())
    tables: Set[str] = set()
    for t in node.find_all(exp.Table):
        name = str(t.name or "").strip().lower()
        if not name or name in ctes:
            continue
        tables.add(name)
    columns: Set[str] = set()
    for c in node.find_all(exp.Column):
        name = str(c.name or "").strip().lower()
        if name:
            columns.add(name)
    has_star = False
    for _ in node.find_all(exp.Star):
        has_star = True
        break
    return {
        "kind": _kind_of(node),
        "tables": sorted(tables),
        "columns": sorted(columns),
        "has_star": has_star,
    }


def parse(sql: str, db_type: Optional[str] = None) -> Dict[str, Any]:
    """用 sqlglot 解析 SQL（失败不抛异常，返回 parsed=False + error）。"""
    out: Dict[str, Any] = {
        "available": available(),
        "parsed": False,
        "error": None,
        "dialect": _dialect_for(db_type),
        "statements": [],
        "statement_types": [],
        "tables": [],
        "columns": [],
        "has_star": False,
    }
    if not out["available"]:
        out["error"] = "sqlglot 未安装"
        return out
    text = str(sql or "").strip()
    if not text:
        out["error"] = "空语句"
        return out
    try:
        kwargs: Dict[str, Any] = {}
        if out["dialect"]:
            kwargs["read"] = out["dialect"]
        nodes = sqlglot.parse(text, **kwargs)
    except Exception as e:  # noqa: BLE001 - 影子解析异常绝不外抛
        out["error"] = f"{type(e).__name__}: {e}"[:300]
        return out
    statements: List[Dict[str, Any]] = []
    for node in nodes or []:
        if node is None:
            continue
        try:
            statements.append(_collect_node(node))
        except Exception as e:  # noqa: BLE001
            out["error"] = f"AST 遍历失败: {type(e).__name__}: {e}"[:300]
            return out
    if not statements:
        out["error"] = "未解析出语句"
        return out
    tables: Set[str] = set()
    columns: Set[str] = set()
    has_star = False
    for st in statements:
        tables.update(st["tables"])
        columns.update(st["columns"])
        has_star = has_star or bool(st["has_star"])
    out.update({
        "parsed": True,
        "statements": statements,
        "statement_types": [st["kind"] for st in statements],
        "tables": sorted(tables),
        "columns": sorted(columns),
        "has_star": has_star,
    })
    return out


def extract_refs(sql: str, db_type: Optional[str] = None) -> SqlRefs:
    """按 `SqlRefs` 契约返回 sqlglot 结构（供后续灰度使用，当前不做判定）。

    失败/缺依赖 → `unparsed=True`，调用方仍须拒绝；解析成功才采用其表/列集合。
    注意：这里 columns 是语句引用的全部列（未区分投影与过滤列），
    真要用于列级授权需另行拆分，不能直接套用。
    """
    res = parse(sql, db_type=db_type)
    if not res.get("parsed"):
        return SqlRefs(unparsed=True,
                       reason=f"sqlglot 不可用或解析失败：{res.get('error') or '未知原因'}")
    kind = (res["statement_types"][0] if res["statement_types"] else "OTHER").lower()
    if kind not in ("select", "insert", "update", "delete"):
        kind = "other"
    refs = SqlRefs(
        kind=kind,
        tables=set(res.get("tables") or []),
        columns=set(res.get("columns") or []),
        has_star=bool(res.get("has_star")),
        unparsed=False,
    )
    return refs


def _norm_set(values: Any) -> Set[str]:
    return {str(v).strip().lower() for v in (values or []) if str(v).strip()}


def record(sql: str, legacy_analysis: Dict[str, Any],
           db_type: Optional[str] = None,
           source: str = "") -> Optional[Dict[str, Any]]:
    """影子双跑并记录差异。**绝不抛异常、绝不改变 legacy_analysis**。"""
    try:
        return _record_inner(sql, legacy_analysis or {}, db_type=db_type, source=source)
    except Exception as e:  # noqa: BLE001 - 影子路径任何异常都不影响主流程
        logger.debug("sql_shadow 记录异常（忽略）: %s", e)
        return None


def _record_inner(sql: str, legacy: Dict[str, Any], *, db_type: Optional[str],
                  source: str) -> Dict[str, Any]:
    legacy_type = str(legacy.get("sql_type") or "OTHER").upper()
    with _lock:
        _STATS["evaluated"] += 1
        _STATS["by_statement_type"][legacy_type] += 1

    shadow = parse(sql, db_type=db_type)
    if not shadow["available"]:
        with _lock:
            _STATS["shadow_unavailable"] += 1
        return {"available": False, "parsed": False, "diffs": [],
                "reason": "sqlglot 未安装"}
    if not shadow["parsed"]:
        with _lock:
            _STATS["shadow_parse_error"] += 1
        logger.debug("sql_shadow 解析失败（不影响判定）: %s | %s",
                     shadow.get("error"), str(sql)[:80])
        return {"available": True, "parsed": False, "diffs": [],
                "reason": shadow.get("error")}

    shadow_type = (shadow["statement_types"][0] if shadow["statement_types"] else "OTHER")
    diffs: List[Dict[str, Any]] = []
    if legacy_type != shadow_type:
        diffs.append({
            "kind": "statement_type",
            "reason": "statement_type_mismatch",
            "legacy": legacy_type,
            "shadow": shadow_type,
        })

    # 表/列集合：与现有手写解析（sql_scope）对照
    legacy_unparsed = True
    try:
        from services import sql_scope
        refs = sql_scope.extract(sql)
        legacy_unparsed = bool(refs.unparsed)
        legacy_tables = {str(t).strip().lower() for t in refs.tables}
        legacy_cols = ({str(c).strip().lower() for c in refs.columns}
                       | {str(c).strip().lower() for c in (refs.filter_columns or {}).keys()})
        shadow_tables = _norm_set(shadow.get("tables"))
        shadow_cols = _norm_set(shadow.get("columns"))
        if legacy_tables != shadow_tables:
            diffs.append({
                "kind": "tables",
                "reason": "tables_mismatch",
                "legacy": sorted(legacy_tables),
                "shadow": sorted(shadow_tables),
                "legacy_unparsed": legacy_unparsed,
            })
        if legacy_cols != shadow_cols:
            diffs.append({
                "kind": "columns",
                "reason": "columns_mismatch",
                "legacy": sorted(legacy_cols),
                "shadow": sorted(shadow_cols),
                "legacy_unparsed": legacy_unparsed,
            })
    except Exception as e:  # noqa: BLE001 - sql_scope 异常不影响影子记录类型差异
        diffs.append({
            "kind": "legacy_error",
            "reason": "legacy_parse_error",
            "detail": f"{type(e).__name__}: {e}"[:200],
        })

    rec: Dict[str, Any] = {
        "available": True,
        "parsed": True,
        "source": source,
        "db_type": db_type,
        "legacy_type": legacy_type,
        "shadow_type": shadow_type,
        "legacy_unparsed": legacy_unparsed,
        "sql_preview": str(sql)[:_PREVIEW_CHARS],
        "diffs": diffs,
    }
    with _lock:
        _STATS["compared"] += 1
        if diffs:
            _STATS["diff_total"] += 1
            for d in diffs:
                _STATS["by_diff_reason"][d["reason"]] += 1
            if legacy_type != shadow_type:
                _STATS["by_type_transition"][f"{legacy_type}->{shadow_type}"] += 1
            _RECENT_DIFFS.appendleft(rec)
    if diffs:
        logger.info("sql_shadow diff: legacy=%s shadow=%s reasons=%s sql=%.80s",
                    legacy_type, shadow_type,
                    ",".join(d["reason"] for d in diffs), str(sql))
    return rec


def shadow_stats() -> Dict[str, Any]:
    """内存统计快照：按语句类型 / 差异原因查看。"""
    with _lock:
        return {
            **status(),
            "evaluated": _STATS["evaluated"],
            "compared": _STATS["compared"],
            "diff_total": _STATS["diff_total"],
            "shadow_unavailable": _STATS["shadow_unavailable"],
            "shadow_parse_error": _STATS["shadow_parse_error"],
            "by_statement_type": dict(_STATS["by_statement_type"].most_common()),
            "by_diff_reason": dict(_STATS["by_diff_reason"].most_common()),
            "by_type_transition": dict(_STATS["by_type_transition"].most_common()),
            "recent_diffs": list(_RECENT_DIFFS),
        }
