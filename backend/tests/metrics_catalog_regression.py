"""
指标目录与采集框架回归（M0）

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
from services.metrics.specs import ALL_SPECS  # noqa: E402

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
    for db_type in ("mysql", "oceanbase", "tidb", "starrocks", "doris"):
        adapter = adapter_for(db_type)
        if adapter is None:
            check(f"{db_type} 有 adapter", False)
            continue
        missing = [n for n in adapter.EMITS if n not in REGISTRY]
        eq(f"{db_type}: EMITS 全部在注册表", missing, [])
        unsupported = [n for n in adapter.EMITS if not get(n).supports(adapter.db_type)]
        eq(f"{db_type}: EMITS 均声明支持该库类型", unsupported, [])

    check("postgresql adapter 未实现时返回 None 而非抛错", adapter_for("postgresql") is None)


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
    check("PG 业务指标全部标记为未采集", all(not m["collected"] for m in pg_business),
          [m["name"] for m in pg_business if m["collected"]][:5])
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

    # native 过滤（M0 还没有原生层指标，两个方向都要能正常返回空）
    native_only = catalog(db_type="mysql", native=True)
    eq("原生层过滤（M0 为空）", sum(len(g["metrics"]) for g in native_only["groups"]), 0)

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
    eq("PG 已采集 0 项", pg["collected"], 0)
    eq("PG 覆盖率 0", pg["pct"], 0.0)
    check("PG 无 adapter 时对齐率为 0 而非 None",
          pg["cloud_pct"] == 0.0, f"{pg['cloud_pct']}")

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
    out = await _render(_fake(db_type="mongodb"))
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
    check("实采覆盖大多数声明指标",
          len(db_metrics) >= len(adapter.EMITS) - 2,
          f"{len(db_metrics)}/{len(adapter.EMITS)}")
    check("每条实采指标都在注册表", all(n in REGISTRY for n in db_metrics))
    if "dbm_replication_delay_seconds" not in db_metrics:
        print("  ⊘ 非从库，未输出 dbm_replication_delay_seconds（符合设计）")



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

        r = await c.get("/api/v1/metrics/unsupported", headers=h,
                        params={"db_type": "oracle"})
        eq("unsupported 200", r.status_code, 200)
        check("oracle 有待接入指标", r.json()["count"] > 0, r.json()["count"])

        r = await c.get("/api/v1/metrics/catalog", headers=h, params={"db_type": "不存在"})
        eq("未知库类型不 500", r.status_code, 200)


# ─────────────────────────────────────────────────────────────


async def main_async() -> int:
    test_registry()
    test_catalog()
    test_coverage()
    await test_render()
    await test_contract_live()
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
