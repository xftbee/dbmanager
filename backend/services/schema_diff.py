"""结构差异对比引擎。

方向约定（很重要，写错会把生产库改成更糟的形态）
----------------------------------------------
调用方传入 `source`（基准，期望形态）与 `target`（待改，现状），
所有 DDL 都是**在 target 上执行、把 target 变成 source 的样子**。
即：`source` 里多出来的列 → target 要 `ADD COLUMN`；`source` 里没有的列 → target 要 `DROP COLUMN`。

风险分级不是装饰
----------------
把「新增一列」和「删一列」标成同一个严重度，等于让操作员闭眼点执行。
分级依据是**能否回滚**：

- `danger`：结构不可逆或数据会丢 —— 删表、删列、窄化类型、删主键/唯一索引、
  `NULL → NOT NULL` 且无默认值（现有 NULL 行会失败）。
- `warning`：可回滚但影响在线业务 —— 删普通索引、改默认值、改字符集、
  `NOT NULL → NULL`（应用侧可能不再兜底）。
- `info`：纯增量或元数据 —— 加列、加索引、改注释、列顺序变动。

等价性判定比字面比较更严格
--------------------------
`int(11)` 与 `int`、`CURRENT_TIMESTAMP` 与 `current_timestamp()`、`(0)` 与 `0`
都是同一个东西。判定前统一走 `_norm_default` / `normalize_type`，
详见 `schema_snapshot.normalize_type` 的说明。

生成不了的 DDL 不会假装配好
---------------------------
ClickHouse 的跳数索引、Oracle 重命名索引、跨家族类型映射这些场景，
`DiffItem.ddl` 留空并置 `manual_reason`，由 UI 标「需人工处理」。
给一条看着能跑但会报错的 SQL，比不给更糟。
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from services.schema_snapshot import (
    ColumnSnap,
    IndexSnap,
    SchemaSnap,
    TableSnap,
    family_of,
    normalize_type,
    type_signature,
)

#: 严重度排序（汇总时按此顺序输出）
SEVERITY_ORDER = ("danger", "warning", "info")

#: 各家族标识符引用符
_QUOTE = {
    "mysql": ("`", "`"),
    "postgres": ('"', '"'),
    "oracle": ('"', '"'),
    "clickhouse": ("`", "`"),
}


def _q(name: str, family: str) -> str:
    lq, rq = _QUOTE.get(family, ("`", "`"))
    return f"{lq}{name.replace(lq, lq * 2)}{rq}"


def _qual(db: str, table: str, family: str) -> str:
    if family == "postgres":
        # TableSnap.database 在 PG 采集里是数据库名而不是 schema（PG 的库名不能
        # 作为表限定符），生成 DDL 时必须落到默认 schema public，否则 SQL 在库上
        # 直接报 relation "dbname.tbl" does not exist。
        return f'"public".{_q(table, family)}'
    return f"{_q(db, family)}.{_q(table, family)}"


# ============================================================================
# 等价性归一
# ============================================================================

_TS_ALIASES = {
    "current_timestamp()", "current_timestamp", "now()", "getdate()", "sysdate",
    "current_date", "current_date()", "curdate()", "curdate",
}


def _norm_default(value: Optional[str], family: Optional[str] = None) -> Optional[str]:
    """把默认值归一成可比较的形式。

    MySQL 5.7 的 `CURRENT_TIMESTAMP`、8.0 的 `CURRENT_TIMESTAMP()`、PG 的 `now()`、
    Oracle 的 `SYSDATE` 在各自库里表示同一个意思，字面比较会刷出成片假差异。

    两条**不能**归一的情况：

    - `0` 与 `'0'`：前者是数字默认值，后者是字符串，类型不同。
    - `'ACTIVE'` 与 `'active'`：字符串字面量大小写敏感，改了就是改数据。

    所以引号内的内容一律原样保留，只对裸标识符（函数名、关键字）做小写归一。
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    low = text.lower()
    if low in ("null", "(null)", "''::text", "null::text"):
        return None
    # PG 的 `'x'::character varying` / `0::numeric` 去掉类型转换尾巴
    text = re.sub(r"::[a-zA-Z_][a-zA-Z0-9_ ]*(\(\d+(,\s*\d+)?\))?(\[\])?\s*$", "", text).strip()
    # 表达式默认值在 MySQL 8 里带外括号
    while len(text) >= 2 and text[0] == "(" and text[-1] == ")":
        text = text[1:-1].strip()
    if not text:
        return None
    if text.startswith("'"):
        # 字符串字面量：保留原样（含引号），不做大小写折叠
        return text
    low = text.lower()
    if low in _TS_ALIASES:
        return "current_timestamp"
    return low


def _norm_expr(value: Optional[str]) -> Optional[str]:
    """注释/生成列表达式的比较用归一：去多余空白、统一小写关键字。"""
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text.lower() if text else None


# ============================================================================
# 差异模型
# ============================================================================

@dataclass
class DiffItem:
    kind: str
    object: str
    severity: str = "info"
    left: Optional[str] = None
    right: Optional[str] = None
    detail: str = ""
    ddl: Optional[str] = None
    #: 生成不了 DDL 时说明原因，UI 据此标「需人工处理」
    manual_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TableDiff:
    table: str
    status: str  # only_source / only_target / changed / same
    items: List[DiffItem] = field(default_factory=list)

    #: 计数做成 property 而不是只在 to_dict 里现算：调用方（前端拿 JSON、
    #: 脚本直接拿对象）访问同一套字段名，避免"对象上没有这个属性"这种坑
    @property
    def change_count(self) -> int:
        return len(self.items)

    @property
    def danger_count(self) -> int:
        return sum(1 for i in self.items if i.severity == "danger")

    @property
    def warning_count(self) -> int:
        return sum(1 for i in self.items if i.severity == "warning")

    @property
    def info_count(self) -> int:
        return sum(1 for i in self.items if i.severity == "info")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "table": self.table,
            "status": self.status,
            "items": [i.to_dict() for i in self.items],
            "change_count": self.change_count,
            "danger_count": self.danger_count,
            "warning_count": self.warning_count,
            "info_count": self.info_count,
        }


@dataclass
class SchemaDiff:
    source: Dict[str, Any]
    target: Dict[str, Any]
    cross_family: bool
    tables: List[TableDiff] = field(default_factory=list)
    summary: Dict[str, int] = field(default_factory=dict)
    ddl: str = ""
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "cross_family": self.cross_family,
            "summary": self.summary,
            "ddl": self.ddl,
            "warnings": self.warnings,
            "tables": [t.to_dict() for t in self.tables],
        }


# ============================================================================
# DDL 生成
# ============================================================================

def _col_def(col: ColumnSnap, family: str, *, with_position: Optional[str] = None) -> str:
    """拼一列的完整定义（用于 ADD COLUMN / MODIFY COLUMN）。"""
    parts = [_q(col.name, family), col.data_type]
    if family == "postgres":
        # PG 的 NULL 是默认行为，只有 NOT NULL 需要写出来
        if not col.nullable:
            parts.append("NOT NULL")
    else:
        parts.append("NULL" if col.nullable else "NOT NULL")
    if col.default is not None:
        # 默认值可能是表达式（CURRENT_TIMESTAMP / nextval(...)），不能无脑加引号
        raw = str(col.default).strip()
        parts.append(f"DEFAULT {raw}")
    # 字符集/排序规则：MySQL 系才有列级设置，且只有字符类型才有值
    if family == "mysql" and col.charset:
        parts.append(f"CHARACTER SET {col.charset}")
        if col.collation:
            parts.append(f"COLLATE {col.collation}")
    if col.extra and "auto_increment" in col.extra.lower() and family == "mysql":
        parts.append("AUTO_INCREMENT")
    if col.comment and family == "mysql":
        parts.append("COMMENT '" + str(col.comment).replace("'", "''") + "'")
    if with_position and family == "mysql":
        parts.append(with_position)
    return " ".join(parts)


def _table_create(t: TableSnap, family: str) -> str:
    """源库有、目标库没有的表：给出建表语句（列 + 主键 + 其余索引）。"""
    cols = []
    for c in t.columns:
        cols.append("  " + _col_def(c, family))
    pk = next((i for i in t.indexes if i.primary), None)
    if pk and pk.columns:
        cols.append("  PRIMARY KEY (" + ", ".join(_q(c.name, family) for c in pk.columns) + ")")
    suffix = ""
    if family == "mysql" and t.engine:
        suffix += f" ENGINE={t.engine}"
    if family == "mysql" and t.charset:
        suffix += f" DEFAULT CHARSET={t.charset}"
    if family == "mysql" and t.collation:
        suffix += f" COLLATE={t.collation}"
    if family == "mysql" and t.comment:
        suffix += " COMMENT='" + str(t.comment).replace("'", "''") + "'"
    body = ",\n".join(cols)
    create = f"CREATE TABLE {_qual(t.database, t.table, family)} (\n{body}\n){suffix};"

    # 建表语句里只放了主键，普通/唯一索引必须单独补 —— 否则新建出来的表缺索引，
    # 看着结构一致、跑起来全表扫描。
    extras: List[str] = []
    for idx in t.indexes:
        if idx.primary:
            continue
        ddl, _reason = _index_ddl(t, idx, family)
        if ddl:
            extras.append(ddl)
    return "\n".join([create] + extras)


def _index_ddl(t: TableSnap, idx: IndexSnap, family: str) -> Tuple[Optional[str], Optional[str]]:
    """返回 (ddl, manual_reason)。"""
    if family == "clickhouse":
        return None, "ClickHouse 索引需随建表定义（ORDER BY / 跳数索引），不能 ALTER 追加"
    cols = []
    for c in idx.columns:
        expr = c.expression or _q(c.name, family)
        if c.prefix_length and family == "mysql":
            expr = f"{_q(c.name, family)}({c.prefix_length})"
        if c.descending:
            expr += " DESC"
        cols.append(expr)
    col_sql = ", ".join(cols)
    if family == "mysql":
        if idx.primary:
            return f"ALTER TABLE {_qual(t.database, t.table, family)} ADD PRIMARY KEY ({col_sql});", None
        kind = "UNIQUE INDEX" if idx.unique else (
            "FULLTEXT INDEX" if idx.index_type == "FULLTEXT" else
            "SPATIAL INDEX" if idx.index_type == "SPATIAL" else "INDEX"
        )
        return (
            f"ALTER TABLE {_qual(t.database, t.table, family)} ADD {kind} "
            f"{_q(idx.name, family)} ({col_sql});",
            None,
        )
    if family == "postgres":
        unique = "UNIQUE " if idx.unique else ""
        name = _q(idx.name, family)
        using = "" if idx.index_type.upper() in ("BTREE", "") else f" USING {idx.index_type.lower()}"
        return (
            f"CREATE {unique}INDEX {name} ON {_qual(t.database, t.table, family)}{using} ({col_sql});",
            None,
        )
    if family == "oracle":
        unique = "UNIQUE " if idx.unique else ""
        return (
            f"CREATE {unique}INDEX {_q(idx.name, family)} ON "
            f"{_q(t.database, family)}.{_q(t.table, family)} ({col_sql});",
            None,
        )
    return None, f"未支持的家族 {family}"


def _drop_index_ddl(t: TableSnap, idx: IndexSnap, family: str) -> Tuple[Optional[str], Optional[str]]:
    if family == "mysql":
        if idx.primary:
            return f"ALTER TABLE {_qual(t.database, t.table, family)} DROP PRIMARY KEY;", None
        return f"ALTER TABLE {_qual(t.database, t.table, family)} DROP INDEX {_q(idx.name, family)};", None
    if family == "postgres":
        return f"DROP INDEX \"public\".{_q(idx.name, family)};", None
    if family == "oracle":
        return f"DROP INDEX {_q(t.database, family)}.{_q(idx.name, family)};", None
    return None, "ClickHouse 的排序键/跳数索引需重建表"


def _add_column_ddl(t: TableSnap, col: ColumnSnap, family: str,
                    after: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    pos = None
    if family == "mysql" and after:
        pos = f"AFTER {_q(after, family)}"
    if family == "clickhouse":
        return (
            f"ALTER TABLE {_qual(t.database, t.table, family)} "
            f"ADD COLUMN IF NOT EXISTS {_q(col.name, family)} {col.data_type}"
            + (f" DEFAULT {col.default}" if col.default else "")
            + (f" COMMENT '{str(col.comment).replace(chr(39), chr(39) * 2)}'" if col.comment else "")
            + ";",
            None,
        )
    return (
        f"ALTER TABLE {_qual(t.database, t.table, family)} ADD COLUMN "
        f"{_col_def(col, family, with_position=pos)};",
        None,
    )


def _drop_column_ddl(t: TableSnap, col: ColumnSnap, family: str) -> Tuple[Optional[str], Optional[str]]:
    return (
        f"ALTER TABLE {_qual(t.database, t.table, family)} DROP COLUMN {_q(col.name, family)};",
        None,
    )


def _modify_column_ddl(t: TableSnap, col: ColumnSnap, family: str,
                       changed: Sequence[str]) -> Tuple[Optional[str], Optional[str]]:
    """生成把 target 的列改成 source 形态的语句。"""
    qual = _qual(t.database, t.table, family)
    if family == "mysql":
        return (
            f"ALTER TABLE {qual} MODIFY COLUMN {_col_def(col, family)};",
            None,
        )
    if family == "clickhouse":
        return (
            f"ALTER TABLE {qual} MODIFY COLUMN {_q(col.name, family)} {col.data_type};",
            None,
        )
    stmts = []
    if "type" in changed:
        stmts.append(
            f"ALTER TABLE {qual} MODIFY ({_q(col.name, family)} {col.data_type});"
            if family == "oracle"
            else f"ALTER TABLE {qual} ALTER COLUMN {_q(col.name, family)} TYPE {col.data_type};"
        )
    if "nullable" in changed:
        if family == "oracle":
            stmts.append(
                f"ALTER TABLE {qual} MODIFY ({_q(col.name, family)} "
                f"{'NULL' if col.nullable else 'NOT NULL'});"
            )
        else:
            stmts.append(
                f"ALTER TABLE {qual} ALTER COLUMN {_q(col.name, family)} "
                f"{'DROP' if col.nullable else 'SET'} NOT NULL;"
            )
    if "default" in changed:
        if family == "oracle":
            stmts.append(
                f"ALTER TABLE {qual} MODIFY ({_q(col.name, family)} DEFAULT {col.default});"
                if col.default is not None
                else f"-- {col.name}: Oracle 去除默认值需重建列（MODIFY ... DEFAULT NULL 不等于去掉默认值）"
            )
        else:
            stmts.append(
                f"ALTER TABLE {qual} ALTER COLUMN {_q(col.name, family)} "
                f"SET DEFAULT {col.default};" if col.default is not None
                else f"ALTER TABLE {qual} ALTER COLUMN {_q(col.name, family)} DROP DEFAULT;"
            )
    if "comment" in changed:
        cmt = str(col.comment or "").replace("'", "''")
        stmts.append(
            f"COMMENT ON COLUMN {qual}.{_q(col.name, family)} IS '{cmt}';"
        )
    if not stmts:
        return None, "差异不涉及可执行的列定义变更"
    return "\n".join(stmts), None


# ============================================================================
# 对比主体
# ============================================================================

def _idx_signature(idx: IndexSnap, family: Optional[str]) -> Tuple:
    """索引的可比较签名。名字不参与 —— 名字差异单独判定为「改名」。"""
    cols = tuple(
        (
            (c.expression or c.name).lower().strip(),
            c.prefix_length or 0,
            bool(c.descending),
        )
        for c in idx.columns
    )
    return (bool(idx.unique), bool(idx.primary), cols)


def _is_widening(old_raw: str, new_raw: str, family: Optional[str]) -> Optional[bool]:
    """判断 new 相对 old 是加宽(True) / 窄化(False) / 无法判断(None)。

    只看同类类型且能解析出长度的情况。判不出来就返回 None，由调用方降级为 warning ——
    猜错方向会把「窄化」标成安全。
    """
    of, oa = normalize_type(old_raw, family)
    nf, na = normalize_type(new_raw, family)
    if of != nf:
        return None
    if not oa or not na:
        return None
    try:
        if of in ("varchar", "char", "blob", "varbit"):
            return int(na[0]) >= int(oa[0])
        if of == "decimal":
            # scale 变大是加宽（能装更多小数），precision-scale 是整数位
            op = int(oa[0]); os_ = int(oa[1]) if len(oa) > 1 else 0
            np_ = int(na[0]); ns_ = int(na[1]) if len(na) > 1 else 0
            return (np_ - ns_) >= (op - os_) and ns_ >= os_
    except (ValueError, IndexError):
        return None
    return None


def _compare_columns(st: TableSnap, tt: TableSnap, sfam: str, tfam: str,
                     cross: bool) -> List[DiffItem]:
    items: List[DiffItem] = []
    src = st.column_map()
    tgt = tt.column_map()

    # ---- 目标缺失的列（source 有） → ADD COLUMN ----
    prev: Optional[str] = None
    for c in st.columns:
        if c.name not in tgt:
            ddl, reason = _add_column_ddl(tt, c, tfam, prev)
            items.append(DiffItem(
                kind="column_added",
                object=f"{st.table}.{c.name}",
                severity="info",
                left=c.data_type,
                right=None,
                detail=f"目标库缺列 {c.name}（{c.data_type}），需在 {tt.table} 上新增",
                ddl=ddl,
                manual_reason=reason,
            ))
        prev = c.name

    # ---- 目标多余列（source 没有） → DROP COLUMN ----
    for c in tt.columns:
        if c.name not in src:
            ddl, reason = _drop_column_ddl(tt, c, tfam)
            items.append(DiffItem(
                kind="column_removed",
                object=f"{tt.table}.{c.name}",
                severity="danger",
                left=None,
                right=c.data_type,
                detail=f"目标库多出列 {c.name}（{c.data_type}），删除会导致该列数据永久丢失",
                ddl=ddl,
                manual_reason=reason,
            ))

    # ---- 双方都有：逐属性比 ----
    for c in st.columns:
        t_col = tgt.get(c.name)
        if t_col is None:
            continue
        changed: List[str] = []
        diffs: List[Tuple[str, Optional[str], Optional[str]]] = []

        s_sig = type_signature(c.data_type, sfam)
        t_sig = type_signature(t_col.data_type, tfam)
        if s_sig != t_sig:
            changed.append("type")
            diffs.append(("type", s_sig, t_sig))

        if c.nullable != t_col.nullable:
            changed.append("nullable")
            diffs.append(("nullable",
                          "NULL" if c.nullable else "NOT NULL",
                          "NULL" if t_col.nullable else "NOT NULL"))

        s_def = _norm_default(c.default, sfam)
        t_def = _norm_default(t_col.default, tfam)
        if s_def != t_def:
            changed.append("default")
            diffs.append(("default", s_def, t_def))

        if not cross:
            # 字符集/排序规则只在同家族比较；跨家族时 MySQL 的 utf8mb4 与 PG 的
            # en_US.UTF-8 本就不可比，比了全是噪音
            s_coll = f"{c.charset or ''}/{c.collation or ''}" if (c.charset or c.collation) else None
            t_coll = f"{t_col.charset or ''}/{t_col.collation or ''}" if (t_col.charset or t_col.collation) else None
            if s_coll and t_coll and s_coll != t_coll:
                changed.append("collation")
                diffs.append(("collation", s_coll, t_coll))

        if _norm_expr(c.comment) != _norm_expr(t_col.comment):
            changed.append("comment")
            diffs.append(("comment", c.comment or None, t_col.comment or None))

        if c.generated and t_col.generated and _norm_expr(c.generated) != _norm_expr(t_col.generated):
            changed.append("generated")
            diffs.append(("generated", c.generated, t_col.generated))

        for field_name, lv, rv in diffs:
            severity = "warning"
            note = ""
            if field_name == "type":
                wider = _is_widening(t_col.data_type, c.data_type, tfam)
                if wider is True:
                    severity = "info"
                    note = "（放宽，通常可在线变更）"
                elif wider is False:
                    severity = "danger"
                    note = "（收窄，超长数据会被截断或报错）"
                else:
                    note = "（无法判断宽窄，需人工确认）"
            elif field_name == "nullable":
                if not c.nullable and t_col.nullable:
                    # NULL → NOT NULL：现有 NULL 行会让 ALTER 失败
                    if _norm_default(c.default, sfam) is None:
                        severity = "danger"
                        note = "（目标库现有 NULL 行会导致变更失败，需先补数据）"
                    else:
                        severity = "warning"
                else:
                    severity = "info"
            elif field_name == "comment":
                severity = "info"
            elif field_name == "collation":
                severity = "warning"
                note = "（排序规则变更会触发重建索引，大表要考虑在线方案）"

            ddl, reason = (None, None)
            if field_name in ("type", "nullable", "default", "comment", "collation"):
                ddl, reason = _modify_column_ddl(tt, c, tfam, [field_name])

            items.append(DiffItem(
                kind=f"column_{field_name}",
                object=f"{st.table}.{c.name}",
                severity=severity,
                left=lv,
                right=rv,
                detail=f"列 {c.name} 的 {field_name} 不一致：基准 {lv or '空'}，目标 {rv or '空'}{note}",
                ddl=ddl,
                manual_reason=reason,
            ))

    # ---- 列顺序（整体判定一次，避免每列一条噪音） ----
    common_src = [c.name for c in st.columns if c.name in tgt]
    common_tgt = [c.name for c in tt.columns if c.name in src]
    if common_src and common_src != common_tgt:
        items.append(DiffItem(
            kind="column_order",
            object=st.table,
            severity="info",
            left=", ".join(common_src[:20]) + ("..." if len(common_src) > 20 else ""),
            right=", ".join(common_tgt[:20]) + ("..." if len(common_tgt) > 20 else ""),
            detail="共有列的顺序不同（对 MySQL 的 SELECT * 结果顺序有影响，通常无需处理）",
            manual_reason="列顺序调整需要重建表或使用 AFTER 子句逐列移动，一般不自动生成",
        ))

    return items


def _compare_indexes(st: TableSnap, tt: TableSnap, sfam: str, tfam: str,
                     cross: bool) -> List[DiffItem]:
    items: List[DiffItem] = []
    src_idx = st.index_map()
    tgt_idx = tt.index_map()

    # 主键按 primary 标志配对（MySQL 叫 PRIMARY，PG 叫 t_pkey，Oracle 叫 PK_t）
    s_pk = next((i for i in st.indexes if i.primary), None)
    t_pk = next((i for i in tt.indexes if i.primary), None)

    if s_pk and not t_pk:
        items.append(DiffItem(
            kind="index_added", object=f"{st.table}.PRIMARY", severity="warning",
            left="PRIMARY", right=None,
            detail="目标库没有主键（同步、在线 DDL、行级定位都会受影响）",
            ddl=_index_ddl(tt, s_pk, tfam)[0],
        ))
    elif not s_pk and t_pk:
        items.append(DiffItem(
            kind="index_removed", object=f"{tt.table}.PRIMARY", severity="danger",
            left=None, right="PRIMARY",
            detail="目标库有主键但基准库没有，去掉主键不可逆",
            ddl=_drop_index_ddl(tt, t_pk, tfam)[0],
        ))
    elif s_pk and t_pk:
        if _idx_signature(s_pk, sfam) != _idx_signature(t_pk, tfam):
            ddl, reason = _drop_index_ddl(tt, t_pk, tfam)
            add_ddl = _index_ddl(tt, s_pk, tfam)[0]
            items.append(DiffItem(
                kind="index_changed", object=f"{st.table}.PRIMARY", severity="danger",
                left=", ".join(s_pk.column_names()), right=", ".join(t_pk.column_names()),
                detail=f"主键定义不一致：基准 ({', '.join(s_pk.column_names())})，"
                       f"目标 ({', '.join(t_pk.column_names())})",
                ddl="\n".join(x for x in (ddl, add_ddl) if x) or None,
                manual_reason=reason,
            ))

    # 普通索引：先按名字，再按签名匹配（处理「改名但定义相同」）
    s_others = [i for i in st.indexes if not i.primary]
    t_others = [i for i in tt.indexes if not i.primary]

    matched_t: set = set()
    for si in s_others:
        ti = tgt_idx.get(si.name)
        if ti is not None and not ti.primary:
            matched_t.add(ti.name)
            if _idx_signature(si, sfam) != _idx_signature(ti, tfam):
                drop_ddl, _ = _drop_index_ddl(tt, ti, tfam)
                add_ddl, reason = _index_ddl(tt, si, tfam)
                sev = "danger" if si.unique and not ti.unique else "warning"
                items.append(DiffItem(
                    kind="index_changed",
                    object=f"{st.table}.{si.name}",
                    severity=sev,
                    left=_idx_desc(si), right=_idx_desc(ti),
                    detail=f"索引 {si.name} 定义不一致：基准 {_idx_desc(si)}，目标 {_idx_desc(ti)}",
                    ddl="\n".join(x for x in (drop_ddl, add_ddl) if x) or None,
                    manual_reason=reason,
                ))
            continue

        # 同名不存在，找签名相同的（视为改名）
        renamed = next(
            (t for t in t_others if t.name not in matched_t
             and _idx_signature(t, tfam) == _idx_signature(si, sfam)),
            None,
        )
        if renamed is not None:
            matched_t.add(renamed.name)
            items.append(DiffItem(
                kind="index_renamed",
                object=f"{st.table}.{si.name}",
                severity="info",
                left=si.name, right=renamed.name,
                detail=f"索引定义相同但名字不同（基准 {si.name} / 目标 {renamed.name}），"
                       "不影响查询，按命名规范决定是否改名",
                manual_reason="重命名索引的语法各库不同（MySQL 不支持直接改名，需 DROP+ADD）",
            ))
            continue

        add_ddl, reason = _index_ddl(tt, si, tfam)
        sev = "warning" if si.unique else "info"
        items.append(DiffItem(
            kind="index_added",
            object=f"{st.table}.{si.name}",
            severity=sev,
            left=_idx_desc(si), right=None,
            detail=f"目标库缺索引 {si.name}（{_idx_desc(si)}）"
                   + ("，唯一约束缺失会导致脏数据" if si.unique else ""),
            ddl=add_ddl,
            manual_reason=reason,
        ))

    for ti in t_others:
        if ti.name in matched_t:
            continue
        drop_ddl, reason = _drop_index_ddl(tt, ti, tfam)
        sev = "danger" if ti.unique else "warning"
        items.append(DiffItem(
            kind="index_removed",
            object=f"{tt.table}.{ti.name}",
            severity=sev,
            left=None, right=_idx_desc(ti),
            detail=f"目标库多出索引 {ti.name}（{_idx_desc(ti)}）"
                   + ("，它是唯一约束，删除前确认应用不依赖" if ti.unique else "，删除一般只影响性能"),
            ddl=drop_ddl,
            manual_reason=reason,
        ))

    return items


def _idx_desc(idx: IndexSnap) -> str:
    cols = []
    for c in idx.columns:
        part = c.expression or c.name
        if c.prefix_length:
            part += f"({c.prefix_length})"
        if c.descending:
            part += " DESC"
        cols.append(part)
    prefix = "UNIQUE " if idx.unique else ""
    return f"{prefix}{idx.index_type}({', '.join(cols)})"


def _compare_table_meta(st: TableSnap, tt: TableSnap, sfam: str, tfam: str,
                        cross: bool) -> List[DiffItem]:
    items: List[DiffItem] = []
    family = tfam
    qual = _qual(tt.database, tt.table, family)

    if not cross and (st.engine or "") != (tt.engine or ""):
        if st.engine and tt.engine:
            items.append(DiffItem(
                kind="table_engine", object=st.table, severity="warning",
                left=st.engine, right=tt.engine,
                detail=f"存储引擎不一致（基准 {st.engine} / 目标 {tt.engine}）",
                ddl=(f"ALTER TABLE {qual} ENGINE={st.engine};" if family == "mysql" else None),
                manual_reason=None if family == "mysql" else "仅 MySQL 支持在线改引擎",
            ))

    if not cross and (st.collation or "") != (tt.collation or ""):
        if st.collation and tt.collation:
            items.append(DiffItem(
                kind="table_collation", object=st.table, severity="warning",
                left=st.collation, right=tt.collation,
                detail=f"表排序规则不一致（基准 {st.collation} / 目标 {tt.collation}），"
                       "跨表 JOIN 字符串列可能报 Illegal mix of collations",
                ddl=(f"ALTER TABLE {qual} CONVERT TO CHARACTER SET {st.charset} "
                     f"COLLATE {st.collation};" if family == "mysql" and st.charset else None),
                manual_reason=None if (family == "mysql" and st.charset)
                else "非 MySQL 家族的排序规则需按库/列单独设置",
            ))

    if _norm_expr(st.comment) != _norm_expr(tt.comment):
        cmt = str(st.comment or "").replace("'", "''")
        ddl = None
        reason = None
        if family == "mysql":
            ddl = f"ALTER TABLE {qual} COMMENT='{cmt}';"
        elif family in ("postgres", "oracle"):
            ddl = f"COMMENT ON TABLE {qual} IS '{cmt}';"
        else:
            reason = "ClickHouse 修改表注释需 ALTER TABLE ... MODIFY COMMENT（老版本不支持）"
        items.append(DiffItem(
            kind="table_comment", object=st.table, severity="info",
            left=st.comment or None, right=tt.comment or None,
            detail="表注释不一致",
            ddl=ddl, manual_reason=reason,
        ))
    return items


def compare_snapshots(source: SchemaSnap, target: SchemaSnap,
                      include_same: bool = False) -> SchemaDiff:
    """对比两个结构快照，生成把 target 对齐到 source 的差异清单。

    Args:
        source: 基准（期望形态）。
        target: 待改（现状）。所有 DDL 都在它上面执行。
        include_same: 是否在结果里带上「完全一致」的表。

    Returns:
        SchemaDiff。`ddl` 字段是可整体复制执行的语句块。
    """
    sfam = family_of(source.db_type) or "mysql"
    tfam = family_of(target.db_type) or "mysql"
    cross = sfam != tfam

    diff = SchemaDiff(
        source={
            "instance_id": source.instance_id,
            "instance_name": source.instance_name,
            "db_type": source.db_type,
            "database": source.database,
            "table_count": len(source.tables),
            "errors": source.errors,
        },
        target={
            "instance_id": target.instance_id,
            "instance_name": target.instance_name,
            "db_type": target.db_type,
            "database": target.database,
            "table_count": len(target.tables),
            "errors": target.errors,
        },
        cross_family=cross,
    )

    if cross:
        diff.warnings.append(
            f"跨数据库家族对比（{source.db_type} → {target.db_type}）："
            "类型只按语义家族比对（varchar/numeric 等），字符集、索引类型、"
            "默认值表达式不做等价判定，结果仅供迁移参考。"
        )
    if not source.tables:
        diff.warnings.append(
            f"基准库 {source.database} 没有采到任何表"
            + ("：" + "；".join(source.errors) if source.errors else "")
        )
    if not target.tables:
        diff.warnings.append(
            f"目标库 {target.database} 没有采到任何表"
            + ("：" + "；".join(target.errors) if target.errors else "")
        )
    if source.errors or target.errors:
        for err in source.errors:
            diff.warnings.append(f"基准库采集告警：{err}")
        for err in target.errors:
            diff.warnings.append(f"目标库采集告警：{err}")

    all_names = list(source.tables.keys())
    all_names += [n for n in target.tables if n not in source.tables]

    for name in all_names:
        st = source.tables.get(name)
        tt = target.tables.get(name)
        if st and not tt:
            tds = TableDiff(table=name, status="only_source")
            tds.items.append(DiffItem(
                kind="table_added",
                object=name,
                severity="info",
                left=f"{len(st.columns)} 列 / {len(st.indexes)} 索引",
                right=None,
                detail=f"目标库没有表 {name}，需要建表（含 {len(st.columns)} 列）",
                ddl=_table_create(st, tfam),
            ))
            diff.tables.append(tds)
            continue
        if tt and not st:
            tds = TableDiff(table=name, status="only_target")
            tds.items.append(DiffItem(
                kind="table_removed",
                object=name,
                severity="danger",
                left=None,
                right=f"{len(tt.columns)} 列 / {len(tt.indexes)} 索引",
                detail=f"目标库多出表 {name}，删除会丢失整表数据；请先确认是否属于待下线对象",
                ddl=f"DROP TABLE {_qual(tt.database, tt.table, tfam)};",
            ))
            diff.tables.append(tds)
            continue

        assert st is not None and tt is not None
        items: List[DiffItem] = []
        items += _compare_table_meta(st, tt, sfam, tfam, cross)
        items += _compare_columns(st, tt, sfam, tfam, cross)
        items += _compare_indexes(st, tt, sfam, tfam, cross)

        if items:
            diff.tables.append(TableDiff(table=name, status="changed", items=items))
        elif include_same:
            diff.tables.append(TableDiff(table=name, status="same"))

    # ---- 汇总 ----
    counts = {
        "total_tables": len(all_names),
        "same": 0,
        "changed": 0,
        "only_source": 0,
        "only_target": 0,
        "total_changes": 0,
    }
    for sev in SEVERITY_ORDER:
        counts[sev] = 0
    for td in diff.tables:
        counts[td.status] = counts.get(td.status, 0) + 1
        counts["total_changes"] += len(td.items)
        for it in td.items:
            counts[it.severity] = counts.get(it.severity, 0) + 1
    diff.summary = counts

    # ---- 汇总 DDL ----
    lines = [
        f"-- 目标：{target.instance_name or target.instance_id} / {target.database}"
        f"（{target.db_type}）",
        f"-- 基准：{source.instance_name or source.instance_id} / {source.database}"
        f"（{source.db_type}）",
        f"-- 生成时间由调用方补充；共 {counts.get('total_changes', 0)} 项差异，"
        f"其中高风险 {counts.get('danger', 0)} 项",
        "",
    ]
    by_table: Dict[str, List[DiffItem]] = {}
    for td in diff.tables:
        for it in td.items:
            if it.ddl:
                by_table.setdefault(td.table, []).append(it)
    for table, its in by_table.items():
        lines.append(f"-- ============ {table} ============")
        # 先删索引再改列，最后加索引：避免改列时被索引卡住
        order = {"index_removed": 0, "index_changed": 0, "column_removed": 1,
                 "column_type": 2, "column_nullable": 2, "column_default": 2,
                 "column_comment": 3, "column_collation": 2,
                 "column_added": 4, "index_added": 5, "index_renamed": 5}
        # MySQL 的 MODIFY COLUMN 自带完整列定义，一列改三个属性会生成三条完全相同的
        # 语句。这里按文本去重 —— 复制出去执行时重复跑同一句既慢又可能触发多余的
        # 表重建。
        emitted: set = set()
        for it in sorted(its, key=lambda x: order.get(x.kind, 6)):
            if it.severity == "danger":
                lines.append(f"-- [高风险] {it.detail}")
            text = it.ddl.rstrip()
            if text in emitted:
                lines.append(f"-- （与上方语句相同，已合并；本条对应：{it.object}）")
                continue
            emitted.add(text)
            lines.append(text if text.endswith(";") else text + ";")
        lines.append("")
    diff.ddl = "\n".join(lines).strip() + "\n"
    return diff
