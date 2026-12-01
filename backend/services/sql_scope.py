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
    """去掉注释与字符串字面量，保留长度无关紧要但结构要正确。

    必须先去字面量再找表名：`WHERE note = 'from orders'` 里的 from
    会被任何朴素正则当成表引用。
    """
    out: List[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        # 行注释：-- 或 #（MySQL）
        if ch == "-" and sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
            out.append(" ")
            continue
        if ch == "#":
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
            out.append(" ")
            continue
        # 块注释
        if ch == "/" and sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
            continue
        # 字符串字面量（'...'，支持 '' 转义与反斜杠转义）
        if ch in ("'", '"'):
            quote = ch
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
            out.append(" '' ")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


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
    columns: Set[str] = field(default_factory=set)
    has_star: bool = False               # 出现 * 或 t.*
    unparsed: bool = False
    reason: str = ""

    def describe(self) -> str:
        t = "、".join(sorted(self.tables)) or "（未识别到表）"
        return f"{self.kind or '未知'} → 表 {t}"


#: 表达式里出现但不代表列的词
_KEYWORDS = frozenset(
    "as distinct all case when then else end null true false and or not interval "
    "is in like between desc asc from where cast".split()
)


def _expr_columns(expr: str) -> Set[str]:
    """从表达式里挑出真正的列引用。

    判定规则简单但够用：**后面紧跟左括号的标识符是函数名，不是列**。
    不这么做的话 `count(*)` 会把 `count` 当成列，`SELECT count(*) FROM orders`
    在列级授权下会被误拒 —— 误拒比误放安全，但会让人觉得功能是坏的。
    """
    cols: Set[str] = set()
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
        # 函数调用：`count(*)` 记 star；其余从表达式里挑列
        if "(" in s:
            if re.search(r"\(\s*\*\s*\)", s):
                refs.has_star = True
            refs.columns |= _expr_columns(s)
            continue
        # 去掉别名：`a AS x` / `a x`
        token = re.split(r"\s+as\s+|\s+", s, maxsplit=1, flags=re.I)[0]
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
        left = item.split("=", 1)[0].strip()
        if re.fullmatch(_QUALIFIED, left):
            refs.columns.add(_norm_ident(left))
        else:
            refs.unparsed = True
            refs.reason = f"无法识别的 SET 目标：{left[:40]}"
            return refs
    return refs


def _extract_delete(clean: str) -> SqlRefs:
    refs = SqlRefs(kind="delete")
    m = re.search(rf"\bdelete\s+from\s+({_QUALIFIED})", clean, re.I)
    if not m:
        refs.unparsed = True
        refs.reason = "无法识别的 DELETE 形态（可能是多表删除）"
        return refs
    refs.tables.add(_norm_ident(m.group(1)))
    # WHERE 里的列不参与列级判定：能删到哪一行由行过滤负责，
    # 列级授权关心的是「读了/写了哪些列」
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
    return refs


# ── 授权范围判定 ────────────────────────────────────────────────


@dataclass
class ScopeDecision:
    allowed: bool
    reason: str = ""
    #: 命中的受限表，用于审计与前端提示
    tables: Set[str] = field(default_factory=set)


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
    if extra:
        return ScopeDecision(
            False,
            f"没有列 {', '.join(sorted(extra))} 的授权（{table} 仅授权 "
            f"{', '.join(sorted(allowed_cols))}）",
            tables={table},
        )
    return ScopeDecision(True)


def _fmt(scope: Dict[str, object]) -> str:
    if not scope:
        return "无表授权"
    parts = []
    for k, v in scope.items():
        parts.append(f"{k}={'全列' if not isinstance(v, list) else '/'.join(map(str, v))}")
    return "、".join(parts)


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
