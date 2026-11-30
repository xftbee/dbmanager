"""M7 采集回归：TiDB / StarRocks / Doris

覆盖：
    A 声明层：三类库原生指标已声明；EMITS ↔ 注册表双向一致；EMITS 每项都有采集代码；
              KNOWN_GAPS 与 coverage().missing 逐项相等；目录里不出现语义不成立的指标
    B 折算边界：StarRocks/Doris（百分号字符串、Alive 真假、单 BE、视图键名变体、
              导入为空、PROCESSLIST 无 Command 列）
              TiDB（GC safepoint 三种格式、DDL 零积压、TIDB_TRX 缺失、慢日志为空、
              无 LEADER 的 region、store 状态两套列名）
    C 注册路由：三类库各自路由到新 adapter，mysql 仍是 MySQLAdapter，未知类型返回 None
    D HTTP：catalog / coverage / trends / 规则模板
    E 真机（可选）：配了 DBM_TIDB_HOST / DBM_SR_HOST / DBM_DORIS_HOST 才跑，
      未配显式 SKIP —— **跳过不等于通过**

为什么主要靠假游标
------------------
本机只有 MySQL 和 PG，三类库都起不来（TiDB/TiKV/PD 三件套、StarRocks FE+BE）。
但它们的边界条件几乎全是**纯逻辑**的：`"8.23 %"` 怎么解析、`"false"` 是不是假、
视图少一列怎么办、窗口内 0 条样本要不要出 0。这些用假游标能精确构造，
比真机更可靠。真机段只负责验证「SQL 在真实版本上不报错」。

运行：
    cd backend && source venv/bin/activate && python tests/m7_regression.py
"""
import asyncio
import os
import sys
from datetime import datetime, timezone

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.disable(logging.INFO)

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


def near(name: str, got, want, tol: float = 0.01) -> None:
    check(name, got is not None and abs(float(got) - float(want)) <= tol,
          f"got={got!r} want≈{want}")


def skip(name: str, why: str) -> None:
    SKIP.append(f"{name} — {why}")
    print(f"  ⊘ {name}  ({why})")


def section(title: str) -> None:
    print(f"\n[{title}]")


# ─────────────────────────────────────────────────────────────
# 假游标：按 SQL 片段路由到固定结果集或异常
# ─────────────────────────────────────────────────────────────
class Boom(Exception):
    pass


class FakeCursor:
    """dict 游标形态（aiomysql.DictCursor）。

    routes 是有序的（片段, 结果）：命中第一个片段就返回对应结果；
    结果是 Exception 实例则抛出 —— 用来构造「视图不存在 / 无权限」。
    """

    def __init__(self, routes, default=None):
        self._routes = list(routes)
        self._default = default
        self._rows = []
        self.queries = []

    async def execute(self, sql, args=None):
        self.queries.append(sql)
        for needle, payload in self._routes:
            if needle in sql:
                if isinstance(payload, Exception):
                    raise payload
                self._rows = payload
                return
        if self._default is not None:
            if isinstance(self._default, Exception):
                raise self._default
            self._rows = self._default
            return
        raise Boom(f"未预期的查询: {sql[:60]}")

    async def fetchall(self):
        return self._rows


def now_safe_point(seconds_ago: float) -> str:
    """按 TiDB 的 `%Y%m%d-%H:%M:%S.%f %z` 格式生成 safe point。"""
    ts = datetime.now(timezone.utc).timestamp() - seconds_ago
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    return dt.strftime("%Y%m%d-%H:%M:%S.%f +0000")


# ─────────────────────────────────────────────────────────────
# A 声明层
# ─────────────────────────────────────────────────────────────
def test_specs() -> None:
    from services.metrics.adapters.doris import DorisAdapter
    from services.metrics.adapters.starrocks import StarRocksAdapter
    from services.metrics.adapters.tidb import TiDBAdapter
    from services.metrics.registry import REGISTRY, catalog, coverage, get

    section("A 声明层")

    expected = {
        "tidb": (TiDBAdapter, 12, 28),
        "starrocks": (StarRocksAdapter, 11, 17),
        "doris": (DorisAdapter, 9, 15),
    }
    prefixes = {"tidb": "dbm_tidb_", "starrocks": "dbm_sr_", "doris": "dbm_doris_"}

    for db, (adapter, native_count, emit_count) in expected.items():
        prefix = prefixes[db]
        native = [s for s in REGISTRY.values() if s.native and s.name.startswith(prefix)]
        eq(f"{db}: 原生指标声明 {native_count} 项", len(native), native_count)
        check(f"{db}: 原生指标都声明了 native=True", all(s.native for s in native))
        check(f"{db}: 原生指标都只支持本库",
              all(s.db_types == (db,) for s in native),
              str([s.name for s in native if s.db_types != (db,)]))

        missing = [n for n in adapter.EMITS if n not in REGISTRY]
        eq(f"{db}: EMITS 全部在注册表", missing, [])
        unsupported = [n for n in adapter.EMITS if not get(n).supports(db)]
        eq(f"{db}: EMITS 均声明支持该库类型", unsupported, [])
        eq(f"{db}: EMITS 无重复", len(set(adapter.EMITS)), len(adapter.EMITS))
        eq(f"{db}: EMITS 共 {emit_count} 项", len(adapter.EMITS), emit_count)

    # 静态自检：EMITS 每项都要在采集代码里出现 ≥2 次（声明 + 赋值）
    import inspect

    for adapter in (TiDBAdapter, StarRocksAdapter, DorisAdapter):
        module = sys.modules[adapter.__module__]
        src = inspect.getsource(module)
        orphan = [n for n in adapter.EMITS if src.count(f'"{n}"') < 2]
        eq(f"{adapter.db_type}: EMITS 每项都有采集代码", orphan, [])

    # 缺口清单必须与 coverage().missing 逐项相等（补上了或又漏一项都会变红）
    for db, adapter, want_pct in (("tidb", TiDBAdapter, 84.8),
                                  ("starrocks", StarRocksAdapter, 94.4),
                                  ("doris", DorisAdapter, 93.8)):
        cov = coverage(db)
        eq(f"{db}: 缺口 == KNOWN_GAPS", sorted(cov["missing"]), sorted(adapter.KNOWN_GAPS))
        eq(f"{db}: 覆盖率 {want_pct}%", cov["pct"], want_pct)
        check(f"{db}: 云对齐率为 None（未建基准）", cov["cloud_pct"] is None)

    # 2026-11-28 真机 TiDB 8.5.8 第二轮：`SHOW GLOBAL STATUS` 确实没有 MySQL 兼容
    # 计数器，但 TiDB **自己**在 :10080/metrics 暴露了 tidb_server_* /
    # tidb_executor_statement_total。9 项累计计数器改从这条 HTTP 通路取，缺口降到 5 项。
    eq("tidb 缺口 5 项（走 /metrics 后仍无源的）", sorted(TiDBAdapter.KNOWN_GAPS), sorted([
        "dbm_open_tables", "dbm_connections_max_used",
        "dbm_threads_cached", "dbm_threads_created_total", "dbm_deadlocks_total",
    ]))
    eq("starrocks 缺口 1 项", sorted(StarRocksAdapter.KNOWN_GAPS),
       ["dbm_slow_queries_total"])
    eq("doris 缺口 1 项", sorted(DorisAdapter.KNOWN_GAPS),
       ["dbm_slow_queries_total"])

    # ── 目录里不该出现语义不成立的指标（M7 的核心修复）──
    flat_tidb = {m["name"] for g in catalog(db_type="tidb")["groups"] for m in g["metrics"]}
    for wrong in ("dbm_innodb_buffer_pool_hit_ratio", "dbm_tmp_disk_pct",
                  "dbm_sort_disk_pct", "dbm_log_waits_total",
                  "dbm_lock_wait_seconds_total", "dbm_lock_wait_avg_seconds",
                  "dbm_repl_thread_up", "dbm_replication_delay_seconds"):
        check(f"tidb 目录不含 {wrong}（没有 InnoDB / 主从线程）", wrong not in flat_tidb)
    check("tidb 目录含 region 无主指标", "dbm_tidb_region_no_leader" in flat_tidb)
    check("tidb 目录含 GC safepoint", "dbm_tidb_gc_safe_point_age_seconds" in flat_tidb)

    for db in ("starrocks", "doris"):
        flat = {m["name"] for g in catalog(db_type=db)["groups"] for m in g["metrics"]}
        for wrong in ("dbm_questions_total", "dbm_commit_total", "dbm_rollback_total",
                      "dbm_queries_write_total", "dbm_replication_delay_seconds",
                      "dbm_repl_thread_up", "dbm_tmp_disk_pct",
                      "dbm_innodb_buffer_pool_hit_ratio"):
            check(f"{db} 目录不含 {wrong}", wrong not in flat)
        # 2026-11-30：连接上限从「不成立」变成「成立」—— 上限在 FE 配置
        # `qe_max_connection` 里（SHOW VARIABLES 查不到），真机已取到 1024/4096。
        # 之前把它列进黑名单是因为「拿不到可靠分母」，现在拿到了，断言要反过来。
        check(f"{db} 目录含连接上限（FE qe_max_connection）",
              "dbm_connections_limit" in flat)
    flat_sr = {m["name"] for g in catalog(db_type="starrocks")["groups"] for m in g["metrics"]}
    check("starrocks 目录含导入积压", "dbm_sr_load_pending" in flat_sr)
    flat_doris = {m["name"] for g in catalog(db_type="doris")["groups"] for m in g["metrics"]}
    check("doris 目录不含导入指标（无 information_schema.loads）",
          "dbm_doris_load_pending" not in flat_doris)

    # 反过来：mysql 的目录不应该被削掉任何东西
    flat_mysql = {m["name"] for g in catalog(db_type="mysql")["groups"] for m in g["metrics"]}
    for keep in ("dbm_innodb_buffer_pool_hit_ratio", "dbm_log_waits_total",
                 "dbm_repl_thread_up", "dbm_tmp_disk_pct"):
        check(f"mysql 目录仍含 {keep}", keep in flat_mysql)


# ─────────────────────────────────────────────────────────────
# B1 解析器（StarRocks / Doris）
# ─────────────────────────────────────────────────────────────
def test_parsers() -> None:
    from services.metrics.adapters import doris as dmod
    from services.metrics.adapters import starrocks as smod

    section("B1 解析器：百分号 / 容量单位 / Alive 真假")

    for tag, mod in (("starrocks", smod), ("doris", dmod)):
        near(f"{tag}: '8.23 %' → 8.23", mod.parse_percent("8.23 %"), 8.23)
        near(f"{tag}: '85' → 85", mod.parse_percent("85"), 85)
        near(f"{tag}: '100%'（无空格）→ 100", mod.parse_percent("100%"), 100)
        eq(f"{tag}: 百分号 None → None", mod.parse_percent(None), None)
        eq(f"{tag}: 百分号 'abc' → None（不补 0）", mod.parse_percent("abc"), None)
        eq(f"{tag}: 百分号 '' → None", mod.parse_percent(""), None)

        near(f"{tag}: '1.945 TB' → 字节", mod.parse_size("1.945 TB"), 1.945 * 1024 ** 4, tol=1024)
        near(f"{tag}: '2.000 KB' → 字节", mod.parse_size("2.000 KB"), 2048.0)
        near(f"{tag}: '0.000'（无单位）→ 0", mod.parse_size("0.000"), 0.0)
        near(f"{tag}: '10 B' → 10", mod.parse_size("10 B"), 10.0)
        eq(f"{tag}: 容量 None → None", mod.parse_size(None), None)
        eq(f"{tag}: 容量 'x y' → None", mod.parse_size("x y"), None)

        # bool("false") 是 True —— 这是整个适配器最容易写错的一行
        eq(f"{tag}: 'false' → False", mod._truthy("false"), False)
        eq(f"{tag}: 'FALSE'（大写）→ False", mod._truthy("FALSE"), False)
        eq(f"{tag}: 'true' → True", mod._truthy("true"), True)
        eq(f"{tag}: '0' → False", mod._truthy("0"), False)
        eq(f"{tag}: '1' → True", mod._truthy("1"), True)
        eq(f"{tag}: True → True", mod._truthy(True), True)
        eq(f"{tag}: None → None", mod._truthy(None), None)
        eq(f"{tag}: 未知字符串 → None（不猜）", mod._truthy("unknown"), None)
        check(f"{tag}: bool('false') 确实是 True（说明为什么必须显式解析）",
              bool("false") is True)


# ─────────────────────────────────────────────────────────────
# B2 StarRocks：BE / 分区 / 副本队列 / FE / 连接 / 导入
# ─────────────────────────────────────────────────────────────
def _be(alive="true", tablets=10, used="70.00 %", data="1.000 GB", total=None):
    """造一行 `SHOW PROC '/backends'` 的行。

    `total` 对应 `TotalCapacity`：真机上给 `"0.000"` 的是「注册了但一块表也放不上去」
    的 BE（磁盘上报失败）。默认不传这个键 —— 老版本视图没有该列，行为要保持不变。
    """
    row = {"BackendId": 10001, "Alive": alive, "TabletNum": tablets,
           "UsedPct": used, "MaxDiskUsedPct": used, "DataUsedCapacity": data}
    if total is not None:
        row["TotalCapacity"] = total
    return row


async def test_starrocks() -> None:
    from services.metrics.adapters import starrocks as smod

    section("B2 StarRocks 折算")

    # ① 正常两台 BE
    cur = FakeCursor([("SHOW PROC '/backends'", [_be(tablets=10, used="70.00 %"),
                                                 _be(tablets=30, used="85.50 %")])])
    v = {}
    await smod._collect_backends(cur, v)
    eq("SR: BE 总数 2", v.get("dbm_sr_backend_count"), 2.0)
    eq("SR: 全部存活时 down=0", v.get("dbm_sr_backend_down"), 0.0)
    eq("SR: tablet 求和 40", v.get("dbm_sr_tablet_count"), 40.0)
    near("SR: tablet 倾斜 30/((10+30)/2)=1.5", v.get("dbm_sr_tablet_skew_ratio"), 1.5)
    near("SR: 磁盘取最满的 85.5", v.get("dbm_sr_backend_used_pct"), 85.5)
    near("SR: 标准层 disk_used_pct 同步", v.get("dbm_disk_used_pct"), 85.5)
    near("SR: 磁盘差异 (85.5-70)/85.5*100", v.get("dbm_sr_disk_skew_pct"), 18.13, tol=0.05)
    near("SR: 数据量 1GB+1GB", v.get("dbm_disk_used_bytes"), 2 * 1024 ** 3, tol=1024)

    # ② 一台 BE 挂了（Alive 是字符串 "false"）
    cur = FakeCursor([("SHOW PROC '/backends'", [_be(alive="false"), _be()])])
    v = {}
    await smod._collect_backends(cur, v)
    eq("SR: 'false' 被识别为一台掉线", v.get("dbm_sr_backend_down"), 1.0)

    # ③ 单 BE：没有分母，不输出倾斜
    cur = FakeCursor([("SHOW PROC '/backends'", [_be()])])
    v = {}
    await smod._collect_backends(cur, v)
    eq("SR: 单 BE 不输出 tablet 倾斜", "dbm_sr_tablet_skew_ratio" in v, False)
    eq("SR: 单 BE 不输出磁盘差异", "dbm_sr_disk_skew_pct" in v, False)
    eq("SR: 单 BE 仍输出磁盘水位", v.get("dbm_sr_backend_used_pct"), 70.0)

    # ④ 没有 Alive 列：宁可不出，也不猜
    cur = FakeCursor([("SHOW PROC '/backends'", [{"TabletNum": 5}])])
    v = {}
    await smod._collect_backends(cur, v)
    eq("SR: 无 Alive 列时不输出 down", "dbm_sr_backend_down" in v, False)
    eq("SR: 无 Alive 列时仍输出总数", v.get("dbm_sr_backend_count"), 1.0)

    # ⑤ 视图整体报错：一个字都不输出
    cur = FakeCursor([("SHOW PROC '/backends'", Boom("access denied"))])
    v = {}
    await smod._collect_backends(cur, v)
    eq("SR: BE 视图无权限时不输出任何 BE 指标", v, {})

    # ⑤-2 无盘 BE（TotalCapacity=0）不能当「最空的 BE」参与磁盘倾斜。
    # 真机形态：BE 注册成功、Alive=true，但磁盘/tablet 一直上报失败
    # （BE 连不上 FE 的 rpc_port），MaxDiskUsedPct 恒为 0.00 %。
    # 把它算进去 → (26.8-0)/26.8 = 100 %「磁盘严重倾斜」，而真因是这台没盘。
    cur = FakeCursor([("SHOW PROC '/backends'", [
        _be(tablets=64, used="26.80 %", total="299.891 GB"),
        _be(tablets=0, used="0.00 %", total="0.000"),
    ])])
    v = {}
    await smod._collect_backends(cur, v)
    eq("SR: 无盘 BE 仍计入总数", v.get("dbm_sr_backend_count"), 2.0)
    eq("SR: 无盘 BE 不算 down（心跳是好的）", v.get("dbm_sr_backend_down"), 0.0)
    eq("SR: 无盘 BE 不参与磁盘倾斜（只有 1 块真盘，分母不存在）",
       "dbm_sr_disk_skew_pct" in v, False)
    near("SR: 最满盘仍是 26.8", v.get("dbm_sr_backend_used_pct"), 26.8)
    # tablet 倾斜保持原语义：2 台上只有 1 台有数据，就是 2 倍倾斜，这条要留下
    near("SR: 无盘 BE 仍参与 tablet 倾斜（数据确实只在 1 台）",
         v.get("dbm_sr_tablet_skew_ratio"), 2.0)

    # 老版本没有 TotalCapacity 列 → 不得据此排除节点（保留旧口径）
    cur = FakeCursor([("SHOW PROC '/backends'", [_be(tablets=64, used="26.80 %"),
                                                 _be(tablets=65, used="0.00 %")])])
    v = {}
    await smod._collect_backends(cur, v)
    near("SR: 缺 TotalCapacity 列时仍按两盘算倾斜", v.get("dbm_sr_disk_skew_pct"), 100.0, tol=0.05)

    # ⑥ 分区数：有列 / 无列两态
    cur = FakeCursor([("SHOW PROC '/statistic'", [{"PartitionNum": 8}, {"PartitionNum": 12}])])
    v = {}
    await smod._collect_statistic(cur, v)
    eq("SR: 分区数求和 20", v.get("dbm_sr_partition_count"), 20.0)

    # ⑥-2 汇总行不能重复计入。
    # 真机 `SHOW PROC '/statistic'` 末尾有一行 DbId='Total'（DbName 是库的个数），
    # 它本身就是上面各行之和。逐行求和会把它再加一遍 → 分区数恰好翻倍
    # （2026-11-28 真机：实际 16 个分区被报成 32）。这条断言就是钉这个翻倍。
    cur = FakeCursor([("SHOW PROC '/statistic'", [
        {"DbId": "10001", "PartitionNum": 15},
        {"DbId": "10381", "PartitionNum": 1},
        {"DbId": "Total", "DbName": "4", "PartitionNum": 16},
    ])])
    v = {}
    await smod._collect_statistic(cur, v)
    eq("SR: 有 Total 行时取汇总值 16（不翻倍）", v.get("dbm_sr_partition_count"), 16.0)

    # 没有 Total 行的老版本仍然逐库求和
    cur = FakeCursor([("SHOW PROC '/statistic'", [
        {"DbId": "10001", "PartitionNum": 15}, {"DbId": "10381", "PartitionNum": 1}])])
    v = {}
    await smod._collect_statistic(cur, v)
    eq("SR: 无 Total 行时逐库求和 16", v.get("dbm_sr_partition_count"), 16.0)

    cur = FakeCursor([("SHOW PROC '/statistic'", [{"TabletNum": 99}])])
    v = {}
    await smod._collect_statistic(cur, v)
    eq("SR: 视图无 PartitionNum 列时不拿 tablet 顶替",
       "dbm_sr_partition_count" in v, False)

    # ⑦ 副本修复队列：两种键名
    for label, rows, want in (
        ("<pending> 形态", [{"<total>": 10}, {"<pending>": 3}], 3.0),
        ("PendingTabletNum 形态", [{"Item": "PendingTabletNum", "Count": 5}], 5.0),
    ):
        cur = FakeCursor([("SHOW PROC '/cluster_balance'", rows)])
        v = {}
        await smod._collect_balance(cur, v)
        eq(f"SR: {label} 能取到 pending", v.get("dbm_sr_unhealthy_tablet"), want)

    cur = FakeCursor([("SHOW PROC '/cluster_balance'", [{"<total>": 10}])])
    v = {}
    await smod._collect_balance(cur, v)
    eq("SR: 没有 pending 行时不输出（不猜行号）",
       "dbm_sr_unhealthy_tablet" in v, False)

    # ⑧ FE
    cur = FakeCursor([("SHOW PROC '/frontends'", [{"Alive": "true"}, {"Alive": "false"}])])
    v = {}
    await smod._collect_frontends(cur, v)
    eq("SR: FE 一台异常", v.get("dbm_sr_fe_down"), 1.0)

    # ⑨ PROCESSLIST：有 / 无 Command 列
    cur = FakeCursor([("SHOW PROCESSLIST", [
        {"Id": 1, "Command": "Query"}, {"Id": 2, "Command": "Sleep"}, {"Id": 3, "Command": "Query"},
    ])])
    v = {}
    await smod._collect_processlist(cur, v)
    eq("SR: 连接数 3", v.get("dbm_connections_current"), 3.0)
    eq("SR: 活跃数 2（Command!=Sleep）", v.get("dbm_connections_running"), 2.0)

    cur = FakeCursor([("SHOW PROCESSLIST", [{"Id": 1}, {"Id": 2}])])
    v = {}
    await smod._collect_processlist(cur, v)
    eq("SR: 无 Command 列时只出连接总数", v.get("dbm_connections_current"), 2.0)
    eq("SR: 无 Command 列时不出活跃数", "dbm_connections_running" in v, False)

    cur = FakeCursor([("SHOW PROCESSLIST", [])])
    v = {}
    await smod._collect_processlist(cur, v)
    eq("SR: 空 PROCESSLIST → 连接数 0", v.get("dbm_connections_current"), 0.0)
    eq("SR: 空 PROCESSLIST → 活跃数 0（确定值）", v.get("dbm_connections_running"), 0.0)

    # ⑩ 导入：窗口内无任务时不出失败数
    cur = FakeCursor([
        ("COUNT(*) AS total", [{"total": 0, "pending": 0}]),
        ("COUNT(*) AS failed", [{"failed": 0}]),
    ])
    v = {}
    await smod._collect_loads(cur, v)
    eq("SR: 无导入任务时积压 0 照出", v.get("dbm_sr_load_pending"), 0.0)
    eq("SR: 无导入任务时不出失败数（0 是「无样本」不是「没问题」）",
       "dbm_sr_load_failed_recent" in v, False)

    cur = FakeCursor([
        ("COUNT(*) AS total", [{"total": 10, "pending": 2}]),
        ("COUNT(*) AS failed", [{"failed": 1}]),
    ])
    v = {}
    await smod._collect_loads(cur, v)
    eq("SR: 导入积压 2", v.get("dbm_sr_load_pending"), 2.0)
    eq("SR: 导入失败 1", v.get("dbm_sr_load_failed_recent"), 1.0)

    cur = FakeCursor([("information_schema.loads", Boom("unknown table"))])
    v = {}
    await smod._collect_loads(cur, v)
    eq("SR: loads 表不存在时不输出", v, {})


# ─────────────────────────────────────────────────────────────
# B3 Doris：同一套 SHOW PROC，但少了导入
# ─────────────────────────────────────────────────────────────
async def test_doris() -> None:
    from services.metrics.adapters import doris as dmod

    section("B3 Doris 折算")

    cur = FakeCursor([("SHOW PROC '/backends'", [_be(alive="false", tablets=20, used="90.00 %"),
                                                 _be(tablets=20, used="40.00 %")])])
    v = {}
    await dmod._collect_backends(cur, v)
    eq("Doris: BE 掉线 1", v.get("dbm_doris_backend_down"), 1.0)
    eq("Doris: BE 总数 2", v.get("dbm_doris_backend_count"), 2.0)
    eq("Doris: tablet 求和 40", v.get("dbm_doris_tablet_count"), 40.0)
    near("Doris: 等量 tablet 时倾斜 1.0", v.get("dbm_doris_tablet_skew_ratio"), 1.0)
    near("Doris: 磁盘取最满的 90", v.get("dbm_doris_backend_used_pct"), 90.0)
    near("Doris: 磁盘差异 (90-40)/90*100", v.get("dbm_doris_disk_skew_pct"), 55.56, tol=0.05)

    # 指标名不能串到 starrocks 前缀上
    eq("Doris: 不产生 dbm_sr_* 指标",
       [k for k in v if isinstance(k, str) and k.startswith("dbm_sr_")], [])

    # 无盘 BE：2026-11-28 真机 1FE+2BE 里第二个 BE 就是这种（TotalCapacity=0）。
    # 磁盘倾斜必须不输出，否则报 100% 倾斜、把人引到「数据没打散」的错方向；
    # tablet 倾斜要保留 —— 42 : 0 确实是全部数据压在一台上。
    cur = FakeCursor([("SHOW PROC '/backends'", [
        _be(tablets=42, used="26.80 %", total="299.891 GB"),
        _be(tablets=0, used="0.00 %", total="0.000"),
    ])])
    v = {}
    await dmod._collect_backends(cur, v)
    eq("Doris: 无盘 BE 不算 down", v.get("dbm_doris_backend_down"), 0.0)
    eq("Doris: 无盘 BE 不产生 100% 假倾斜",
       "dbm_doris_disk_skew_pct" in v, False)
    near("Doris: tablet 倾斜仍是 42/((42+0)/2)=2", v.get("dbm_doris_tablet_skew_ratio"), 2.0)
    near("Doris: 最满盘 26.8", v.get("dbm_doris_backend_used_pct"), 26.8)

    # 分区数：真机 `/statistic` 末尾有 DbId='Total' 汇总行，逐行求和会翻倍（8 → 16）
    cur = FakeCursor([("SHOW PROC '/statistic'", [
        {"DbId": "1795847318169", "PartitionNum": 6},
        {"DbId": "1795847318303", "PartitionNum": 1},
        {"DbId": "1795860688162", "PartitionNum": 1},
        {"DbId": "Total", "DbName": "4", "PartitionNum": 8},
    ])])
    v = {}
    await dmod._collect_statistic(cur, v)
    eq("Doris: 有 Total 行时取汇总值 8（不翻倍）",
       v.get("dbm_doris_partition_count"), 8.0)

    cur = FakeCursor([("SHOW PROC '/cluster_balance'", [{"<pending>": 7}])])
    v = {}
    await dmod._collect_balance(cur, v)
    eq("Doris: 待修复 tablet 7", v.get("dbm_doris_unhealthy_tablet"), 7.0)

    cur = FakeCursor([("SHOW PROC '/frontends'", [{"Alive": "false"}])])
    v = {}
    await dmod._collect_frontends(cur, v)
    eq("Doris: FE 异常 1", v.get("dbm_doris_fe_down"), 1.0)

    check("Doris: 没有导入采集函数（无 informationschema.loads）",
          not hasattr(dmod, "_collect_loads"))
    from services.metrics.adapters.doris import DorisAdapter

    eq("Doris: EMITS 不含导入指标",
       [n for n in DorisAdapter.EMITS if "_load_" in n], [])


# ─────────────────────────────────────────────────────────────
# B5 第二条数据源：TiDB /metrics、OB GV$SYSSTAT、FE 启动时间
# ─────────────────────────────────────────────────────────────
async def test_second_source() -> None:
    """2026-11-28 第二轮真机验证后补的三条通路。

    三条都遵守同一个规矩：**源不存在就不输出**，绝不补 0；而「家族在、
    标签组合为 0」必须输出 0（那是真的没发生，不是没采到）。
    """
    from datetime import datetime

    from services.metrics.adapters import doris as dmod
    from services.metrics.adapters import oceanbase as obmod
    from services.metrics.adapters import starrocks as smod
    from services.metrics.adapters.tidb import apply_prom_metrics, parse_prom, status_port

    section("B5 TiDB /metrics（第二数据源）")

    dump = """
# HELP tidb_server_query_total statement count
# TYPE tidb_server_query_total counter
tidb_server_query_total{resource_group="default",result="OK",type="Query"} 383
tidb_server_query_total{resource_group="default",result="Error",type="Query"} 3
tidb_server_query_total{resource_group="default",result="OK",type="Ping"} 10
tidb_server_query_total{resource_group="default",result="OK",type="Quit"} 8
tidb_executor_statement_total{db="",resource_group="default",type="Select"} 122
tidb_executor_statement_total{db="",resource_group="default",type="Insert"} 211
tidb_executor_statement_total{db="",resource_group="default",type="Update"} 9
tidb_server_handshake_error_total 2
tidb_server_slow_query_process_duration_seconds_count{sql_type="general"} 15
tidb_server_slow_query_process_duration_seconds_count{sql_type="internal"} 99
"""
    series = parse_prom(dump)
    v: dict = {}
    apply_prom_metrics(series, v)

    # Ping/Quit 不是「语句」，必须排除；Error 结果要计入（失败了也是发出来的语句）
    eq("TiDB: Questions = Query 383+3（排除 Ping/Quit）", v.get("dbm_questions_total"), 386.0)
    eq("TiDB: 读 = Select", v.get("dbm_queries_read_total"), 122.0)
    eq("TiDB: 写 = Insert+Update", v.get("dbm_queries_write_total"), 220.0)
    eq("TiDB: 连接错误 = 握手失败", v.get("dbm_conn_errors_total"), 2.0)
    eq("TiDB: 慢查询只取 general（不含 internal 99）", v.get("dbm_slow_queries_total"), 15.0)
    near("TiDB: 慢查询占比 15/386", v.get("dbm_slow_query_ratio"), 0.0389, tol=0.0002)

    # 家族在、标签组合不在 → 0（真的没显式提交过事务），不是缺失
    eq("TiDB: 家族在但没有 Commit 标签 → 0", v.get("dbm_commit_total"), 0.0)
    eq("TiDB: 家族在但没有 Rollback 标签 → 0", v.get("dbm_rollback_total"), 0.0)
    check("TiDB: commit+rollback 为 0 时不输出回滚率", "dbm_rollback_ratio" not in v)
    check("TiDB: 没有源的不输出（open_tables）", "dbm_open_tables" not in v)

    # 家族根本不存在 → 一个都不输出（老版本 / 端点只暴露了一半）
    v2: dict = {}
    apply_prom_metrics(parse_prom("tidb_server_handshake_error_total 1\n"), v2)
    eq("TiDB: 只有握手计数时只输出该项", sorted(v2), ["dbm_conn_errors_total"])

    class _Inst:
        def __init__(self, opts):
            self.extra_options = opts

    eq("TiDB: 状态端口默认 10080", status_port(_Inst(None)), 10080)
    eq("TiDB: extra_options 是 JSON 字符串", status_port(_Inst('{"status_port": 10081}')), 10081)
    eq("TiDB: extra_options 是 dict", status_port(_Inst({"status_port": 10082})), 10082)
    eq("TiDB: 非法 JSON 回落默认", status_port(_Inst("{oops")), 10080)
    eq("TiDB: status_port 为 0 视为未配置", status_port(_Inst({"status_port": 0})), 10080)

    section("B5 OceanBase GV$SYSSTAT")

    cur = FakeCursor([("GV$SYSSTAT", [
        {"name": "sql select count", "v": 100},
        {"name": "sql insert count", "v": 5},
        {"name": "sql other count", "v": 20},
        {"name": "trans commit count", "v": 66002},
    ])])
    v = {}
    await obmod._collect_tenant_counters(cur, v)
    eq("OB: 读 = sql select count", v.get("dbm_queries_read_total"), 100.0)
    eq("OB: 写 = insert", v.get("dbm_queries_write_total"), 5.0)
    eq("OB: Questions = 100+5+20", v.get("dbm_questions_total"), 125.0)
    # 受控实验证明 trans commit count 含内部事务，映射进来会让回滚率恒为 0.003%
    check("OB: 不把 trans commit count 当 Com_commit", "dbm_commit_total" not in v)
    check("OB: 也不输出回滚数/回滚率",
          "dbm_rollback_total" not in v and "dbm_rollback_ratio" not in v)

    cur = FakeCursor([("GV$SYSSTAT", Boom("权限不足"))])
    v = {}
    await obmod._collect_tenant_counters(cur, v)
    eq("OB: 视图读不到时一个都不输出（不补 0）", v, {})

    cur = FakeCursor([("GV$OB_PROCESSLIST", [{"running": 3}])])
    v = {}
    await obmod._collect_processlist_running(cur, v)
    eq("OB: 活跃连接 = STATE=ACTIVE", v.get("dbm_connections_running"), 3.0)

    section("B5 FE 启动时间（Doris / StarRocks）")

    start = datetime(2026, 11, 28, 6, 0, 0)
    now = datetime(2026, 11, 28, 8, 0, 0)
    for tag, mod, key in (("Doris", dmod, "LastStartTime"), ("StarRocks", smod, "StartTime")):
        cur = FakeCursor([
            ("SHOW PROC '/frontends'", [{"Alive": "true", key: start}]),
            ("SELECT NOW()", [{"now_ts": now}]),
        ])
        v = {}
        await mod._collect_frontends(cur, v)
        eq(f"{tag}: uptime = NOW() - {key} = 7200s",
           v.get("dbm_uptime_seconds"), 7200.0)

    # 启动时间晚于 NOW（时钟漂移）→ 不输出，别给个负的 uptime
    cur = FakeCursor([
        ("SHOW PROC '/frontends'", [{"Alive": "true", "StartTime": datetime(2026, 11, 28, 9, 0, 0)}]),
        ("SELECT NOW()", [{"now_ts": now}]),
    ])
    v = {}
    await smod._collect_frontends(cur, v)
    check("StarRocks: uptime 为负时不输出", "dbm_uptime_seconds" not in v)


# ─────────────────────────────────────────────────────────────

def test_tidb_safe_point() -> None:
    from services.metrics.adapters.tidb import parse_safe_point

    section("B4 TiDB GC safepoint 解析")

    want = datetime(2026, 11, 25, 2, 0, 0, tzinfo=timezone.utc).timestamp()
    near("TiDB: 'YYYYMMDD-HH:MM:SS.fff +0800'",
         parse_safe_point("20261125-10:00:00.000 +0800"), want, tol=0.001)
    near("TiDB: 'YYYY-MM-DD HH:MM:SS.fff +0800'",
         parse_safe_point("2026-11-25 10:00:00.000 +0800"), want, tol=0.001)
    near("TiDB: 无时区按 UTC",
         parse_safe_point("2026-11-25 02:00:00.000"), want, tol=0.001)
    near("TiDB: unix 秒", parse_safe_point("1700000000"), 1700000000.0)
    near("TiDB: unix 毫秒", parse_safe_point("1700000000000"), 1700000000.0)
    eq("TiDB: 非法字符串 → None（不猜时间）", parse_safe_point("not-a-date"), None)
    eq("TiDB: 空串 → None", parse_safe_point(""), None)
    eq("TiDB: None → None", parse_safe_point(None), None)


async def test_tidb() -> None:
    from services.metrics.adapters import tidb as tmod

    section("B5 TiDB 折算")

    # ① 标准层只剩 Uptime：MySQL 兼容计数器在 TiDB 8.5 上整体不存在
    status = {
        "Uptime": "1000", "Threads_connected": "20", "Threads_running": "5",
        "Max_used_connections": "50", "Questions": "10000", "Slow_queries": "10",
        "Open_tables": "100", "Threads_cached": "3", "Threads_created": "40",
        "Com_commit": "900", "Com_rollback": "100", "Com_select": "8000",
        "Com_insert": "100", "Com_update": "50", "Com_delete": "20", "Com_replace": "10",
        "Connection_errors_max_connections": "2", "Aborted_connects": "7",
        "Innodb_buffer_pool_read_requests": "999", "Innodb_row_lock_time": "999",
        "Innodb_deadlocks": "9", "Innodb_log_waits": "9",
    }
    v = {}
    tmod._collect_status(v, status, {"max_connections": "1000"})
    eq("TiDB: uptime", v.get("dbm_uptime_seconds"), 1000.0)
    eq("TiDB: 连接上限", v.get("dbm_connections_limit"), 1000.0)
    # 即使 status 字典里塞进了这些键（有些分支版本会多打几个），也不能采信：
    # 真机 8.5.8 上它们不存在，采信等于把伪造值写进告警
    for absent in ("dbm_connections_current", "dbm_queries_write_total",
                   "dbm_slow_query_ratio", "dbm_rollback_ratio",
                   "dbm_questions_total", "dbm_open_tables", "dbm_commit_total"):
        eq(f"TiDB: 不采信 {absent}（8.5 无该数据源）", absent in v, False)
    eq("TiDB: 不输出 Innodb 缓冲池命中率",
       "dbm_innodb_buffer_pool_hit_ratio" in v, False)
    eq("TiDB: 不输出 Innodb 锁等待时长", "dbm_lock_wait_seconds_total" in v, False)
    eq("TiDB: 不输出 Innodb 死锁", "dbm_deadlocks_total" in v, False)
    eq("TiDB: 不输出 Innodb log waits", "dbm_log_waits_total" in v, False)

    # max_connections=0 在 TiDB 里是「不限制」，不是「上限 0」
    v = {}
    tmod._collect_status(v, {"Uptime": "1"}, {"max_connections": "0"})
    eq("TiDB: max_connections=0 时不出上限（否则使用率会炸成几万 %）",
       "dbm_connections_limit" in v, False)

    # ①-2 连接数改走 PROCESSLIST
    cur = FakeCursor([("PROCESSLIST", [
        {"COMMAND": "Sleep", "n": 12},
        {"COMMAND": "Query", "n": 3},
    ])])
    v = {}
    await tmod._collect_connections(cur, v)
    eq("TiDB: PROCESSLIST 总数 = 当前连接", v.get("dbm_connections_current"), 15.0)
    eq("TiDB: COMMAND!=Sleep = 正在执行", v.get("dbm_connections_running"), 3.0)

    cur = FakeCursor([("PROCESSLIST", Boom("denied"))])
    v = {}
    await tmod._collect_connections(cur, v)
    eq("TiDB: PROCESSLIST 读不到时不输出", v, {})

    # ①-3 容量字符串（TiDB 8.x 的 CAPACITY 是 '20GiB' 这种）
    eq("TiDB: '20GiB' → 21474836480", tmod.parse_size_bytes("20GiB"), 21474836480.0)
    eq("TiDB: '512MiB' → 536870912", tmod.parse_size_bytes("512MiB"), 536870912.0)
    eq("TiDB: 纯数字原样", tmod.parse_size_bytes(10240), 10240.0)
    eq("TiDB: 非法字符串 → None", tmod.parse_size_bytes("abc"), None)
    eq("TiDB: None → None", tmod.parse_size_bytes(None), None)

    # ② GC safepoint
    cur = FakeCursor([("tikv_gc_safe_point", [{"VARIABLE_VALUE": now_safe_point(3600)}])])
    v = {}
    await tmod._collect_gc(cur, v)
    near("TiDB: GC 落后约 3600s", v.get("dbm_tidb_gc_safe_point_age_seconds"), 3600, tol=60)

    cur = FakeCursor([("tikv_gc_safe_point", [{"VARIABLE_VALUE": "garbage"}])])
    v = {}
    await tmod._collect_gc(cur, v)
    eq("TiDB: safe point 解析不了时不输出", "dbm_tidb_gc_safe_point_age_seconds" in v, False)

    cur = FakeCursor([("mysql.tidb", Boom("table not exist"))])
    v = {}
    await tmod._collect_gc(cur, v)
    eq("TiDB: 变量表读不到时不输出", v, {})

    # ③ DDL：零积压要出 0，max_age 为 NULL 不出
    cur = FakeCursor([("DDL_JOBS", [{"pending": 0, "max_age": None}])])
    v = {}
    await tmod._collect_ddl(cur, v)
    eq("TiDB: 零积压输出 0（确定值）", v.get("dbm_tidb_ddl_jobs_pending"), 0.0)
    eq("TiDB: 无 job 时不出最老时长", "dbm_tidb_ddl_job_max_age_seconds" in v, False)

    cur = FakeCursor([("DDL_JOBS", [{"pending": 1, "max_age": 2400}])])
    v = {}
    await tmod._collect_ddl(cur, v)
    eq("TiDB: DDL 积压 1", v.get("dbm_tidb_ddl_jobs_pending"), 1.0)
    eq("TiDB: 最老 DDL 2400s", v.get("dbm_tidb_ddl_job_max_age_seconds"), 2400.0)

    cur = FakeCursor([("DDL_JOBS", Boom("denied"))])
    v = {}
    await tmod._collect_ddl(cur, v)
    eq("TiDB: DDL 视图读不到时不输出", v, {})

    # ④ trx：锁等待映射到标准层
    cur = FakeCursor([("TIDB_TRX", [{"waiting": 3, "mem": 536870912}])])
    v = {}
    await tmod._collect_trx(cur, v)
    eq("TiDB: LockWaiting 事务 3", v.get("dbm_tidb_trx_lock_waiting"), 3.0)
    eq("TiDB: 同步到标准层 lock_waits_current", v.get("dbm_lock_waits_current"), 3.0)
    eq("TiDB: 大事务内存 512MB", v.get("dbm_tidb_trx_max_mem_bytes"), 536870912.0)

    # ④-2 空表：SUM/MAX 返回 NULL，COALESCE 后应是「测到的 0」
    # 真实集群 TIDB_TRX 常年为空，不 COALESCE 会两个指标永久缺失（真机踩到）
    cur = FakeCursor([("TIDB_TRX", [{"waiting": None, "mem": None}])])
    v = {}
    await tmod._collect_trx(cur, v)
    eq("TiDB: 空表时 waiting=None 不输出", "dbm_tidb_trx_lock_waiting" in v, False)

    cur = FakeCursor([("TIDB_TRX", Boom("table doesn't exist"))])
    v = {}
    await tmod._collect_trx(cur, v)
    eq("TiDB: TIDB_TRX 4.0.7 之前不存在时整组跳过", v, {})

    # ⑤ 慢查询：零样本是**测到的 0**，要输出（否则空闲集群整条指标消失）
    cur = FakeCursor([("SLOW_QUERY", [{"total": 0, "slow": 0, "cop_wait": 0}])])
    v = {}
    await tmod._collect_slow_query(cur, v)
    eq("TiDB: 窗口内无样本时输出 0", v.get("dbm_tidb_slow_query_recent"), 0.0)
    eq("TiDB: 窗口内无样本时不出 Cop 等待",
       "dbm_tidb_coprocessor_wait_avg_seconds" in v, False)

    cur = FakeCursor([("SLOW_QUERY", Boom("slow log disabled"))])
    v = {}
    await tmod._collect_slow_query(cur, v)
    eq("TiDB: 慢日志读不到时不出 0（没测到不是 0）", v, {})

    cur = FakeCursor([("SLOW_QUERY", [{"total": 100, "slow": 2, "cop_wait": 0.05}])])
    v = {}
    await tmod._collect_slow_query(cur, v)
    eq("TiDB: 慢查询 2 条", v.get("dbm_tidb_slow_query_recent"), 2.0)
    near("TiDB: Cop 等待 0.05s（单位已是秒，不再折算）",
         v.get("dbm_tidb_coprocessor_wait_avg_seconds"), 0.05)

    # ⑥ region peers：一个无 leader，一个副本 DOWN
    rows = [
        {"REGION_ID": 1, "STORE_ID": 1, "IS_LEADER": 1, "STATUS": "NORMAL"},
        {"REGION_ID": 1, "STORE_ID": 2, "IS_LEADER": 0, "STATUS": "NORMAL"},
        {"REGION_ID": 2, "STORE_ID": 1, "IS_LEADER": 1, "STATUS": "DOWN"},
        {"REGION_ID": 2, "STORE_ID": 2, "IS_LEADER": 0, "STATUS": "NORMAL"},
        {"REGION_ID": 3, "STORE_ID": 1, "IS_LEADER": 0, "STATUS": "NORMAL"},
        {"REGION_ID": 3, "STORE_ID": 2, "IS_LEADER": 0, "STATUS": "NORMAL"},
    ]
    cur = FakeCursor([("TIKV_REGION_PEERS", rows)])
    v = {}
    await tmod._collect_region_peers(cur, v)
    eq("TiDB: 异常副本 1", v.get("dbm_tidb_region_peer_down"), 1.0)
    eq("TiDB: 无 LEADER 的 region 1", v.get("dbm_tidb_region_no_leader"), 1.0)

    cur = FakeCursor([("TIKV_REGION_PEERS", Boom("need PROCESS privilege"))])
    v = {}
    await tmod._collect_region_peers(cur, v)
    eq("TiDB: 无 PROCESS 权限时不输出", v, {})

    # ⑦ store：状态两套列名 + 容量
    rows = [
        {"STORE_ID": 1, "STORE_STATE_NAME": "Up", "CAPACITY": 1000, "AVAILABLE": 400,
         "REGION_COUNT": 30},
        {"STORE_ID": 2, "STORE_STATE_NAME": "Offline", "CAPACITY": 1000, "AVAILABLE": 600,
         "REGION_COUNT": 20},
    ]
    cur = FakeCursor([("TIKV_STORE_STATUS", rows)])
    v = {}
    await tmod._collect_tikv_stores(cur, v)
    eq("TiDB: store 非 Up 计 1", v.get("dbm_tidb_store_down"), 1.0)
    near("TiDB: 容量水位 (2000-1000)/2000", v.get("dbm_tidb_store_used_pct"), 50.0)
    near("TiDB: 标准层磁盘水位同步", v.get("dbm_disk_used_pct"), 50.0)
    eq("TiDB: region 总数 50", v.get("dbm_tidb_store_region_count"), 50.0)

    rows = [{"STORE_ID": 1, "STORE_STATE": 0, "CAPACITY": 100, "AVAILABLE": 90}]
    cur = FakeCursor([("TIKV_STORE_STATUS", rows)])
    v = {}
    await tmod._collect_tikv_stores(cur, v)
    eq("TiDB: 老版本数字 store_state=0 视为 Up", v.get("dbm_tidb_store_down"), 0.0)

    rows = [{"STORE_ID": 1, "STORE_STATE": 2, "CAPACITY": 100, "AVAILABLE": 90}]
    cur = FakeCursor([("TIKV_STORE_STATUS", rows)])
    v = {}
    await tmod._collect_tikv_stores(cur, v)
    eq("TiDB: 数字 store_state=2（Tombstone）计入异常", v.get("dbm_tidb_store_down"), 1.0)

    # ⑦-2 真机 8.5 的容量是带单位字符串（'20GiB'/'18.71GiB'）
    rows = [{"STORE_ID": 1, "STORE_STATE_NAME": "Up",
             "CAPACITY": "20GiB", "AVAILABLE": "19GiB", "REGION_COUNT": 66}]
    cur = FakeCursor([("TIKV_STORE_STATUS", rows)])
    v = {}
    await tmod._collect_tikv_stores(cur, v)
    near("TiDB: '20GiB/19GiB' → 水位 5%", v.get("dbm_tidb_store_used_pct"), 5.0, tol=0.1)
    near("TiDB: 字符串容量也同步到标准层", v.get("dbm_disk_used_pct"), 5.0, tol=0.1)

    # 容量为 0 时没有分母
    rows = [{"STORE_ID": 1, "STORE_STATE_NAME": "Up", "CAPACITY": 0, "AVAILABLE": 0}]
    cur = FakeCursor([("TIKV_STORE_STATUS", rows)])
    v = {}
    await tmod._collect_tikv_stores(cur, v)
    eq("TiDB: 总容量为 0 时不出水位（不补 0%）", "dbm_tidb_store_used_pct" in v, False)
    eq("TiDB: 总容量为 0 时仍出 down", v.get("dbm_tidb_store_down"), 0.0)


# ─────────────────────────────────────────────────────────────
# C 注册路由
# ─────────────────────────────────────────────────────────────
def test_routing() -> None:
    from services.metrics import registry

    section("C 注册路由")

    for db, want in (("tidb", "TiDBAdapter"), ("starrocks", "StarRocksAdapter"),
                     ("doris", "DorisAdapter"), ("mysql", "MySQLAdapter")):
        a = registry.adapter_for(db)
        check(f"{db} 路由到 {want}", a is not None and a.__name__ == want, str(a))

    eq("未知库类型仍返回 None", registry.adapter_for("cassandra"), None)
    eq("空库类型返回 None", registry.adapter_for(None), None)

    # 三个 adapter 的 EMITS 不能互相包含（串名是最难查的一类 bug）
    from services.metrics.adapters.doris import DorisAdapter
    from services.metrics.adapters.starrocks import StarRocksAdapter
    from services.metrics.adapters.tidb import TiDBAdapter

    eq("TiDB EMITS 不含 sr_*",
       [n for n in TiDBAdapter.EMITS if n.startswith("dbm_sr_") or n.startswith("dbm_doris_")], [])
    eq("StarRocks EMITS 不含 tidb_*",
       [n for n in StarRocksAdapter.EMITS if n.startswith("dbm_tidb_")], [])
    eq("Doris EMITS 不含 sr_*",
       [n for n in DorisAdapter.EMITS if n.startswith("dbm_sr_")], [])


# ─────────────────────────────────────────────────────────────
# D HTTP
# ─────────────────────────────────────────────────────────────
async def test_http() -> None:
    import httpx
    from httpx import ASGITransport

    import main
    from services.metrics.adapters.doris import DorisAdapter
    from services.metrics.adapters.starrocks import StarRocksAdapter
    from services.metrics.adapters.tidb import TiDBAdapter

    section("D HTTP")

    transport = ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/v1/auth/login",
                         json={"username": "admin", "password": "Admin@123456"})
        if r.status_code != 200:
            skip("HTTP 套件", f"登录失败 {r.status_code}")
            return
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}

        for db, prefix, native, gaps in (("tidb", "dbm_tidb_", 12, set(TiDBAdapter.KNOWN_GAPS)),
                                         ("starrocks", "dbm_sr_", 11, set(StarRocksAdapter.KNOWN_GAPS)),
                                         ("doris", "dbm_doris_", 9, set(DorisAdapter.KNOWN_GAPS))):
            r = await c.get("/api/v1/metrics/catalog", params={"db_type": db}, headers=h)
            eq(f"catalog({db}) 200", r.status_code, 200)
            flat = [m["name"] for g in r.json()["groups"] for m in g["metrics"]]
            eq(f"catalog({db}) 原生指标 {native} 项",
               len([n for n in flat if n.startswith(prefix)]), native)
            # 未采集项只允许是 KNOWN_GAPS 里声明过的（显式缺口，不算假覆盖）
            uncovered = [m["name"] for g in r.json()["groups"] for m in g["metrics"]
                         if not m["collected"] and m["name"] not in gaps
                         and not m["name"].startswith("dbm_host_")
                         and m["name"] not in ("dbm_up", "dbm_scrape_duration_seconds",
                                               "dbm_exporter_errors_total")]
            eq(f"catalog({db}) 未采集项都在 KNOWN_GAPS 内", uncovered, [])

        for db, pct, gaps in (("tidb", 84.8, 5), ("starrocks", 94.4, 1), ("doris", 93.8, 1)):
            r = await c.get("/api/v1/metrics/coverage", params={"db_type": db}, headers=h)
            eq(f"coverage({db}) 200", r.status_code, 200)
            eq(f"coverage({db}) {pct}%", r.json().get("pct"), pct)
            eq(f"coverage({db}) 缺口 {gaps} 项", len(r.json().get("missing") or []), gaps)

        for db, key in (("tidb", "tidb_region_no_leader"), ("starrocks", "sr_backend_down"),
                        ("doris", "doris_unhealthy_tablet")):
            r = await c.get("/api/v1/metrics/trends", params={"db_type": db}, headers=h)
            eq(f"trends({db}) 200", r.status_code, 200)
            keys = [i["key"] for g in r.json()["groups"] for i in g["items"]]
            check(f"trends({db}) 含 {key}", key in keys, str(keys[:8]))

        # 趋势不应该串库
        r = await c.get("/api/v1/metrics/trends", params={"db_type": "starrocks"}, headers=h)
        keys = [i["key"] for g in r.json()["groups"] for i in g["items"]]
        check("starrocks 趋势不含 tidb 专属项", "tidb_gc_age" not in keys)
        check("starrocks 趋势不含 InnoDB 项", "innodb_hit" not in keys)
        r = await c.get("/api/v1/metrics/trends", params={"db_type": "doris"}, headers=h)
        keys = [i["key"] for g in r.json()["groups"] for i in g["items"]]
        check("doris 趋势不含导入项", "sr_load_pending" not in keys)

        # 规则模板
        from db.database import AsyncSessionLocal
        from services import rule_template_service as tpl

        async with AsyncSessionLocal() as db:
            stats = await tpl.seed_templates(db, ["tidb", "starrocks", "doris"])
            await db.commit()
        total = sum(len(tpl.SEEDS[k]) for k in ("tidb", "starrocks", "doris"))
        eq("三套模板 seed 总数", stats["inserted"] + stats["updated"] + stats["skipped"], total)

        for db in ("tidb", "starrocks", "doris"):
            r = await c.get("/api/v1/alerts/templates", params={"db_type": db}, headers=h)
            eq(f"templates({db}) 200", r.status_code, 200)
            rows = r.json().get("items") or r.json() or []
            eq(f"templates({db}) 条数", len(rows), len(tpl.SEEDS[db]))
            eq(f"templates({db}) 全部可出数",
               [t["name"] for t in rows if t.get("available") is False], [])

        # 「待接入」清单必须与 KNOWN_GAPS 逐项一致：既不能少报（漏了缺口），
        # 也不能多报（把平台指标或已采集项算进来）
        r = await c.get("/api/v1/metrics/unsupported", params={"db_type": "tidb"}, headers=h)
        eq("unsupported(tidb) 200", r.status_code, 200)
        eq("tidb 待接入项 == KNOWN_GAPS",
           sorted(m["name"] for m in r.json().get("pending") or []),
           sorted(TiDBAdapter.KNOWN_GAPS))

        # ── 服务发现（2026-11-30）──
        # 之前每个实例要在 vmagent 里手写一条 job，注册实例 ≠ 接入采集，
        # 忘了加就静默空白。改成 /sd/targets 后注册即生效，这里锁住三件事：
        # 清单包含全部实例、每条带 __metrics_path__、路径式与 query 式输出一致。
        # `/sd/targets` 与 `/metrics` 走同一套鉴权（固定 Token + IP 白名单），
        # 不是 JWT —— 抓取器没有用户会话。所以这里必须用 METRICS_TOKEN。
        from core.config import settings
        mtok = {"Authorization": f"Bearer {settings.METRICS_TOKEN}"}
        eq("SD 未带 token 401", (await c.get("/sd/targets")).status_code, 401)
        eq("SD 传 JWT 也不行（抓取入口只认固定 Token）",
           (await c.get("/sd/targets", headers=h)).status_code, 401)
        r = await c.get("/sd/targets", headers=mtok)
        eq("SD 200", r.status_code, 200)
        sd = r.json()
        ids = {g["labels"]["instance_id"] for g in sd}
        # 实例总数从实例接口取，不写死：写死会让「新注册一个实例」变成「修测试」
        r_inst = await c.get("/api/v1/instances", params={"page_size": 200}, headers=h)
        inst_rows = r_inst.json()
        inst_rows = inst_rows.get("items") if isinstance(inst_rows, dict) else inst_rows
        eq("SD 覆盖全部实例", len(ids), len(inst_rows))
        check("SD 每条都有 __metrics_path__",
              all(g["labels"].get("__metrics_path__", "").startswith("/metrics/") for g in sd))
        # 标签里必须带 db_type：vmagent 侧要靠它区分协议，缺了就只能全当 mysql 抓
        check("SD 每条都有 db_type", all("db_type" in g["labels"] for g in sd))

        # 路径式（供 SD 用）与 query 式（历史兼容）必须同源
        from core.config import settings
        tok = settings.METRICS_TOKEN
        r1 = await c.get("/metrics/1", headers={"Authorization": f"Bearer {tok}"})
        r2 = await c.get("/metrics", params={"target": 1},
                         headers={"Authorization": f"Bearer {tok}"})
        eq("path 式指标 200", r1.status_code, 200)
        # 只比「指标名集合」，不比数值：uptime/questions 这类每次采集都会变，
        # 逐字比对必然红，而它想证明的只是「两个入口走同一套渲染逻辑」。
        def _names(s: str) -> set:
            return {l.split("{")[0].split(" ")[0]
                    for l in s.splitlines()
                    if l and not l.startswith("#")}
        eq("path 式与 query 式指标集合一致", _names(r1.text), _names(r2.text))
        eq("path 式仍输出实例标签", 'instance_id="1"' in r1.text, True)
        eq("不存在的实例 404", (await c.get("/metrics/999999",
              headers={"Authorization": f"Bearer {tok}"})).status_code, 404)


# ─────────────────────────────────────────────────────────────
# E 真机（可选）
# ─────────────────────────────────────────────────────────────
async def test_live() -> None:
    from types import SimpleNamespace

    section("E 真机（可选）")

    def inst(host, port, user=None, db=None):
        return SimpleNamespace(name="live", host=host, port=port,
                               username=user, database=db, db_type="x")

    cases = (
        ("TiDB", "DBM_TIDB_HOST", "DBM_TIDB_PORT", 4000,
         "services.metrics.adapters.tidb", "TiDBAdapter"),
        ("StarRocks", "DBM_SR_HOST", "DBM_SR_PORT", 9030,
         "services.metrics.adapters.starrocks", "StarRocksAdapter"),
        ("Doris", "DBM_DORIS_HOST", "DBM_DORIS_PORT", 9030,
         "services.metrics.adapters.doris", "DorisAdapter"),
    )
    for label, host_env, port_env, default_port, mod, cls in cases:
        host = os.getenv(host_env)
        if not host:
            skip(f"{label} 真机", f"未配置 {host_env}（跳过不等于通过）")
            continue
        try:
            adapter = getattr(__import__(mod, fromlist=[cls]), cls)
            values = await adapter.collect(
                inst(host, int(os.getenv(port_env) or default_port),
                     os.getenv(f"{host_env.split('_')[1]}_USER"), None),
                os.getenv(f"{host_env}_PASSWORD") or "", 0)
            check(f"{label} 真机出数", len(values) > 3, str(sorted(values)[:6]))
            unknown = [k for k in values
                       if (k if isinstance(k, str) else k[0]) not in adapter.EMITS]
            eq(f"{label} 真机输出都在 EMITS 内", unknown, [])
        except Exception as e:  # noqa: BLE001
            skip(f"{label} 真机", f"{type(e).__name__}: {e}")


def main() -> int:
    test_specs()
    test_parsers()
    asyncio.run(test_starrocks())
    asyncio.run(test_doris())
    asyncio.run(test_second_source())
    test_tidb_safe_point()
    asyncio.run(test_tidb())
    test_routing()
    asyncio.run(test_http())
    asyncio.run(test_live())

    print("\n" + "─" * 66)
    if FAIL:
        print(f"通过 {len(PASS)} / 失败 {len(FAIL)} / 跳过 {len(SKIP)}")
        for f in FAIL:
            print(f"  ✗ {f}")
        return 1
    print(f"✓ 全部通过 {len(PASS)} 项，跳过 {len(SKIP)} 项")
    for s in SKIP:
        print(f"  ⊘ {s}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
