"""
SQL 标识符与条件安全工具

背景
----
MySQL 的标识符用反引号包裹，但**反引号可以出现在标识符内部**（需转义为双反引号）。
因此 `f"SELECT * FROM `{table}`"` 这种写法只要 table 里含一个反引号就能闭合上下文，
后续内容变成真实 SQL —— 这就是运维类接口最常见的注入面。

这里提供三件套：
- validate_identifier：白名单校验（库名/表名/列名只允许字母数字下划线 $）
- quote_ident：反引号安全转义（纵深防御，即使校验被绕过也不会逃逸）
- validate_where_condition：归档条件这类"允许用户写表达式"的场景，用黑名单挡掉
  堆叠语句、注释截断、UNION 与危险函数，同时保留 `col < '2024-01-01' AND ...` 的常规用法

用法
----
    from core.sql_safety import validate_identifier, quote_ident, validate_where_condition

    table = validate_identifier(table, "表名")
    await cursor.execute(f"SELECT COUNT(*) FROM {quote_ident(database)}.{quote_ident(table)}")
"""
from __future__ import annotations

import re
from typing import Optional

# 标识符白名单：与 MySQL 非保留标识符的常见子集一致。
# 不放开中文/短横线是有意的——需要这些字符的库表极罕见，放开等于放大攻击面。
_IDENT_RE = re.compile(r"^[A-Za-z0-9_$]+$")

# WHERE 条件里明确禁止的模式。
# 符号类用子串语义，关键字/函数类必须加 \b 词边界——否则 created_at 会被
# "create" 误伤、updated_at 会被 "update" 误伤。
_FORBIDDEN_PATTERNS = (
    (r";", "分号（不允许堆叠语句）"),
    (r"--", "行注释"),
    (r"#", "行注释"),
    (r"/\*", "块注释"),
    (r"\*/", "块注释"),
    (r"\\", "反斜杠转义"),
    (r"@@", "系统变量"),
    (r"\bunion\b", "UNION"),
    (r"\bselect\b", "子查询取值"),
    (r"\binsert\b", "INSERT"),
    (r"\bupdate\b", "UPDATE"),
    (r"\bdelete\b", "DELETE"),
    (r"\bdrop\b", "DROP"),
    (r"\balter\b", "ALTER"),
    (r"\bcreate\b", "CREATE"),
    (r"\btruncate\b", "TRUNCATE"),
    (r"\bgrant\b", "GRANT"),
    (r"\brevoke\b", "REVOKE"),
    (r"\bload_file\b", "LOAD_FILE"),
    (r"\binto\s+(out|dump)file\b", "写文件"),
    (r"\bbenchmark\s*\(", "BENCHMARK"),
    (r"\bsleep\s*\(", "SLEEP"),
    (r"\binformation_schema\b", "系统库"),
    (r"\bperformance_schema\b", "系统库"),
    (r"\bmysql\s*\.", "系统库"),
    (r"\bsys\s*\.", "系统库"),
)

MAX_CONDITION_LEN = 1000


class SqlSafetyError(ValueError):
    """标识符或条件非法（属于用户输入错误，调用方应映射为 400）"""


def validate_identifier(value: Optional[str], label: str = "标识符") -> str:
    """
    校验单个 SQL 标识符（库名 / 表名 / 列名）。

    :raises SqlSafetyError: 为空或含非法字符
    """
    if value is None or not str(value).strip():
        raise SqlSafetyError(f"{label}不能为空")
    text = str(value).strip()
    if len(text) > 64:  # MySQL 标识符上限
        raise SqlSafetyError(f"{label}长度不能超过 64 字符")
    if not _IDENT_RE.match(text):
        raise SqlSafetyError(f"{label}只能包含字母、数字和下划线")
    return text


def quote_ident(value: str) -> str:
    """
    用反引号包裹标识符，并转义内部反引号（`` ` `` → ``` `` ```）。

    即便没有先做 validate_identifier，这一步也能阻止标识符逃逸。
    """
    return "`" + str(value).replace("`", "``") + "`"


def validate_where_condition(condition: Optional[str], label: str = "过滤条件") -> str:
    """
    归档/清理类接口允许用户写 WHERE 条件，这里是唯一的人工表达式入口，
    因此用黑名单挡掉堆叠语句、注释截断、UNION 取值与危险函数。

    :return: 去掉首尾空白后的条件（空输入返回空串）
    :raises SqlSafetyError: 命中禁用子串或超长
    """
    if condition is None:
        return ""
    text = str(condition).strip()
    if not text:
        return ""
    if len(text) > MAX_CONDITION_LEN:
        raise SqlSafetyError(f"{label}长度不能超过 {MAX_CONDITION_LEN} 字符")

    lowered = text.lower()
    for pattern, reason in _FORBIDDEN_PATTERNS:
        if re.search(pattern, lowered):
            raise SqlSafetyError(f"{label}包含不允许的内容：{reason}")
    return text


# 只读语句允许的首个关键字（导出/预览类接口用）
_READONLY_PREFIXES = ("select", "show", "describe", "desc", "explain", "with", "use")

# 去注释：-- 与 # 行注释、/* */ 块注释（保守实现，够用于语句分类）
_LINE_COMMENT_RE = re.compile(r"(?:--\s|#)[^\n]*")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)


def strip_sql_comments(sql: str) -> str:
    """去掉 SQL 中的注释，防止 `/*x*/ DROP TABLE` 这类伪装成只读的语句。"""
    text = _BLOCK_COMMENT_RE.sub(" ", str(sql or ""))
    return _LINE_COMMENT_RE.sub(" ", text)


# 字面量与带引号标识符（单引号 / 双引号 / 反引号；MySQL 的 '' 与 \\ 转义一并处理）
_LITERAL_RE = re.compile(
    r"'(?:[^'\\]|\\.|'')*'|\"(?:[^\"\\]|\\.|\"\")*\"|`(?:[^`]|``)*`",
    re.S,
)


def _mask_literals(sql: str) -> str:
    """把字符串字面量与带引号标识符替换成空格，避免内容里的关键字误判。"""
    return _LITERAL_RE.sub(" ", sql)


def ensure_readonly_sql(sql: str, label: str = "SQL") -> str:
    """
    强制语句为只读（导出/预览 / ChatOps 查询专用）。

    - 去注释后，语句必须以 SELECT/SHOW/DESC(RIBE)/EXPLAIN/WITH/USE 开头
    - 不允许多语句（内部出现分号即拒绝，结尾一个分号允许）
    - 禁止写文件（INTO OUTFILE/DUMPFILE）与读取服务器文件（LOAD_FILE）
    - 禁止加锁读（FOR UPDATE / LOCK IN SHARE MODE）
    - 以 WITH 开头的可写 CTE（WITH ... DELETE/UPDATE/INSERT）同样拒绝
    - 禁止 SLEEP/BENCHMARK 这类拖垮连接的函数

    :return: 清理后的 SQL
    :raises SqlSafetyError: 非只读语句或含堆叠语句
    """
    text = strip_sql_comments(sql).strip().rstrip(";").strip()
    if not text:
        raise SqlSafetyError(f"{label}不能为空")
    lowered = text.lower()
    if not lowered.startswith(_READONLY_PREFIXES):
        raise SqlSafetyError(f"{label}仅允许只读查询（SELECT/SHOW/DESC/EXPLAIN）")
    if ";" in text:
        raise SqlSafetyError(f"{label}不允许包含多条语句")
    scanned = _mask_literals(lowered)
    if re.search(r"\binto\s+(out|dump)file\b", scanned):
        raise SqlSafetyError(f"{label}不允许写文件（INTO OUTFILE/DUMPFILE）")
    if re.search(r"\bload_file\s*\(|\bsleep\s*\(|\bbenchmark\s*\(", scanned):
        raise SqlSafetyError(f"{label}不允许调用 LOAD_FILE/SLEEP/BENCHMARK")
    if re.search(r"\bfor\s+update\b|\block\s+in\s+share\s+mode\b", scanned):
        raise SqlSafetyError(f"{label}不允许加锁读（FOR UPDATE / LOCK IN SHARE MODE）")
    if lowered.startswith("with") and re.search(
            r"\b(insert|update|delete|replace|merge)\b", scanned):
        raise SqlSafetyError(f"{label}不允许在 WITH 语句中执行写操作")
    return text
