"""SQL 引用提取：为表级 / 列级权限判定提供「这条语句碰了哪些表、哪些列」。

为什么手写而不是引入 sqlglot
---------------------------
1. `sqlglot` 是可选依赖，缺了就不能启动；而权限判定属于平台基线能力。
2. 更关键的是**失败语义**：解析器遇到不认识的语法通常返回 None 或抛异常，
   调用方很容易写成「解析不了就放行」——那就等于没有权限控制。
   这里的契约是反过来的：认不出来就 `unparsed=True`，调用方必须拒绝。

所以这个模块的目标不是「解析 SQL」，而是「在没有把握时敢说没把握」。
它只处理能确定的部分：

- 去掉注释与字符串字面量（否则 `-- from t` 会凭空造出一张表）
- 语句类型：SELECT / INSERT / UPDATE / DELETE / 其他(DDL 等)
- 表名：`FROM` / `JOIN` / `INTO` / `UPDATE` 之后，含逗号连接的多表
- 列名：SELECT 列表、INSERT 列清单、UPDATE 的 SET 左侧
- 隐式读列：`WHERE` / `ORDER BY` / `GROUP BY` / `HAVING` / `ON`、`SET` 右值。
  这些列不进入结果集，但**能反推取值**，见 `_collect_filter_columns`
- `*` / `t.*` 单独标记：列级授权下无法证明它没碰受限列

不处理的（一律进 `unparsed`，宁严不松）：
CTE(`WITH`)、子查询里带别名再外层引用、UNION、存储过程调用、动态 SQL。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

#: 标识符：反引号 / 双引号 / 方括号 / 裸标识符
_IDENT = r"(?:`[^`]+`|\"[^\"]+\"|\[[^\]]+\]|[A-Za-z_][\w$]*)"
#: 可带库前缀的标识符，如 `db`.`t` / db.t
_QUALIFIED = rf"(?:{_IDENT}\s*\.\s*)?{_IDENT}"

#: FROM 子句到下一个顶层关键字为止
_FROM_END = re.compile(
    r"\b(where|group\s+by|order\s+by|having|limit|union|window|for\s+update|lock\s+in)\b",
    re.I,
)

#: 这些关键字出现在 SELECT 列表里说明语句形态超出本模块能力
_UNSUPPORTED_HINTS = re.compile(r"\b(with|union|intersect|except)\b", re.I)


def _strip_literals(sql: str) -> str:
    """去掉注释与字符串字面量。**保持长度不变**（内容换成空格，引号保留）。

    必须先去字面量再找表名：`WHERE note = 'from orders'` 里的 from
    会被任何朴素正则当成表引用。

    为什么强调保长度：行级过滤要靠位置切片把谓词插进原 SQL，
    一旦掩码改变了字符偏移，`sql[:pos]` 切出来的就是错位的半截语句。
    所以这里不能用「整段替换成一个空格」的写法。
    """
    out: List[str] = list(sql)
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        # 行注释：-- 或 #（MySQL）
        if ch == "-" and sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
            i = j
            continue
        if ch == "#":
            j = sql.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
            i = j
            continue
        # 块注释
        if ch == "/" and sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                out[k] = " "
            i = j
            continue
        # 字符串字面量（'...'，支持 '' 转义与反斜杠转义）
        if ch in ("'", '"'):
            quote = ch
            start = i
            i += 1
            while i < n:
                if sql[i] == "\\":
                    i += 2
                    continue
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            # 保留首尾引号，中间抹平：正则仍能看出"这里是个字面量"
            for k in range(start + 1, min(i - 1, n)):
                out[k] = " "
            continue
        i += 1
    return "".join(out)


#: 保长度掩码，供位置切片使用（语义与 `_strip_literals` 相同）
mask = _strip_literals


def _norm_ident(raw: str) -> str:
    """归一化标识符：去引号、去库前缀、转小写。"""
    s = raw.strip()
    for pair in (("`", "`"), ('"', '"'), ("[", "]")):
        if s.startswith(pair[0]) and s.endswith(pair[1]) and len(s) >= 2:
            s = s[1:-1]
            break
    if "." in s:
        s = s.rsplit(".", 1)[-1]
    for pair in (("`", "`"), ('"', '"'), ("[", "]")):
        if s.startswith(pair[0]) and s.endswith(pair[1]) and len(s) >= 2:
            s = s[1:-1]
            break
    return s.strip().lower()


def _split_top_level(text: str, sep: str = ",") -> List[str]:
    """按顶层分隔符切分，忽略括号内的分隔符。"""
    parts: List[str] = []
    depth = 0
    cur: List[str] = []
    for ch in text:
        if ch in "(":
            depth += 1
        elif ch in ")":
            depth = max(0, depth - 1)
        if ch == sep and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if cur:
        parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


@dataclass
class SqlRefs:
    """一条语句的引用集合。`unparsed=True` 时调用方必须拒绝受限用户。"""

    kind: str = ""                       # select / insert / update / delete / other
    tables: Set[str] = field(default_factory=set)
    #: 投影 / 写入目标列（结果集里真的会出现，或者会被改写）
    columns: Set[str] = field(default_factory=set)
    #: 条件与排序里出现的列 → 出处子句（"WHERE" / "ORDER BY" …）。
    #: 单独放一个字段是为了报错时能说清「是被 WHERE 拦下的」，
    #: 否则用户看着 `SELECT id` 被拒只会觉得功能坏了。
    filter_columns: Dict[str, str] = field(default_factory=dict)
    #: SELECT 列表里定义的别名（ORDER BY 等子句引用别名时不算读列）
    aliases: Set[str] = field(default_factory=set)
    has_star: bool = False               # 出现 * 或 t.*
    unparsed: bool = False
    reason: str = ""

    def describe(self) -> str:
        t = "、".join(sorted(self.tables)) or "（未识别到表）"
        return f"{self.kind or '未知'} → 表 {t}"


#: 表达式里出现但不代表列的词
_KEYWORDS = frozenset(
    "as distinct all case when then else end null true false and or not interval "
    "is in like between desc asc from where cast "
    # 条件/排序子句里的常见记号。不排除的话 `WHERE a IS NOT NULL` 会把
    # not / null 当成未授权列，正常查询被误拒，用户会以为功能是坏的。
    "exists any some nulls first last regexp rlike div mod binary collate "
    "escape separator unknown".split()
)

#: `INTERVAL 7 DAY` 这类时间字面量：单位不是列名，但它也不在 SQL 关键字表里，
#: 不专门处理就会被当成未授权列（`WHERE t > NOW() - INTERVAL 7 DAY` 直接误拒）。
_INTERVAL_LITERAL = re.compile(
    r"\binterval\s+[^()]{0,30}?\b"
    r"(?:microsecond|second|minute|hour|day|week|month|quarter|year)\b",
    re.I,
)


def _expr_columns(expr: str) -> Set[str]:
    """从表达式里挑出真正的列引用。

    判定规则简单但够用：**后面紧跟左括号的标识符是函数名，不是列**。
    不这么做的话 `count(*)` 会把 `count` 当成列，`SELECT count(*) FROM orders`
    在列级授权下会被误拒 —— 误拒比误放安全，但会让人觉得功能是坏的。
    """
    cols: Set[str] = set()
    expr = _INTERVAL_LITERAL.sub(" ", expr)
    for m in re.finditer(_QUALIFIED, expr):
        if re.match(r"\s*\(", expr[m.end():]):
            continue                      # 函数名
        name = _norm_ident(m.group(0))
        if name and name not in _KEYWORDS:
            cols.add(name)
    # 去掉 AS 后面的别名（别名不是列）
    for m in re.finditer(rf"\bas\s+({_IDENT})", expr, re.I):
        cols.discard(_norm_ident(m.group(1)))
    return cols


#: 裸别名的前一段以这些符号收尾，说明最后那个词是操作数而不是别名
#: （`SELECT a + b` 里的 b 是列，`SELECT a b` 里的 b 才是别名）
_BAD_ALIAS_TAIL = set("+-*/%(,<>=!|&^~")


def _select_alias(item: str) -> str:
    """取 SELECT 列表项的别名（`x AS n` / `x n`），没有则返回空串。

    别名要单独记：`ORDER BY` / `GROUP BY` / `HAVING` 允许引用别名，
    那几列已经在投影里判过了，重复计入就会把合法查询拒掉。
    """
    m = re.search(rf"\bas\s+({_IDENT})\s*$", item, re.I)
    if m:
        return _norm_ident(m.group(1))
    m = re.match(rf"^(.+?)\s+({_IDENT})$", item, re.S)
    if not m:
        return ""
    head = m.group(1).rstrip()
    if not head or head[-1] in _BAD_ALIAS_TAIL or head.endswith("."):
        return ""
    # `SELECT DISTINCT a` / `SELECT ALL a` 的最后一段是列而不是别名
    if _norm_ident(head) in _KEYWORDS:
        return ""
    return _norm_ident(m.group(2))


def _extract_select(clean: str) -> SqlRefs:
    refs = SqlRefs(kind="select")
    m = re.search(r"\bselect\b", clean, re.I)
    if not m:
        refs.unparsed = True
        refs.reason = "找不到 SELECT 关键字"
        return refs

    # SELECT 列表：到第一个顶层 FROM 为止
    after = clean[m.end():]
    fm = re.search(r"\bfrom\b", after, re.I)
    select_list = after[: fm.start()] if fm else after
    if not fm:
        # `SELECT 1` 这类没有 FROM 的语句：不碰任何表，无需受限
        if select_list.strip():
            for item in _split_top_level(select_list):
                if item.strip() == "*":
                    refs.has_star = True
        return refs

    for item in _split_top_level(select_list):
        s = item.strip()
        if not s:
            continue
        if s == "*" or s.endswith(".*"):
            refs.has_star = True
            continue
        alias = _select_alias(s)
        if alias:
            refs.aliases.add(alias)
        # 函数调用：`count(*)` 记 star；其余从表达式里挑列
        if "(" in s:
            if re.search(r"\(\s*\*\s*\)", s):
                refs.has_star = True
            cols = _expr_columns(s)
            if alias:
                cols.discard(alias)       # 裸别名（`upper(name) n`）不是列
            refs.columns |= cols
            continue
        # 去掉别名：`a AS x` / `a x`；顺带剥掉前导 DISTINCT/ALL，
        # 否则 `SELECT DISTINCT id` 会把 distinct 当成列名去判定。
        body = re.sub(r"^(?:distinct|all)\s+", "", s, flags=re.I)
        token = re.split(r"\s+as\s+|\s+", body, maxsplit=1, flags=re.I)[0]
        if re.fullmatch(_QUALIFIED, token):
            refs.columns.add(_norm_ident(token))
        else:
            refs.unparsed = True
            refs.reason = f"无法识别的选择项：{s[:40]}"
            return refs
    return refs


def _collect_tables(clean: str, refs: SqlRefs) -> None:
    """收集 FROM / JOIN / INTO / UPDATE / TRUNCATE 后面的表名。"""
    for m in re.finditer(rf"\b(?:from|join|into|update|truncate\s+table)\s+({_QUALIFIED})",
                         clean, re.I):
        refs.tables.add(_norm_ident(m.group(1)))

    # FROM 子句里的逗号多表：`FROM a, b`
    for m in re.finditer(r"\bfrom\b", clean, re.I):
        head = clean[m.end():]
        end = _FROM_END.search(head)
        clause = head[: end.start()] if end else head
        # 只取顶层逗号（子查询里的逗号不算）
        if "," in clause:
            for part in _split_top_level(clause):
                token = re.split(r"\s+", part.strip(), maxsplit=1)[0]
                if re.fullmatch(_QUALIFIED, token):
                    refs.tables.add(_norm_ident(token))


#: 条件/排序子句的起点
_FILTER_CLAUSE = re.compile(r"\b(where|having|order\s+by|group\s+by|on)\b", re.I)
#: 子句体的终止符：下一个子句或结构关键字
_CLAUSE_END = re.compile(
    r"\b(where|having|order\s+by|group\s+by|on|join|left|right|inner|outer"
    r"|cross|natural|straight_join|using|limit|union|window|for\s+update"
    r"|lock\s+in|select|from|set|values|into)\b|;",
    re.I,
)
#: 这些子句允许引用 SELECT 别名，别名背后的列已在投影里判过
_ALIAS_OK_CLAUSES = frozenset({"having", "group by", "order by"})


def _collect_filter_columns(clean: str, refs: SqlRefs) -> None:
    """收集 WHERE / ORDER BY / GROUP BY / HAVING / ON 里引用的列。

    为什么这些列也要判：它们是**侧信道**。`WHERE phone LIKE '138%'` 一行
    都不返回，也够逐位试出号码；`ORDER BY salary` 能把敏感列按大小排出来。
    只判 SELECT 列表，等于「结果集里看不到，但你说什么它都答」。

    别名例外是有意为之：MySQL/PG 允许 ORDER BY / GROUP BY / HAVING 引用
    SELECT 别名，别名对应的列已经在投影里判过了。但 WHERE 不允许引用别名
    （MySQL 会把它解析成真实列），所以 WHERE 里出现的一律按真实列算 ——
    否则 `SELECT 1 AS phone FROM users WHERE phone = 'x'` 就绕过去了。
    """
    for m in _FILTER_CLAUSE.finditer(clean):
        clause = " ".join(m.group(1).lower().split())
        rest = clean[m.end():]
        end = _CLAUSE_END.search(rest)
        body = rest[: end.start()] if end else rest
        if not body.strip():
            continue
        # `ON DUPLICATE KEY UPDATE` 是 INSERT 的冲突处理，不是 JOIN 条件
        if clause == "on" and body.lstrip().lower().startswith("duplicate"):
            continue
        for col in _expr_columns(body):
            if clause in _ALIAS_OK_CLAUSES and col in refs.aliases:
                continue
            refs.filter_columns.setdefault(col, clause.upper())


def _extract_insert(clean: str) -> SqlRefs:
    refs = SqlRefs(kind="insert")
    m = re.search(rf"\binsert\s+(?:ignore\s+)?into\s+({_QUALIFIED})\s*(\(([^)]*)\))?",
                  clean, re.I)
    if not m:
        refs.unparsed = True
        refs.reason = "无法识别的 INSERT 形态"
        return refs
    refs.tables.add(_norm_ident(m.group(1)))
    cols = m.group(3)
    if cols:
        for c in _split_top_level(cols):
            if re.fullmatch(_QUALIFIED, c):
                refs.columns.add(_norm_ident(c))
            else:
                refs.unparsed = True
                refs.reason = f"无法识别的列：{c[:40]}"
                return refs
    else:
        # `INSERT INTO t VALUES (...)` 没写列清单 → 影响所有列
        refs.has_star = True
    return refs


def _extract_update(clean: str) -> SqlRefs:
    refs = SqlRefs(kind="update")
    m = re.search(rf"\bupdate\s+({_QUALIFIED})\s+set\b", clean, re.I)
    if not m:
        refs.unparsed = True
        refs.reason = "无法识别的 UPDATE 形态（可能是多表更新）"
        return refs
    refs.tables.add(_norm_ident(m.group(1)))
    head = clean[m.end():]
    end = _FROM_END.search(head)
    set_clause = head[: end.start()] if end else head
    for item in _split_top_level(set_clause):
        left, _, right = item.partition("=")
        left = left.strip()
        if re.fullmatch(_QUALIFIED, left):
            refs.columns.add(_norm_ident(left))
        else:
            refs.unparsed = True
            refs.reason = f"无法识别的 SET 目标：{left[:40]}"
            return refs
        # `SET a = b` 读了 b：右值是隐式读列，跟 WHERE 同性质
        for c in _expr_columns(right):
            refs.filter_columns.setdefault(c, "SET")
    return refs


def _extract_delete(clean: str) -> SqlRefs:
    refs = SqlRefs(kind="delete")
    m = re.search(rf"\bdelete\s+from\s+({_QUALIFIED})", clean, re.I)
    if not m:
        refs.unparsed = True
        refs.reason = "无法识别的 DELETE 形态（可能是多表删除）"
        return refs
    refs.tables.add(_norm_ident(m.group(1)))
    # WHERE 里的列由 _collect_filter_columns 统一收：删除到哪一行归行过滤管，
    # 但「用哪一列去挑行」本身是读操作 —— `DELETE ... WHERE phone LIKE '138%'`
    # 就是拿删除影响的行数当探针。
    return refs


def extract(sql: str) -> SqlRefs:
    """提取语句引用。任何不确定都体现为 `unparsed=True`。"""
    if not sql or not sql.strip():
        return SqlRefs(unparsed=True, reason="空语句")

    clean = _strip_literals(sql).strip()

    m = re.match(r"\s*([a-zA-Z]+)", clean)
    if not m:
        return SqlRefs(unparsed=True, reason="无法识别语句开头")
    head = m.group(1).lower()

    if _UNSUPPORTED_HINTS.search(clean) and head in ("select", "with"):
        # CTE / UNION 的列归属无法静态确定。受限用户走这里即被拒，
        # 不受限用户（库级授权）根本不会调用本函数判定。
        refs = SqlRefs(kind="select", unparsed=True,
                       reason="包含 CTE 或 UNION，列归属无法静态判定")
        _collect_tables(clean, refs)
        return refs

    if head == "select":
        refs = _extract_select(clean)
    elif head in ("insert", "replace"):
        refs = _extract_insert(clean)
    elif head == "update":
        refs = _extract_update(clean)
    elif head == "delete":
        refs = _extract_delete(clean)
    else:
        refs = SqlRefs(kind="other")
        refs.reason = f"{head.upper()} 语句不在表/列级授权的可判定范围内"
        _collect_tables(clean, refs)

    if not refs.unparsed:
        _collect_tables(clean, refs)
        _collect_filter_columns(clean, refs)
    return refs


# ── 授权范围判定 ────────────────────────────────────────────────


@dataclass
class ScopeDecision:
    allowed: bool
    reason: str = ""
    #: 拒绝时=命中的受限表（给前端提示）；允许时=语句涉及的表（给脱敏判定用）
    tables: Set[str] = field(default_factory=set)
    #: 拒绝码，前端据此分派提示（SCOPE_DENIED / ROW_FILTER_BLOCKED）
    code: str = "SCOPE_DENIED"
    #: 允许时实际执行的 SQL（行过滤会把谓词注进去，可能已改写）
    sql: str = ""
    #: 已注入的行过滤 [(表, 谓词)]，用于在结果里明说「看到的不是全部」
    applied: List[tuple] = field(default_factory=list)


def check_scope(scope: Optional[Dict[str, object]], refs: SqlRefs) -> ScopeDecision:
    """按授权范围判定语句是否可执行。

    `scope` 语义（存 `user_instance_access.table_scope`）：
        None                    库级授权 —— 全表全列，不做表/列判定
        {}                      空授权 —— 一张表都不许（比 None 严，用于"只给了实例"）
        {"*": "*"}              全表全列（显式写法）
        {"orders": "*"}         仅 orders 表，全列
        {"orders": ["id","amt"]} 仅 orders 表的这两列
    """
    if scope is None:
        return ScopeDecision(True)

    if refs.unparsed:
        return ScopeDecision(
            False,
            f"无法静态判定该语句访问的表/列（{refs.reason}），"
            "在表级/列级授权下不予执行；如需执行请申请库级权限",
        )

    if refs.kind == "other":
        return ScopeDecision(
            False,
            f"{refs.kind.upper() if refs.kind else '该'}语句不在表/列级授权范围内，"
            "DDL 需要库级权限",
        )

    if not refs.tables:
        # 不碰表的语句（SELECT 1 / 变量查询）不涉及数据，放行
        return ScopeDecision(True)

    allow_all_tables = "*" in scope
    for t in refs.tables:
        if t not in scope and not allow_all_tables:
            return ScopeDecision(False, f"没有表 {t} 的授权（当前授权范围：{_fmt(scope)}）",
                                 tables={t})

    # 列级判定：多表联查时列归属无法确定，只要有任意一张表限了列就拒绝
    restricted = {
        t: scope.get(t, scope.get("*"))
        for t in refs.tables
        if t in scope or allow_all_tables
    }
    limited = {t: v for t, v in restricted.items() if isinstance(v, list)}
    if not limited:
        return ScopeDecision(True)

    if refs.has_star:
        return ScopeDecision(
            False,
            f"授权限制到列级（{_fmt_scope_cols(limited)}），"
            "`SELECT *` 无法证明不涉及受限列，请显式列出列名",
            tables=set(limited),
        )

    if len(refs.tables) > 1:
        return ScopeDecision(
            False,
            "多表查询无法逐列核对归属，在列级授权下不予执行；"
            "请拆成单表查询或申请库级权限",
            tables=set(limited),
        )

    table = next(iter(limited))
    allowed_cols = {str(c).lower() for c in limited[table]}
    extra = refs.columns - allowed_cols
    extra_cond = {c: src for c, src in refs.filter_columns.items()
                  if c not in allowed_cols}
    if extra or extra_cond:
        # 分开点名：「投影里用了 secret」和「WHERE 里用了 phone」是两种错，
        # 混成一句用户会照着改 SELECT 列表却依然跑不通。
        names = "、".join(sorted(set(extra) | set(extra_cond)))
        reason = (f"没有列 {names} 的授权"
                  f"（{table} 仅授权 {'、'.join(sorted(allowed_cols))}）")
        if extra_cond:
            used = "、".join(f"{c} 在 {src}"
                            for c, src in sorted(extra_cond.items()))
            reason += (f"；{used}，条件/排序里的列不进入结果集，"
                       "但能反推取值，与投影列同等校验")
        return ScopeDecision(False, reason, tables={table})
    return ScopeDecision(True)


def _fmt(scope: Dict[str, object]) -> str:
    if not scope:
        return "无表授权"
    parts = []
    for k, v in scope.items():
        parts.append(f"{k}={'全列' if not isinstance(v, list) else '/'.join(map(str, v))}")
    return "、".join(parts)


def describe_scope(scope: Optional[Dict[str, object]]) -> str:
    """范围的人类可读描述。前端与审计共用同一套措辞，避免两处说法不一致。"""
    if scope is None:
        return "整库（全表全列）"
    return _fmt(scope)


def _fmt_scope_cols(limited: Dict[str, object]) -> str:
    return "、".join(
        f"{k}({'/'.join(map(str, v)) if isinstance(v, list) else '全列'})"
        for k, v in limited.items()
    )


def normalize_scope(raw: object) -> Optional[Dict[str, object]]:
    """把外部传来的 scope 归一化成内部形态。`None` = 不限（库级授权）。

    接受两种写法：
        ["orders", "users"]                  → 这些表全列
        {"orders": ["id"], "users": "*"}     → 逐表列清单
        {"orders": []}                       → 非法（空列清单不等于全列）
    非法输入一律抛 ValueError —— 权限配置写错不能静默变成"全部放行"。
    """
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        out: Dict[str, object] = {}
        for t in raw:
            if not isinstance(t, str) or not t.strip():
                raise ValueError(f"表名非法：{t!r}")
            out[_norm_ident(t)] = "*"
        return out
    if isinstance(raw, dict):
        out = {}
        for t, cols in raw.items():
            if not isinstance(t, str) or not t.strip():
                raise ValueError(f"表名非法：{t!r}")
            name = "*" if t.strip() == "*" else _norm_ident(t)
            # 注意 `[]` 不在这个白名单里：空的列清单是配置错误，
            # 若当成"全列"，写错一个字段就等于放开了整张表。
            if cols in (None, "*", ""):
                out[name] = "*"
            elif isinstance(cols, (list, tuple)):
                cleaned = [_norm_ident(str(c)) for c in cols if str(c).strip()]
                if not cleaned:
                    raise ValueError(f"表 {name} 的列清单为空")
                out[name] = cleaned
            else:
                raise ValueError(f"表 {name} 的列清单类型不支持：{type(cols).__name__}")
        return out
    raise ValueError(f"scope 类型不支持：{type(raw).__name__}（应为 null / 数组 / 对象）")


# ── 行级过滤 ────────────────────────────────────────────────────
#
# 与表/列权限的关系：表/列决定「能碰哪张表、哪几列」，行过滤决定
# 「同一张表里能碰到哪些行」。判定上必须叠在列判定之后 —— 先证明这句
# 只碰了授权列，再决定要不要加 WHERE 谓词。
#
# 为什么不是「要求用户自己带条件」：那是提示不是控制。用户写
# `WHERE 1=1 OR tenant_id = 2` 就能绕过去，而平台还以为自己防住了。
# 所以这里做的是**改写**：把谓词强行注入到原语句的 WHERE 上。


class RowFilterError(ValueError):
    """过滤条件本身不合法（配置错误，写不进库）。"""


#: 冒号分隔的顶层子句：谓词必须插在它们之前
_TAIL_KEYWORD = re.compile(
    r"\b(group\s+by|having|order\s+by|limit|window|for\s+update|lock\s+in"
    r"|union|returning|into\s+outfile|into\s+dumpfile)\b|;",
    re.I,
)

#: 出现在表名后面但其实是子句关键字，不能当别名
_CLAUSE_WORDS = frozenset(
    "where group order having limit on using set join left right inner outer "
    "cross natural straight_join union window for lock values select partition "
    "force ignore as".split()
)


def _depths(s: str) -> List[int]:
    """每个字符所处的括号深度（"(" 记外层深度，")" 记收尾后的深度）。"""
    d: List[int] = []
    cur = 0
    for ch in s:
        if ch == "(":
            d.append(cur)
            cur += 1
        elif ch == ")":
            cur = max(0, cur - 1)
            d.append(cur)
        else:
            d.append(cur)
    return d


def _at_depth0(pattern: "re.Pattern[str]", masked: str, depths: List[int],
               start: int = 0):
    """匹配第一个位于顶层（括号深度 0）的 pattern。"""
    for m in pattern.finditer(masked, start):
        if depths[m.start()] == 0:
            return m
    return None


def validate_filter_expr(expr: object) -> str:
    """校验并归一化一条行过滤条件（如 `tenant_id = 7`）。

    这个字符串会被拼进 SQL，所以只做「不许逃逸」的硬校验：禁多语句、
    禁注释符、括号与引号必须配平。它不是防注入的通用方案 —— 条件本身
    由审批人配置，属于可信输入；这里防的是配置手滑把语句拆坏。
    """
    if not isinstance(expr, str):
        raise RowFilterError(f"过滤条件必须是字符串，收到 {type(expr).__name__}")
    s = expr.strip()
    if not s:
        raise RowFilterError("过滤条件不能为空")
    if len(s) > 500:
        raise RowFilterError("过滤条件过长（上限 500 字符）")
    for bad, why in ((";", "多语句"), ("--", "行注释"), ("/*", "块注释"),
                     ("*/", "块注释"), ("#", "注释符")):
        if bad in s:
            raise RowFilterError(f"过滤条件不能包含 {bad!r}（{why}）")

    # 括号与引号配平：不配平会把外层 SQL 直接改坏，且报错信息离现场很远
    depth = 0
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch in ("'", '"'):
            q = ch
            i += 1
            closed = False
            while i < n:
                if s[i] == "\\":
                    i += 2
                    continue
                if s[i] == q:
                    if i + 1 < n and s[i + 1] == q:
                        i += 2
                        continue
                    closed = True
                    break
                i += 1
            if not closed:
                raise RowFilterError("过滤条件里的引号没有闭合")
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise RowFilterError("过滤条件的括号不配平")
        i += 1
    if depth != 0:
        raise RowFilterError("过滤条件的括号不配平")
    return s


def normalize_row_filter(raw: object) -> Optional[Dict[str, str]]:
    """归一化行过滤配置。

    `None` = 不限制（与 `table_scope` 的 NULL 同义）；
    `{"orders": "tenant_id = 7"}` = 仅 orders 表加该谓词；
    `{"*": "tenant_id = 7"}` = 所有被授权的表都加（租户隔离的常用写法）。
    与列清单一样，**空串是配置错误**而不是「不过滤」——
    否则少写一个条件就等于把整张表放开。
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise RowFilterError(f"行过滤配置必须是对象，收到 {type(raw).__name__}")
    out: Dict[str, str] = {}
    for t, expr in raw.items():
        if not isinstance(t, str) or not t.strip():
            raise RowFilterError(f"表名非法：{t!r}")
        name = "*" if t.strip() == "*" else _norm_ident(t)
        out[name] = validate_filter_expr(expr)
    return out


@dataclass
class RowRewrite:
    """改写结果。`blocked` 非空表示拒绝执行（附带原因）。"""

    sql: str
    applied: List[tuple] = field(default_factory=list)   # [(表, 谓词)]
    blocked: str = ""


def _find_main_table(masked: str, depths: List[int], table: str):
    """找表在**顶层** `FROM` / `JOIN` / `UPDATE` 里的位置与别名。

    只认顶层（括号深度 0）：子查询里的同名表不算数，那里的行过滤
    注不进去，交给调用方按「嵌套引用」直接拒绝。
    """
    hits = []
    for m in re.finditer(rf"\b(?:from|join|update)\s+({_QUALIFIED})", masked, re.I):
        if depths[m.start()] != 0:
            continue
        if _norm_ident(m.group(1)) != table:
            continue
        am = re.match(rf"\s+(?:as\s+)?({_IDENT})", masked[m.end():], re.I)
        alias = ""
        if am and _norm_ident(am.group(1)) not in _CLAUSE_WORDS:
            alias = _norm_ident(am.group(1))
        hits.append((m.start(), m.end(), alias))
    if len(hits) != 1:
        return None
    return hits[0]


def apply_row_filters(
    sql: str, refs: "SqlRefs", filters: Optional[Dict[str, str]]
) -> RowRewrite:
    """把行过滤谓词注入到语句的顶层 WHERE 上。

    注入形态固定为 `WHERE (原条件) AND (过滤条件)`，**原条件必须整体加括号**：
    `WHERE a = 1 OR b = 2` 直接接 `AND` 会因为优先级变成
    `a = 1 OR (b = 2 AND 过滤)`，过滤对 a=1 的行形同虚设。
    """
    if not filters:
        return RowRewrite(sql)

    if refs.unparsed:
        return RowRewrite(sql, blocked=(
            f"无法静态判定语句结构（{refs.reason}），在行级授权下不予执行"
        ))
    if refs.kind in ("insert", "replace"):
        return RowRewrite(sql, blocked=(
            "INSERT 无法用 WHERE 约束写入的行，行级授权下不允许写入；"
            "如需写入请申请库级或表级权限"
        ))
    if refs.kind == "other":
        return RowRewrite(sql, blocked=(
            "该语句（DDL/管理命令）不受行过滤约束，行级授权下不允许执行"
        ))

    targets = {t: filters.get(t) or filters.get("*")
               for t in refs.tables if (t in filters or "*" in filters)}
    targets = {t: e for t, e in targets.items() if e}
    if not targets:
        return RowRewrite(sql)
    if len(targets) > 1:
        return RowRewrite(sql, blocked=(
            "多表语句无法逐表注入行过滤（涉及 "
            + "、".join(sorted(targets)) + "），请拆成单表查询"
        ))

    # 只要语句里还出现别的表，注入的谓词就归属不明：不限定列的
    # `tenant_id = 7` 在 JOIN 里会撞上「Column is ambiguous」，
    # 而限定写法又依赖用户怎么写。这在列级授权下也是同一条规矩。
    if len({t for t in refs.tables}) > 1:
        return RowRewrite(sql, blocked=(
            "语句涉及多张表（"
            + "、".join(sorted(refs.tables))
            + "），行过滤谓词无法确定归属，请拆成单表查询"
        ))

    table, expr = next(iter(targets.items()))
    masked = mask(sql)
    if ";" in masked.rstrip().rstrip(";"):
        return RowRewrite(sql, blocked="不允许多条语句拼接")

    depths = _depths(masked)

    # FROM 后面直接跟括号 = 派生表，谓词注不进去（注在外层会引用不到列）
    derived = _at_depth0(re.compile(r"\bfrom\s*\(", re.I), masked, depths)
    if derived:
        return RowRewrite(sql, blocked="FROM 子句是子查询，无法注入行过滤，请改为直查表")

    # 表在子查询里也出现了：外层注入管不住内层。典型绕过是
    # `SELECT (SELECT count(*) FROM orders) FROM orders` —— 外层只返回 1 行，
    # 但那个聚合值统计的是全部租户的行。只在顶层注入等于给了个后门。
    for m in re.finditer(rf"\b(?:from|join|update)\s+({_QUALIFIED})", masked, re.I):
        if _norm_ident(m.group(1)) == table and depths[m.start()] != 0:
            return RowRewrite(sql, blocked=(
                f"表 {table} 还出现在子查询中，外层注入的行过滤管不住内层，"
                "请改写为单层查询"
            ))

    hit = _find_main_table(masked, depths, table)
    if not hit:
        return RowRewrite(sql, blocked=(
            f"无法确定表 {table} 的过滤注入位置（可能出现在子查询或多处），"
            "行级授权下不予执行"
        ))
    _, table_end, alias = hit

    # 过滤器里若写了表名限定（orders.tenant_id），而语句用了别名，
    # 原样拼进去会报 Unknown column —— 跟着别名改写。
    bound = expr
    if alias and alias != table:
        bound = re.sub(rf"\b{re.escape(table)}\s*\.", f"{alias}.", expr)

    where_m = _at_depth0(re.compile(r"\bwhere\b", re.I), masked, depths, table_end)
    if where_m:
        cond_start = where_m.end()
        tail = _at_depth0(_TAIL_KEYWORD, masked, depths, cond_start)
        end = tail.start() if tail else len(sql.rstrip().rstrip(";"))
        cond = sql[cond_start:end].strip()
        if not cond:
            return RowRewrite(sql, blocked="WHERE 后面没有条件，无法安全注入行过滤")
        new_sql = f"{sql[:cond_start]} ({cond}) AND ({bound}) {sql[end:]}".rstrip()
    else:
        tail = _at_depth0(_TAIL_KEYWORD, masked, depths, table_end)
        pos = tail.start() if tail else len(sql.rstrip().rstrip(";"))
        new_sql = f"{sql[:pos].rstrip()} WHERE ({bound}) {sql[pos:]}".rstrip()

    return RowRewrite(new_sql, applied=[(table, bound)])
