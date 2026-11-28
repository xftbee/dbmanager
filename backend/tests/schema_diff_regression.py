"""
表结构对比 / 数据字典回归

覆盖：
    A 类型归一化：跨库同义类型等价、整数显示宽度忽略、tinyint(1)→bool、
      ClickHouse 驼峰（Int8 与 PG int8 语义相反）、多词类型、unsigned
    B 默认值归一：CURRENT_TIMESTAMP 各写法、PG 的 ::type 尾巴、MySQL 8 表达式括号、
      NULL 与空串不等价
    C 快照模型：to_dict 结构、索引列名、错误透传
    D 差异判定：列增删 / 类型放宽收窄 / 可空性方向 / 注释 / 字符集 / 索引唯一性 / 索引改名
    E 风险分级：删列删表必为 danger、加列必为 info、窄化必为 danger
    F DDL 生成：MySQL 同列多属性合并为一条 MODIFY、建表补索引、PG/Oracle 语法、
      ClickHouse 给 manual_reason 而不是给假 SQL
    G 跨家族：cross_family 标记、字符集不参与比较、必须给出语义警告
    H 数据字典：CSV 带 BOM、HTML 零外链、Markdown 结构、空库不崩
    I 采集降级：假 aiomysql 模拟 StarRocks 式缺列的 information_schema，
      断言 SQL 不含不存在的列、索引查询失败时表仍返回且带告警

不用任何真库；采集部分靠假驱动精确构造「列缺失 / 查询失败」这两种真机上很难复现的场景。

运行：
    cd backend && source venv/bin/activate && python tests/schema_diff_regression.py
"""
from __future__ import annotations

import asyncio
import io
import os
import sys

os.environ.setdefault("DEBUG", "false")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging  # noqa: E402

logging.disable(logging.INFO)

from services import schema_dictionary as dict_mod  # noqa: E402
from services.schema_diff import (  # noqa: E402
    _norm_default,
    compare_snapshots,
)
from services.schema_snapshot import (  # noqa: E402
    ColumnSnap,
    IndexColumnSnap,
    IndexSnap,
    SchemaSnap,
    TableSnap,
    _collect_mysql,
    _parse_pg_indexdef,
    _split_top_level,
    normalize_type,
    type_signature,
)

PASS, FAIL = [], []


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:60s} {str(detail)[:60]}")


def eq(name: str, got, expect) -> None:
    check(name, got == expect, f"got={got} expect={expect}")


# ============================================================================
# 构造工具
# ============================================================================

def col(name: str, pos: int, dtype: str, nullable: bool = True,
        default=None, comment: str = "", charset=None, collation=None,
        extra: str = "", generated=None) -> ColumnSnap:
    return ColumnSnap(
        name=name, position=pos, data_type=dtype, nullable=nullable,
        default=default, comment=comment, charset=charset, collation=collation,
        extra=extra, generated=generated,
        auto_increment="auto_increment" in extra.lower(),
    )


def table(name: str, columns, indexes=None, **kw) -> TableSnap:
    return TableSnap(database=kw.pop("database", "app"), table=name,
                     columns=columns, indexes=indexes or [], **kw)


def pk(name: str = "id") -> IndexSnap:
    return IndexSnap("PRIMARY", True, [IndexColumnSnap(name, 1)], primary=True)


def snap(db_type="mysql", instance_id=1, name="inst", database="app") -> SchemaSnap:
    return SchemaSnap(database=database, db_type=db_type,
                      instance_id=instance_id, instance_name=name, host="127.0.0.1:3306")


# ============================================================================
# A 类型归一化
# ============================================================================

def test_type_normalize() -> None:
    print("\n[A] 类型归一化")

    eq("A1 varchar(64) 自身", normalize_type("varchar(64)"), ("varchar", ("64",)))
    eq("A2 MySQL varchar = PG character varying",
       normalize_type("character varying(64)", "postgres"),
       normalize_type("varchar(64)", "mysql"))
    eq("A3 整数显示宽度被忽略", normalize_type("int(11)"), ("int", ()))
    eq("A4 bigint(20) = bigint", normalize_type("bigint(20)"), normalize_type("bigint"))
    eq("A5 tinyint(1) 归为 bool", normalize_type("tinyint(1)"), ("bool", ()))
    eq("A6 tinyint(4) 仍是 tinyint", normalize_type("tinyint(4)"), ("tinyint", ()))
    eq("A7 Oracle NUMBER(10,2) = decimal(10,2)",
       normalize_type("NUMBER(10,2)", "oracle"), ("decimal", ("10", "2")))
    eq("A8 VARCHAR2 归为 varchar",
       normalize_type("VARCHAR2(100)", "oracle"), ("varchar", ("100",)))

    # 关键分歧点：CH 的 Int8 是 8 位，PG 的 int8 是 64 位
    eq("A9 CH Int8 = tinyint", normalize_type("Int8", "clickhouse"), ("tinyint", ()))
    eq("A10 PG int8 = bigint", normalize_type("int8", "postgres"), ("bigint", ()))
    eq("A11 CH UInt64 = bigint unsigned",
       normalize_type("UInt64", "clickhouse"), ("bigint", ("unsigned",)))
    eq("A12 CH Nullable 包装被剥离",
       normalize_type("Nullable(String)", "clickhouse"), ("varchar", ()))
    eq("A13 CH LowCardinality 包装被剥离",
       normalize_type("LowCardinality(String)", "clickhouse"), ("varchar", ()))
    eq("A14 CH DateTime64(3)",
       normalize_type("DateTime64(3)", "clickhouse"), ("datetime", ("3",)))

    eq("A15 timestamp with time zone 与 without 不同",
       normalize_type("timestamp with time zone", "postgres")
       != normalize_type("timestamp without time zone", "postgres"), True)
    eq("A16 double precision = double",
       normalize_type("double precision", "postgres"), ("double", ()))
    eq("A17 enum 值原样保留（含逗号）",
       normalize_type("enum('a','b')")[1], ("'a','b'",))
    eq("A18 空类型不抛异常", normalize_type(None), ("", ()))
    eq("A19 无法识别时回落原串", normalize_type("myweirdtype")[0], "myweirdtype")

    eq("A20 signature 可读", type_signature("NUMBER(12,4)", "oracle"), "decimal(12,4)")
    eq("A21 大小写不敏感",
       normalize_type("VARCHAR(32)"), normalize_type("varchar(32)"))


# ============================================================================
# B 默认值归一
# ============================================================================

def test_default_normalize() -> None:
    print("\n[B] 默认值归一")

    eq("B1 CURRENT_TIMESTAMP 三种写法等价",
       (_norm_default("CURRENT_TIMESTAMP"), _norm_default("current_timestamp()"),
        _norm_default("now()")),
       ("current_timestamp", "current_timestamp", "current_timestamp"))
    eq("B2 NULL 与 'null' 都归为无默认值",
       (_norm_default(None), _norm_default("NULL"), _norm_default("(null)")),
       (None, None, None))
    eq("B3 PG 类型转换尾巴被剥掉（引号内容原样保留）",
       _norm_default("'abc'::character varying"), "'abc'")
    eq("B4 数值转换尾巴被剥掉", _norm_default("0::numeric"), "0")
    eq("B5 MySQL 8 表达式外括号被剥掉", _norm_default("(0)"), "0")
    # 0 与 '0' 类型不同，不能归一
    check("B6 数字 0 与字符串 '0' 不等价",
          _norm_default("0") != _norm_default("'0'"),
          f"{_norm_default('0')} vs {_norm_default(chr(39)+'0'+chr(39))}")
    eq("B7 字符串字面量大小写敏感，不做折叠", _norm_default("'ACTIVE'"), "'ACTIVE'")
    eq("B8 字符串 '0' 与数字 0 不等价",
       _norm_default("'0'") != _norm_default("0"), True)
    eq("B9 布尔默认值 true/false 归一",
       (_norm_default("true"), _norm_default("FALSE")), ("true", "false"))


# ============================================================================
# C 快照模型
# ============================================================================

def test_snapshot_model() -> None:
    print("\n[C] 快照模型")

    t = table("users", [col("id", 1, "bigint", False)], [pk()],
              engine="InnoDB", charset="utf8mb4", collation="utf8mb4_general_ci",
              comment="用户")
    s = snap()
    s.tables["users"] = t
    d = s.to_dict()
    eq("C1 库级字段完整",
       (d["database"], d["db_type"], d["table_count"], d["supported"]),
       ("app", "mysql", 1, True))
    eq("C2 表级计数派生正确",
       (d["tables"][0]["column_count"], d["tables"][0]["index_count"]), (1, 1))
    eq("C3 索引列名列表存在", d["tables"][0]["indexes"][0]["column_names"], ["id"])
    eq("C4 column_map 可用", list(t.column_map().keys()), ["id"])
    eq("C5 index_map 可用", list(t.index_map().keys()), ["PRIMARY"])

    s.errors.append("某表取 DDL 失败")
    eq("C6 错误透传到 dict", s.to_dict()["errors"], ["某表取 DDL 失败"])

    empty = SchemaSnap(database="kv", db_type="redis", supported=False)
    eq("C7 不支持类型标记", empty.to_dict()["supported"], False)


# ============================================================================
# D/E 差异判定与风险分级
# ============================================================================

def test_diff_detection() -> None:
    print("\n[D] 差异判定")

    src, tgt = snap(), snap(instance_id=2, name="tgt")
    src.tables["t"] = table("t", [
        col("id", 1, "bigint", False),
        col("name", 2, "varchar(128)", False, None, "名称"),
        col("created_at", 3, "datetime", False, "CURRENT_TIMESTAMP", "创建时间"),
    ], [pk(), IndexSnap("uk_name", True, [IndexColumnSnap("name", 1)])],
        engine="InnoDB", charset="utf8mb4", collation="utf8mb4_general_ci", comment="表A")
    tgt.tables["t"] = table("t", [
        col("id", 1, "bigint", False),
        col("name", 2, "varchar(64)", True, None, ""),
        col("legacy", 3, "int", True),
    ], [pk(), IndexSnap("uk_name", False, [IndexColumnSnap("name", 1)])],
        engine="MyISAM", charset="utf8mb4", collation="utf8mb4_unicode_ci", comment="")

    d = compare_snapshots(src, tgt, include_same=True)
    kinds = {it.kind for td in d.tables for it in td.items}
    for k in ("table_engine", "table_collation", "table_comment", "column_added",
              "column_removed", "column_type", "column_nullable", "column_comment",
              "index_changed"):
        check(f"D 检测到 {k}", k in kinds, sorted(kinds))

    # 列顺序：两侧顺序相同（id, name），不应报 column_order
    check("D 列顺序一致不报差异", "column_order" not in kinds, sorted(kinds))

    by_kind = {it.kind: it for td in d.tables for it in td.items}
    eq("D 类型差异方向：基准 128 / 目标 64",
       (by_kind["column_type"].left, by_kind["column_type"].right),
       ("varchar(128)", "varchar(64)"))

    # 顺序不同的一侧
    src2, tgt2 = snap(), snap(instance_id=2)
    src2.tables["t"] = table("t", [col("a", 1, "int"), col("b", 2, "int")])
    tgt2.tables["t"] = table("t", [col("b", 1, "int"), col("a", 2, "int")])
    d2 = compare_snapshots(src2, tgt2)
    check("D 列顺序不一致单独报一条",
          any(it.kind == "column_order" for td in d2.tables for it in td.items))

    print("\n[E] 风险分级")
    sev = {}
    for td in d.tables:
        for it in td.items:
            sev.setdefault(it.kind, it.severity)
    eq("E1 删列 = danger", sev.get("column_removed"), "danger")
    eq("E2 加列 = info", sev.get("column_added"), "info")
    eq("E3 唯一索引退化为普通索引 = danger", sev.get("index_changed"), "danger")
    eq("E4 表注释差异 = info", sev.get("table_comment"), "info")
    eq("E5 排序规则变更 = warning", sev.get("table_collation"), "warning")
    eq("E6 NULL→NOT NULL 且无默认值 = danger", sev.get("column_nullable"), "danger")

    # 收窄 vs 放宽
    a, b = snap(), snap(instance_id=2)
    a.tables["t"] = table("t", [col("c", 1, "varchar(200)")])
    b.tables["t"] = table("t", [col("c", 1, "varchar(50)")])
    item = compare_snapshots(a, b).tables[0].items[0]
    eq("E7 目标 50 → 基准 200 属放宽，判 info", item.severity, "info")

    a2, b2 = snap(), snap(instance_id=2)
    a2.tables["t"] = table("t", [col("c", 1, "varchar(50)")])
    b2.tables["t"] = table("t", [col("c", 1, "varchar(200)")])
    item2 = compare_snapshots(a2, b2).tables[0].items[0]
    eq("E8 目标 200 → 基准 50 属收窄，判 danger", item2.severity, "danger")

    # 主键缺失
    a3, b3 = snap(), snap(instance_id=2)
    a3.tables["t"] = table("t", [col("id", 1, "int")], [pk()])
    b3.tables["t"] = table("t", [col("id", 1, "int")], [])
    items3 = {it.kind: it for it in compare_snapshots(a3, b3).tables[0].items}
    check("E9 目标缺主键被识别", "index_added" in items3, list(items3))
    eq("E10 补主键 = warning", items3["index_added"].severity, "warning")

    # 索引改名（同名不存在但定义相同）
    a4, b4 = snap(), snap(instance_id=2)
    a4.tables["t"] = table("t", [col("id", 1, "int"), col("email", 2, "varchar(64)")],
                           [pk(), IndexSnap("uk_email", True, [IndexColumnSnap("email", 1)])])
    b4.tables["t"] = table("t", [col("id", 1, "int"), col("email", 2, "varchar(64)")],
                           [pk(), IndexSnap("uniq_email_addr", True,
                                            [IndexColumnSnap("email", 1)])])
    items4 = compare_snapshots(a4, b4).tables[0].items
    eq("E11 定义相同名字不同 → 判为改名",
       [it.kind for it in items4], ["index_renamed"])


# ============================================================================
# F DDL 生成
# ============================================================================

def test_ddl_generation() -> None:
    print("\n[F] DDL 生成")

    src, tgt = snap(), snap(instance_id=2)
    src.tables["t"] = table("t", [
        col("id", 1, "bigint", False, None, extra="auto_increment"),
        col("email", 2, "varchar(128)", False, None, "邮箱", "utf8mb4", "utf8mb4_general_ci"),
        col("created_at", 3, "datetime", False, "CURRENT_TIMESTAMP"),
    ], [pk(), IndexSnap("idx_email", False, [IndexColumnSnap("email", 1)])],
        engine="InnoDB", charset="utf8mb4", collation="utf8mb4_general_ci", comment="表T")
    tgt.tables["t"] = table("t", [
        col("id", 1, "bigint", False),
        col("email", 2, "varchar(64)", True, None, ""),
    ], [pk()])

    d = compare_snapshots(src, tgt)
    by_kind = {}
    for td in d.tables:
        for it in td.items:
            by_kind.setdefault(it.kind, []).append(it)

    mods = by_kind.get("column_type", []) + by_kind.get("column_nullable", []) + \
        by_kind.get("column_comment", [])
    check("F1 同列多属性都有 DDL", len(mods) >= 3, len(mods))
    uniq = {it.ddl for it in mods}
    eq("F2 但生成的 MODIFY 语句是同一句（可去重）", len(uniq), 1)
    mod_ddl = list(uniq)[0]
    check("F3 MODIFY 带完整列定义",
          "MODIFY COLUMN" in mod_ddl and "varchar(128)" in mod_ddl
          and "NOT NULL" in mod_ddl and "COMMENT '邮箱'" in mod_ddl, mod_ddl)

    # 汇总 DDL 里同一句只出现一次
    eq("F4 汇总 DDL 中重复语句已被合并",
       d.ddl.count("MODIFY COLUMN `email`"), 1)
    check("F5 合并处留有说明", "已合并" in d.ddl)

    add_col = by_kind.get("column_added", [])
    eq("F6 加列 DDL 数量", len(add_col), 1)
    check("F7 加列带 AFTER 定位",
          "AFTER `email`" in (add_col[0].ddl or ""), add_col[0].ddl)

    add_idx = by_kind.get("index_added", [])
    eq("F8 加索引 DDL 数量", len(add_idx), 1)
    check("F9 MySQL 加索引语法",
          "ADD INDEX `idx_email`" in (add_idx[0].ddl or ""), add_idx[0].ddl)

    # 建表：源有目标没有
    src2, tgt2 = snap(), snap(instance_id=2)
    src2.tables["orders"] = table("orders", [
        col("id", 1, "bigint", False),
        col("amount", 2, "decimal(12,2)", False, "0.00"),
    ], [pk(), IndexSnap("idx_amount", False, [IndexColumnSnap("amount", 1)])],
        engine="InnoDB", charset="utf8mb4", collation="utf8mb4_general_ci")
    d2 = compare_snapshots(src2, tgt2)
    item = d2.tables[0].items[0]
    eq("F10 缺表判定", item.kind, "table_added")
    check("F11 建表语句含主键", "PRIMARY KEY (`id`)" in item.ddl, "ok")
    check("F12 建表后补普通索引", "ADD INDEX `idx_amount`" in item.ddl,
          (item.ddl or "")[-80:])
    check("F13 建表带字符集", "DEFAULT CHARSET=utf8mb4" in item.ddl)

    # PG 语法
    sp, tp = snap("postgresql"), snap("postgresql", instance_id=2)
    sp.tables["t"] = table("t", [col("id", 1, "bigint", False),
                                 col("n", 2, "numeric(10,2)", False, "0")])
    tp.tables["t"] = table("t", [col("id", 1, "bigint", False),
                                 col("n", 2, "numeric(8,2)", True)])
    dp = compare_snapshots(sp, tp)
    dp_kinds = {it.kind: it for it in dp.tables[0].items}
    check("F14 PG 改类型用 ALTER COLUMN TYPE",
          "ALTER COLUMN \"n\" TYPE" in (dp_kinds["column_type"].ddl or ""),
          dp_kinds["column_type"].ddl)
    check("F15 PG 设 NOT NULL 用 SET NOT NULL",
          "SET NOT NULL" in (dp_kinds["column_nullable"].ddl or ""),
          dp_kinds["column_nullable"].ddl)
    check("F16 PG 标识符用双引号",
          "\"t\"" in (dp_kinds["column_type"].ddl or ""))

    # Oracle 语法
    so, to = snap("oracle"), snap("oracle", instance_id=2)
    so.tables["T1"] = table("T1", [col("C1", 1, "NUMBER(10,2)", False)])
    to.tables["T1"] = table("T1", [col("C1", 1, "NUMBER(8,2)", False)])
    do = compare_snapshots(so, to)
    check("F17 Oracle 用 MODIFY (...)",
          "MODIFY (" in (do.tables[0].items[0].ddl or ""), do.tables[0].items[0].ddl)

    # ClickHouse：不能自动生成索引 DDL，必须说明原因
    sc, tc = snap("clickhouse"), snap("clickhouse", instance_id=2)
    sc.tables["t"] = table("t", [col("a", 1, "String")],
                           [IndexSnap("sk", False, [IndexColumnSnap("a", 1)],
                                      index_type="SKIP(minmax)")])
    tc.tables["t"] = table("t", [col("a", 1, "String")], [])
    dc = compare_snapshots(sc, tc)
    item_c = dc.tables[0].items[0]
    check("F18 CH 索引差异不给假 DDL",
          item_c.ddl is None and item_c.manual_reason, item_c.manual_reason)


# ============================================================================
# G 跨家族
# ============================================================================

def test_cross_family() -> None:
    print("\n[G] 跨家族对比")

    sp, tm = snap("postgresql", name="pg"), snap("mysql", instance_id=2, name="my")
    sp.tables["t"] = table("t", [
        col("id", 1, "bigint", False),
        col("title", 2, "character varying(64)", False, None, "标题"),
    ], [pk()])
    tm.tables["t"] = table("t", [
        col("id", 1, "bigint", False),
        col("title", 2, "varchar(64)", False, None, "标题"),
    ], [pk()])

    d = compare_snapshots(sp, tm)
    eq("G1 跨家族被标记", d.cross_family, True)
    check("G2 必须给出语义警告",
          any("跨数据库家族" in w for w in d.warnings), d.warnings)
    eq("G3 等价类型在跨库时不报差异", d.summary["total_changes"], 0)

    # 真实差异仍能识别
    tm.tables["t"].columns[1].data_type = "varchar(32)"
    d2 = compare_snapshots(sp, tm)
    eq("G4 跨库仍能识别长度差异", d2.summary["total_changes"], 1)

    # 同家族时字符集参与比较，跨家族不参与
    sm, tm2 = snap("mysql"), snap("mysql", instance_id=2)
    sm.tables["t"] = table("t", [col("c", 1, "varchar(10)", True, None, "", "utf8mb4", "utf8mb4_bin")])
    tm2.tables["t"] = table("t", [col("c", 1, "varchar(10)", True, None, "", "utf8mb4", "utf8mb4_ci")])
    eq("G5 同家族比较字符集",
       compare_snapshots(sm, tm2).summary["total_changes"], 1)


# ============================================================================
# H 数据字典
# ============================================================================

def test_dictionary() -> None:
    print("\n[H] 数据字典导出")

    s = snap()
    s.tables["users"] = table("users", [
        col("id", 1, "bigint", False, extra="auto_increment", comment="主键"),
        col("email", 2, "varchar(128)", False, None, "邮箱"),
        col("memo", 3, "text", True),
    ], [pk(), IndexSnap("uk_email", True, [IndexColumnSnap("email", 1)], comment="唯一")],
        engine="InnoDB", charset="utf8mb4", collation="utf8mb4_general_ci",
        comment="用户表 <主>", est_rows=1200)

    csv_text = dict_mod.to_csv(s)
    check("H1 CSV 带 BOM（Excel 中文不乱码）", csv_text.startswith("\ufeff"))
    eq("H2 CSV 表头列数", len(csv_text.lstrip("\ufeff").splitlines()[0].split(",")), 16)
    check("H3 CSV 含所属索引列", "uk_email" in csv_text)
    check("H4 CSV 行数与字段数一致",
          len(csv_text.strip().splitlines()) == 1 + 3,
          len(csv_text.strip().splitlines()))

    html = dict_mod.to_html(s)
    check("H5 HTML 是完整文档",
          html.startswith("<!DOCTYPE html>") and html.rstrip().endswith("</html>"))
    check("H6 HTML 零外部请求", "http://" not in html and "https://" not in html)
    check("H7 HTML 转义了注释里的尖括号", "&lt;主&gt;" in html)
    check("H8 HTML 含搜索输入", 'id="q"' in html)
    check("H9 HTML 标注自增列", "AUTO" in html)

    md = dict_mod.to_markdown(s)
    check("H10 Markdown 有标题", md.startswith("# 数据字典：app"))
    check("H11 Markdown 有表清单", "## 表清单" in md)
    check("H12 Markdown 有字段表", "| # | 列名 | 类型 |" in md)
    check("H13 Markdown 有索引表", "| 索引 | 类型 | 唯一 | 列 |" in md)

    # 空库
    empty = snap()
    csv_empty = dict_mod.to_csv(empty)
    eq("H14 空库 CSV 只有表头", len(csv_empty.strip().splitlines()), 1)
    html_empty = dict_mod.to_html(empty)
    check("H15 空库 HTML 有提示", "没有采集到任何表" in html_empty)
    md_empty = dict_mod.to_markdown(empty)
    check("H16 空库 Markdown 有提示", "没有采集到任何表" in md_empty)

    # 导出封装
    payload = dict_mod.export(s, "csv")
    eq("H17 export 返回媒体类型", payload["media_type"].split(";")[0], "text/csv")
    check("H18 export 文件名带库名", payload["filename"].startswith("dict-app-"))
    try:
        dict_mod.export(s, "docx")
        check("H19 不支持的格式应报错", False, "没报错")
    except ValueError:
        check("H19 不支持的格式应报错", True)


# ============================================================================
# I 解析辅助
# ============================================================================

def test_parsers() -> None:
    print("\n[I] 解析辅助")

    eq("I1 顶层逗号切分不切括号内",
       _split_top_level("a, lower(b), c"), ["a", "lower(b)", "c"])
    cols, _ = _parse_pg_indexdef(
        "CREATE UNIQUE INDEX idx ON public.t USING btree (email, lower(name) DESC)")
    eq("I2 PG 索引列名解析", [c.name for c in cols], ["email", "lower(name)"])
    eq("I3 PG DESC 被识别", cols[1].descending, True)
    eq("I4 PG 表达式列被标记", cols[1].expression is not None, True)
    cols2, _ = _parse_pg_indexdef("CREATE INDEX i ON t USING btree (a)")
    eq("I5 简单列不误判为表达式", cols2[0].expression, None)


# ============================================================================
# J 采集降级（假 aiomysql）
# ============================================================================

class _FakeCursor:
    def __init__(self, handler):
        self._handler = handler
        self._rows = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, sql, args=None):
        self._rows = self._handler(sql, args)

    async def fetchall(self):
        return self._rows

    async def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeConn:
    def __init__(self, handler):
        self._handler = handler
        self.closed = False

    def cursor(self, *a, **kw):
        return _FakeCursor(self._handler)

    def close(self):
        self.closed = True


class _Inst:
    def __init__(self):
        self.id = 9
        self.name = "fake-doris"
        self.db_type = "doris"
        self.host = "127.0.0.1"
        self.port = 9030
        self.username = "root"
        self.database = "analytics"


async def test_mysql_collector_degrade() -> None:
    print("\n[J] 采集降级（StarRocks/Doris 式缺列）")

    import aiomysql

    executed = []

    def handler(sql, args=None):
        executed.append(sql)
        # 列探测：模拟 StarRocks / Doris 兼容层，四组列各有缺失
        if "TABLE_SCHEMA = 'information_schema'" in sql:
            known = {
                "TABLES": ["TABLE_NAME", "TABLE_TYPE", "ENGINE", "TABLE_ROWS"],
                "COLUMNS": ["TABLE_NAME", "COLUMN_NAME", "ORDINAL_POSITION",
                            "COLUMN_TYPE", "IS_NULLABLE", "COLUMN_DEFAULT", "EXTRA",
                            "COLUMN_COMMENT"],
                "STATISTICS": ["TABLE_NAME", "INDEX_NAME", "NON_UNIQUE",
                               "SEQ_IN_INDEX", "COLUMN_NAME"],
            }
            key = args[0] if args else ""
            return [{"COLUMN_NAME": c} for c in known.get(key, [])]
        if "information_schema.TABLES" in sql:
            return [{"tname": "orders", "ttype": "BASE TABLE", "engine": "Doris",
                     "trows": 100}]
        if "information_schema.COLUMNS" in sql:
            return [
                {"tname": "orders", "cname": "id", "pos": 1, "ctype": "bigint",
                 "nullable": "NO", "dflt": None, "extra": "",
                 "ccomment": "主键"},
                {"tname": "orders", "cname": "amount", "pos": 2, "ctype": "decimal(12,2)",
                 "nullable": "YES", "dflt": "0.00", "extra": "", "ccomment": "金额"},
            ]
        if "information_schema.STATISTICS" in sql:
            raise RuntimeError("Unknown column 'EXPRESSION' in information_schema.STATISTICS")
        return []

    orig_connect = aiomysql.connect
    last_conn = {}

    async def fake_connect(**kw):
        conn = _FakeConn(handler)
        last_conn["conn"] = conn
        return conn

    aiomysql.connect = fake_connect  # type: ignore[assignment]
    try:
        s = await _collect_mysql(_Inst(), "pwd", "analytics", None, False)
    finally:
        aiomysql.connect = orig_connect  # type: ignore[assignment]

    eq("J1 表被正确采集", list(s.tables.keys()), ["orders"])
    eq("J2 列数正确", len(s.tables["orders"].columns), 2)
    eq("J3 列类型保留原生写法", s.tables["orders"].columns[1].data_type, "decimal(12,2)")
    eq("J4 可空性正确", s.tables["orders"].columns[0].nullable, False)
    eq("J5 默认值正确", s.tables["orders"].columns[1].default, "0.00")
    eq("J6 列注释正确", s.tables["orders"].columns[0].comment, "主键")
    eq("J7 连接已关闭", last_conn["conn"].closed, True)

    # 索引查询失败不应让整个采集崩，且必须留告警
    check("J8 索引失败有告警", any("索引信息读取失败" in e for e in s.errors), s.errors)
    check("J9 表结构仍然返回（降级而非失败）", len(s.tables) == 1)

    # 探测到 COLUMNS 缺列后，SQL 里就不该出现该列
    col_sql = next((q for q in executed if "TABLE_SCHEMA = %s" in q
                    and "information_schema.COLUMNS" in q), "")
    check("J10 缺 GENERATION_EXPRESSION 的库不查该列",
          "GENERATION_EXPRESSION" not in col_sql, col_sql[:90])
    check("J11 缺 CHARACTER_SET_NAME 的库不查该列",
          "CHARACTER_SET_NAME" not in col_sql, col_sql[:90])
    table_sql = next((q for q in executed if "information_schema.TABLES" in q), "")
    check("J12 缺 TABLE_COMMENT 的库不查该列",
          "TABLE_COMMENT" not in table_sql, table_sql[:90])

    # 连接失败要抛 CollectorUnavailable，而不是返回空快照
    async def bad_connect(**kw):
        raise OSError("connection refused")

    aiomysql.connect = bad_connect  # type: ignore[assignment]
    try:
        from services.schema_snapshot import CollectorUnavailable
        raised = False
        try:
            await _collect_mysql(_Inst(), "pwd", "analytics", None, False)
        except CollectorUnavailable as e:
            raised = "connection refused" in str(e)
        check("J13 连不上必须抛 CollectorUnavailable（不能伪装成空库）", raised)
    finally:
        aiomysql.connect = orig_connect  # type: ignore[assignment]


# ============================================================================
# K 汇总 DDL 可执行性（语法层面）
# ============================================================================

def test_ddl_sanity() -> None:
    print("\n[K] 汇总 DDL 基本可执行性")

    src, tgt = snap(), snap(instance_id=2)
    src.tables["t"] = table("t", [col("id", 1, "bigint", False),
                                  col("v", 2, "varchar(64)", False, None, "值")], [pk()])
    tgt.tables["t"] = table("t", [col("id", 1, "bigint", False),
                                  col("v", 2, "varchar(32)", True)], [pk()])
    d = compare_snapshots(src, tgt)

    lines = [ln for ln in d.ddl.splitlines()
             if ln.strip() and not ln.strip().startswith("--")]
    check("K1 每条可执行语句都以分号结尾",
          all(ln.rstrip().endswith(";") for ln in lines), lines)
    check("K2 高风险项在 DDL 里被注释标出", "[高风险]" in d.ddl, "")
    check("K3 头部说明包含两侧库名",
          "基准" in d.ddl and "目标" in d.ddl, d.ddl.splitlines()[0])
    eq("K4 汇总统计与明细一致",
       d.summary["total_changes"],
       sum(len(td.items) for td in d.tables))
    eq("K5 三个严重度之和等于总数",
       d.summary["danger"] + d.summary["warning"] + d.summary["info"],
       d.summary["total_changes"])


# ============================================================================
# main
# ============================================================================

async def main_test() -> int:
    print("=" * 70)
    print("表结构对比 / 数据字典 回归")
    print("=" * 70)

    test_type_normalize()
    test_default_normalize()
    test_snapshot_model()
    test_diff_detection()
    test_ddl_generation()
    test_cross_family()
    test_dictionary()
    test_parsers()
    await test_mysql_collector_degrade()
    test_ddl_sanity()

    print("\n" + "=" * 70)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：")
        for n in FAIL:
            print("  -", n)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main_test()))
