"""
PostgreSQL 采集回归（M3）

覆盖：
    A 声明层：PG 原生指标已声明、EMITS 与注册表一致、目录/趋势按库类型正确过滤
    B 折算逻辑：用假连接喂固定行，验证比值口径、缺值不输出、备库延迟不误报
    C HTTP：catalog / coverage / trends 对 postgresql 的返回
    D 真机（可选）：有 PG 实例时连上去看真实出数，连不上显式 SKIP

为什么用假连接而不是等真机
--------------------------
PG 的这些坑都是**纯折算**问题，与数据库里真实有什么数据无关：

- `blks_hit=0, blks_read=0`（刚启动、无访问）时 `hit/(hit+read)` 分母为 0。
  若补 0 再算，会得到「命中率 0%」或「100%」这种看起来正常的假数 ——
  M1 在 MySQL 上正是这么踩的（StarRocks 命中率恒 100%）。
- 备库长时间无新事务时 `pg_last_xact_replay_timestamp()` 是「很久以前」，
  直接算 `now() - ts` 会报「延迟 3 小时」，而字节差其实是 0。
- `pg_stat_wal` 在 PG13 及以下不存在，`pg_stat_statements` 未 preload 时查询报错。

这三条都能用假连接精确构造，比装一套 PG 稳定得多。真机验证放在 D，
没有实例时 SKIP（**跳过不等于通过**，run_all 会单独列出）。

运行：
    cd backend && source venv/bin/activate && python tests/pg_regression.py
"""
import asyncio
import os
import sys

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.disable(logging.INFO)
# 假连接故意让部分查询抛错（模拟扩展缺失），exporter / adapter 会打 debug 日志，
# 不影响结果，但会让 run_all 摘要抓到无关行
logging.getLogger("services.metrics.adapters.postgresql").setLevel(logging.CRITICAL)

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
# 假连接：按 SQL 关键字返回固定行，可精确构造边界
# ─────────────────────────────────────────────────────────────
class FakeConn:
    def __init__(self, db_row=None, act_row=None, settings=None, locks=0,
                 xid=0, wal=None, in_recovery=False, repl=None, standby=None,
                 db_size=0, data_dir=None, pgss=None, pgss_ok=False,
                 idx_row=None, uptime=0.0):
        self.db_row = db_row
        self.idx_row = idx_row
        self.uptime = uptime
        self.act_row = act_row
        self.settings = settings or {}
        self.locks = locks
        self.xid = xid
        self.wal = wal                 # None 表示模拟「视图不存在」
        self.in_recovery = in_recovery
        self.repl = repl               # 主库 pg_stat_replication 行
        self.standby = standby         # 备库行
        self.db_size = db_size
        self.data_dir = data_dir
        self.pgss = pgss
        self.pgss_ok = pgss_ok
        self.queries = []

    async def fetchrow(self, sql, *args):
        self.queries.append(sql.strip().split("\n")[0][:40])
        s = " ".join(sql.split())
        if "pg_stat_database" in s and "xact_commit" in s:
            return self.db_row
        if "pg_statio_all_indexes" in s:
            return self.idx_row
        if "pg_stat_activity" in s:
            return self.act_row
        if "pg_stat_replication" in s:
            return self.repl
        if "pg_last_xact_replay_timestamp" in s:
            return self.standby
        if "pg_stat_statements" in s:
            # 哨兵 "raise"：扩展已创建但未 preload，查询会报错 —— 这是真实环境最常见的情况
            if self.pgss == "raise" or not self.pgss_ok:
                raise RuntimeError("pg_stat_statements must be loaded via shared_preload_libraries")
            return self.pgss
        raise AssertionError(f"未预期的 fetchrow: {s[:60]}")

    async def fetchval(self, sql, *args):
        self.queries.append(sql.strip().split("\n")[0][:40])
        s = " ".join(sql.split())
        if "pg_is_in_recovery" in s:
            return self.in_recovery
        if "pg_locks" in s:
            return self.locks
        if "age(datfrozenxid)" in s:
            return self.xid
        if "pg_stat_wal" in s:
            if self.wal is None:
                raise RuntimeError('relation "pg_stat_wal" does not exist')
            return self.wal
        if "pg_postmaster_start_time" in s:
            return self.uptime
        if "pg_database_size" in s:
            return self.db_size
        if "data_directory" in s:
            return self.data_dir
        if "pg_get_wal_replay_pause_state" in s:
            return "not paused"
        if "pg_extension" in s:
            return self.pgss_ok
        raise AssertionError(f"未预期的 fetchval: {s[:60]}")

    async def fetch(self, sql, *args):
        if "pg_settings" in " ".join(sql.split()):
            return [{"name": k, "setting": str(v)} for k, v in self.settings.items()]
        return []

    async def close(self):
        return None


def _db_row(commit=1000, rollback=10, hit=900, read=100, temp=1024, deadlocks=0):
    """pg_stat_database 聚合行 —— 注意这里**没有** idx_blks_*。

    真机上 `pg_stat_database` 没有 `idx_blks_hit` 列，索引命中率来自
    `pg_statio_all_indexes`；如果假连接把两类字段塞进同一行，就永远测不出
    「SQL 写错视图」这类问题（2026-11-24 就是这么漏到真机上才发现的）。
    """
    return {"commit": commit, "rollback": rollback, "hit": hit, "read": read,
            "temp_bytes": temp, "deadlocks": deadlocks}


def _idx_row(idx_hit=400, idx_read=100):
    return {"idx_hit": idx_hit, "idx_read": idx_read}


def _act_row(total=10, active=2, idle_in_tx=0, long_tx=0):
    return {"total": total, "active": active, "idle_in_tx": idle_in_tx, "long_tx": long_tx}


# ─────────────────────────────────────────────────────────────
# A 声明层
# ─────────────────────────────────────────────────────────────
def test_specs() -> None:
    from services.metrics import REGISTRY, adapter_for, catalog, coverage, get
    from services.metrics.specs.postgresql import POSTGRESQL_METRICS

    section("A 声明层")

    pg = adapter_for("postgresql")
    check("PG adapter 已实现", pg is not None)
    eq("PG adapter db_type", pg.db_type, "postgresql")

    missing = [n for n in pg.EMITS if n not in REGISTRY]
    eq("EMITS 全部在注册表", missing, [])
    unsupported = [n for n in pg.EMITS if not get(n).supports("postgresql")]
    eq("EMITS 均声明支持 postgresql", unsupported, [])
    eq("EMITS 无重复", len(set(pg.EMITS)), len(pg.EMITS))

    native = [s.name for s in POSTGRESQL_METRICS]
    eq("原生层指标数 7", len(native), 7)
    for n in native:
        check(f"{n} 标记为 native", get(n).native is True)
        eq(f"{n} 只支持 postgresql", tuple(get(n).db_types), ("postgresql",))
        check(f"{n} 出现在 EMITS", n in pg.EMITS)

    # 反向：注册表里声明支持 PG 的指标，adapter 要么采集要么是平台指标，
    # 不能出现「目录说支持、采集永远没有」的静默缺口
    cat = catalog(db_type="postgresql")
    flat = [m["name"] for g in cat["groups"] for m in g["metrics"]]
    platform = {"dbm_up", "dbm_scrape_duration_seconds", "dbm_exporter_errors_total"}
    platform |= {m for m in flat if m.startswith("dbm_host_")}
    gap = [m for m in flat if m not in pg.EMITS and m not in platform]
    eq("目录里 PG 适用的指标都在 EMITS 中（无静默缺口）", gap, [])

    # 反向自检：EMITS 里每一项都必须真的出现在采集代码里（至少出现两次：
    # 一次在 EMITS 声明，一次在赋值处）。少了这一步，`dbm_uptime_seconds`
    # 这种「声明了但根本没写采集代码」的指标会一直是绿的 —— 真机实测才暴露。
    import inspect

    import services.metrics.adapters.postgresql as pgmod
    src = inspect.getsource(pgmod)
    orphan = [n for n in pg.EMITS if src.count(f'"{n}"') < 2]
    eq("EMITS 每一项都有采集代码（无「声明了但没采」）", orphan, [])

    cov = coverage("postgresql")
    eq("PG 覆盖率 100%（声明与采集一致）", cov["pct"], 100.0)
    # 云基线只建了 MySQL，PG 必须是 None 而不是 0% 或 100%
    check("PG 云对齐率仍为 None（未建基准）", cov["cloud_pct"] is None, f"{cov['cloud_pct']}")


# ─────────────────────────────────────────────────────────────
# B 折算逻辑
# ─────────────────────────────────────────────────────────────
async def test_derivation() -> None:
    import services.metrics.adapters.postgresql as pgmod

    section("B 折算逻辑")

    # B1 正常一行
    values = {}
    await pgmod._collect_database(values, FakeConn(db_row=_db_row(), idx_row=_idx_row()))
    eq("upsert：commit", values.get("dbm_commit_total"), 1000.0)
    eq("upsert：rollback", values.get("dbm_rollback_total"), 10.0)
    # 声明层 unit="ratio" 就是 0~1；换算成百分比是 promql 的事（`* 100`）。
    # 曾经这里断言 0.99（adapter 自己乘了 100），把双重换算固化成了「正确」。
    near("rollback_ratio = 10/(1000+10)（0~1，不乘 100）",
         values.get("dbm_rollback_ratio"), 0.009901, 0.0001)
    near("cache_hit_ratio = 900/1000", values.get("dbm_cache_hit_ratio"), 0.9)
    near("index_hit_ratio = 400/500", values.get("dbm_pg_index_hit_ratio"), 0.8)
    eq("deadlocks", values.get("dbm_deadlocks_total"), 0.0)
    eq("temp_bytes", values.get("dbm_pg_temp_bytes_total"), 1024.0)

    # B2 分母为 0：必须不输出，而不是输出 1.0 / 0.0
    values = {}
    await pgmod._collect_database(values, FakeConn(
        db_row=_db_row(hit=0, read=0, commit=0, rollback=0),
        idx_row=_idx_row(idx_hit=0, idx_read=0)))
    check("空库不输出 cache_hit_ratio（分母 0）", "dbm_cache_hit_ratio" not in values,
          f"输出成了 {values.get('dbm_cache_hit_ratio')}")
    check("空库不输出 index_hit_ratio", "dbm_pg_index_hit_ratio" not in values)
    check("空事务不输出 rollback_ratio", "dbm_rollback_ratio" not in values)

    # B3 NULL 字段：不输出该指标，其他照常
    values = {}
    await pgmod._collect_database(values, FakeConn(db_row=_db_row(deadlocks=None, temp=None)))
    check("deadlocks 为 NULL 时不输出", "dbm_deadlocks_total" not in values)
    check("temp 为 NULL 时不输出", "dbm_pg_temp_bytes_total" not in values)
    eq("其他指标不受影响", values.get("dbm_commit_total"), 1000.0)

    # B4 查询失败：整体跳过，不抛
    class Boom(FakeConn):
        async def fetchrow(self, sql, *args):
            raise RuntimeError("view 不存在")
    values = {}
    await pgmod._collect_database(values, Boom())
    eq("pg_stat_database 失败时返回空集而不抛", values, {})

    # B5 会话
    values = {}
    await pgmod._collect_activity(values, FakeConn(
        act_row=_act_row(total=42, active=7, idle_in_tx=3, long_tx=1), locks=5))
    eq("connections_current", values.get("dbm_connections_current"), 42.0)
    eq("connections_running", values.get("dbm_connections_running"), 7.0)
    eq("idle_in_transaction", values.get("dbm_pg_idle_in_transaction"), 3.0)
    eq("long_transactions", values.get("dbm_pg_long_transactions"), 1.0)
    eq("lock_waits_current", values.get("dbm_lock_waits_current"), 5.0)

    # B6 参数 / uptime / 慢查询阈值
    values = {}
    slow_ms = await pgmod._collect_settings(values, FakeConn(
        settings={"max_connections": 500, "log_min_duration_statement": -1}, uptime=3600))
    eq("connections_limit 来自 pg_settings", values.get("dbm_connections_limit"), 500.0)
    near("uptime 来自 postmaster 启动时间", values.get("dbm_uptime_seconds"), 3600.0)
    eq("log_min_duration_statement=-1（关闭日志）→ 回退默认 1000ms", slow_ms, 1000.0)

    # 库自己配了阈值就跟着库走：DBA 在库里调成 200ms，监控按 1000ms 统计，
    # 会出现「DBA 说慢查询很多、监控说没有」的口径冲突
    values = {}
    slow_ms = await pgmod._collect_settings(values, FakeConn(
        settings={"max_connections": 500, "log_min_duration_statement": 200}, uptime=0))
    eq("慢阈值跟随 log_min_duration_statement", slow_ms, 200.0)

    # 0 表示「记录全部语句」，不是一个有意义的慢阈值，不能拿来当过滤条件
    values = {}
    slow_ms = await pgmod._collect_settings(values, FakeConn(
        settings={"max_connections": 500, "log_min_duration_statement": 0}))
    eq("阈值 0（记录全部）→ 回退默认", slow_ms, 1000.0)

    # uptime 缺失（权限不足）时不能拖垮其他参数
    values = {}
    slow_ms = await pgmod._collect_settings(values, FakeConn(
        settings={"max_connections": 500, "log_min_duration_statement": 500}, uptime=None))
    eq("uptime 取不到时仍输出 connections_limit", values.get("dbm_connections_limit"), 500.0)
    check("uptime 取不到时不输出 uptime", "dbm_uptime_seconds" not in values)
    eq("uptime 缺失不影响慢阈值", slow_ms, 500.0)

    # B6b SQL 写错视图的回归：索引命中率必须来自 pg_statio_all_indexes。
    # pg_stat_database 任何版本都没有 idx_blks_* 列，写错就会整条查询报错，
    # 一次丢掉提交/回滚/死锁/缓存命中/临时文件 5 个指标（真机踩过）
    import inspect
    src = inspect.getsource(pgmod)
    db_sql = src[src.index("FROM pg_stat_database d"):][:400]
    check("pg_stat_database 查询不含 idx_blks_*", "idx_blks" not in db_sql, db_sql[:120])
    check("索引命中率走 pg_statio_all_indexes", "pg_statio_all_indexes" in src)
    # datallowconn / datistemplate 属于 pg_database，不是 pg_stat_database
    check("库过滤条件走 pg_database（不是 pg_stat_database）",
          "JOIN pg_database" in db_sql, db_sql[:160])

    # B7 扩展存在但未 preload：查询抛错 → 不输出，且把可用性缓存置为 False，
    #    避免每个采集周期都打一条同样的错误日志
    pgmod._pgss_cache.clear()
    values = {}
    await pgmod._collect_statements(values, FakeConn(pgss_ok=True, pgss="raise"), 999)
    eq("扩展未 preload 时不输出 questions_total", values, {})
    eq("失败后缓存为不可用", pgmod._pgss_cache.get(999, (0, True))[1], False)

    # B7b 查询返回 None（聚合行缺失）：不能抛 TypeError
    pgmod._pgss_cache.clear()

    class NoneRow(FakeConn):
        async def fetchval(self, sql, *args):
            if "pg_extension" in sql:
                return True
            return await super().fetchval(sql, *args)

        async def fetchrow(self, sql, *args):
            return None

    values = {}
    await pgmod._collect_statements(values, NoneRow(pgss_ok=True), 998)
    eq("返回 None 行时不崩溃也不输出", values, {})

    # B8 扩展可用且真的出数
    pgmod._pgss_cache.clear()
    values = {}
    await pgmod._collect_statements(
        values, NoneRow(pgss_ok=True), 1001)
    # NoneRow 的 fetchrow 恒为 None，这里换回带数据的假连接
    pgmod._pgss_cache.clear()

    class PgssConn(FakeConn):
        last_args = ()

        async def fetchval(self, sql, *args):
            if "pg_extension" in sql:
                return True
            return await super().fetchval(sql, *args)

        async def fetchrow(self, sql, *args):
            PgssConn.last_args = args
            return await super().fetchrow(sql, *args)

    values = {}
    await pgmod._collect_statements(
        values, PgssConn(pgss_ok=True, pgss={"calls": 1000, "slow": 5, "total_ms": 5000}), 1001)
    eq("questions_total = sum(calls)", values.get("dbm_questions_total"), 1000.0)
    eq("slow_queries_total", values.get("dbm_slow_queries_total"), 5.0)
    near("slow_query_ratio = 5/1000（0~1，不乘 100）",
         values.get("dbm_slow_query_ratio"), 0.005, 0.0001)
    eq("默认慢阈值随查询下发", PgssConn.last_args, (1000.0,))

    # 库自己配了阈值时要真的传到 SQL 参数里（只改返回值不传参 = 没生效）
    pgmod._pgss_cache.clear()
    values = {}
    await pgmod._collect_statements(
        values, PgssConn(pgss_ok=True, pgss={"calls": 10, "slow": 1, "total_ms": 900}), 1002,
        slow_ms=200.0)
    eq("自定义慢阈值传到查询参数", PgssConn.last_args, (200.0,))

    # B9 主库无下游：不输出延迟（而不是 0）
    values = {}
    await pgmod._collect_replication(values, FakeConn(
        in_recovery=False, repl={"streams": 0, "lag_s": None, "lag_bytes": None}))
    check("主库无下游时不输出延迟", "dbm_replication_delay_seconds" not in values)

    # B10 主库有下游且延迟为 0
    values = {}
    await pgmod._collect_replication(values, FakeConn(
        in_recovery=False, repl={"streams": 1, "lag_s": 0.0, "lag_bytes": 0.0}))
    eq("主库有下游且已追平 → 延迟 0", values.get("dbm_replication_delay_seconds"), 0.0)
    eq("lag_bytes 0", values.get("dbm_pg_repl_lag_bytes"), 0.0)

    # B11 备库空闲：pg_last_xact_replay_timestamp 很久以前，但字节差 0 → 不能报大延迟
    values = {}
    await pgmod._collect_replication(values, FakeConn(
        in_recovery=True,
        standby={"lag_s": 10800.0, "lag_bytes": 0.0, "receiver": 1}))
    eq("备库已追平时延迟归 0（防「延迟 3 小时」误报）",
       values.get("dbm_replication_delay_seconds"), 0.0)
    eq("备库 receiver 线程 up",
       values.get(("dbm_repl_thread_up", (("thread", "receiver"),))), 1.0)

    # B12 备库真落后
    values = {}
    await pgmod._collect_replication(values, FakeConn(
        in_recovery=True, standby={"lag_s": 30.0, "lag_bytes": 4096.0, "receiver": 1}))
    eq("备库真落后时延迟 30s", values.get("dbm_replication_delay_seconds"), 30.0)
    eq("lag_bytes 4096", values.get("dbm_pg_repl_lag_bytes"), 4096.0)

    # B13 xid age / WAL
    values = {}
    await pgmod._collect_native(values, FakeConn(xid=1_200_000_000, wal=1024))
    eq("xid_age", values.get("dbm_pg_xid_age"), 1_200_000_000.0)
    eq("wal_bytes_total", values.get("dbm_pg_wal_bytes_total"), 1024.0)

    values = {}
    await pgmod._collect_native(values, FakeConn(xid=100, wal=None))  # PG13 无 pg_stat_wal
    check("PG13 无 pg_stat_wal 时不输出", "dbm_pg_wal_bytes_total" not in values)
    eq("xid_age 不受影响", values.get("dbm_pg_xid_age"), 100.0)

    # B14 容量
    pgmod._dbsize_cache.clear()
    values = {}
    await pgmod._collect_disk(values, FakeConn(db_size=8 << 30), FakeConn(), 2001, 300)
    eq("disk_used_bytes", values.get("dbm_disk_used_bytes"), float(8 << 30))

    values = {}
    await pgmod._collect_disk(values, FakeConn(db_size=1), FakeConn(), 2001, 300)
    eq("缓存命中时仍输出（不回表）", values.get("dbm_disk_used_bytes"), float(8 << 30))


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

        r = await c.get("/api/v1/metrics/catalog", params={"db_type": "postgresql"}, headers=h)
        eq("catalog 200", r.status_code, 200)
        flat = [m["name"] for g in r.json()["groups"] for m in g["metrics"]]
        eq("catalog 含 7 个 PG 原生指标",
           len([n for n in flat if n.startswith("dbm_pg_")]), 7)
        check("catalog 不含 MySQL 专属指标", "dbm_tmp_disk_pct" not in flat, str(flat[:6]))

        r = await c.get("/api/v1/metrics/coverage", params={"db_type": "postgresql"}, headers=h)
        eq("coverage 200", r.status_code, 200)
        body = r.json()
        check("PG 覆盖率 > 0", (body.get("pct") or 0) > 0, str(body.get("pct")))

        r = await c.get("/api/v1/metrics/trends", params={"db_type": "postgresql"}, headers=h)
        eq("trends 200", r.status_code, 200)
        keys = [i["key"] for g in r.json()["groups"] for i in g["items"]]
        check("trends 含 pg_xid_age", "pg_xid_age" in keys, str(keys[:8]))
        check("trends 不含 MySQL 专属项", "innodb_hit" not in keys)
        check("trends 非空", len(keys) > 5, f"{len(keys)} 项")


# ─────────────────────────────────────────────────────────────
# D 真机（可选）
# ─────────────────────────────────────────────────────────────
async def test_live() -> None:
    import socket

    section("D 真机（可选）")

    host = os.environ.get("DBM_PG_HOST", "")
    port = int(os.environ.get("DBM_PG_PORT", "5432"))
    pwd = os.environ.get("DBM_PG_PASSWORD", "")
    user = os.environ.get("DBM_PG_USER", "postgres")
    dbname = os.environ.get("DBM_PG_DB", "postgres")

    if not host:
        skip("真机采集", "未设置 DBM_PG_HOST")
        return
    try:
        with socket.create_connection((host, port), timeout=3):
            pass
    except OSError:
        skip("真机采集", f"{host}:{port} 连不上")
        return

    from types import SimpleNamespace

    from services.metrics.adapters.postgresql import PostgreSQLAdapter

    inst = SimpleNamespace(host=host, port=port, username=user, database=dbname,
                           db_type="postgresql")
    try:
        values = await PostgreSQLAdapter.collect(inst, pwd, 0, 300)
    except Exception as e:  # noqa: BLE001
        skip("真机采集", f"连接/查询失败：{type(e).__name__}: {e}")
        return

    check("真机采集返回非空", len(values) > 0, f"{len(values)} 项")
    for name in ("dbm_commit_total", "dbm_connections_current", "dbm_connections_limit",
                 "dbm_pg_xid_age", "dbm_disk_used_bytes"):
        check(f"真机出数：{name}", name in values, str(list(values)[:8]))
    unknown = [k for k in values
               if (k if isinstance(k, str) else k[0]) not in PostgreSQLAdapter.EMITS]
    eq("真机输出的指标都在 EMITS 中", unknown, [])
    check("真机无负值",
          all(float(v) >= 0 for v in values.values()), "存在负值")


async def main_async() -> int:
    print("═" * 66)
    print("M3 回归：PostgreSQL 采集适配器")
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
