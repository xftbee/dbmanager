"""回滚预案：执行前采集证据，执行后生成反向 SQL（CHG-2026-12-18-01 4.2）。

不变量
------
1. **没把握就标 unavailable**：识别不了语句、没有主键、binlog 不可用、结构差异里
   有生成不了的 DDL —— 都返回 `state="unavailable"` + 明确 `reason`，
   不生成「看着像能跑」的反向语句。
2. **不阻断主执行**：所有函数都吞掉自身异常并转成 unavailable，主执行结果不受影响。
3. **反向 SQL 原样保存**：生成后存入 `workflow_rollback_plans.sql_content` 并计算
   `sql_hash`，回滚单直接引用，人工不改（工单链路会按 4.1 复核 sql_hash）。
4. **回滚单自身不生成预案**（由调用方按 `kind` 判断），避免无限递归。

两类证据
--------
- DDL（ALTER / CREATE TABLE / CREATE|DROP INDEX）：执行前后各采一次结构快照，
  用 `schema_diff.compare_snapshots(source=执行前, target=执行后)` 得到「把执行后的
  结构改回执行前」的 DDL。DROP TABLE / TRUNCATE / RENAME 不做自动回滚
  （删数据不可逆；重命名的反向不是重建表，直接交给 schema_diff 会把表里的数据
  弄丢）。
- DML（INSERT / UPDATE / DELETE / REPLACE，单表）：执行前后各取一次 binlog 位点，
  执行后回读区间内的行事件，按 `binlog_row_image=FULL` 的 before/after 镜像生成
  反向语句（逆序执行）。要求 ROW 格式、FULL 行镜像、目标表有主键；任一不满足就
  不可用。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

ROLLBACK_AVAILABLE = "available"
ROLLBACK_UNAVAILABLE = "unavailable"
ROLLBACK_CONSUMED = "consumed"

#: evidence 落 TEXT 列（64KB 上限），留足余量
_EVIDENCE_MAX_CHARS = 48000
_DDL_DETAIL_MAX = 4000

# ── 语句解析 ────────────────────────────────────────────────────────────

_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
_LINE_COMMENT_RE = re.compile(r"(?:--|#)[^\n]*")

_IDENT = r'(?:`(?:[^`]|``)+`|"(?:[^"]|"")+"|[A-Za-z0-9_$]+)'
_REF = rf"(?P<ref>{_IDENT}(?:\s*\.\s*{_IDENT})?)"


def _strip_comments(sql: str) -> str:
    """去掉注释但**保留大小写**（表名在 MySQL 上可能区分大小写）。"""
    text = _BLOCK_COMMENT_RE.sub(" ", str(sql or ""))
    return _LINE_COMMENT_RE.sub(" ", text)


def _unquote(name: str) -> str:
    """去掉标识符引用符（MySQL 反引号 / PG 双引号）。"""
    s = name.strip()
    if len(s) >= 2 and s[0] == "`" and s[-1] == "`":
        return s[1:-1].replace("``", "`")
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1].replace('""', '"')
    return s


def _parse_table_ref(ref: str, database: Optional[str], *, pg: bool = False
                     ) -> Tuple[Optional[str], Optional[str]]:
    """解析 `[db.]table`（PG 为 `[schema.]table`）→ (表名, 错误原因)。

    MySQL 两段式的第一段是库名，必须与目标库一致；PG 两段式的第一段是
    schema，采集只覆盖 public，其他 schema 明确不支持。
    """
    m = re.fullmatch(rf"\s*({_IDENT})\s*(?:\.\s*({_IDENT})\s*)?", ref or "")
    if not m:
        return None, f"无法解析表名：{ref!r}"
    a = _unquote(m.group(1))
    b = m.group(2)
    if b is None:
        return a, None
    db_part, tbl = a, _unquote(b)
    if pg:
        if db_part.lower() != "public":
            return None, f"跨 schema 表引用 `{db_part}`.`{tbl}` 不在自动回滚支持范围（仅支持 public）"
        return tbl, None
    if database and db_part.lower() != str(database).lower():
        return None, f"跨库表引用 `{db_part}`.`{tbl}` 不在自动回滚支持范围"
    return tbl, None


def _first_word(upper_sql: str) -> str:
    m = re.match(r"^\s*\(*\s*([A-Z]+)", upper_sql or "")
    return m.group(1) if m else ""


def _ddl_tables(stmt: str, up: str, database: Optional[str], *, pg: bool = False
                ) -> Tuple[List[str], Optional[str], Optional[str]]:
    """解析单条 DDL → (涉及表, 不支持原因, 提示性 warning)。

    只认白名单形式；白名单之外一律返回原因（宁可不支持，不猜）。
    """
    # ALTER TABLE [ONLINE|IGNORE] tbl ...（MySQL）/ ALTER TABLE [ONLY] tbl ...（PG）
    m = re.match(rf"^\s*ALTER\s+(?:(?:ONLINE|IGNORE)\s+)*TABLE\s+(?:ONLY\s+)?{_REF}", stmt, re.I)
    if m:
        if re.search(r"\bRENAME\b", up):
            return [], "ALTER TABLE ... RENAME 的自动反向语句无法保证数据不丢，不做自动回滚", None
        t, err = _parse_table_ref(m.group("ref"), database, pg=pg)
        return ([t] if t else []), err, None

    # CREATE [TEMPORARY] TABLE [IF NOT EXISTS] tbl
    m = re.match(rf"^\s*CREATE\s+(?:TEMPORARY\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{_REF}", stmt, re.I)
    if m:
        t, err = _parse_table_ref(m.group("ref"), database, pg=pg)
        if err:
            return [], err, None
        return [t], None, (
            f"CREATE TABLE `{t}` 的反向语句是 DROP TABLE：会删除建表后写入的数据，执行回滚前请确认")

    # CREATE [UNIQUE|FULLTEXT|SPATIAL] INDEX idx ON tbl
    m = re.match(
        rf"^\s*CREATE\s+(?:(?:UNIQUE|FULLTEXT|SPATIAL)\s+)?INDEX\s+"
        rf"(?:IF\s+NOT\s+EXISTS\s+)?{_IDENT}\s+"
        rf"(?:USING\s+\w+\s+)?ON\s+{_REF}",
        stmt, re.I)
    if m:
        t, err = _parse_table_ref(m.group("ref"), database, pg=pg)
        return ([t] if t else []), err, None

    # DROP TABLE ...
    if re.match(r"^\s*DROP\s+(?:TEMPORARY\s+)?TABLE\b", up):
        return [], "DROP TABLE 删除的数据无法通过回滚 SQL 恢复（请依赖备份）", None

    # DROP INDEX idx ON tbl
    m = re.match(rf"^\s*DROP\s+INDEX\s+{_IDENT}\s+ON\s+{_REF}", stmt, re.I)
    if m:
        t, err = _parse_table_ref(m.group("ref"), database, pg=pg)
        return ([t] if t else []), err, None

    # TRUNCATE [TABLE] tbl
    if re.match(r"^\s*TRUNCATE\b", up):
        return [], "TRUNCATE 删除的数据无法通过回滚 SQL 恢复（请依赖备份）", None

    # 其余 DDL：CREATE VIEW / DATABASE / TRIGGER / PROCEDURE、DROP VIEW 等
    verb = _first_word(up)
    return [], f"不支持的 DDL 类型（{verb}）：无法自动生成可靠的反向语句", None


def _dml_table(stmt: str, database: Optional[str], *, pg: bool = False
               ) -> Tuple[Optional[str], Optional[str]]:
    """解析单表 DML 的目标表 → (表名, 不支持原因)。

    多表 UPDATE / DELETE ... JOIN 等一律不支持：binlog 里的反向语句虽然能逐行还原，
    但「哪些表受影响」靠猜测，宁可交人工。
    """
    # INSERT / REPLACE
    m = re.match(
        rf"^\s*(?:INSERT|REPLACE)\s+"
        rf"(?:(?:LOW_PRIORITY|DELAYED|HIGH_PRIORITY|IGNORE)\s+)*(?:INTO\s+)?{_REF}",
        stmt, re.I)
    if m:
        return _parse_table_ref(m.group("ref"), database, pg=pg)

    # UPDATE：表引用后到 SET 之间必须是空白（若有别名 / JOIN / 逗号 → 多表）
    m = re.match(rf"^\s*UPDATE\s+(?:(?:LOW_PRIORITY|IGNORE)\s+)*{_REF}", stmt, re.I)
    if m:
        rest = stmt[m.end():]
        ms = re.search(r"\bSET\b", rest, re.I)
        if not ms:
            return None, "无法定位 UPDATE 的 SET 子句"
        between = rest[:ms.start()].strip()
        if between:
            return None, "多表/带别名的 UPDATE 不在自动回滚支持范围"
        return _parse_table_ref(m.group("ref"), database, pg=pg)

    # DELETE：只认 `DELETE ... FROM tbl [WHERE ...]`
    m = re.match(
        rf"^\s*DELETE\s+(?:(?:LOW_PRIORITY|QUICK|IGNORE)\s+)*FROM\s+{_REF}",
        stmt, re.I)
    if m:
        rest = stmt[m.end():].lstrip()
        if rest.startswith(",") or re.match(r"^(?:JOIN|USING)\b", rest, re.I):
            return None, "多表 / JOIN 的 DELETE 不在自动回滚支持范围"
        return _parse_table_ref(m.group("ref"), database, pg=pg)

    return None, "无法解析 DML 的目标表（仅支持单表 INSERT/UPDATE/DELETE/REPLACE）"


def parse_plan(sql: str, database: Optional[str] = None, *, pg: bool = False) -> Dict[str, Any]:
    """识别脚本能否生成回滚预案。

    返回 {"mode": "ddl"|"dml"|"unsupported", "reason": str|None,
          "tables": [str], "warnings": [str], "statement_count": int}

    pg=True 时按 PostgreSQL 方言解析标识符（双引号、schema.table）。
    """
    text = _strip_comments(sql)
    stmts = [s for s in _split_statements(text) if s.strip()]
    out: Dict[str, Any] = {
        "mode": "unsupported", "reason": None, "tables": [], "warnings": [],
        "statement_count": len(stmts),
    }
    if not stmts:
        out["reason"] = "SQL 为空"
        return out

    kinds: List[str] = []
    tables: List[str] = []
    warnings: List[str] = []

    for stmt in stmts:
        up = re.sub(r"\s+", " ", stmt).strip().upper()
        first = _first_word(up)
        if first == "WITH":
            out["reason"] = "WITH（CTE）语句不在自动回滚支持范围"
            return out
        if first in ("INSERT", "UPDATE", "DELETE", "REPLACE"):
            t, err = _dml_table(stmt, database, pg=pg)
            if err:
                out["reason"] = err
                return out
            kinds.append("dml")
            if t not in tables:
                tables.append(t)
        elif first in ("ALTER", "CREATE", "DROP", "TRUNCATE", "RENAME"):
            if first == "RENAME":
                out["reason"] = "RENAME TABLE 不做自动回滚（重建表会丢数据，请人工处理）"
                return out
            ts, err, warn = _ddl_tables(stmt, up, database, pg=pg)
            if err:
                out["reason"] = err
                return out
            kinds.append("ddl")
            for t in ts:
                if t not in tables:
                    tables.append(t)
            if warn:
                warnings.append(warn)
        elif first == "SELECT":
            # 只有查询：没有可回滚的变更
            continue
        else:
            out["reason"] = f"不支持的语句类型（{first or '无法识别'}）"
            return out

    if not kinds:
        out["reason"] = "工单仅包含查询语句，没有需要回滚的数据/结构变更"
        return out
    if len(set(kinds)) > 1:
        out["reason"] = "脚本同时包含 DDL 与 DML，无法生成统一且可靠的回滚预案"
        return out
    if not tables:
        out["reason"] = "未能识别脚本涉及的表"
        return out
    out["mode"] = kinds[0]
    out["tables"] = tables
    out["warnings"] = warnings
    return out


def _split_statements(text: str) -> List[str]:
    """复用规则引擎的语句切分（能识别引号/反引号内的分号）。"""
    from services.sql_rule_service import split_statements
    return split_statements(text)


# ── SQL 字面量与行事件解析 ──────────────────────────────────────────────

def _sql_literal(value: Any) -> str:
    """把 binlog 行值转成 SQL 字面量。

    字符串按 MySQL 默认模式转义（反斜杠 + 单引号），并把控制字符写成转义序列，
    保证生成的语句复制出去人看也是干净的。
    """
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    if isinstance(value, datetime):
        return "'" + value.strftime("%Y-%m-%d %H:%M:%S.%f") + "'"
    if isinstance(value, date):
        return "'" + value.isoformat() + "'"
    if isinstance(value, time):
        return "'" + value.isoformat() + "'"
    if isinstance(value, timedelta):
        # TIME 列在 pymysqlreplication 里是 timedelta
        total = value.total_seconds()
        sign = "-" if total < 0 else ""
        total = abs(total)
        hh, rem = divmod(int(total), 3600)
        mm, ss = divmod(rem, 60)
        return f"'{sign}{hh:02d}:{mm:02d}:{ss:02d}'"
    if isinstance(value, (bytes, bytearray)):
        return "X'" + bytes(value).hex() + "'"
    if isinstance(value, (set, frozenset)):
        return "'" + ",".join(sorted(str(x) for x in value)) + "'"
    s = str(value)
    s = (s.replace("\\", "\\\\").replace("'", "''")
         .replace("\x00", "\\0").replace("\n", "\\n")
         .replace("\r", "\\r").replace("\x1a", "\\Z"))
    return "'" + s + "'"


def _canonical_values(row: Dict[str, Any], columns: List[Dict[str, Any]]) -> Dict[str, Any]:
    """把行事件里的键（真实列名或 UNKNOWN_COL<n>）对齐到列名。

    `use_column_name_cache=True` 时是真实列名；没有控制连接时会退化成
    `UNKNOWN_COL0` 这类占位键 —— 此时按序号映射到 information_schema 的列序。
    """
    by_name: Dict[str, str] = {}
    for c in columns:
        by_name[c["name"].lower()] = c["name"]

    out: Dict[str, Any] = {}
    for key, val in (row or {}).items():
        name = str(key)
        m = re.fullmatch(r"UNKNOWN_COL(\d+)", name, re.I)
        if m:
            idx = int(m.group(1))
            if idx >= len(columns):
                raise ValueError(f"binlog 列序号 {idx} 超出表结构列数 {len(columns)}")
            name = columns[idx]["name"]
        else:
            name = by_name.get(name.lower(), name)
        out[name] = val
    return out


def _reverse_statements(
    events: List[Dict[str, Any]],
    columns: Dict[str, List[Dict[str, Any]]],
    pks: Dict[str, List[str]],
) -> Tuple[Optional[str], Optional[str]]:
    """把按时间顺序的行事件转成逆序执行的反向 SQL。

    events 元素：{"action": "insert"|"update"|"delete", "table": str,
                  "values": {...}}（update 时含 "before" / "after"）。
    返回 (sql, 错误原因)。
    """
    stmts: List[str] = []
    for ev in reversed(events):
        table = ev["table"]
        cols = columns.get(table) or []
        col_names = [c["name"] for c in cols]
        generated = {c["name"] for c in cols if c.get("generated")}
        pk = pks.get(table) or []
        if not pk:
            return None, f"表 `{table}` 无主键，无法生成行级回滚语句"
        qt = "`" + table.replace("`", "``") + "`"

        def q(name: str) -> str:
            return "`" + name.replace("`", "``") + "`"

        if ev["action"] == "insert":
            vals = ev.get("values") or {}
            missing = [c for c in pk if c not in vals]
            if missing:
                return None, f"行事件缺少主键列 {missing}，无法定位插入行"
            where = " AND ".join(f"{q(k)} = {_sql_literal(vals[k])}" for k in pk)
            stmts.append(f"DELETE FROM {qt} WHERE {where} LIMIT 1")
        elif ev["action"] == "update":
            before = ev.get("before") or {}
            after = ev.get("after") or {}
            miss_b = [c for c in col_names if c not in before and c not in generated]
            miss_a = [c for c in pk if c not in after]
            if miss_b or miss_a:
                return None, (
                    f"行事件缺少完整的前后镜像（表 `{table}`；binlog_row_image 需为 FULL）")
            sets = [f"{q(c)} = {_sql_literal(before[c])}"
                    for c in col_names if c not in generated]
            where = " AND ".join(f"{q(k)} = {_sql_literal(after[k])}" for k in pk)
            stmts.append(f"UPDATE {qt} SET {', '.join(sets)} WHERE {where} LIMIT 1")
        elif ev["action"] == "delete":
            vals = ev.get("values") or {}
            miss = [c for c in col_names if c not in vals and c not in generated]
            if miss:
                return None, f"DELETE 行事件缺少列 {miss} 的旧值，无法重建插入语句"
            names = [c for c in col_names if c not in generated]
            col_sql = ", ".join(q(c) for c in names)
            val_sql = ", ".join(_sql_literal(vals[c]) for c in names)
            stmts.append(f"INSERT INTO {qt} ({col_sql}) VALUES ({val_sql})")
        else:
            return None, f"未知行事件类型 {ev['action']}"
    if not stmts:
        return None, "没有可生成反向语句的行事件"
    return ";\n".join(stmts) + ";", None


# ── binlog 读取 ─────────────────────────────────────────────────────────

def _binlog_pos_ge(file: Optional[str], pos: Optional[int],
                   end_file: str, end_pos: int) -> bool:
    """判断 (file,pos) 是否已到达或越过结束位点。"""
    if not file or pos is None:
        return False
    if file == end_file:
        return int(pos) >= int(end_pos)

    def _seq(name: str) -> int:
        m = re.search(r"(\d+)$", name or "")
        return int(m.group(1)) if m else -1

    return _seq(file) > _seq(end_file)


def _read_row_events_sync(
    settings: Dict[str, Any], schema: str, tables: List[str],
    start_file: str, start_pos: int, end_file: str, end_pos: int,
    max_events: int,
) -> List[Dict[str, Any]]:
    """同步读取 binlog 区间内目标表的行事件（在线程里跑）。"""
    from pymysqlreplication import BinLogStreamReader
    from pymysqlreplication.row_event import (
        DeleteRowsEvent, UpdateRowsEvent, WriteRowsEvent,
    )

    def _run(use_column_cache: bool) -> List[Dict[str, Any]]:
        kwargs = dict(
            connection_settings=settings,
            server_id=987000 + (abs(hash(settings.get("host", ""))) % 900),
            blocking=False,
            resume_stream=True,
            log_file=start_file,
            log_pos=int(start_pos),
            only_schemas=[schema],
            only_tables=tables,
            only_events=[WriteRowsEvent, UpdateRowsEvent, DeleteRowsEvent],
            use_column_name_cache=use_column_cache,
        )
        reader = BinLogStreamReader(**kwargs)
        events: List[Dict[str, Any]] = []
        try:
            for ev in reader:
                packet_pos = getattr(getattr(ev, "packet", None), "log_pos", None)
                if isinstance(ev, WriteRowsEvent):
                    for row in ev.rows:
                        events.append({"action": "insert", "table": ev.table,
                                       "values": dict(row.get("values") or {})})
                elif isinstance(ev, UpdateRowsEvent):
                    for row in ev.rows:
                        events.append({"action": "update", "table": ev.table,
                                       "before": dict(row.get("before_values") or {}),
                                       "after": dict(row.get("after_values") or {})})
                elif isinstance(ev, DeleteRowsEvent):
                    for row in ev.rows:
                        events.append({"action": "delete", "table": ev.table,
                                       "values": dict(row.get("values") or {})})
                if len(events) > max_events:
                    raise ValueError(
                        f"binlog 区间行事件超过上限 {max_events}，疑似范围过大或并发写入过多")
                if _binlog_pos_ge(reader.log_file, packet_pos, end_file, end_pos):
                    break
        finally:
            try:
                reader.close()
            except Exception:  # noqa: BLE001
                pass
        return events

    try:
        return _run(True)
    except Exception:
        # 账号没有控制连接所需权限时退化为不带列名缓存，改由序号映射列名
        return _run(False)


async def _read_row_events(host: str, port: int, user: str, password: str,
                           schema: str, tables: List[str],
                           start_file: str, start_pos: int,
                           end_file: str, end_pos: int,
                           max_events: int = 5000) -> List[Dict[str, Any]]:
    settings = {"host": host, "port": int(port), "user": user, "passwd": password}
    return await asyncio.to_thread(
        _read_row_events_sync, settings, schema, tables,
        start_file, start_pos, end_file, end_pos, max_events)


# ── 采集（执行前）──────────────────────────────────────────────────────

def _conn_info(instance: Any) -> Tuple[str, int, str]:
    return (str(getattr(instance, "host", "") or ""),
            int(getattr(instance, "port", 3306) or 3306),
            str(getattr(instance, "username", "") or ""))


async def _fetch_binlog_status(host: str, port: int, user: str, password: str) -> Optional[Dict[str, Any]]:
    import aiomysql
    from services.mysql_compat import fetch_binlog_status

    conn = await aiomysql.connect(
        host=host, port=port, user=user, password=password,
        connect_timeout=8, charset="utf8mb4", autocommit=True,
    )
    try:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            st = await fetch_binlog_status(cur)
            if not st:
                return None
            return {"file": st.get("File"), "pos": int(st.get("Position") or 0)}
    finally:
        conn.close()


async def _fetch_binlog_vars(host: str, port: int, user: str, password: str) -> Dict[str, Any]:
    import aiomysql
    conn = await aiomysql.connect(
        host=host, port=port, user=user, password=password,
        connect_timeout=8, charset="utf8mb4", autocommit=True,
    )
    try:
        out: Dict[str, Any] = {}
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                "SHOW VARIABLES WHERE Variable_name IN "
                "('log_bin','binlog_format','binlog_row_image')")
            for row in await cur.fetchall():
                name = str(row.get("Variable_name") or row.get("VARIABLE_NAME") or "").lower()
                out[name] = str(row.get("Value") or row.get("VARIABLE_VALUE") or "").upper()
        return out
    finally:
        conn.close()


async def _fetch_table_meta(host: str, port: int, user: str, password: str,
                            database: str, tables: List[str]) -> Dict[str, Dict[str, Any]]:
    """读取目标表列信息与主键：{table: {"columns": [...], "pk": [...]}}。"""
    import aiomysql
    conn = await aiomysql.connect(
        host=host, port=port, user=user, password=password,
        db=database, connect_timeout=8, charset="utf8mb4", autocommit=True,
    )
    try:
        meta: Dict[str, Dict[str, Any]] = {t: {"columns": [], "pk": []} for t in tables}
        placeholders = ", ".join(["%s"] * len(tables))
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                "SELECT TABLE_NAME, COLUMN_NAME, ORDINAL_POSITION, EXTRA "
                "FROM information_schema.COLUMNS "
                f"WHERE TABLE_SCHEMA = %s AND TABLE_NAME IN ({placeholders}) "
                "ORDER BY TABLE_NAME, ORDINAL_POSITION",
                (database, *tables))
            for row in await cur.fetchall():
                t = str(row.get("TABLE_NAME") or row.get("table_name") or "")
                name = str(row.get("COLUMN_NAME") or row.get("column_name") or "")
                extra = str(row.get("EXTRA") or row.get("extra") or "").upper()
                if t in meta and name:
                    meta[t]["columns"].append({
                        "name": name,
                        "ordinal": int(row.get("ORDINAL_POSITION") or row.get("ordinal_position") or 0),
                        "generated": "GENERATED" in extra,
                    })
            await cur.execute(
                "SELECT TABLE_NAME, COLUMN_NAME, SEQ_IN_INDEX "
                "FROM information_schema.STATISTICS "
                f"WHERE TABLE_SCHEMA = %s AND TABLE_NAME IN ({placeholders}) "
                "AND INDEX_NAME = 'PRIMARY' ORDER BY TABLE_NAME, SEQ_IN_INDEX",
                (database, *tables))
            for row in await cur.fetchall():
                t = str(row.get("TABLE_NAME") or row.get("table_name") or "")
                name = str(row.get("COLUMN_NAME") or row.get("column_name") or "")
                if t in meta and name:
                    meta[t]["pk"].append(name)
        for t in meta:
            meta[t]["columns"].sort(key=lambda c: c["ordinal"])
        return meta
    finally:
        conn.close()


async def capture_before(instance: Any, password: str, database: str,
                         sql: str) -> Dict[str, Any]:
    """执行前采集回滚证据。**永不抛异常**。

    返回值序列化前只保留必要字段；结构快照对象放在 `_snap_before`（不落库）。
    """
    capture: Dict[str, Any] = {"mode": "unsupported", "reason": None,
                               "plan": None, "error": None}
    password = password or ""
    try:
        from services.workflow_service import MYSQL_FAMILY_DB_TYPES, PG_FAMILY_DB_TYPES
        db_type = str(getattr(instance, "db_type", "") or "mysql").lower()
        is_pg = db_type in PG_FAMILY_DB_TYPES
        plan = parse_plan(sql, database, pg=is_pg)
        capture["plan"] = plan
        capture["mode"] = plan["mode"]
        if plan["mode"] == "unsupported":
            capture["reason"] = plan["reason"]
            return capture

        if is_pg:
            # PG 没有与 MySQL binlog 等价的「带前后行镜像的变更捕获」，DML 无法
            # 自动生成反向 SQL —— 明确标 unavailable 并说明原因，交人工准备。
            # DDL 仍走结构快照对比，下面继续采集执行前快照。
            if plan["mode"] == "dml":
                capture["error"] = (
                    "PostgreSQL 协议族没有与 MySQL binlog 等价的变更捕获，"
                    "DML 不支持自动生成回滚 SQL；请在工单外人工准备回滚脚本")
                return capture
        elif db_type not in MYSQL_FAMILY_DB_TYPES:
            capture["error"] = f"实例类型 {db_type} 暂不支持自动生成回滚预案"
            capture["mode"] = "unsupported"
            return capture

        if plan["mode"] == "ddl":
            from services.schema_snapshot import collect_snapshot, CollectorUnavailable
            try:
                snap = await collect_snapshot(
                    instance, password, database, tables=plan["tables"], include_ddl=True)
            except CollectorUnavailable as e:
                capture["error"] = f"执行前结构快照采集失败：{e}"
                return capture
            capture["_snap_before"] = snap
            return capture

        # DML：校验 binlog 前置条件 + 目标表元数据 + 起始位点
        host, port, user = _conn_info(instance)
        try:
            vars_ = await _fetch_binlog_vars(host, port, user, password)
        except Exception as e:  # noqa: BLE001
            capture["error"] = f"读取 binlog 配置失败：{e}"
            return capture
        if vars_.get("log_bin") not in ("ON", "1"):
            capture["error"] = "实例未开启 binlog，无法捕获行级回滚证据"
            return capture
        if vars_.get("binlog_format") != "ROW":
            capture["error"] = (
                f"binlog_format={vars_.get('binlog_format') or '?'}，需为 ROW 才能生成行级回滚")
            return capture
        if vars_.get("binlog_row_image") != "FULL":
            capture["error"] = (
                f"binlog_row_image={vars_.get('binlog_row_image') or '?'}，需为 FULL 才能还原整行")
            return capture

        try:
            meta = await _fetch_table_meta(host, port, user, password, database, plan["tables"])
        except Exception as e:  # noqa: BLE001
            capture["error"] = f"读取表结构元数据失败：{e}"
            return capture
        for t in plan["tables"]:
            info = meta.get(t) or {"columns": [], "pk": []}
            if not info["columns"]:
                capture["error"] = f"表 `{t}` 不存在或不可见，无法生成回滚预案"
                return capture
            if not info["pk"]:
                capture["error"] = f"表 `{t}` 无主键，无法唯一确定要回滚的行"
                return capture
        try:
            start = await _fetch_binlog_status(host, port, user, password)
        except Exception as e:  # noqa: BLE001
            capture["error"] = f"读取 binlog 起始位点失败：{e}"
            return capture
        if not start or not start.get("file"):
            capture["error"] = "无法获取 binlog 位点（权限不足或语句不兼容）"
            return capture
        capture["meta"] = meta
        capture["binlog_start"] = start
        return capture
    except Exception as e:  # noqa: BLE001 - 预案采集不得影响主执行
        capture["error"] = f"采集回滚证据时异常：{e}"
        return capture


# ── 生成预案（执行后）──────────────────────────────────────────────────

def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _unavailable(reason: str, evidence: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {"state": ROLLBACK_UNAVAILABLE, "reason": reason[:250],
            "sql_content": None, "sql_hash": None, "evidence": evidence or {}}


def _ddl_plan_from_diff(snap_before: Any, snap_after: Any, tables: List[str],
                        warnings_in: List[str]) -> Dict[str, Any]:
    from services.schema_diff import compare_snapshots, SEVERITY_ORDER

    diff = compare_snapshots(source=snap_before, target=snap_after)
    # 与 schema_diff 汇总 DDL 的排序一致：先删索引、再改列、再加列、最后加索引
    order = {"index_removed": 0, "index_changed": 0, "column_removed": 1,
             "column_type": 2, "column_nullable": 2, "column_default": 2,
             "column_comment": 3, "column_collation": 2,
             "column_added": 4, "index_added": 5, "index_renamed": 5}
    stmts: List[str] = []
    seen = set()
    warnings = list(warnings_in)
    ungenerated: List[str] = []

    for td in diff.tables:
        for it in sorted(td.items, key=lambda x: order.get(x.kind, 6)):
            if it.severity == "danger":
                warnings.append(f"{td.table}: {it.detail}")
            if not it.ddl:
                ungenerated.append(f"{td.table}.{it.object}（{it.manual_reason or it.detail}）")
                continue
            text = it.ddl.strip()
            if not text.endswith(";"):
                text += ";"
            if text in seen:
                continue
            seen.add(text)
            stmts.append(text)

    evidence: Dict[str, Any] = {
        "mode": "ddl",
        "tables": tables,
        "statement_count": len(stmts),
        "warnings": warnings[:20],
    }
    for err in list(getattr(snap_before, "errors", []) or [])[:5]:
        evidence["warnings"].append(f"执行前采集告警：{err}")
    for err in list(getattr(snap_after, "errors", []) or [])[:5]:
        evidence["warnings"].append(f"执行后采集告警：{err}")

    if ungenerated:
        return _unavailable(
            "结构差异中存在无法自动生成反向 DDL 的项：" + "、".join(ungenerated[:3]),
            evidence)
    if not stmts:
        return _unavailable("执行前后表结构没有差异，无需生成回滚 DDL", evidence)

    # 结构证据（截断保存，样本足够人工核对即可）
    before_ddl: Dict[str, str] = {}
    after_ddl: Dict[str, str] = {}
    for t in tables:
        tb = snap_before.tables.get(t)
        ta = snap_after.tables.get(t)
        if tb and getattr(tb, "raw_ddl", None):
            before_ddl[t] = str(tb.raw_ddl)[:_DDL_DETAIL_MAX]
        if ta and getattr(ta, "raw_ddl", None):
            after_ddl[t] = str(ta.raw_ddl)[:_DDL_DETAIL_MAX]
    evidence["before_ddl"] = before_ddl
    evidence["after_ddl"] = after_ddl

    sql = "\n".join(stmts)
    return {"state": ROLLBACK_AVAILABLE, "reason": None, "sql_content": sql,
            "sql_hash": _sha256(sql), "evidence": evidence}


async def build_plan(instance: Any, password: str, database: str,
                     capture: Optional[Dict[str, Any]], *,
                     affected_rows: int = 0) -> Dict[str, Any]:
    """执行成功后生成回滚预案。**永不抛异常**。"""
    password = password or ""
    try:
        if not capture:
            return _unavailable("未采集执行前证据，无法生成回滚预案")
        if capture.get("error"):
            return _unavailable(str(capture["error"]))
        plan = capture.get("plan") or {}
        mode = capture.get("mode") or plan.get("mode") or "unsupported"
        if mode == "unsupported":
            return _unavailable(plan.get("reason") or "语句不支持自动生成回滚预案")
        tables: List[str] = list(plan.get("tables") or [])
        warnings_in: List[str] = list(plan.get("warnings") or [])

        if mode == "ddl":
            from services.schema_snapshot import collect_snapshot, CollectorUnavailable
            snap_before = capture.get("_snap_before")
            if snap_before is None:
                return _unavailable("缺少执行前结构快照")
            try:
                snap_after = await collect_snapshot(
                    instance, password, database, tables=tables, include_ddl=True)
            except CollectorUnavailable as e:
                return _unavailable(f"执行后结构快照采集失败：{e}")
            result = _ddl_plan_from_diff(snap_before, snap_after, tables, warnings_in)
            return _finalize(result, database)

        # ── DML ────────────────────────────────────────────────
        if affected_rows <= 0:
            return _unavailable("执行影响 0 行，没有需要回滚的数据变更")
        start = capture.get("binlog_start") or {}
        if not start.get("file"):
            return _unavailable("缺少 binlog 起始位点")
        host, port, user = _conn_info(instance)
        try:
            end = await _fetch_binlog_status(host, port, user, password)
        except Exception as e:  # noqa: BLE001
            return _unavailable(f"读取 binlog 结束位点失败：{e}")
        if not end or not end.get("file"):
            return _unavailable("无法获取执行后的 binlog 位点")
        if end["file"] == start["file"] and end["pos"] <= start["pos"]:
            return _unavailable("执行前后 binlog 位点未变化，未捕获到数据变更")

        meta = capture.get("meta") or {}
        try:
            raw_events = await _read_row_events(
                host, port, user, password, database, tables,
                start["file"], start["pos"], end["file"], end["pos"],
                max_events=5000)
        except Exception as e:  # noqa: BLE001
            return _unavailable(f"读取 binlog 行事件失败：{e}")
        if not raw_events:
            return _unavailable(
                "binlog 区间内未找到目标表的行事件（可能未按 ROW 记录或事件已过期）")

        # 对齐列名
        columns = {t: list((meta.get(t) or {}).get("columns") or []) for t in tables}
        pks = {t: list((meta.get(t) or {}).get("pk") or []) for t in tables}
        events: List[Dict[str, Any]] = []
        for ev in raw_events:
            t = ev["table"]
            if t not in columns:
                return _unavailable(f"binlog 中出现未预期的表 `{t}`")
            try:
                if ev["action"] == "update":
                    events.append({
                        "action": "update", "table": t,
                        "before": _canonical_values(ev["before"], columns[t]),
                        "after": _canonical_values(ev["after"], columns[t]),
                    })
                else:
                    events.append({
                        "action": ev["action"], "table": t,
                        "values": _canonical_values(ev["values"], columns[t]),
                    })
            except Exception as e:  # noqa: BLE001 - 二进制列解码失败等
                return _unavailable(f"行事件解码失败：{e}")

        sql, err = _reverse_statements(events, columns, pks)
        if err or not sql:
            return _unavailable(err or "生成反向 SQL 失败")

        from core.config import settings
        max_stmts = int(getattr(settings, "ROLLBACK_MAX_STATEMENTS", 500) or 500)
        stmt_count = sql.count(";\n") + 1
        if stmt_count > max_stmts:
            return _unavailable(
                f"回滚语句 {stmt_count} 条超过上限 {max_stmts}（ROLLBACK_MAX_STATEMENTS），"
                "请人工编写回滚脚本")

        warnings = list(warnings_in)
        if len(events) != int(affected_rows):
            warnings.append(
                f"binlog 区间命中 {len(events)} 条行事件，与影响行数 {affected_rows} 不一致："
                "可能混入执行窗口内其他会话对同表的写入，请务必人工核对回滚语句")

        # 事件类型统计
        counts = {"insert": 0, "update": 0, "delete": 0}
        for ev in events:
            counts[ev["action"]] = counts.get(ev["action"], 0) + 1
        evidence = {
            "mode": "dml",
            "tables": tables,
            "binlog_start": start,
            "binlog_end": end,
            "event_count": len(events),
            "event_breakdown": counts,
            "affected_rows": int(affected_rows),
            "statement_count": stmt_count,
            "warnings": warnings[:20],
        }
        result = {"state": ROLLBACK_AVAILABLE, "reason": None,
                  "sql_content": sql, "sql_hash": _sha256(sql),
                  "evidence": evidence}
        return _finalize(result, database)
    except Exception as e:  # noqa: BLE001 - 预案生成永不打断主执行
        return _unavailable(f"生成回滚预案时异常：{e}")


def _finalize(result: Dict[str, Any], database: Optional[str]) -> Dict[str, Any]:
    """evidence 体积控制：超限时丢掉结构原文，保留摘要与告警。"""
    if result.get("state") != ROLLBACK_AVAILABLE:
        return result
    ev = result.get("evidence") or {}
    raw = json.dumps(ev, ensure_ascii=False, default=str)
    if len(raw) > _EVIDENCE_MAX_CHARS:
        for k in ("before_ddl", "after_ddl"):
            if k in ev:
                ev[k] = {"_truncated": "结构原文过长，已省略；请到库上 SHOW CREATE TABLE 核对"}
        ev.setdefault("warnings", []).append("证据体积过大，结构原文未保存")
    result["evidence"] = ev
    return result
