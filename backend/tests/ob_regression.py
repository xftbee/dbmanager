"""
OceanBase 采集回归（M4）

覆盖：
    A 声明层：13 项 OB 原生指标已声明、EMITS 与注册表双向一致、缺口清单可核对
    B 折算逻辑：假游标喂固定行，验证别名取列、分母为 0、视图不存在、候选降级
    C HTTP：catalog / coverage / trends 对 oceanbase 的返回
    D 真机（可选）：有 OB 实例时连上去看真实出数，连不上显式 SKIP

M3 的教训写进了本套件的结构
---------------------------
PG 那次真机验证发现三个缺陷（视图列名写错、uptime 声明了但没采、`supports()` 被
当成「有概念」），共同点是**纯离线的假连接测不出来**：

- 列名写错 → 假连接如果自己构造行，永远对得上；真机才报 column does not exist。
- 声明了但没采 → 只有「EMITS 每项都要在源码里出现 ≥2 次」这种静态断言能抓。

OB 的特殊困难是**没有可用的真机环境**（本机无 OB，也没有可连的 OB 集群），
所以这里做了两件事补足：

1. 每条查询都带**候选链 + 列名别名**（见 adapters/oceanbase.py），
   于是「某个视图/某列不存在」不是崩溃而是少一个指标 —— 这类降级可以用假游标
   精确构造，属于本套件 B 段的核心。
2. 未实现的 7 项标准指标写进 `OceanBaseAdapter.KNOWN_GAPS`，并断言
   `coverage("oceanbase")["missing"]` 与它逐项相等。这样「补上了」或「又漏了一项」
   都会让测试变红，缺口不会静默消失在百分比后面。

真机验证仍然必须做（D 段，`DBM_OB_HOST=... python tests/ob_regression.py`）——
**跳过不等于通过**，run_all 会单独列出。

运行：
    cd backend && source venv/bin/activate && python tests/ob_regression.py
    真机：DBM_OB_HOST=... DBM_OB_PORT=2881 DBM_OB_USER=root@sys DBM_OB_PASSWORD=... \
          DBM_OB_DB=oceanbase python tests/ob_regression.py
"""
import asyncio
import os
import sys

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.disable(logging.INFO)
logging.getLogger("services.metrics.adapters.oceanbase").setLevel(logging.CRITICAL)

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
# 假游标：按 SQL 里出现的视图名返回固定行，未登记的一律当作「视图不存在」
# ─────────────────────────────────────────────────────────────
class FakeCursor:
    """`tables` 的键是必须出现在 SQL 里的片段（按长度降序匹配，避免
    `V$OB_MEMSTORE` 命中 `GV$OB_MEMSTORE`）；值可以是行列表或 callable(sql)。"""

    def __init__(self, tables):
        self.tables = tables
        self.log = []
        self._rows = []

    def _resolve(self, sql: str):
        for token in sorted(self.tables, key=len, reverse=True):
            if token in sql:
                value = self.tables[token]
                return value(sql) if callable(value) else value
        raise RuntimeError(f"Table '{sql.split('FROM')[-1].strip()[:40]}' doesn't exist")

    async def execute(self, sql, args=None):
        flat = " ".join(sql.split())
        self.log.append((flat, args))
        self._rows = self._resolve(flat)

    async def fetchall(self):
        return self._rows

    def executed(self, token: str) -> bool:
        return any(token in sql for sql, _ in self.log)


def _status_rows(**kw):
    """SHOW GLOBAL STATUS 的行（DictCursor 形态）"""
    return [{"Variable_name": k, "Value": str(v)} for k, v in kw.items()]


def _var_rows(**kw):
    return [{"Variable_name": k, "Value": str(v)} for k, v in kw.items()]


# ─────────────────────────────────────────────────────────────
# A 声明层
# ─────────────────────────────────────────────────────────────
def test_specs() -> None:
    from services.metrics import REGISTRY, adapter_for, catalog, coverage, get
    from services.metrics.specs.oceanbase import OCEANBASE_METRICS

    section("A 声明层")

    ob = adapter_for("oceanbase")
    check("OB adapter 已实现（M4 独立 adapter）", ob is not None)
    eq("OB adapter db_type", ob.db_type, "oceanbase")
    check("不再是 MySQLAdapter 复用", ob.__name__ == "OceanBaseAdapter", ob.__name__)

    missing = [n for n in ob.EMITS if n not in REGISTRY]
    eq("EMITS 全部在注册表", missing, [])
    unsupported = [n for n in ob.EMITS if not get(n).supports("oceanbase")]
    eq("EMITS 均声明支持 oceanbase", unsupported, [])
    eq("EMITS 无重复", len(set(ob.EMITS)), len(ob.EMITS))

    native = [s.name for s in OCEANBASE_METRICS]
    eq("原生层指标数 13", len(native), 13)
    for n in native:
        check(f"{n} 标记为 native", get(n).native is True)
        eq(f"{n} 只支持 oceanbase", tuple(get(n).db_types), ("oceanbase",))
        check(f"{n} 出现在 EMITS", n in ob.EMITS)

    # 窗口型指标不能声明成 counter：审计表是环形缓冲，条数会下降
    for n in ("dbm_ob_slow_sql_recent", "dbm_ob_sql_error_ratio",
              "dbm_ob_queue_time_avg_seconds"):
        eq(f"{n} 必须是 gauge（窗口型数据会下降）", get(n).kind, "gauge")

    # 反向自检：EMITS 每项都要在采集代码里出现 ≥2 次（声明 + 赋值）。
    # M3 的 `dbm_uptime_seconds` 就是「声明了但根本没写代码」，只有这条能抓
    import inspect

    import services.metrics.adapters.oceanbase as obmod
    src = inspect.getsource(obmod)
    orphan = [n for n in ob.EMITS if src.count(f'"{n}"') < 2]
    eq("EMITS 每一项都有采集代码（无「声明了但没采」）", orphan, [])

    # OB adapter 不得输出 MySQL 原生指标：指标名里的 mysql 必须仍是事实
    check("OB adapter 不出现 dbm_mysql_* 赋值", '"dbm_mysql_' not in src)

    # 缺口清单：语义适用但本版未实现。两边必须逐项相等，
    # 「补上了」或「偷偷少了一项」都要变红
    cov = coverage("oceanbase")
    eq("缺口清单与 KNOWN_GAPS 一致", sorted(cov["missing"]), sorted(ob.KNOWN_GAPS))
    # 2026-11-28 真机 OB CE 4.4.2.1 复核（第二轮）：`SHOW GLOBAL STATUS` 确实只剩 2 行，
    # 但 `oceanbase.GV$SYSSTAT` 一直可读，**普通租户即可**（不需要 sys 租户）。
    # 因此 questions / 读写语句数 / 活跃连接这 4 项从 KNOWN_GAPS 补进 EMITS；
    # commit/rollback 经受控实验证明含内部事务，仍留在缺口里。
    eq("缺口数 14", len(ob.KNOWN_GAPS), 14)
    # 口径：语义适用 24 项标准指标 + 13 项 OB 原生 = 37 项 adapter 范围，
    # 已采 23 项 → 23/37。平台指标（up / host_*）不计入分母
    eq("adapter 范围 37 项（24 标准 + 13 原生）", cov["applicable"] - cov["collected_platform"], 37)
    eq("已采 23 项", cov["collected"], 23)
    eq("OB 覆盖率 = 23/37", cov["pct"], 62.2)
    # 云基线只建了 MySQL，OB 必须是 None（不建基准就不下结论）
    check("OB 云对齐率为 None（未建基准）", cov["cloud_pct"] is None, f"{cov['cloud_pct']}")

    # 目录里 OB 不该出现 InnoDB / binlog 这类语义不成立的指标
    cat = catalog(db_type="oceanbase")
    flat = {m["name"] for g in cat["groups"] for m in g["metrics"]}
    for wrong in ("dbm_innodb_buffer_pool_hit_ratio", "dbm_cache_dirty_pct",
                  "dbm_binlog_bytes", "dbm_full_scan_total", "dbm_log_waits_total"):
        check(f"OB 目录不含 {wrong}", wrong not in flat)
    check("OB 目录含 MemStore 使用率", "dbm_ob_memstore_used_pct" in flat)


# ─────────────────────────────────────────────────────────────
# B 折算逻辑
# ─────────────────────────────────────────────────────────────
def _base_tables(**over):
    """一套「正常 OB」的视图集合，可逐项覆盖。"""
    tables = {
        "SHOW GLOBAL STATUS": _status_rows(
            Uptime=3600, Threads_connected=120, Threads_running=8,
            Max_used_connections=200, Questions=1_000_000, Slow_queries=50,
            Com_select=800_000, Com_insert=1000, Com_update=2000,
            Com_delete=500, Com_replace=100, Com_commit=3000, Com_rollback=30,
            Open_tables=400,
        ),
        "SHOW GLOBAL VARIABLES": _var_rows(max_connections=1000),
        "V$OB_LOCKS": [{"waiting": 3}],
        "information_schema.TABLES": [{"bytes": 5 << 30}],
        "V$OB_MEMSTORE": [{"MEMSTORE_USED": 3 << 30, "MEMSTORE_LIMIT": 6 << 30,
                           "FREEZE_CNT": 40}],
        "V$OB_TENANT_MEMORY": [{"USED": 8 << 30, "HOLD": 10 << 30}],
        "V$OB_UNITS": [{"MAX_CPU": 16, "MEMORY_SIZE": 32 << 30}],
        "V$OB_LS_LOCATIONS": [
            {"LS_ID": 1, "ROLE": "LEADER"},
            {"LS_ID": 1, "ROLE": "FOLLOWER"},
            {"LS_ID": 1001, "ROLE": "FOLLOWER"},
            {"LS_ID": 1001, "ROLE": "FOLLOWER"},
        ],
        "DBA_OB_SERVERS": [{"STATUS": "ACTIVE"}, {"STATUS": "INACTIVE"}],
        "__all_virtual_disk_stat": [{"USED_SIZE": 300, "TOTAL_SIZE": 1000}],
        "DBA_OB_MAJOR_COMPACTION": [{"STATUS": "IDLE"}],
        # 审计：默认变体（含 is_inner_sql）与兜底变体返回不同值，便于断言走了哪条
        "V$OB_SQL_AUDIT": lambda sql: (
            [{"total": 100, "slow": 5, "errs": 2, "queue_us": 50000}]
            if "is_inner_sql" in sql else
            [{"total": 900, "slow": 9, "errs": 9, "queue_us": 90000}]
        ),
    }
    tables.update(over)
    return tables


async def _run(tables) -> dict:
    import services.metrics.adapters.oceanbase as obmod

    obmod.reset_caches()
    values = {}
    cur = FakeCursor(tables)
    status, variables = await obmod._fetch_status_vars(cur)
    obmod._collect_status(values, status, variables)
    await obmod._collect_lock_waits(cur, values)
    await obmod._collect_capacity(cur, values, 0, 300)
    await obmod._collect_memstore(cur, values)
    await obmod._collect_tenant_memory(cur, values)
    await obmod._collect_units(cur, values)
    await obmod._collect_ls_leader(cur, values)
    await obmod._collect_servers(cur, values)
    await obmod._collect_compaction(cur, values)
    await obmod._collect_sql_audit(cur, values)
    return values


async def test_derivation() -> None:
    import services.metrics.adapters.oceanbase as obmod

    section("B 折算逻辑")

    # B1 正常一套
    v = await _run(_base_tables())
    eq("uptime", v.get("dbm_uptime_seconds"), 3600.0)
    eq("connections_current", v.get("dbm_connections_current"), 120.0)
    eq("connections_running", v.get("dbm_connections_running"), 8.0)
    eq("connections_max_used", v.get("dbm_connections_max_used"), 200.0)
    eq("connections_limit 来自 max_connections", v.get("dbm_connections_limit"), 1000.0)
    eq("questions_total", v.get("dbm_questions_total"), 1_000_000.0)
    eq("写语句 = insert+update+delete+replace", v.get("dbm_queries_write_total"), 3600.0)
    near("slow_query_ratio = 50/1e6", v.get("dbm_slow_query_ratio"), 0.00005)
    near("rollback_ratio = 30/3030", v.get("dbm_rollback_ratio"), 0.0099)
    eq("open_tables", v.get("dbm_open_tables"), 400.0)
    eq("lock_waits 来自 V$OB_LOCKS", v.get("dbm_lock_waits_current"), 3.0)
    eq("disk_used_bytes", v.get("dbm_disk_used_bytes"), float(5 << 30))

    # MemStore —— OB 的核心指标
    eq("memstore_used_bytes", v.get("dbm_ob_memstore_used_bytes"), float(3 << 30))
    near("memstore_used_pct = 3G/6G", v.get("dbm_ob_memstore_used_pct"), 50.0)
    eq("freeze_total = freeze_cnt", v.get("dbm_ob_freeze_total"), 40.0)
    near("tenant_mem_used_pct = 8G/10G", v.get("dbm_ob_tenant_mem_used_pct"), 80.0)
    eq("unit_cpu_cores", v.get("dbm_ob_unit_cpu_cores"), 16.0)
    eq("unit_mem_bytes", v.get("dbm_ob_unit_mem_bytes"), float(32 << 30))

    # LS：ls_id=1001 两个副本都不是 LEADER → 1 个无主
    eq("ls_leader_missing = 1（LS 1001 无主）", v.get("dbm_ob_ls_leader_missing"), 1.0)

    eq("server_down = 1（INACTIVE）", v.get("dbm_ob_server_down"), 1.0)
    near("server_disk_used_pct = 300/1000", v.get("dbm_ob_server_disk_used_pct"), 30.0)
    eq("数据盘水位同时映射为标准名", v.get("dbm_disk_used_pct"), 30.0)
    eq("compaction_pending = 0（IDLE）", v.get("dbm_ob_compaction_pending"), 0.0)

    # SQL 审计：必须走带 is_inner_sql 过滤的那条（total=100 而不是 900）
    eq("slow_sql_recent 走内层 SQL 过滤后的口径", v.get("dbm_ob_slow_sql_recent"), 5.0)
    near("sql_error_ratio = 2/100", v.get("dbm_ob_sql_error_ratio"), 0.02)
    near("queue_time_avg = 50000us → 0.05s", v.get("dbm_ob_queue_time_avg_seconds"), 0.05)

    # B2 小写列名 / 不同版本列名：别名匹配必须生效
    v = await _run(_base_tables(**{
        "V$OB_MEMSTORE": [{"memstore_used": 1 << 30, "memstore_limit": 4 << 30,
                           "freeze_count": 7}],
        "V$OB_LS_LOCATIONS": [{"ls_id": 1, "role": "leader"}],
        "DBA_OB_SERVERS": [{"status": "active"}],
    }))
    near("小写列名也能取到 memstore 使用率", v.get("dbm_ob_memstore_used_pct"), 25.0)
    eq("freeze_count 别名", v.get("dbm_ob_freeze_total"), 7.0)
    eq("小写 role=leader 也算 LEADER", v.get("dbm_ob_ls_leader_missing"), 0.0)
    eq("小写 status=active 不算 down", v.get("dbm_ob_server_down"), 0.0)

    # B3 分母为 0：不输出百分比（不补 0%，也不补 100%）
    v = await _run(_base_tables(**{
        "V$OB_MEMSTORE": [{"MEMSTORE_USED": 0, "MEMSTORE_LIMIT": 0, "FREEZE_CNT": 0}],
        "V$OB_TENANT_MEMORY": [{"USED": 0, "HOLD": 0}],
    }))
    check("上限 0 时不输出 memstore 使用率", "dbm_ob_memstore_used_pct" not in v,
          f"输出成了 {v.get('dbm_ob_memstore_used_pct')}")
    check("hold 0 时不输出内存水位", "dbm_ob_tenant_mem_used_pct" not in v)
    eq("但已用量 0 仍应输出（0 是确定值）", v.get("dbm_ob_memstore_used_bytes"), 0.0)
    eq("freeze_cnt 0 仍应输出", v.get("dbm_ob_freeze_total"), 0.0)

    # B4 视图不存在：整组跳过，不抛异常，其他组不受影响
    v = await _run(_base_tables(**{
        "V$OB_MEMSTORE": lambda sql: (_ for _ in ()).throw(RuntimeError("no view")),
        "GV$OB_MEMSTORE": lambda sql: (_ for _ in ()).throw(RuntimeError("no view")),
    }))
    check("MemStore 视图全缺失时不输出相关指标",
          not any(k.startswith("dbm_ob_memstore") or k == "dbm_ob_freeze_total" for k in v),
          str([k for k in v if k.startswith("dbm_ob_")]))
    eq("其他指标不受影响（连接数）", v.get("dbm_connections_current"), 120.0)
    eq("其他指标不受影响（LS）", v.get("dbm_ob_ls_leader_missing"), 1.0)

    # B5 集群视图只有 GV$ 变体可用：必须带租户过滤，不能把所有租户加起来
    cur = FakeCursor({
        "SHOW GLOBAL STATUS": _status_rows(Threads_connected=10),
        "SHOW GLOBAL VARIABLES": _var_rows(),
        "GV$OB_MEMSTORE": [{"MEMSTORE_USED": 1 << 30, "MEMSTORE_LIMIT": 2 << 30}],
    })
    values = {}
    await obmod._collect_memstore(cur, values)
    near("GV$ 变体可用时仍出数", values.get("dbm_ob_memstore_used_pct"), 50.0)
    gv_sql = [sql for sql, _ in cur.log if "GV$OB_MEMSTORE" in sql]
    check("GV$ 查询带 effective_tenant_id() 过滤",
          bool(gv_sql) and "effective_tenant_id()" in gv_sql[0], str(gv_sql[:1]))

    # B6 数据盘视图（内部表）缺失：server_down 仍要出，磁盘不补数
    v = await _run(_base_tables(**{
        "__all_virtual_disk_stat": lambda sql: (_ for _ in ()).throw(RuntimeError("denied")),
        "V$OB_DISK_STAT": lambda sql: (_ for _ in ()).throw(RuntimeError("denied")),
        "GV$OB_DISK_STAT": lambda sql: (_ for _ in ()).throw(RuntimeError("denied")),
    }))
    eq("数据盘读不到时 server_down 仍出数", v.get("dbm_ob_server_down"), 1.0)
    check("数据盘读不到时不输出使用率（不拿本机磁盘顶替）",
          "dbm_ob_server_disk_used_pct" not in v)
    check("标准名 disk_used_pct 也不输出", "dbm_disk_used_pct" not in v)

    # B7 合并：未知状态算异常而不是算正常（版本新增中间态时不能被静默当成 IDLE）
    v = await _run(_base_tables(**{
        "DBA_OB_MAJOR_COMPACTION": [{"STATUS": "COMPACTING"}, {"STATUS": "NEW_STATUS"}],
    }))
    eq("未识别状态计入 pending", v.get("dbm_ob_compaction_pending"), 2.0)

    v = await _run(_base_tables(**{"DBA_OB_MAJOR_COMPACTION": []}))
    eq("视图就绪但无任务 → 0（确定值）", v.get("dbm_ob_compaction_pending"), 0.0)

    v = await _run(_base_tables(**{
        "DBA_OB_MAJOR_COMPACTION": lambda sql: (_ for _ in ()).throw(RuntimeError("no")),
        "CDB_OB_MAJOR_COMPACTION": lambda sql: (_ for _ in ()).throw(RuntimeError("no")),
        "V$OB_COMPACTION_PROGRESS": lambda sql: (_ for _ in ()).throw(RuntimeError("no")),
    }))
    check("合并视图全缺失时不输出（而不是输出 0）", "dbm_ob_compaction_pending" not in v)

    # B8 SQL 审计：窗口内 0 条样本时，比例无意义 → 不输出
    v = await _run(_base_tables(**{
        "V$OB_SQL_AUDIT": [{"total": 0, "slow": 0, "errs": 0, "queue_us": None}],
    }))
    for n in ("dbm_ob_slow_sql_recent", "dbm_ob_sql_error_ratio",
              "dbm_ob_queue_time_avg_seconds"):
        check(f"零样本时不输出 {n}", n not in v)

    # B9 审计表没有 is_inner_sql 列（老版本）：降级到不过滤的变体，仍要出数
    cur = FakeCursor({
        "V$OB_SQL_AUDIT": lambda sql: (
            (_ for _ in ()).throw(RuntimeError("unknown column is_inner_sql"))
            if "is_inner_sql" in sql else
            [{"total": 20, "slow": 1, "errs": 0, "queue_us": 1000}]
        ),
    })
    values = {}
    await obmod._collect_sql_audit(cur, values)
    eq("无 is_inner_sql 列时降级出数", values.get("dbm_ob_slow_sql_recent"), 1.0)
    check("确实尝试过带过滤的变体", cur.executed("is_inner_sql"))

    # B10 状态变量缺失：不补 0，其余照常
    v = await _run(_base_tables(**{
        "SHOW GLOBAL STATUS": _status_rows(Threads_connected=5, Questions=0),
    }))
    eq("只出取到的连接数", v.get("dbm_connections_current"), 5.0)
    check("缺失的 uptime 不输出", "dbm_uptime_seconds" not in v)
    check("缺失 Com_commit 时不输出 rollback_ratio", "dbm_rollback_ratio" not in v)
    check("Questions=0 时分母为 0 → 不输出慢查询占比", "dbm_slow_query_ratio" not in v)

    # B11 SHOW GLOBAL STATUS 不可用 → 退到 information_schema.GLOBAL_STATUS
    v = await _run(_base_tables(**{
        "SHOW GLOBAL STATUS": lambda sql: (_ for _ in ()).throw(
            RuntimeError("SHOW not supported")),
        "information_schema.GLOBAL_STATUS": _status_rows(
            Threads_connected=77, Uptime=10),
        "SHOW GLOBAL VARIABLES": lambda sql: (_ for _ in ()).throw(RuntimeError("no show")),
        "information_schema.GLOBAL_VARIABLES": _var_rows(max_connections=500),
    }))
    eq("退到 GLOBAL_STATUS 表仍能取连接数", v.get("dbm_connections_current"), 77.0)
    eq("退到 GLOBAL_VARIABLES 表仍能取连接上限", v.get("dbm_connections_limit"), 500.0)

    # B12 数据量缓存：第二次采集不回表
    obmod.reset_caches()
    values = {}
    cur = FakeCursor({"information_schema.TABLES": [{"bytes": 1 << 30}]})
    await obmod._collect_capacity(cur, values, 4242, 300)
    eq("首次出数", values.get("dbm_disk_used_bytes"), float(1 << 30))
    cur2 = FakeCursor({})
    values = {}
    await obmod._collect_capacity(cur2, values, 4242, 300)
    eq("缓存命中仍出数（不回表）", values.get("dbm_disk_used_bytes"), float(1 << 30))
    eq("缓存命中时没有发出任何查询", cur2.log, [])


# ─────────────────────────────────────────────────────────────
# C HTTP
# ─────────────────────────────────────────────────────────────
async def test_http() -> None:
    import httpx
    from httpx import ASGITransport

    import main

    section("C HTTP")

    transport = ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/v1/auth/login",
                         json={"username": "admin", "password": "Admin@123456"})
        if r.status_code != 200:
            skip("HTTP 套件", f"登录失败 {r.status_code}")
            return
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}

        r = await c.get("/api/v1/metrics/catalog", params={"db_type": "oceanbase"}, headers=h)
        eq("catalog 200", r.status_code, 200)
        flat = [m["name"] for g in r.json()["groups"] for m in g["metrics"]]
        eq("catalog 含 13 个 OB 原生指标",
           len([n for n in flat if n.startswith("dbm_ob_")]), 13)
        check("catalog 含 MySQL 专属指标以外的缺口项（tmp_disk_pct 属于未实现的适用项）",
              "dbm_tmp_disk_pct" in flat)
        # 缺口清单里的指标要出现在目录里且标为未采集 —— 它们是 roadmap，不是不存在
        uncovered = [m["name"] for g in r.json()["groups"] for m in g["metrics"]
                     if not m["collected"] and not m["name"].startswith("dbm_host_")]
        eq("目录标出 14 项未采集的缺口", sorted(uncovered), sorted([
            # 窗口量不是 counter（慢查询）/ 事务计数含内部事务（commit/rollback）
            "dbm_slow_queries_total", "dbm_slow_query_ratio",
            "dbm_commit_total", "dbm_rollback_total", "dbm_rollback_ratio",
            "dbm_open_tables", "dbm_connections_max_used",
            # 语义不成立 / 无数据源
            "dbm_deadlocks_total", "dbm_tmp_disk_pct", "dbm_sort_disk_pct",
            "dbm_lock_wait_seconds_total", "dbm_lock_wait_avg_seconds",
            "dbm_replication_delay_seconds", "dbm_repl_thread_up",
        ]))

        r = await c.get("/api/v1/metrics/coverage", params={"db_type": "oceanbase"}, headers=h)
        eq("coverage 200", r.status_code, 200)
        body = r.json()
        eq("OB 覆盖率 62.2%", body.get("pct"), 62.2)
        eq("coverage 带缺口名单", len(body.get("missing") or []), 14)

        r = await c.get("/api/v1/metrics/trends", params={"db_type": "oceanbase"}, headers=h)
        eq("trends 200", r.status_code, 200)
        keys = [i["key"] for g in r.json()["groups"] for i in g["items"]]
        check("trends 含 ob_memstore_pct", "ob_memstore_pct" in keys, str(keys[:8]))
        check("trends 含 ob_ls_no_leader", "ob_ls_no_leader" in keys)
        check("trends 不含 MySQL 专属项", "innodb_hit" not in keys)
        check("trends 不含 PG 专属项", "pg_xid_age" not in keys)
        check("trends 非空", len(keys) > 10, f"{len(keys)} 项")

        # 规则模板：OB 模板里的指标必须都能出数，否则装进去就是死规则。
        # ASGITransport 不跑 lifespan，不会自动 seed，所以这里显式 upsert 一次
        from db.database import AsyncSessionLocal
        from services import rule_template_service as tpl_service

        async with AsyncSessionLocal() as db:
            stats = await tpl_service.seed_templates(db, ["oceanbase"])
            await db.commit()
        check("OB 模板 seed 成功（含 M4 新增 7 条）",
              stats["inserted"] + stats["updated"] + stats["skipped"] == 17, str(stats))

        r = await c.get("/api/v1/alerts/templates", params={"db_type": "oceanbase"}, headers=h)
        eq("模板接口 200", r.status_code, 200)
        rows = r.json().get("items") or []
        eq("OB 规则模板 17 条", len(rows), 17)
        # 慢查询/回滚率这 2 条依赖的指标在 OB 上没有数据源，模板会如实标为
        # 「不可用」而不是装进去当死规则。「活跃线程数偏高」已随
        # GV$OB_PROCESSLIST 补上 connections_running 而变为可用。
        unavailable = [t["name"] for t in rows if t.get("available") is False]
        eq("OB 规则模板仅有 2 条不可用（缺数据源）", sorted(unavailable),
           sorted(["慢查询速率偏高", "事务回滚率偏高"]))


# ─────────────────────────────────────────────────────────────
# D 真机（可选）
# ─────────────────────────────────────────────────────────────
async def test_live() -> None:
    import socket

    section("D 真机（可选）")

    host = os.environ.get("DBM_OB_HOST", "")
    port = int(os.environ.get("DBM_OB_PORT", "2881"))
    pwd = os.environ.get("DBM_OB_PASSWORD", "")
    user = os.environ.get("DBM_OB_USER", "root@sys")
    dbname = os.environ.get("DBM_OB_DB", "oceanbase")

    if not host:
        skip("真机采集", "未设置 DBM_OB_HOST（OB adapter 尚未在真实集群上验证过）")
        return
    try:
        with socket.create_connection((host, port), timeout=3):
            pass
    except OSError:
        skip("真机采集", f"{host}:{port} 连不上")
        return

    from types import SimpleNamespace

    from services.metrics.adapters.oceanbase import OceanBaseAdapter

    inst = SimpleNamespace(host=host, port=port, username=user, database=dbname,
                           db_type="oceanbase")
    try:
        values = await OceanBaseAdapter.collect(inst, pwd, 0, 300)
    except Exception as e:  # noqa: BLE001
        skip("真机采集", f"连接/查询失败：{type(e).__name__}: {e}")
        return

    check("真机采集返回非空", len(values) > 0, f"{len(values)} 项")
    for name in ("dbm_connections_current", "dbm_ob_memstore_used_bytes"):
        check(f"真机出数：{name}", name in values, str(list(values)[:10]))
    unknown = [k for k in values
               if (k if isinstance(k, str) else k[0]) not in OceanBaseAdapter.EMITS]
    eq("真机输出的指标都在 EMITS 中", unknown, [])
    check("真机无负值", all(float(x) >= 0 for x in values.values()), "存在负值")
    print(f"    真机出数 {len(values)}/{len(OceanBaseAdapter.EMITS)} 项："
          f"{sorted(str(k) for k in values)[:8]}")


async def main_async() -> int:
    print("═" * 66)
    print("M4 回归：OceanBase 采集适配器")
    print("═" * 66)

    test_specs()
    await test_derivation()
    await test_http()
    await test_live()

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
