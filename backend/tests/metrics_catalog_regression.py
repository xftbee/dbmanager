"""
指标目录与采集框架回归（M0 + M1）

覆盖：
    A 注册表自检：命名/分类/层级/kind 校验真的生效；adapter EMITS 与注册表双向一致
    B 目录：分组有序、库类型过滤、类别/层级/原生层过滤、未实现库显示「待接入」
    C 覆盖度：指标覆盖率与云厂商对齐率两个口径，按监控项去重
    D 渲染：HELP/TYPE 成对、无未声明指标、标签转义、未接库类型不报错、采集失败仍合法
    E 契约：真实实例上 adapter 输出的指标集合 == EMITS（连不上则显式 SKIP）
    F HTTP：catalog / coverage / categories / unsupported + 未认证 401

为什么单独一个套件
------------------
这一层的错误都是**静默的**：少一张图、单位错、counter 声明成 gauge、adapter 输出了
没声明的指标（HELP 变成指标名本身）。没有一个测试会因此变红，直到有人看图表
才发现「这条线一直是平的」。所以把「声明与实现一致」做成断言。

运行：
    cd backend && source venv/bin/activate && python tests/metrics_catalog_regression.py
"""
import asyncio
import os
import sys
from types import SimpleNamespace

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.disable(logging.INFO)
# 「采集失败」用例是**预期**行为，exporter 会打 warning。若不管它，run_all 的
# 结果摘要会抓到这行字，把 PASS 的套件显示成「实例 999999 采集失败」，极其误导。
logging.getLogger("services.metrics_exporter").setLevel(logging.CRITICAL)

import httpx
from httpx import ASGITransport

import main  # noqa: E402
from services.metrics_exporter import MetricsExporter  # noqa: E402
from services.metrics import (  # noqa: E402
    REGISTRY,
    adapter_for,
    all_specs,
    catalog,
    coverage,
    get,
)
from services.metrics.spec import CATEGORIES, LAYERS, MetricSpec  # noqa: E402
from services.metrics.adapters import mysql as mysql_adapter  # noqa: E402
from services.metrics.adapters.base import labeled  # noqa: E402
from services.metrics.specs import ALL_SPECS, MYSQL_METRICS  # noqa: E402

PASS, FAIL, SKIP = [], [], []


def check(name: str, cond, detail: str = "") -> None:
    if cond:
        PASS.append(name)
        print(f"  ✓ {name}")
    else:
        FAIL.append(f"{name} — {detail}")
        print(f"  ✗ {name}  {detail}")


def eq(name: str, got, want) -> None:
    check(name, got == want, f"got={got!r} want={want!r}")


def skip(name: str, why: str) -> None:
    SKIP.append(f"{name} — {why}")
    print(f"  ⊘ {name}  ({why})")


def section(title: str) -> None:
    print(f"\n[{title}]")


# ─────────────────────────────────────────────────────────────
# A 注册表自检
# ─────────────────────────────────────────────────────────────


def test_registry() -> None:
    section("A 注册表自检")

    check("注册表非空", len(REGISTRY) >= 20, f"{len(REGISTRY)} 项")
    eq("注册表条目数与声明一致", len(REGISTRY), len(ALL_SPECS))

    # 重复注册会在 import 时抛错，这里再确认一次「谁生效」不是 import 顺序决定的
    names = [s.name for s in ALL_SPECS]
    eq("无重复指标名", len(names), len(set(names)))

    bad_prefix = [s.name for s in REGISTRY.values() if not s.name.startswith("dbm_")]
    eq("全部以 dbm_ 开头", bad_prefix, [])

    bad_cat = [s.name for s in REGISTRY.values() if s.category not in CATEGORIES]
    eq("类别全部合法", bad_cat, [])

    bad_layer = [s.name for s in REGISTRY.values() if s.layer not in LAYERS]
    eq("层级全部合法", bad_layer, [])

    # counter 命名规则：反例必须被拒绝，否则这条规则等于没写
    try:
        MetricSpec(name="dbm_bad_counter", category="throughput", layer="L2",
                   unit="count", kind="counter", help="x")
        counter_rejected = False
    except ValueError:
        counter_rejected = True
    check("counter 不带 _total 会被拒绝", counter_rejected)

    try:
        MetricSpec(name="dbm_bad_gauge_total", category="throughput", layer="L2",
                   unit="count", kind="gauge", help="x")
        gauge_rejected = False
    except ValueError:
        gauge_rejected = True
    check("gauge 带 _total 会被拒绝", gauge_rejected)

    try:
        MetricSpec(name="dbm_bad_cat", category="不存在的类别", layer="L2",
                   unit="count", kind="gauge", help="x")
        cat_rejected = False
    except ValueError:
        cat_rejected = True
    check("未知类别会被拒绝", cat_rejected)

    # adapter EMITS 与注册表双向一致
    for db_type in ("mysql", "oceanbase", "tidb", "starrocks", "doris", "postgresql"):
        adapter = adapter_for(db_type)
        if adapter is None:
            check(f"{db_type} 有 adapter", False)
            continue
        missing = [n for n in adapter.EMITS if n not in REGISTRY]
        eq(f"{db_type}: EMITS 全部在注册表", missing, [])
        unsupported = [n for n in adapter.EMITS if not get(n).supports(adapter.db_type)]
        eq(f"{db_type}: EMITS 均声明支持该库类型", unsupported, [])

    # M3 PG / M4 OB / M5 Oracle / M6 MongoDB·Redis·ClickHouse 均已接入。
    # 「未知库类型返回 None」这条仍要保：实例表里可能留着历史库类型，
    # 目录页与 /metrics 不能因此整批 500。用平台不提供的类型名验证。
    check("postgresql adapter 已实现（M3）", adapter_for("postgresql") is not None)
    check("oceanbase adapter 已实现（M4）", adapter_for("oceanbase") is not None)
    check("oracle adapter 已实现（M5）", adapter_for("oracle") is not None)
    check("mongodb adapter 已实现（M6）", adapter_for("mongodb") is not None)
    check("redis adapter 已实现（M6）", adapter_for("redis") is not None)
    check("clickhouse adapter 已实现（M6）", adapter_for("clickhouse") is not None)
    check("未知库类型返回 None 而非抛错", adapter_for("cassandra") is None)


# ─────────────────────────────────────────────────────────────
# B 目录
# ─────────────────────────────────────────────────────────────


def test_catalog() -> None:
    section("B 目录")

    data = catalog(db_type="mysql")
    eq("db_type 回显", data["db_type"], "mysql")
    check("有分组", len(data["groups"]) >= 5, f"{len(data['groups'])} 组")
    order = [g["category"] for g in data["groups"]]
    eq("分组按 CATEGORIES 顺序", order, [c for c in CATEGORIES if c in order])
    check("每组有中文名", all(g["label"] for g in data["groups"]))

    flat = [m for g in data["groups"] for m in g["metrics"]]
    eq("mysql 指标全部已采集", [m["name"] for m in flat if not m["collected"]], [])

    # PG 尚未实现：语义适用的指标应该出现，但 collected=False
    pg = catalog(db_type="postgresql")
    pg_flat = [m for g in pg["groups"] for m in g["metrics"]]
    check("PG 目录列出语义适用指标", len(pg_flat) > 0, f"{len(pg_flat)} 项")
    # 平台指标（up / host / scrape）对任何库都存在且恒为已采集，不算 PG 的实现进度
    pg_business = [m for m in pg_flat if not m["name"].startswith("dbm_host_")
                   and m["name"] not in ("dbm_up", "dbm_scrape_duration_seconds",
                                         "dbm_exporter_errors_total")]
    # M3 起 PG 已接入：语义适用且 adapter 声明会输出的，必须都标成已采集；
    # 不在这份 EMITS 里的（如 MySQL 专属的 tmp_disk_pct 之类）不该出现在 PG 目录。
    pg_emits = set(adapter_for("postgresql").EMITS)
    check("PG 业务指标全部标记为已采集",
          all(m["collected"] for m in pg_business if m["name"] in pg_emits),
          [m["name"] for m in pg_business if m["name"] in pg_emits and not m["collected"]][:5])
    check("PG 平台指标标记为已采集",
          all(m["collected"] for m in pg_flat if m not in pg_business))
    check("PG 目录含连接指标", any(m["name"] == "dbm_connections_current" for m in pg_flat))

    # MySQL 专属指标不应出现在 PG 目录
    check("PG 目录不含 InnoDB 指标",
          not any("innodb" in m["name"] for m in pg_flat),
          [m["name"] for m in pg_flat if "innodb" in m["name"]])

    # 类别过滤
    conn_only = catalog(db_type="mysql", category="connection")
    eq("类别过滤只剩一组", [g["category"] for g in conn_only["groups"]], ["connection"])

    # native 过滤：M1 起 MySQL 有 12 个原生层指标
    native_only = catalog(db_type="mysql", native=True)
    native_count = sum(len(g["metrics"]) for g in native_only["groups"])
    eq("原生层过滤（M1 为 12）", native_count, len(MYSQL_METRICS))
    check("原生层指标都带 dbm_mysql_ 前缀",
          all(m["name"].startswith("dbm_mysql_") for g in native_only["groups"]
              for m in g["metrics"]),
          [m["name"] for g in native_only["groups"] for m in g["metrics"]
           if not m["name"].startswith("dbm_mysql_")])

    std = catalog(db_type="mysql", native=False)
    check("标准层过滤有内容", sum(len(g["metrics"]) for g in std["groups"]) > 0)

    # 未实现库类型不能 500
    oracle = catalog(db_type="oracle")
    check("oracle 目录可返回", isinstance(oracle["groups"], list))

    # 每条指标都要有必填元信息
    missing_meta = [
        m["name"] for g in data["groups"] for m in g["metrics"]
        if not m["unit"] or not m["help"] or not m["category_label"] or not m["layer_label"]
    ]
    eq("指标元信息完整", missing_meta, [])


# ─────────────────────────────────────────────────────────────
# C 覆盖度
# ─────────────────────────────────────────────────────────────


def test_coverage() -> None:
    section("C 覆盖度")

    cov = coverage("mysql")
    eq("mysql 指标覆盖率 100%（M0 已实现全部声明项）", cov["pct"], 100.0)
    check("云厂商对齐项已统计", cov["cloud_total"] > 0, f"{cov['cloud_total']} 项")
    check("对齐率在 0-100 之间",
          cov["cloud_pct"] is not None and 0 <= cov["cloud_pct"] <= 100,
          f"{cov['cloud_pct']}")

    # by_category 的分母必须等于 applicable 总和，否则说明统计漏了类别
    cat_sum = sum(v["applicable"] for v in cov["by_category"].values())
    eq("by_category 分母合计 == applicable", cat_sum, cov["applicable"])
    layer_sum = sum(v["applicable"] for v in cov["by_layer"].values())
    eq("by_layer 分母合计 == applicable", layer_sum, cov["applicable"])

    pg = coverage("postgresql")
    # M3：PG adapter 的 EMITS 数量即「已采集」，不再恒为 0
    eq("PG 已采集数 == adapter EMITS 数", pg["collected"],
       len(adapter_for("postgresql").EMITS))
    check("PG 覆盖率 = 已采集 / 语义适用（不再是 0）", pg["pct"] > 0, f"{pg['pct']}")
    # M1 起对齐率的分母是**外部基准清单**（阿里云 RDS），PG 还没建基准。
    # 没建基准不等于「全部对齐」，所以必须是 None 而不是 100%/0%：
    # 把「没测」显示成一个数字，是这个项目一开始就在修的那类错。
    check("PG 未建基准时对齐率为 None（不是 0 也不是 100）",
          pg["cloud_pct"] is None, f"{pg['cloud_pct']}")

    # 全局口径：不对齐实现，只描述注册表本身
    glob = coverage(None)
    eq("全局 applicable == 注册表大小", glob["applicable"], len(REGISTRY))
    check("全局不对齐实现（cloud_pct 为 None）", glob["cloud_pct"] is None)

    # 同一云厂商监控项被多个指标覆盖时只算一次（磁盘吞吐量 = 读 + 写两项）
    mysql_specs = [s for s in all_specs() if s.supports("mysql") and s.cloud_name]
    names = {s.cloud_name for s in mysql_specs}
    check("云厂商项按名称去重", cov["cloud_total"] <= len(mysql_specs),
          f"{cov['cloud_total']} vs {len(mysql_specs)} 个指标")


# ─────────────────────────────────────────────────────────────
# D 渲染
# ─────────────────────────────────────────────────────────────


def _fake(name="localmysql", db_type="mysql", host="127.0.0.1", port=3306):
    return SimpleNamespace(name=name, db_type=db_type, host=host, port=port,
                           username="root")


async def _render(fake, password="", iid=1) -> str:
    return await MetricsExporter.render(fake, password, iid, scrape_timeout=5, disk_ttl=300)


def _parse(text: str):
    """极简解析：返回 [(name, help, type, value_line)]，并检查 HELP/TYPE 成对"""
    helps, types, series, problems = {}, {}, [], []
    for line in text.splitlines():
        if line.startswith("# HELP "):
            rest = line[len("# HELP "):]
            name, _, h = rest.partition(" ")
            if name in helps:
                problems.append(f"{name} HELP 重复")
            helps[name] = h
        elif line.startswith("# TYPE "):
            rest = line[len("# TYPE "):]
            name, _, t = rest.partition(" ")
            types[name] = t
        elif line and not line.startswith("#"):
            series.append(line)
    for line in series:
        name = line.split("{")[0]
        if name not in helps:
            problems.append(f"{name} 缺 HELP")
        if name not in types:
            problems.append(f"{name} 缺 TYPE")
    for name in helps:
        if name not in types:
            problems.append(f"{name} 有 HELP 无 TYPE")
    return helps, types, series, problems


async def test_render() -> None:
    section("D 渲染")

    # 1) 未接入的库类型：不连库、不报错、up 仍为 1
    out = await _render(_fake(db_type="cassandra"))
    helps, types, series, problems = _parse(out)
    eq("未接库类型无格式问题", problems, [])
    emitted = {x.split("{")[0] for x in series}
    platform = {"dbm_up", "dbm_scrape_duration_seconds", "dbm_exporter_errors_total"}
    check("未接库类型必出 3 个平台指标", platform <= emitted, sorted(emitted))
    check("未接库类型不输出业务指标",
          not (emitted - platform - {n for n in emitted if n.startswith("dbm_host_")}),
          sorted(emitted))
    check("未接库类型 up=1", any("dbm_up{" in s and s.endswith(" 1") for s in series), series)
    check("未接库类型不输出业务指标",
          not any(s.startswith("dbm_connections") for s in series))

    # 2) 标签转义：名字里带引号/反斜杠/换行不能破坏文本格式
    tricky = 'a"b\\c\nd'
    out = await _render(_fake(name=tricky, db_type="redis"))
    _, _, series, problems = _parse(out)
    eq("畸形标签值不产生格式问题", problems, [])
    check("引号被转义", '\\"' in out, [s for s in series if s.startswith("dbm_up")])
    check("反斜杠被转义", "\\\\" in out)

    # 3) 采集失败：adapter 抛异常 → up=0 + 错误计数递增，但仍返回合法文本
    #
    # 用假 adapter 而不是连一个不可达端口：aiomysql 连接失败时内部已分配 transport，
    # 那个半成品对象没人持有，会在 loop 关闭后被 GC 触发 __del__ → close() → 报
    # "Event loop is closed"。测的是 render 的兜底逻辑，不该顺带测网络超时。
    import services.metrics_exporter as me

    class _Boom:
        EMITS: tuple = ()

        @staticmethod
        async def collect(*_a, **_k):
            raise RuntimeError("模拟采集失败")

    _orig = me.adapter_for
    me.adapter_for = lambda _db_type: _Boom
    try:
        out = await _render(_fake(db_type="mysql"), iid=999999)
    finally:
        me.adapter_for = _orig
    helps, types, series, problems = _parse(out)
    eq("采集失败仍有格式问题为零", problems, [])
    check("采集失败 up=0", any(s.startswith("dbm_up{") and s.endswith(" 0") for s in series),
          [s for s in series if s.startswith("dbm_up")])
    check("采集失败错误计数 >=1",
          any(s.startswith("dbm_exporter_errors_total{") and not s.endswith(" 0")
              for s in series),
          [s for s in series if s.startswith("dbm_exporter_errors_total")])

    # 4) TYPE 必须与注册表声明一致（counter 被写成 gauge 会让 rate() 静默失真）
    out = await _render(_fake(db_type="redis"))
    _, types, _, _ = _parse(out)
    for name, t in types.items():
        spec = get(name)
        if spec is None:
            continue
        if t != spec.kind:
            check(f"{name} TYPE 与声明一致", False, f"输出 {t} 声明 {spec.kind}")
            break
    else:
        check("所有指标 TYPE 与声明一致", True)

    # 5) HELP 不能等于指标名（那是「未声明指标」的默认兜底，说明注册表缺条目）
    out = await _render(_fake(db_type="redis"))
    helps, _, _, _ = _parse(out)
    eq("无「HELP 退化成指标名」的指标",
       [n for n, h in helps.items() if h == n], [])


# ─────────────────────────────────────────────────────────────
# E 契约：真实实例上 EMITS == 实际输出
# ─────────────────────────────────────────────────────────────


async def test_contract_live() -> None:
    section("E 契约（真实实例）")

    # 不单独建连接探活：多一个 aiomysql Connection 会在 loop 关闭时被 GC，
    # 打印 "Event loop is closed" 噪音并污染 run_all 的结果摘要。
    # 直接用 render 的 up 值判断可达性，连不上就 skip。
    out = await _render(_fake(db_type="mysql"), iid=1)
    _, _, series, problems = _parse(out)
    if not any(x.startswith("dbm_up{") and x.endswith(" 1") for x in series):
        skip("MySQL 实采契约", "本地 MySQL 不可用（dbm_up=0）")
        return
    eq("实采无格式问题", problems, [])

    emitted = {s.split("{")[0] for s in series}
    platform = {"dbm_up", "dbm_scrape_duration_seconds", "dbm_exporter_errors_total"}
    host = {n for n in emitted if n.startswith("dbm_host_")}
    db_metrics = emitted - platform - host

    adapter = adapter_for("mysql")
    # 非从库不输出 replication_delay（这是设计而非缺失），所以允许 EMITS 有而输出无
    unexpected = db_metrics - set(adapter.EMITS)
    eq("实采未出现未声明指标", sorted(unexpected), [])
    # 设计上「条件性不输出」的指标：本地实例不是从库、也不是 MGR 成员，
    # 这些系列本来就不该出现。断言要按「应该输出的集合」算，
    # 而不是拿 EMITS 全集去比 —— 否则每加一组条件性指标就得改一次阈值，
    # 久而久之会把阈值改到失去意义。
    conditional = {
        "dbm_replication_delay_seconds",
        "dbm_repl_thread_up",
        "dbm_mysql_mgr_is_member",
        "dbm_mysql_mgr_members_online",
        "dbm_mysql_mgr_view_size",
        "dbm_mysql_mgr_majority_ok",
        "dbm_mysql_mgr_member_up",
        "dbm_mysql_mgr_queue_transactions",
        "dbm_mysql_mgr_applier_queue",
        "dbm_mysql_mgr_conflicts_total",
        "dbm_mysql_mgr_local_rollback_total",
        "dbm_mysql_mgr_view_id",
    }
    expected = set(adapter.EMITS) - conditional
    check("实采覆盖大多数声明指标",
          len(db_metrics & expected) >= len(expected) - 2,
          f"{len(db_metrics & expected)}/{len(expected)}")
    check("每条实采指标都在注册表", all(n in REGISTRY for n in db_metrics))
    if "dbm_replication_delay_seconds" not in db_metrics:
        print("  ⊘ 非从库，未输出 dbm_replication_delay_seconds（符合设计）")
    if not any(n.startswith("dbm_mysql_mgr_") for n in db_metrics):
        print("  ⊘ 非 MGR 成员，未输出 dbm_mysql_mgr_*（符合设计）")



# ─────────────────────────────────────────────────────────────
# G M1：MySQL 对齐阿里云（声明 / 折算口径 / 标签 / 对齐率）
# ─────────────────────────────────────────────────────────────

#: M1 新增的标准层指标。写死在测试里而不是从注册表 diff 出来：
#: 如果哪天有人删掉一条，从注册表 diff 出来的清单会跟着变，测试就永远不会失败。
M1_STANDARD = (
    "dbm_conn_errors_total", "dbm_threads_cached", "dbm_threads_created_total",
    "dbm_commit_total", "dbm_rollback_total", "dbm_queries_read_total",
    "dbm_queries_write_total", "dbm_full_scan_total", "dbm_query_latency_avg_seconds",
    "dbm_slow_query_ratio", "dbm_cache_hit_ratio", "dbm_cache_dirty_pct",
    "dbm_cache_used_bytes", "dbm_tmp_disk_pct", "dbm_sort_disk_pct",
    "dbm_table_cache_hit_ratio", "dbm_lock_wait_seconds_total",
    "dbm_lock_wait_avg_seconds", "dbm_deadlocks_total", "dbm_log_waits_total",
    "dbm_rollback_ratio", "dbm_repl_thread_up", "dbm_binlog_bytes", "dbm_disk_used_pct",
)


def test_m1_specs() -> None:
    section("G M1 声明")

    missing = [n for n in M1_STANDARD if n not in REGISTRY]
    eq("M1 标准指标全部已注册", missing, [])

    # 每条指标都要有 note。note 不是装饰：口径（分母、单位、何时不输出）只能写在这里，
    # 没有 note 的指标，下一个人接手时一定会算错。
    no_note = [n for n in M1_STANDARD if REGISTRY[n].note.strip() == ""]
    eq("M1 标准指标都写了口径说明", no_note, [])

    # 原生层必须 native=True 且只对 mysql 生效：它带引擎特征，别的库没有对应物
    bad_native = [n for n in MYSQL_METRICS if not n.native]
    eq("原生层全部标记 native", bad_native, [])
    bad_scope = [n.name for n in MYSQL_METRICS if n.db_types != ("mysql",)]
    eq("原生层只声明 mysql", bad_scope, [])

    # 标签类指标：声明了 labels 就必须真的用上（渲染测试覆盖），且不能漏声明
    conn_err = get("dbm_conn_errors_total")
    eq("conn_errors_total 声明 type 标签", list(conn_err.labels), ["type"])
    repl = get("dbm_repl_thread_up")
    eq("repl_thread_up 声明 thread 标签", list(repl.labels), ["thread"])

    # 磁盘两个口径不能混：一个是数据量绝对值（L2），一个是使用率（L1 主机资源）
    eq("disk_used_bytes 属于数据库容量", get("dbm_disk_used_bytes").layer, "L2")
    eq("disk_used_pct 属于主机资源", get("dbm_disk_used_pct").layer, "L1")

    # counter 必须能 rate()，gauge 必须不能 —— 声明层已校验，这里确认没有漏网的
    bad = [s.name for s in REGISTRY.values()
           if s.kind == "counter" and not s.name.endswith("_total")]
    eq("所有 counter 以 _total 结尾", bad, [])


def test_m1_derivation() -> None:
    section("H M1 折算口径")

    # 1) 「取不到」必须返回 None 而不是 0 —— M1 最重要的一条
    eq("缺失状态变量返回 None", mysql_adapter._s({}, "Innodb_buffer_pool_reads"), None)
    eq("空值返回 None", mysql_adapter._s({"X": ""}, "X"), None)
    eq("非法值返回 None", mysql_adapter._s({"X": "abc"}, "X"), None)
    eq("正常值转 float", mysql_adapter._s({"X": "42"}, "X"), 42.0)

    eq("分母为 0 返回 None", mysql_adapter._ratio(5, 0), None)
    eq("分子缺失返回 None", mysql_adapter._ratio(None, 10), None)
    eq("比值正常计算", mysql_adapter._ratio(1, 4), 0.25)
    eq("百分比上限 100", mysql_adapter._pct(30, 10), 100.0)

    # 2) 非 InnoDB 库（StarRocks/Doris）只有 Com_* 时，不能产出任何 cache_* 指标。
    #    旧写法补 0 会得到「缓冲池命中率 100%」「脏页 0%」，比不显示更糟。
    values: dict = {}
    mysql_adapter._collect_derived(values, {"Com_select": "10"}, {})
    eq("无 InnoDB 变量时不输出命中率", [k for k in values if "cache" in str(k)], [])
    eq("无 InnoDB 变量时不输出脏页比", [k for k in values if "dirty" in str(k)], [])

    # 3) 正常输入下的折算
    status = {
        "Innodb_buffer_pool_reads": "100",
        "Innodb_buffer_pool_read_requests": "10000",
        "Innodb_buffer_pool_pages_total": "1000",
        "Innodb_buffer_pool_pages_dirty": "50",
        "Innodb_buffer_pool_pages_data": "800",
        "Created_tmp_disk_tables": "2",
        "Created_tmp_tables": "8",
        "Sort_merge_passes": "10",
        "Sort_scan": "1",
        "Sort_range": "0",
        "Table_open_cache_hits": "900",
        "Table_open_cache_misses": "100",
        "Slow_queries": "5",
        "Questions": "1000",
        "Com_commit": "30",
        "Com_rollback": "10",
        "Innodb_row_lock_waits": "4",
        "Innodb_row_lock_time": "2000",
        "Innodb_row_lock_time_avg": "250",
    }
    values = {}
    mysql_adapter._collect_derived(values, status, {})
    eq("命中率 = 1 - 物理读/逻辑读", values["dbm_cache_hit_ratio"], 0.99)
    eq("历史名与标准名同值", values["dbm_innodb_buffer_pool_hit_ratio"], 0.99)
    eq("脏页占比", values["dbm_cache_dirty_pct"], 5.0)
    eq("缓冲池已用字节 = 页数 × 16K", values["dbm_cache_used_bytes"], 800 * 16384.0)
    eq("磁盘临时表占比", values["dbm_tmp_disk_pct"], 25.0)
    # 10 轮归并 / 1 次排序 = 1000%，必须被截到 100：这个比值不是百分比分子，
    # 只借它表达「排序在落盘」的强弱，超过 100% 会让看板刻度彻底失真
    eq("磁盘排序占比封顶 100", values["dbm_sort_disk_pct"], 100.0)
    eq("表缓存命中率", values["dbm_table_cache_hit_ratio"], 0.9)
    eq("慢查询占比", values["dbm_slow_query_ratio"], 0.005)
    eq("回滚率 = rollback/(commit+rollback)", values["dbm_rollback_ratio"], 0.25)
    # 引擎已经给了均值（毫秒）就直接用，不再自己算一遍
    eq("行锁平均等待优先用引擎值", values["dbm_lock_wait_avg_seconds"], 0.25)

    # 4) 写 QPS 四项相加，缺项不补 0 也不报错
    values = {}
    mysql_adapter._collect_basic(values, {"Com_insert": "1", "Com_update": "2",
                                          "Com_delete": "3", "Com_replace": "4"}, {})
    eq("写 QPS = 四类之和", values["dbm_queries_write_total"], 10.0)
    values = {}
    mysql_adapter._collect_basic(values, {"Com_insert": "1", "Com_delete": "3"}, {})
    eq("缺项时按已有项求和", values["dbm_queries_write_total"], 4.0)

    # 5) 连接失败必须拆两类，混成一个数就区分不了「客户端风暴」与「服务端拒绝」
    values = {}
    mysql_adapter._collect_basic(values, {"Connection_errors_max_connections": "5",
                                          "Aborted_connects": "7"}, {})
    labeled_keys = {k for k in values if not isinstance(k, str)}
    eq("连接失败拆成两个 type", len(labeled_keys), 2)
    eq("type=max_connect 取拒绝次数",
       values[labeled("dbm_conn_errors_total", type="max_connect")], 5.0)
    eq("type=aborted 取握手断开次数",
       values[labeled("dbm_conn_errors_total", type="aborted")], 7.0)

    # 6) 行锁累计时长毫秒 → 秒
    values = {}
    mysql_adapter._collect_basic(values, {"Innodb_row_lock_time": "1500"}, {})
    eq("行锁等待时长折算成秒", values["dbm_lock_wait_seconds_total"], 1.5)

    # 7) 原生层 gate：非 mysql 不输出原生指标，哪怕状态变量取得到
    values = {}
    mysql_adapter._collect_native(values, {"Com_select": "10"}, "starrocks")
    eq("StarRocks 不输出 dbm_mysql_*", values, {})
    values = {}
    mysql_adapter._collect_native(values, {"Com_select": "10"}, "mysql")
    eq("MySQL 输出原生 com_select", values.get("dbm_mysql_com_select_total"), 10.0)


async def test_m1_render() -> None:
    section("I M1 标签渲染")

    # 同一个指标多条 series：HELP / TYPE 只能写一次。写两次是**格式错误**，
    # Prometheus 会整批丢弃这个 target 的所有指标 —— 一次采集白干。
    class _Labeled:
        EMITS = ("dbm_conn_errors_total", "dbm_repl_thread_up")

        @staticmethod
        async def collect(*_a, **_k):
            return {
                labeled("dbm_conn_errors_total", type="aborted"): 14.0,
                labeled("dbm_conn_errors_total", type="max_connect"): 0.0,
                labeled("dbm_repl_thread_up", thread="io"): 1.0,
            }

    import services.metrics_exporter as me

    orig = me.adapter_for
    me.adapter_for = lambda _db_type: _Labeled
    try:
        out = await _render(_fake(db_type="mysql"), iid=777)
    finally:
        me.adapter_for = orig

    _, _, series, problems = _parse(out)
    eq("标签 series 无格式问题", problems, [])
    eq("HELP 只出现一次", out.count("# HELP dbm_conn_errors_total"), 1)
    eq("TYPE 只出现一次", out.count("# TYPE dbm_conn_errors_total"), 1)
    check("两条 type series 都在",
          sum(1 for s in series if s.startswith("dbm_conn_errors_total{")) == 2, series)
    check("标签值写进 series", 'type="aborted"' in out, [s for s in series if "conn_errors" in s])
    check("复制线程标签写进 series", 'thread="io"' in out, [s for s in series if "repl_thread" in s])


def test_m1_cloud() -> None:
    section("J M1 云厂商对齐")

    cov = coverage("mysql")
    # 分母来自外部基准清单（阿里云 RDS MySQL 标准监控），不是「我们声明了多少」。
    # 后者删一个指标就能让比例变好看，那不叫对齐率。
    eq("基准清单 43 项", cov["cloud_total"], 43)
    eq("已对齐 40 项", cov["cloud_covered"], 40)
    eq("对齐率 93.0%", cov["cloud_pct"], 93.0)
    eq("缺口 3 项", len(cov["cloud_missing"]), 3)
    check("缺口列出的都是真正缺的",
          set(cov["cloud_missing"]) == {"IOPS使用率", "binlog日志生成量", "连接使用率"},
          cov["cloud_missing"])
    # 每个缺口都要有原因，否则「为什么没有」永远只能靠猜
    gaps = cov["cloud_gaps"]
    check("每个缺口都有原因说明",
          all(g in gaps and gaps[g].strip() for g in cov["cloud_missing"]),
          [g for g in cov["cloud_missing"] if g not in gaps])
    check("未建基准的库不下结论", coverage("postgresql")["cloud_pct"] is None)


# ─────────────────────────────────────────────────────────────
# F HTTP
# ─────────────────────────────────────────────────────────────


async def test_http() -> None:
    section("F HTTP")

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app), base_url="http://t", timeout=60
    ) as c:
        r = await c.get("/api/v1/metrics/catalog", params={"db_type": "mysql"})
        eq("未认证返回 401", r.status_code, 401)

        r = await c.post("/api/v1/auth/login",
                         json={"username": "admin", "password": "Admin@123456"})
        if r.status_code != 200:
            check("登录成功", False, f"{r.status_code} {r.text[:100]}")
            return
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}

        r = await c.get("/api/v1/metrics/catalog", headers=h, params={"db_type": "mysql"})
        eq("catalog 200", r.status_code, 200)
        body = r.json()
        check("catalog 有 groups", len(body.get("groups", [])) > 0)
        check("catalog 带 coverage", "coverage" in body)

        r = await c.get("/api/v1/metrics/catalog", headers=h,
                        params={"db_type": "postgresql", "layer": "L2"})
        eq("按层级过滤 200", r.status_code, 200)
        check("层级过滤后只剩 L2",
              all(m["layer"] == "L2" for g in r.json()["groups"] for m in g["metrics"]))

        r = await c.get("/api/v1/metrics/coverage", headers=h, params={"db_type": "mysql"})
        eq("coverage 200", r.status_code, 200)
        check("coverage 覆盖率 100", r.json()["pct"] == 100.0, r.json().get("pct"))

        r = await c.get("/api/v1/metrics/categories", headers=h)
        eq("categories 200", r.status_code, 200)
        check("categories 含 12 类", len(r.json()["categories"]) >= 11)
        check("categories 含库类型", "mysql" in r.json()["db_types"])

        # M5 起 Oracle / M6 起 MongoDB 的标准指标全部实现，缺口均为 0。
        # 「有待接入指标」这个能力本身改用平台不支持的库类型验证 ——
        # 它返回的是「语义适用但没采集」，与 adapter 是否存在无关。
        # clickhouse 例外：26.x 真机确认未压缩缓存计数器已移除，该端点为 1 项
        for db in ("oracle", "mongodb", "redis"):
            r = await c.get("/api/v1/metrics/unsupported", headers=h,
                            params={"db_type": db})
            eq(f"unsupported({db}) 200", r.status_code, 200)
            eq(f"{db} 已无待接入指标", r.json()["count"], 0)

        r = await c.get("/api/v1/metrics/unsupported", headers=h,
                        params={"db_type": "clickhouse"})
        eq("unsupported(clickhouse) 200", r.status_code, 200)
        names = [i.get("name") for i in r.json().get("pending", [])]
        eq("clickhouse 唯一待接入项是未压缩缓存命中率", names,
           ["dbm_ck_uncompressed_cache_hit_ratio"])

        r = await c.get("/api/v1/metrics/catalog", headers=h, params={"db_type": "不存在"})
        eq("未知库类型不 500", r.status_code, 200)


# ─────────────────────────────────────────────────────────────


async def main_async() -> int:
    test_registry()
    test_catalog()
    test_coverage()
    await test_render()
    await test_contract_live()
    test_m1_specs()
    test_m1_derivation()
    await test_m1_render()
    test_m1_cloud()
    await test_http()

    # 释放元数据库连接池：不 dispose 的话 pool 里的 aiomysql 连接会拖到进程退出、
    # loop 已关闭时才被 GC，__del__ 里 close() 抛 "Event loop is closed" 噪音，
    # 污染 run_all 抓取的结果摘要。
    from db.database import engine
    await engine.dispose()

    print("\n" + "═" * 66)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项，跳过 {len(SKIP)} 项")
    if FAIL:
        print("\n失败明细：")
        for f in FAIL:
            print(f"  ✗ {f}")
    if SKIP:
        print("\n跳过：")
        for s in SKIP:
            print(f"  ⊘ {s}")
    print("═" * 66)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async()))
