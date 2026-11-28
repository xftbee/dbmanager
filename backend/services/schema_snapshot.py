"""表结构快照：DDL 差异对比与数据字典导出的共同底座。

为什么不用 `SHOW CREATE TABLE` 直接比字符串
------------------------------------------
比对 DDL 文本看起来最省事，但实际不可用：

1. **等价写法太多**。`int(11)` 与 `int`（MySQL 8.0.19 起不再输出显示宽度）、
   `character varying(64)` 与 `varchar(64)`、`numeric(10,2)` 与 `decimal(10,2)`，
   比文本会把它们全判成「不同」，一个几百张表的库能刷出上千条假差异。
2. **顺序不稳定**。索引在 `SHOW CREATE TABLE` 里的顺序与创建顺序相关，两台机器
   同步同一个 schema 也可能不同。
3. **跨库没法比**。`SHOW CREATE TABLE` 是方言文本，MySQL 的 DDL 拿去和
   PostgreSQL 的比毫无意义。

所以这里把结构拆成**结构化快照**（表 → 列 → 索引），对比在结构上进行，
`raw_ddl` 只作为展示与人工兜底，不参与判定。

归一化只在对比时用，生成 DDL 一律用原生类型
--------------------------------------------
`type_family` / `type_args` 是为了让「MySQL 的 varchar(64)」和「PG 的
character varying(64)」在跨库对比时能被认成同一件事。它们是**判定用的语义标签**，
不是可执行类型。生成对齐 DDL 时必须回落到 `ColumnSnap.data_type`（原库原文），
否则会往 MySQL 里写 `character varying`。

跨家族对比本身是有损的
----------------------
MySQL 的 `tinyint(1)` 在 PG 里没有对应物，Oracle 的 `NUMBER` 不区分 int/decimal，
ClickHouse 的 `Nullable(String)` 承载了「可空」语义。所以跨家族对比**只能给参考**，
调用方必须看 `SchemaDiff.cross_family` 标志决定是否把差异当缺陷。

驱动可用性
----------
每个家族独立 import，缺驱动时抛 `CollectorUnavailable`（带安装提示），
由上层转成明确的错误信息。绝不允许「缺驱动 → 采集返回空 → 界面上显示没有差异」
这种把故障伪装成健康的路径。
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.sql_safety import quote_ident, validate_identifier

logger = logging.getLogger(__name__)

#: 连接超时（秒）。结构快照是交互式操作，宁可快失败。
CONNECT_TIMEOUT = 8
#: 单次查询超时（秒）
QUERY_TIMEOUT = 20


class CollectorUnavailable(RuntimeError):
    """该数据库家族的驱动不可用 / 连接失败。信息要能直接展示给用户。"""


# ============================================================================
# 数据模型
# ============================================================================

@dataclass
class ColumnSnap:
    """一列的结构。字段命名尽量贴近 information_schema。"""

    name: str
    position: int
    #: 原生完整类型（含长度精度），如 `varchar(64)` / `numeric(10,2)`
    data_type: str
    nullable: bool = True
    default: Optional[str] = None
    extra: str = ""
    charset: Optional[str] = None
    collation: Optional[str] = None
    comment: str = ""
    #: 生成列/虚拟列表达式
    generated: Optional[str] = None
    #: 自增/identity
    auto_increment: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class IndexColumnSnap:
    name: str
    position: int
    #: 前缀索引长度（MySQL SUB_PART），None 表示整列
    prefix_length: Optional[int] = None
    descending: bool = False
    #: 表达式索引（MySQL 8 函数索引 / PG 表达式索引）
    expression: Optional[str] = None


@dataclass
class IndexSnap:
    name: str
    unique: bool
    columns: List[IndexColumnSnap] = field(default_factory=list)
    #: BTREE / HASH / FULLTEXT / SPATIAL / GIN / GIST / BITMAP ...
    index_type: str = "BTREE"
    comment: str = ""
    #: MySQL 8 不可见索引；其它库恒 True
    visible: bool = True
    primary: bool = False

    def column_names(self) -> List[str]:
        return [c.expression or c.name for c in self.columns]

    def display_columns(self) -> List[str]:
        """带前缀长度与降序标记的列串，用于数据字典展示。

        `column_names()` 只给名字，`nick(8)` 这类前缀索引在字典里会显示成
        `nick` —— 看不出它只索引了前 8 个字符，评审时容易误判成完整索引。
        """
        out: List[str] = []
        for c in self.columns:
            part = c.expression or c.name
            if c.prefix_length:
                part += f"({c.prefix_length})"
            if c.descending:
                part += " DESC"
            out.append(part)
        return out

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["column_names"] = self.column_names()
        d["display_columns"] = self.display_columns()
        return d


@dataclass
class TableSnap:
    database: str
    table: str
    engine: Optional[str] = None
    charset: Optional[str] = None
    collation: Optional[str] = None
    comment: str = ""
    columns: List[ColumnSnap] = field(default_factory=list)
    indexes: List[IndexSnap] = field(default_factory=list)
    #: BASE TABLE / VIEW / MATERIALIZED VIEW / FOREIGN TABLE
    table_type: str = "BASE TABLE"
    partition_key: Optional[str] = None
    est_rows: Optional[int] = None
    raw_ddl: Optional[str] = None

    def column_map(self) -> Dict[str, ColumnSnap]:
        return {c.name: c for c in self.columns}

    def index_map(self) -> Dict[str, IndexSnap]:
        return {i.name: i for i in self.indexes}

    def to_dict(self, with_columns: bool = True) -> Dict[str, Any]:
        d = {
            "database": self.database,
            "table": self.table,
            "engine": self.engine,
            "charset": self.charset,
            "collation": self.collation,
            "comment": self.comment,
            "table_type": self.table_type,
            "partition_key": self.partition_key,
            "est_rows": self.est_rows,
            "raw_ddl": self.raw_ddl,
            "column_count": len(self.columns),
            "index_count": len(self.indexes),
        }
        if with_columns:
            d["columns"] = [c.to_dict() for c in self.columns]
            d["indexes"] = [i.to_dict() for i in self.indexes]
        return d


@dataclass
class SchemaSnap:
    database: str
    db_type: str
    instance_id: int = 0
    instance_name: str = ""
    host: str = ""
    tables: Dict[str, TableSnap] = field(default_factory=dict)
    #: 采集过程中的部分失败（不吞异常，逐条带出来）
    errors: List[str] = field(default_factory=list)
    #: 该家族是否支持结构快照（Redis/MongoDB 为 False）
    supported: bool = True

    def to_dict(self, with_columns: bool = True) -> Dict[str, Any]:
        return {
            "database": self.database,
            "db_type": self.db_type,
            "instance_id": self.instance_id,
            "instance_name": self.instance_name,
            "host": self.host,
            "supported": self.supported,
            "table_count": len(self.tables),
            "errors": self.errors,
            "tables": [t.to_dict(with_columns) for t in self.tables.values()],
        }


# ============================================================================
# 类型归一化
# ============================================================================

#: 家族判定（只用于对比，不用于生成 DDL）
_FAMILY_RULES: Tuple[Tuple[str, str], ...] = (
    # 多词类型必须排在最前，精确匹配时才不会被 `timestamp` 抢先命中。
    # with / without time zone 是同库内的真实语义差异，不能并成一张标签。
    ("timestamp with time zone", "timestamptz"),
    ("timestamptz", "timestamptz"),
    ("timestamp without time zone", "timestamp"),
    ("time with time zone", "timetz"),
    ("time without time zone", "time"),
    ("double precision", "double"),
    ("character varying", "varchar"),
    ("bit varying", "varbit"),
    ("tinyint(1)", "bool"),
    ("bool", "bool"),
    ("boolean", "bool"),
    ("bit(1)", "bool"),
    ("tinyint", "tinyint"),
    ("smallint", "smallint"),
    ("mediumint", "int"),
    ("int", "int"),
    ("integer", "int"),
    ("int2", "smallint"),
    ("int4", "int"),
    ("int8", "bigint"),
    ("bigint", "bigint"),
    ("serial", "int"),
    ("bigserial", "bigint"),
    ("decimal", "decimal"),
    ("numeric", "decimal"),
    ("number", "decimal"),
    ("float", "float"),
    ("double", "double"),
    ("real", "double"),
    ("money", "decimal"),
    ("char", "char"),
    ("nchar", "char"),
    ("varchar", "varchar"),
    ("nvarchar", "varchar"),
    ("character varying", "varchar"),
    ("character", "char"),
    ("text", "text"),
    ("tinytext", "text"),
    ("mediumtext", "text"),
    ("longtext", "text"),
    ("clob", "text"),
    ("nclob", "text"),
    ("string", "varchar"),
    ("fixedstring", "char"),
    ("json", "json"),
    ("jsonb", "json"),
    ("xml", "text"),
    ("enum", "enum"),
    ("set", "set"),
    ("date", "date"),
    ("datetime", "datetime"),
    ("timestamp", "timestamp"),
    ("time", "time"),
    ("year", "year"),
    ("interval", "interval"),
    ("blob", "blob"),
    ("tinyblob", "blob"),
    ("mediumblob", "blob"),
    ("longblob", "blob"),
    ("binary", "blob"),
    ("varbinary", "blob"),
    ("bytea", "blob"),
    ("raw", "blob"),
    ("uuid", "uuid"),
    ("uniqueidentifier", "uuid"),
    ("inet", "inet"),
    ("array", "array"),
    ("map", "map"),
    ("tuple", "tuple"),
    ("object", "object"),
    ("variant", "variant"),
    ("geometry", "geometry"),
    ("point", "geometry"),
)

#: 类型名 + 可选括号参数 + 剩余修饰。类型名允许中间有空格
#: （`timestamp without time zone`、`character varying` 这类多词类型）。
_TYPE_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*(?:\s+[A-Za-z_][A-Za-z0-9_]*)*)\s*(?:\((.*)\))?\s*(.*)$",
    re.S,
)

#: ClickHouse 类型名单独映射。
#: 不并进 `_FAMILY_RULES` 的原因：`Int8` 在 CH 里是 8 位有符号整数，而 PG 的
#: `int8` 是 64 位（bigint），拼在一张表里必然有一个映射是错的。
_CH_TYPES: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "int8": ("tinyint", ()),
    "int16": ("smallint", ()),
    "int32": ("int", ()),
    "int64": ("bigint", ()),
    "int128": ("bigint", ()),
    "int256": ("bigint", ()),
    "uint8": ("tinyint", ("unsigned",)),
    "uint16": ("smallint", ("unsigned",)),
    "uint32": ("int", ("unsigned",)),
    "uint64": ("bigint", ("unsigned",)),
    "uint128": ("bigint", ("unsigned",)),
    "uint256": ("bigint", ("unsigned",)),
    "float32": ("float", ()),
    "float64": ("double", ()),
    "bfloat16": ("float", ()),
    "string": ("varchar", ()),
    "fixedstring": ("char", None),  # 带长度，用 args
    "bool": ("bool", ()),
    "boolean": ("bool", ()),
    "date": ("date", ()),
    "date32": ("date", ()),
    "datetime": ("datetime", ()),
    "datetime64": ("datetime", None),
    "uuid": ("uuid", ()),
    "ipv4": ("inet", ()),
    "ipv6": ("inet", ()),
    "decimal": ("decimal", None),
    "decimal32": ("decimal", None),
    "decimal64": ("decimal", None),
    "decimal128": ("decimal", None),
    "decimal256": ("decimal", None),
    "enum8": ("enum", ()),
    "enum16": ("enum", ()),
    "array": ("array", ()),
    "map": ("map", ()),
    "tuple": ("tuple", ()),
    "nothing": ("", ()),
    "nested": ("object", ()),
    "object": ("json", ()),
}


def _normalize_clickhouse(head_lower: str, args_raw: str) -> Tuple[str, Tuple[str, ...]]:
    """ClickHouse 用大小写敏感的驼峰类型名，单独处理。"""
    if head_lower not in _CH_TYPES:
        return (head_lower, (args_raw,) if args_raw else ())
    family, fixed = _CH_TYPES[head_lower]
    if fixed is not None:
        return (family, fixed)
    if not args_raw:
        return (family, ())
    if family == "enum":
        return (family, (args_raw,))
    return (family, tuple(a.strip().lower() for a in args_raw.split(",") if a.strip()))


def normalize_type(raw: Optional[str], family: Optional[str] = None) -> Tuple[str, Tuple[str, ...]]:
    """把原生类型归一成 (family, args)。

    只保留对比必需的参数：长度/精度/scale 与 unsigned。其余（如 MySQL 整数类型
    的显示宽度、CH 的 LowCardinality、PG 的时区修饰）一律丢弃 —— 它们是写法差异，
    不是结构差异。

    Args:
        raw: 原生类型字符串。
        family: 来源家族（`clickhouse` / `mysql` / `postgres` / `oracle`），
            显式给出时能正确处理 CH 驼峰类型名与 PG 的多词类型；不传则按名字猜。

    Returns:
        (family, args)，如 `("varchar", ("64",))`、`("decimal", ("10", "2"))`。
        无法识别时 family 为小写原串，args 为空。
    """
    if not raw:
        return ("", ())
    text = str(raw).strip()

    # ClickHouse 的 Nullable(...) / LowCardinality(...) 是包装，剥掉再判
    for wrapper in ("Nullable", "LowCardinality"):
        if text.startswith(wrapper + "(") and text.endswith(")"):
            text = text[len(wrapper) + 1: -1].strip()
            break

    m = _TYPE_RE.match(text)
    if not m:
        return (text.lower(), ())
    head_raw = " ".join(m.group(1).split())
    head = head_raw.lower()
    args_raw = (m.group(2) or "").strip()
    tail = (m.group(3) or "").lower()

    is_ch = family == "clickhouse" or (
        family is None and head_raw[:1].isupper() and head in _CH_TYPES
    )
    if is_ch:
        fam, ch_args = _normalize_clickhouse(head, args_raw)
        if "nullable(" in str(raw).lower():
            pass  # 可空性记在 ColumnSnap.nullable，不进类型签名
        return (fam, ch_args)

    family_out = ""
    # 先精确匹配（含多词类型），再按前缀兜底
    for prefix, fam in _FAMILY_RULES:
        if head == prefix:
            family_out = fam
            break
    if not family_out:
        for prefix, fam in _FAMILY_RULES:
            if len(prefix) >= 4 and head.startswith(prefix + " "):
                family_out = fam
                break
    if not family_out:
        for prefix, fam in _FAMILY_RULES:
            if head.startswith(prefix):
                family_out = fam
                break
    if not family_out:
        family_out = head

    args: List[str] = []
    if args_raw:
        # MySQL 的 enum('a','b') 里含逗号，不能无脑 split
        if family_out in ("enum", "set"):
            args = [args_raw]
        else:
            args = [a.strip().lower() for a in args_raw.split(",") if a.strip()]

    # 整数类型忽略显示宽度：int(11) / int(10) unsigned 都归 int
    if family_out in ("int", "bigint", "smallint", "tinyint", "mediumint"):
        if family_out == "tinyint" and args and args[0] == "1":
            return ("bool", ())  # tinyint(1) 是 MySQL 的布尔惯用写法
        args = []

    if "unsigned" in tail or "unsigned" in head:
        args = args + ["unsigned"]
    return (family_out, tuple(args))


def type_signature(raw: Optional[str], family: Optional[str] = None) -> str:
    """归一化类型的可读签名，用于展示与比较（如 `varchar(64)`）。"""
    fam, args = normalize_type(raw, family)
    if not args:
        return fam
    return f"{fam}({','.join(args)})"


# ============================================================================
# 家族路由
# ============================================================================

#: db_type → 采集家族
FAMILY_OF: Dict[str, str] = {
    "mysql": "mysql",
    "mariadb": "mysql",
    "tidb": "mysql",
    "oceanbase": "mysql",
    "starrocks": "mysql",
    "doris": "mysql",
    "postgresql": "postgres",
    "postgres": "postgres",
    "greenplum": "postgres",
    "opengauss": "postgres",
    "oracle": "oracle",
    "dm8": "oracle",
    "dameng": "oracle",
    "clickhouse": "clickhouse",
    "mongodb": "document",
    "redis": "kv",
}

#: 家族的中文名（错误信息里用）
FAMILY_LABEL: Dict[str, str] = {
    "mysql": "MySQL 系",
    "postgres": "PostgreSQL 系",
    "oracle": "Oracle 系",
    "clickhouse": "ClickHouse",
    "document": "文档型",
    "kv": "键值型",
}


def family_of(db_type: str) -> str:
    return FAMILY_OF.get((db_type or "").lower(), "")


# ============================================================================
# MySQL 系采集
# ============================================================================

async def _mysql_available_columns(cur: Any, table_name: str) -> set:
    """探测 information_schema 某张表实际有哪些列。

    StarRocks / Doris 的 information_schema 是兼容实现，列比 MySQL 少；
    MySQL 5.7 没有 `STATISTICS.EXPRESSION` / `IS_VISIBLE`（8.0 才有）。
    与其写死版本判断，不如直接问数据字典。

    注意：游标是 `DictCursor`，行是 dict 而不是 tuple。早先按 `r[0]` 取值会抛
    KeyError 被 except 吞掉，函数永远返回空集 —— 于是调用方认为「探测失败」，
    把全部列都塞进 SELECT，在列确实缺失的库上直接报 Unknown column。
    """
    try:
        await cur.execute(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = 'information_schema' AND TABLE_NAME = %s",
            (table_name,),
        )
        rows = await cur.fetchall() or []
    except Exception as e:  # noqa: BLE001 - 探测失败就退回最小列集
        logger.debug("探测 information_schema.%s 列失败: %s", table_name, e)
        return set()

    out: set = set()
    for r in rows:
        value = None
        if isinstance(r, dict):
            # DictCursor：键名取决于查询里选了什么，取第一个值即可
            value = next(iter(r.values()), None)
        elif isinstance(r, (list, tuple)) and r:
            value = r[0]
        if value:
            out.add(str(value).upper())
    return out


def _mysql_name_filter(tables: Optional[Sequence[str]]):
    """把表名白名单拼成 `AND TABLE_NAME IN (%s,...)`，返回 (SQL 片段, 参数)。

    用参数化而不是把名字拼进字符串：表名来自前端，拼字符串等于开放注入。
    """
    if not tables:
        return "", ()
    names = [str(t) for t in tables if t]
    if not names:
        return "", ()
    placeholders = ", ".join(["%s"] * len(names))
    return f" AND TABLE_NAME IN ({placeholders})", tuple(names)


def _pick(row: Any, name: str, index: int) -> Any:
    """从 DictCursor 的 dict 或普通 tuple 里按列名/位置取值。

    不同兼容层返回的键名大小写不一致（MySQL 是 `Field`，有的实现是 `field`），
    所以按名字大小写不敏感匹配，取不到再退到位置。
    """
    if isinstance(row, dict):
        for k, v in row.items():
            if str(k).lower() == name.lower():
                return v
        return None
    if isinstance(row, (list, tuple)):
        return row[index] if len(row) > index else None
    return None


async def _collect_mysql_via_show(cur: Any, snap: SchemaSnap, database: str,
                                  tables: Optional[Sequence[str]]) -> None:
    """`SHOW` 语句降级通路。

    什么时候需要它：Doris 在内存紧张时 `information_schema.TABLES` /
    `SHOW TABLE STATUS` 会直接抛 `MEM_ALLOC_FAILED`（两者底层都走 SchemaScan），
    但 `SHOW TABLES` / `SHOW FULL COLUMNS` / `SHOW INDEX` 仍然可用。
    某些受限账号也只给了 SHOW 权限。

    拿不到的东西**不编造**：引擎、字符集、排序规则、表注释都留空，
    并在 `snap.errors` 里写清「这些维度不参与本次对比」。
    代价是这些维度在差异结果里恒等 —— 这个局限必须让人看见，不能让 0 差异
    看起来像「已验证一致」。
    """
    await cur.execute("SHOW TABLES")
    rows = await cur.fetchall() or []
    names: List[str] = []
    for r in rows:
        value = next(iter(r.values()), None) if isinstance(r, dict) else (r[0] if r else None)
        if value:
            names.append(str(value))

    wanted = {t.lower() for t in tables} if tables else None
    if wanted is not None:
        names = [n for n in names if n.lower() in wanted]

    for name in names:
        try:
            tbl = _q_ident(name)
            dbq = _q_ident(database)
            t = TableSnap(database=database, table=name)

            await cur.execute(f"SHOW FULL COLUMNS FROM {dbq}.{tbl}")
            for cr in await cur.fetchall() or []:
                collation = _pick(cr, "Collation", 2)
                extra = str(_pick(cr, "Extra", 6) or "")
                t.columns.append(ColumnSnap(
                    name=str(_pick(cr, "Field", 0)),
                    position=len(t.columns) + 1,
                    data_type=str(_pick(cr, "Type", 1) or ""),
                    nullable=str(_pick(cr, "Null", 3) or "YES").upper() == "YES",
                    default=(None if _pick(cr, "Default", 5) is None
                             else str(_pick(cr, "Default", 5))),
                    extra=extra,
                    collation=(str(collation) if collation else None),
                    charset=(str(collation).split("_")[0] if collation else None),
                    comment=str(_pick(cr, "Comment", 8) or ""),
                    auto_increment="auto_increment" in extra.lower(),
                ))

            await cur.execute(f"SHOW INDEX FROM {dbq}.{tbl}")
            for ir in await cur.fetchall() or []:
                iname = str(_pick(ir, "Key_name", 2))
                idx = t.index_map().get(iname)
                sub_part = _pick(ir, "Sub_part", 7)
                expr = _pick(ir, "Expression", 14)
                if idx is None:
                    idx = IndexSnap(
                        name=iname,
                        unique=not int(_pick(ir, "Non_unique", 1) or 0),
                        index_type=str(_pick(ir, "Index_type", 10) or "BTREE").upper(),
                        comment=str(_pick(ir, "Index_comment", 12) or ""),
                        primary=iname.upper() == "PRIMARY",
                    )
                    t.indexes.append(idx)
                idx.columns.append(IndexColumnSnap(
                    name=str(_pick(ir, "Column_name", 4) or (expr or "")),
                    position=int(_pick(ir, "Seq_in_index", 3) or 0),
                    prefix_length=int(sub_part) if sub_part else None,
                    descending=str(_pick(ir, "Collation", 5) or "A").upper() == "D",
                    expression=(str(expr) if expr else None),
                ))
            for idx in t.indexes:
                idx.columns.sort(key=lambda c: c.position)
            t.indexes.sort(key=lambda i: (not i.primary, i.name))
            snap.tables[name] = t
        except Exception as e:  # noqa: BLE001 - 单表失败不影响其余表
            snap.errors.append(f"{name}: SHOW 回落读取失败（{' '.join(str(e).split())[:120]}）")

    if snap.tables:
        snap.errors.append(
            "该库 information_schema 不可用，已回落到 SHOW 语句："
            "表引擎 / 字符集 / 排序规则 / 表注释 无法获取，本次对比不含这些维度"
        )


def _q_ident(name: str) -> str:
    return "`" + str(name).replace("`", "``") + "`"


async def _collect_mysql(instance: Any, password: str, database: str,
                         tables: Optional[Sequence[str]], include_ddl: bool) -> SchemaSnap:
    try:
        import aiomysql  # noqa: F401
    except ImportError as e:  # pragma: no cover - 依赖已在 requirements
        raise CollectorUnavailable(f"缺少 aiomysql 驱动：{e}") from e

    import aiomysql

    snap = SchemaSnap(
        database=database,
        db_type=str(getattr(instance, "db_type", "mysql")),
        instance_id=int(getattr(instance, "id", 0) or 0),
        instance_name=str(getattr(instance, "name", "") or ""),
        host=f"{getattr(instance, 'host', '')}:{getattr(instance, 'port', '')}",
    )
    try:
        conn = await asyncio.wait_for(
            aiomysql.connect(
                host=getattr(instance, "host", "127.0.0.1"),
                port=int(getattr(instance, "port", 3306) or 3306),
                user=getattr(instance, "username", None),
                password=password or "",
                db=database or None,
                connect_timeout=CONNECT_TIMEOUT,
                charset="utf8mb4",
                autocommit=True,
            ),
            timeout=CONNECT_TIMEOUT + 2,
        )
    except Exception as e:  # noqa: BLE001
        raise CollectorUnavailable(f"连接失败：{e}") from e

    try:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            table_cols = await _mysql_available_columns(cur, "TABLES")
            col_cols = await _mysql_available_columns(cur, "COLUMNS")
            idx_cols = await _mysql_available_columns(cur, "STATISTICS")

            # ---- 表清单 ----
            sel = ["TABLE_NAME AS tname", "TABLE_TYPE AS ttype"]
            if not table_cols or "ENGINE" in table_cols:
                sel.append("ENGINE AS engine")
            if not table_cols or "TABLE_COLLATION" in table_cols:
                sel.append("TABLE_COLLATION AS collation")
            if not table_cols or "TABLE_COMMENT" in table_cols:
                sel.append("TABLE_COMMENT AS tcomment")
            if not table_cols or "TABLE_ROWS" in table_cols:
                sel.append("TABLE_ROWS AS trows")
            # 指定了表就把白名单下推到 SQL：Doris / StarRocks 扫全库 information_schema
            # 代价很高（实测 3G 内存的 Doris 单表对比也会 MEM_ALLOC_FAILED），
            # 先过滤掉不关心的行能省一大截。
            name_clause, name_args = _mysql_name_filter(tables)
            sql = (
                "SELECT " + ", ".join(sel)
                + " FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s" + name_clause
            )
            try:
                await cur.execute(sql, (database, *name_args))
                rows = await cur.fetchall() or []
            except Exception as e:  # noqa: BLE001
                # Doris 内存紧张时这条直接 MEM_ALLOC_FAILED；某些受限账号则完全
                # 没有 information_schema 读权限。两条都退到 SHOW 语句。
                logger.info("information_schema.TABLES 不可用，回落 SHOW：%s", e)
                await _collect_mysql_via_show(cur, snap, database, tables)
                return snap

            if not rows:
                # information_schema 查得到但没行：可能是库名错、权限不足，
                # 也可能兼容层返回了空集而表其实存在。用 SHOW TABLES 复核一次，
                # 避免把「查不到」误报成「空库」。
                await _collect_mysql_via_show(cur, snap, database, tables)
                if snap.tables:
                    return snap
                snap.errors.append(
                    f"库 {database} 在 information_schema 中没有任何表（可能库名错误或无权限）")

            wanted = {t.lower() for t in tables} if tables else None
            for r in rows:
                name = str(r["tname"])
                if wanted is not None and name.lower() not in wanted:
                    continue
                collation = r.get("collation")
                snap.tables[name] = TableSnap(
                    database=database,
                    table=name,
                    engine=r.get("engine"),
                    collation=collation,
                    charset=collation.split("_")[0] if collation else None,
                    comment=str(r.get("tcomment") or ""),
                    table_type=str(r.get("ttype") or "BASE TABLE").upper().replace("_", " "),
                    est_rows=int(r["trows"]) if r.get("trows") is not None else None,
                )

            if not snap.tables:
                return snap

            # ---- 列（整库一次取回，避免 N 次往返） ----
            csel = [
                "TABLE_NAME AS tname",
                "COLUMN_NAME AS cname",
                "ORDINAL_POSITION AS pos",
                "COLUMN_TYPE AS ctype",
                "IS_NULLABLE AS nullable",
                "COLUMN_DEFAULT AS dflt",
                "EXTRA AS extra",
            ]
            if not col_cols or "CHARACTER_SET_NAME" in col_cols:
                csel.append("CHARACTER_SET_NAME AS charset")
            if not col_cols or "COLLATION_NAME" in col_cols:
                csel.append("COLLATION_NAME AS collation")
            if not col_cols or "COLUMN_COMMENT" in col_cols:
                csel.append("COLUMN_COMMENT AS ccomment")
            if "GENERATION_EXPRESSION" in col_cols:
                csel.append("GENERATION_EXPRESSION AS gen")
            await cur.execute(
                "SELECT " + ", ".join(csel)
                + " FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = %s"
                + name_clause + " ORDER BY TABLE_NAME, ORDINAL_POSITION",
                (database, *name_args),
            )
            for r in await cur.fetchall() or []:
                t = snap.tables.get(str(r["tname"]))
                if t is None:
                    continue
                extra = str(r.get("extra") or "")
                gen = r.get("gen")
                t.columns.append(ColumnSnap(
                    name=str(r["cname"]),
                    position=int(r.get("pos") or 0),
                    data_type=str(r.get("ctype") or ""),
                    nullable=str(r.get("nullable") or "YES").upper() == "YES",
                    default=None if r.get("dflt") is None else str(r["dflt"]),
                    extra=extra,
                    charset=r.get("charset"),
                    collation=r.get("collation"),
                    comment=str(r.get("ccomment") or ""),
                    generated=(str(gen) if gen else None),
                    auto_increment="auto_increment" in extra.lower(),
                ))

            # ---- 索引（MySQL 8 一列一行；5.7 没有 EXPRESSION/IS_VISIBLE） ----
            isel = [
                "TABLE_NAME AS tname",
                "INDEX_NAME AS iname",
                "NON_UNIQUE AS nonuniq",
                "SEQ_IN_INDEX AS seq",
                "COLUMN_NAME AS cname",
            ]
            if not idx_cols or "SUB_PART" in idx_cols:
                isel.append("SUB_PART AS subpart")
            if not idx_cols or "INDEX_TYPE" in idx_cols:
                isel.append("INDEX_TYPE AS itype")
            if "COLLATION" in idx_cols:
                isel.append("COLLATION AS dir")
            if "EXPRESSION" in idx_cols:
                isel.append("EXPRESSION AS expr")
            if "IS_VISIBLE" in idx_cols:
                isel.append("IS_VISIBLE AS visible")
            if "INDEX_COMMENT" in idx_cols:
                isel.append("INDEX_COMMENT AS icomment")
            try:
                await cur.execute(
                    "SELECT " + ", ".join(isel)
                    + " FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = %s"
                    + name_clause
                    + " ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX",
                    (database, *name_args),
                )
                irows = await cur.fetchall() or []
            except Exception as e:  # noqa: BLE001 - Doris/StarRocks 兼容层可能缺列
                snap.errors.append(f"索引信息读取失败（{e}），表差异不含索引")
                irows = []

            for r in irows:
                t = snap.tables.get(str(r["tname"]))
                if t is None:
                    continue
                iname = str(r["iname"])
                idx = t.index_map().get(iname)
                if idx is None:
                    idx = IndexSnap(
                        name=iname,
                        unique=not bool(r.get("nonuniq")),
                        index_type=str(r.get("itype") or "BTREE").upper(),
                        comment=str(r.get("icomment") or ""),
                        visible=str(r.get("visible") or "YES").upper() != "NO",
                        primary=iname.upper() == "PRIMARY",
                    )
                    t.indexes.append(idx)
                expr = r.get("expr")
                idx.columns.append(IndexColumnSnap(
                    name=str(r.get("cname") or (expr or "")),
                    position=int(r.get("seq") or 0),
                    prefix_length=int(r["subpart"]) if r.get("subpart") else None,
                    descending=str(r.get("dir") or "A").upper() == "D",
                    expression=(str(expr) if expr else None),
                ))
            for t in snap.tables.values():
                t.indexes.sort(key=lambda i: (not i.primary, i.name))

            # ---- 原始 DDL（可选，逐表） ----
            if include_ddl:
                for name, t in snap.tables.items():
                    if t.table_type != "BASE TABLE":
                        continue
                    try:
                        await cur.execute(f"SHOW CREATE TABLE {quote_ident(validate_identifier(name, '表名'))}")
                        row = await cur.fetchone()
                        if row:
                            vals = list(row.values())
                            t.raw_ddl = str(vals[1]) if len(vals) > 1 else None
                    except Exception as e:  # noqa: BLE001
                        snap.errors.append(f"{name}: 取 DDL 失败（{e}）")
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return snap


# ============================================================================
# PostgreSQL 系采集
# ============================================================================

_PG_INDEX_ITEM_RE = re.compile(r"\s+(ASC|DESC|NULLS\s+\w+|COLLATE\s+\S+|USING\s+\w+)\b", re.I)


def _split_top_level(text: str) -> List[str]:
    """按顶层逗号切分（忽略括号内的逗号，用于 PG 表达式索引）。"""
    out, depth, buf = [], 0, []
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            out.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        out.append("".join(buf).strip())
    return [x for x in out if x]


def _parse_pg_indexdef(indexdef: str) -> Tuple[List[IndexColumnSnap], bool]:
    """从 `CREATE [UNIQUE] INDEX ... ON t USING m (a DESC, lower(b))` 解析列。

    Returns:
        (columns, has_expression)
    """
    m = re.search(r"\((.+)\)\s*(?:WHERE|INCLUDE|WITH|TABLESPACE|$)", indexdef, re.S)
    if not m:
        return ([], False)
    inner = m.group(1)
    cols: List[IndexColumnSnap] = []
    has_expr = False
    for pos, item in enumerate(_split_top_level(inner), start=1):
        raw = item.strip()
        desc = bool(re.search(r"\s+DESC\b", raw, re.I))
        # 去掉排序/排序规则/操作符类修饰
        cleaned = _PG_INDEX_ITEM_RE.sub("", raw).strip()
        cleaned = re.sub(r"\s+(ASC|DESC)\b", "", cleaned, flags=re.I).strip()
        is_expr = "(" in cleaned or " " in cleaned
        if is_expr:
            has_expr = True
        cols.append(IndexColumnSnap(
            name=cleaned.strip('"'),
            position=pos,
            descending=desc,
            expression=cleaned if is_expr else None,
        ))
    return cols, has_expr


async def _collect_postgres(instance: Any, password: str, database: str,
                            tables: Optional[Sequence[str]], include_ddl: bool) -> SchemaSnap:
    try:
        import asyncpg
    except ImportError as e:  # pragma: no cover
        raise CollectorUnavailable(f"缺少 asyncpg 驱动：{e}") from e

    schema = "public"
    dbname = database or str(getattr(instance, "database", "") or "postgres")
    snap = SchemaSnap(
        database=dbname,
        db_type=str(getattr(instance, "db_type", "postgresql")),
        instance_id=int(getattr(instance, "id", 0) or 0),
        instance_name=str(getattr(instance, "name", "") or ""),
        host=f"{getattr(instance, 'host', '')}:{getattr(instance, 'port', '')}",
    )
    try:
        conn = await asyncio.wait_for(
            asyncpg.connect(
                host=getattr(instance, "host", "127.0.0.1"),
                port=int(getattr(instance, "port", 5432) or 5432),
                user=getattr(instance, "username", None),
                password=password or "",
                database=dbname,
                timeout=CONNECT_TIMEOUT,
            ),
            timeout=CONNECT_TIMEOUT + 2,
        )
    except Exception as e:  # noqa: BLE001
        raise CollectorUnavailable(f"连接失败：{e}") from e

    try:
        # ---- 表 ----
        trows = await conn.fetch(
            """
            SELECT c.relname AS table_name,
                   CASE c.relkind WHEN 'r' THEN 'BASE TABLE'
                                  WHEN 'p' THEN 'PARTITIONED TABLE'
                                  WHEN 'v' THEN 'VIEW'
                                  WHEN 'm' THEN 'MATERIALIZED VIEW'
                                  WHEN 'f' THEN 'FOREIGN TABLE'
                                  ELSE 'BASE TABLE' END AS table_type,
                   obj_description(c.oid, 'pg_class') AS comment
              FROM pg_class c
              JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = $1 AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
             ORDER BY c.relname
            """,
            schema,
        )
        wanted = {t.lower() for t in tables} if tables else None
        for r in trows:
            name = str(r["table_name"])
            if wanted is not None and name.lower() not in wanted:
                continue
            snap.tables[name] = TableSnap(
                database=dbname, table=name,
                comment=str(r["comment"] or ""),
                table_type=str(r["table_type"]),
            )
        if not snap.tables:
            snap.errors.append(f"{dbname}.{schema} 下没有表（schema 不对或无权限）")
            return snap

        # ---- 列（attgenerated 是 PG12+，openGauss 无；分两路兜底） ----
        base_sql = """
            SELECT c.relname AS table_name, a.attname AS col_name, a.attnum AS position,
                   format_type(a.atttypid, a.atttypmod) AS data_type,
                   a.attnotnull AS not_null,
                   pg_get_expr(d.adbin, d.adrelid) AS default_expr,
                   col_description(a.attrelid, a.attnum) AS comment
              FROM pg_class c
              JOIN pg_namespace n ON n.oid = c.relnamespace
              JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
              LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
             WHERE n.nspname = $1 AND c.relkind IN ('r', 'p', 'm', 'f')
             ORDER BY c.relname, a.attnum
        """
        crows = await conn.fetch(base_sql, schema)
        gen_map: Dict[Tuple[str, str], str] = {}
        ident_cols: set = set()
        try:
            grows = await conn.fetch(
                "SELECT c.relname, a.attname, a.attgenerated FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 "
                "WHERE n.nspname = $1 AND a.attgenerated <> ''",
                schema,
            )
            for g in grows:
                gen_map[(str(g["relname"]), str(g["attname"]))] = str(g["attgenerated"])
        except Exception:  # noqa: BLE001 - PG11 及更早没有 attgenerated
            pass
        try:
            irows = await conn.fetch(
                "SELECT c.relname, a.attname FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 "
                "WHERE n.nspname = $1 AND a.attidentity <> ''",
                schema,
            )
            for i in irows:
                ident_cols.add((str(i["relname"]), str(i["attname"])))
        except Exception:  # noqa: BLE001 - PG9.x
            pass

        for r in crows:
            t = snap.tables.get(str(r["table_name"]))
            if t is None:
                continue
            key = (str(r["table_name"]), str(r["col_name"]))
            dflt = r["default_expr"]
            t.columns.append(ColumnSnap(
                name=str(r["col_name"]),
                position=int(r["position"]),
                data_type=str(r["data_type"]),
                nullable=not bool(r["not_null"]),
                default=None if dflt is None else str(dflt),
                extra=("generated" if key in gen_map else ""),
                generated=gen_map.get(key),
                auto_increment=key in ident_cols,
                comment=str(r["comment"] or ""),
            ))

        # ---- 索引 ----
        idxrows = await conn.fetch(
            """
            SELECT c.relname AS table_name, ic.relname AS index_name,
                   ix.indisunique AS is_unique, ix.indisprimary AS is_primary,
                   am.amname AS method, pg_get_indexdef(ix.indexrelid) AS indexdef
              FROM pg_index ix
              JOIN pg_class ic ON ic.oid = ix.indexrelid
              JOIN pg_class c ON c.oid = ix.indrelid
              JOIN pg_namespace n ON n.oid = c.relnamespace
              LEFT JOIN pg_am am ON am.oid = ic.relam
             WHERE n.nspname = $1
             ORDER BY c.relname, ic.relname
            """,
            schema,
        )
        for r in idxrows:
            t = snap.tables.get(str(r["table_name"]))
            if t is None:
                continue
            cols, _ = _parse_pg_indexdef(str(r["indexdef"]))
            t.indexes.append(IndexSnap(
                name=str(r["index_name"]),
                unique=bool(r["is_unique"]),
                columns=cols,
                index_type=str(r["method"] or "btree").upper(),
                primary=bool(r["is_primary"]),
            ))
        for t in snap.tables.values():
            t.indexes.sort(key=lambda i: (not i.primary, i.name))
    finally:
        try:
            await conn.close()
        except Exception:  # noqa: BLE001
            pass
    return snap


# ============================================================================
# Oracle / DM8 采集（同步驱动，整体丢线程）
# ============================================================================

def _oracle_type(row: Dict[str, Any]) -> str:
    """把 all_tab_columns 的分散字段拼成完整类型。"""
    dt = str(row.get("data_type") or "").upper()
    length = row.get("data_length")
    precision = row.get("data_precision")
    scale = row.get("data_scale")
    char_len = row.get("char_length")

    if dt in ("VARCHAR2", "NVARCHAR2", "VARCHAR", "CHAR", "NCHAR"):
        n = char_len or length
        return f"{dt}({n})" if n else dt
    if dt == "NUMBER":
        if precision is None:
            return "NUMBER"
        if scale is None:
            return f"NUMBER({precision})"
        return f"NUMBER({precision},{scale})"
    if dt in ("FLOAT", "BINARY_FLOAT", "BINARY_DOUBLE", "DATE", "CLOB", "BLOB", "NCLOB",
              "LONG", "RAW", "ROWID", "XMLTYPE", "JSON"):
        if dt == "RAW" and length:
            return f"RAW({length})"
        return dt
    if dt.startswith("TIMESTAMP") or dt.startswith("INTERVAL"):
        # data_type 本身已经带精度，如 TIMESTAMP(6)
        return dt
    if dt == "CHARACTER VARYING":
        return f"VARCHAR2({char_len or length})"
    return dt


def _collect_oracle_sync(instance: Any, password: str, database: str,
                         tables: Optional[Sequence[str]], include_ddl: bool) -> SchemaSnap:
    db_type = str(getattr(instance, "db_type", "oracle") or "oracle").lower()
    is_dm = db_type in ("dm8", "dameng")

    if is_dm:
        try:
            import dmPython  # noqa: F401
        except ImportError as e:
            raise CollectorUnavailable(
                f"缺少 dmPython 驱动（达梦官方包，不在 PyPI）：{e}。"
                "安装方式见 docs/REAL-ENV-VERIFY 说明，或改用 Oracle 客户端。"
            ) from e
        import dmPython as driver
    else:
        try:
            import oracledb as driver
        except ImportError as e:
            raise CollectorUnavailable(f"缺少 python-oracledb 驱动：{e}") from e

    # Oracle 的「库」有两个不同概念，混用会直接连不上：
    #   - service name：连接串 `host:port/<service>` 里那段，来自实例的 database 字段
    #   - schema/owner：数据字典里的 OWNER，来自调用方传入的 database 参数
    # 早先把参数 database 当作 service name 拼进 DSN，选 SYSTEM schema 时会报
    # DPY-6001 Service "SYSTEM" is not registered with the listener。
    owner = (database or str(getattr(instance, "database", "") or "") or
             str(getattr(instance, "username", "") or "")).upper()
    service = (str(getattr(instance, "database", "") or "").strip()
               or str(getattr(instance, "username", "") or "")).strip()
    snap = SchemaSnap(
        database=owner,
        db_type=db_type,
        instance_id=int(getattr(instance, "id", 0) or 0),
        instance_name=str(getattr(instance, "name", "") or ""),
        host=f"{getattr(instance, 'host', '')}:{getattr(instance, 'port', '')}",
    )
    host = getattr(instance, "host", "127.0.0.1")
    port = int(getattr(instance, "port", 1521) or 1521)
    user = getattr(instance, "username", None) or "system"
    try:
        if is_dm:
            conn = driver.connect(user=user, password=password or "",
                                  server=host, port=port, autoCommit=True)
        else:
            dsn = f"{host}:{port}/{service}" if service else f"{host}:{port}"
            kwargs = dict(user=user, password=password or "", dsn=dsn)
            try:
                conn = driver.connect(tcp_connect_timeout=CONNECT_TIMEOUT, **kwargs)
            except TypeError:
                conn = driver.connect(**kwargs)
    except Exception as e:  # noqa: BLE001
        raise CollectorUnavailable(f"连接失败：{e}") from e

    try:
        cur = conn.cursor()

        def rows_of(sql: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
            cur.execute(sql, params or {})
            cols = [d[0].lower() for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

        # ---- 表 ----
        trows = rows_of(
            "SELECT t.table_name, c.comments, t.num_rows "
            "  FROM all_tables t "
            "  LEFT JOIN all_tab_comments c ON c.owner = t.owner AND c.table_name = t.table_name "
            " WHERE t.owner = :owner ORDER BY t.table_name",
            {"owner": owner},
        )
        wanted = {t.lower() for t in tables} if tables else None
        for r in trows:
            name = str(r["table_name"])
            if wanted is not None and name.lower() not in wanted:
                continue
            snap.tables[name] = TableSnap(
                database=owner, table=name,
                comment=str(r.get("comments") or ""),
                est_rows=int(r["num_rows"]) if r.get("num_rows") is not None else None,
            )
        if not snap.tables:
            snap.errors.append(f"schema {owner} 下没有表（schema 名不对或无权限）")
            return snap

        # ---- 列（IDENTITY_COLUMN / VIRTUAL_COLUMN 是 Oracle 12c+，DM8 没有） ----
        # 用 `SELECT *` 拿游标 description 判断列是否存在，比「先查一次、报错再回滚」
        # 干净：后者会在同一连接上留下失败的语句，DM8 上还可能把会话标脏。
        optional: set = set()
        try:
            cur.execute(
                "SELECT * FROM all_tab_columns WHERE owner = :owner AND rownum <= 1",
                {"owner": owner},
            )
            optional = {d[0].lower() for d in cur.description}
        except Exception as e:  # noqa: BLE001
            logger.debug("all_tab_columns 列探测失败: %s", e)
        extra_cols = ""
        if "identity_column" in optional:
            extra_cols += ", c.identity_column AS ident"
        if "virtual_column" in optional:
            extra_cols += ", c.virtual_column AS virt"
        crows = rows_of(
            "SELECT c.table_name, c.column_name, c.column_id, c.data_type, c.data_length, "
            "       c.data_precision, c.data_scale, c.nullable, c.data_default, c.char_length, "
            "       c.char_used, cc.comments" + extra_cols +
            "  FROM all_tab_columns c "
            "  LEFT JOIN all_col_comments cc "
            "    ON cc.owner = c.owner AND cc.table_name = c.table_name AND cc.column_name = c.column_name "
            " WHERE c.owner = :owner ORDER BY c.table_name, c.column_id",
            {"owner": owner},
        )
        for r in crows:
            t = snap.tables.get(str(r["table_name"]))
            if t is None:
                continue
            dflt = r.get("data_default")
            t.columns.append(ColumnSnap(
                name=str(r["column_name"]),
                position=int(r.get("column_id") or 0),
                data_type=_oracle_type(r),
                nullable=str(r.get("nullable") or "Y").upper() == "Y",
                default=None if dflt is None else str(dflt).strip(),
                comment=str(r.get("comments") or ""),
                generated=(str(r["virt"]) if r.get("virt") else None),
                auto_increment=str(r.get("ident") or "NO").upper() in ("YES", "Y"),
            ))

        # ---- 索引 ----
        irows = rows_of(
            "SELECT i.table_name, i.index_name, i.uniqueness, i.index_type, "
            "       ic.column_name, ic.column_position, ic.descend "
            "  FROM all_indexes i "
            "  JOIN all_ind_columns ic ON ic.index_owner = i.owner AND ic.index_name = i.index_name "
            " WHERE i.owner = :owner ORDER BY i.table_name, i.index_name, ic.column_position",
            {"owner": owner},
        )
        for r in irows:
            t = snap.tables.get(str(r["table_name"]))
            if t is None:
                continue
            iname = str(r["index_name"])
            idx = t.index_map().get(iname)
            if idx is None:
                idx = IndexSnap(
                    name=iname,
                    unique=str(r.get("uniqueness") or "NONUNIQUE").upper() == "UNIQUE",
                    index_type=str(r.get("index_type") or "NORMAL").upper(),
                    primary=iname.startswith("PK_") or iname.upper().endswith("_PK"),
                )
                t.indexes.append(idx)
            idx.columns.append(IndexColumnSnap(
                name=str(r["column_name"]),
                position=int(r.get("column_position") or 0),
                descending=str(r.get("descend") or "ASC").upper() == "DESC",
            ))
        for t in snap.tables.values():
            t.indexes.sort(key=lambda i: (not i.primary, i.name))

        # ---- DDL（DBMS_METADATA，DM8 上可能不可用） ----
        if include_ddl:
            for name, t in snap.tables.items():
                try:
                    cur.execute(
                        "SELECT DBMS_METADATA.GET_DDL('TABLE', :t, :o) FROM dual",
                        {"t": name, "o": owner},
                    )
                    row = cur.fetchone()
                    if row and row[0] is not None:
                        val = row[0]
                        t.raw_ddl = val.read() if hasattr(val, "read") else str(val)
                except Exception as e:  # noqa: BLE001
                    snap.errors.append(f"{name}: 取 DDL 失败（{e}）")
                    try:
                        conn.rollback()
                    except Exception:  # noqa: BLE001
                        pass
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return snap


# ============================================================================
# ClickHouse 采集
# ============================================================================

async def _collect_clickhouse(instance: Any, password: str, database: str,
                              tables: Optional[Sequence[str]], include_ddl: bool) -> SchemaSnap:
    import json as _json
    try:
        import aiohttp
    except ImportError as e:  # pragma: no cover
        raise CollectorUnavailable(f"缺少 aiohttp 驱动：{e}") from e

    host = getattr(instance, "host", "127.0.0.1")
    port = int(getattr(instance, "port", 8123) or 8123)
    scheme = "http"
    if port == 9000:
        port = 8123
    elif port == 9440:
        port, scheme = 8443, "https"
    elif port == 8443:
        scheme = "https"
    base = f"{scheme}://{host}:{port}"
    dbname = database or str(getattr(instance, "database", "") or "default")

    snap = SchemaSnap(
        database=dbname,
        db_type="clickhouse",
        instance_id=int(getattr(instance, "id", 0) or 0),
        instance_name=str(getattr(instance, "name", "") or ""),
        host=f"{host}:{port}",
    )
    auth = aiohttp.BasicAuth(str(getattr(instance, "username", None) or "default"), password or "")
    timeout = aiohttp.ClientTimeout(total=QUERY_TIMEOUT, connect=CONNECT_TIMEOUT)

    async def fetch_json(session: Any, sql: str) -> List[Dict[str, Any]]:
        async with session.post(base + "/", data=sql.encode()) as resp:
            text = await resp.text()
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}: {text[:200]}")
            out = []
            for line in text.splitlines():
                line = line.strip()
                if line:
                    out.append(_json.loads(line))
            return out

    try:
        async with aiohttp.ClientSession(auth=auth, timeout=timeout) as session:
            async with session.get(base + "/", params={"query": "SELECT 1"}) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    raise CollectorUnavailable(f"连接失败 HTTP {resp.status}: {body[:200]}")
                await resp.text()

            trows = await fetch_json(session, (
                "SELECT name, engine, sorting_key, primary_key, partition_key, comment, "
                "       total_rows, create_table_query "
                f"FROM system.tables WHERE database = '{dbname}' FORMAT JSONEachRow"
            ))
            wanted = {t.lower() for t in tables} if tables else None
            for r in trows:
                name = str(r["name"])
                if wanted is not None and name.lower() not in wanted:
                    continue
                engine = str(r.get("engine") or "")
                snap.tables[name] = TableSnap(
                    database=dbname, table=name, engine=engine,
                    comment=str(r.get("comment") or ""),
                    partition_key=(r.get("partition_key") or None),
                    est_rows=int(r["total_rows"]) if r.get("total_rows") is not None else None,
                    table_type=("VIEW" if engine in ("View", "MaterializedView") else "BASE TABLE"),
                    raw_ddl=(str(r.get("create_table_query")) if include_ddl else None),
                )
            if not snap.tables:
                snap.errors.append(f"库 {dbname} 下没有表")

            crows = await fetch_json(session, (
                "SELECT table, name, type, position, default_kind, default_expression, comment "
                f"FROM system.columns WHERE database = '{dbname}' ORDER BY table, position FORMAT JSONEachRow"
            ))
            for r in crows:
                t = snap.tables.get(str(r["table"]))
                if t is None:
                    continue
                raw_type = str(r.get("type") or "")
                kind = str(r.get("default_kind") or "")
                t.columns.append(ColumnSnap(
                    name=str(r["name"]),
                    position=int(r.get("position") or 0),
                    data_type=raw_type,
                    # CH 的可空性写在类型里：Nullable(String)
                    nullable=raw_type.startswith("Nullable("),
                    default=(str(r["default_expression"]) if r.get("default_expression") else None),
                    extra=kind,
                    comment=str(r.get("comment") or ""),
                    generated=(str(r["default_expression"]) if kind in ("MATERIALIZED", "ALIAS") else None),
                ))

            # CH 没有传统索引，只有跳数索引
            try:
                srows = await fetch_json(session, (
                    "SELECT table, name, type, expr, granularity "
                    f"FROM system.data_skipping_indices WHERE database = '{dbname}' FORMAT JSONEachRow"
                ))
            except Exception as e:  # noqa: BLE001
                snap.errors.append(f"跳数索引读取失败（{e}）")
                srows = []
            for r in srows:
                t = snap.tables.get(str(r["table"]))
                if t is None:
                    continue
                t.indexes.append(IndexSnap(
                    name=str(r["name"]),
                    unique=False,
                    columns=[IndexColumnSnap(name=str(r.get("expr") or ""), position=1,
                                             expression=str(r.get("expr") or ""))],
                    index_type=f"SKIP({r.get('type')})",
                    comment=f"granularity={r.get('granularity')}",
                ))

            # 排序键 / 主键当作「隐式索引」呈现，否则 CH 表在对比里永远没有索引差异
            trow_by_name = {str(r["name"]): r for r in trows}
            for t in snap.tables.values():
                r = trow_by_name.get(t.table)
                if r is None:
                    continue
                sk = str(r.get("sorting_key") or "")
                if sk and not any(i.name == "sorting_key" for i in t.indexes):
                    cols = [c.strip() for c in sk.split(",") if c.strip()]
                    t.indexes.append(IndexSnap(
                        name="sorting_key",
                        unique=False,
                        columns=[IndexColumnSnap(name=c, position=n + 1)
                                 for n, c in enumerate(cols)],
                        index_type="SORTING KEY",
                    ))
                pk = str(r.get("primary_key") or "")
                if pk and not any(i.name == "primary_key" for i in t.indexes):
                    cols = [c.strip() for c in pk.split(",") if c.strip()]
                    t.indexes.append(IndexSnap(
                        name="primary_key", unique=True,
                        columns=[IndexColumnSnap(name=c, position=n + 1)
                                 for n, c in enumerate(cols)],
                        index_type="PRIMARY KEY",
                    ))
    except CollectorUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        raise CollectorUnavailable(f"采集失败：{e}") from e
    return snap


# ============================================================================
# 对外入口
# ============================================================================

async def collect_snapshot(
    instance: Any,
    password: str,
    database: str,
    tables: Optional[Sequence[str]] = None,
    include_ddl: bool = False,
) -> SchemaSnap:
    """采集一个实例中某个库的结构快照。

    Args:
        instance: 实例 ORM 对象（只用 host/port/username/db_type/id/name/database）。
        password: 明文密码（上层已解密）。
        database: 目标库/schema 名。
        tables: 只采这些表；None 表示全库。
        include_ddl: 是否抓原始 DDL（逐表 SHOW CREATE，慢，数据字典不需要）。

    Returns:
        SchemaSnap。部分对象失败会写进 `errors`，不抛异常。

    Raises:
        CollectorUnavailable: 驱动缺失、连接失败，或采集过程中服务端报错
            （如 Doris 的 MEM_ALLOC_FAILED）。这类是「整个库都拿不到」，
            与「某张表取失败」不同，必须让调用方看到明确原因。
    """
    if not database:
        raise CollectorUnavailable("未指定数据库名")

    db_type = str(getattr(instance, "db_type", "") or "").lower()
    family = family_of(db_type)
    if family == "mysql":
        collector = _collect_mysql(instance, password, database, tables, include_ddl)
    elif family == "postgres":
        collector = _collect_postgres(instance, password, database, tables, include_ddl)
    elif family == "oracle":
        collector = asyncio.to_thread(
            _collect_oracle_sync, instance, password, database, tables, include_ddl
        )
    elif family == "clickhouse":
        collector = _collect_clickhouse(instance, password, database, tables, include_ddl)
    elif family in ("document", "kv"):
        snap = SchemaSnap(
            database=database, db_type=db_type,
            instance_id=int(getattr(instance, "id", 0) or 0),
            instance_name=str(getattr(instance, "name", "") or ""),
            supported=False,
        )
        snap.errors.append(
            f"{db_type} 是{'文档型' if family == 'document' else '键值型'}数据库，"
            "没有表/列/索引这类关系结构，不支持结构对比与数据字典"
        )
        return snap
    else:
        raise CollectorUnavailable(f"暂不支持 {db_type} 的结构快照（未登记的数据库类型）")

    try:
        return await collector
    except CollectorUnavailable:
        raise
    except asyncio.TimeoutError as e:
        raise CollectorUnavailable(
            f"采集超时（>{QUERY_TIMEOUT}s），库可能过大或实例负载过高"
        ) from e
    except Exception as e:  # noqa: BLE001
        # 查询阶段的异常原先会漏到 FastAPI 变成 500「Internal Server Error」。
        # Doris 内存不足时抛的 MEM_ALLOC_FAILED 带几 KB 的 C++ 堆栈，直接透出
        # 到界面会撑爆布局，这里截断到一段可读的长度。
        detail = " ".join(str(e).split())
        if len(detail) > 300:
            detail = detail[:300] + "…（已截断）"
        raise CollectorUnavailable(f"采集失败：{detail}") from e


async def list_databases(instance: Any, password: str) -> List[str]:
    """列出实例中的库/schema（供前端下拉框用）。"""
    db_type = str(getattr(instance, "db_type", "") or "").lower()
    family = family_of(db_type)
    if family == "mysql":
        import aiomysql
        conn = await aiomysql.connect(
            host=getattr(instance, "host", "127.0.0.1"),
            port=int(getattr(instance, "port", 3306) or 3306),
            user=getattr(instance, "username", None),
            password=password or "",
            connect_timeout=CONNECT_TIMEOUT,
            autocommit=True,
        )
        try:
            async with conn.cursor() as cur:
                await cur.execute("SHOW DATABASES")
                rows = await cur.fetchall()
            return sorted(r[0] for r in rows)
        finally:
            conn.close()
    if family == "postgres":
        import asyncpg
        conn = await asyncpg.connect(
            host=getattr(instance, "host", "127.0.0.1"),
            port=int(getattr(instance, "port", 5432) or 5432),
            user=getattr(instance, "username", None),
            password=password or "",
            database=str(getattr(instance, "database", "") or "postgres"),
            timeout=CONNECT_TIMEOUT,
        )
        try:
            rows = await conn.fetch(
                "SELECT datname FROM pg_database WHERE datistemplate = false ORDER BY datname")
            return [r["datname"] for r in rows]
        finally:
            await conn.close()
    if family == "oracle":
        def _sync() -> List[str]:
            db = db_type in ("dm8", "dameng")
            if db:
                import dmPython as driver
                conn = driver.connect(user=getattr(instance, "username", None),
                                      password=password or "",
                                      server=getattr(instance, "host", "127.0.0.1"),
                                      port=int(getattr(instance, "port", 5236) or 5236))
            else:
                import oracledb as driver
                # 这里的「库」列表其实是 schema/owner 列表，连接仍要 service name
                service = (str(getattr(instance, "database", "") or "").strip()
                           or str(getattr(instance, "username", "") or ""))
                host = getattr(instance, "host", "127.0.0.1")
                port = int(getattr(instance, "port", 1521) or 1521)
                dsn = f"{host}:{port}/{service}" if service else f"{host}:{port}"
                conn = driver.connect(
                    user=getattr(instance, "username", None),
                    password=password or "",
                    dsn=dsn,
                )
            try:
                cur = conn.cursor()
                cur.execute(
                    "SELECT username FROM all_users "
                    "WHERE username NOT IN ('SYS','SYSTEM','SYSAUX','OUTLN','DBSNMP','APPQOSSYS',"
                    "'ANONYMOUS','XDB','WMSYS','ORDSYS','ORDDATA','CTXSYS','MDSYS','LBACSYS',"
                    "'DVSYS','GSMADMIN_INTERNAL','AUDSYS','OJVMSYS') ORDER BY username")
                return [r[0] for r in cur.fetchall()]
            finally:
                conn.close()
        return await asyncio.to_thread(_sync)
    if family == "clickhouse":
        import aiohttp
        host = getattr(instance, "host", "127.0.0.1")
        port = int(getattr(instance, "port", 8123) or 8123)
        scheme = "http"
        if port == 9000:
            port = 8123
        elif port == 9440:
            port, scheme = 8443, "https"
        base = f"{scheme}://{host}:{port}"
        auth = aiohttp.BasicAuth(str(getattr(instance, "username", None) or "default"), password or "")
        async with aiohttp.ClientSession(auth=auth, timeout=aiohttp.ClientTimeout(total=QUERY_TIMEOUT)) as s:
            async with s.post(base + "/", data=b"SHOW DATABASES") as resp:
                text = await resp.text()
                if resp.status != 200:
                    raise CollectorUnavailable(f"HTTP {resp.status}: {text[:200]}")
        return sorted(line.strip() for line in text.splitlines() if line.strip())
    raise CollectorUnavailable(f"{db_type} 不支持列举数据库")
