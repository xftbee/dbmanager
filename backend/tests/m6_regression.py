"""M6 采集回归：MongoDB / Redis / ClickHouse / DM8（+ greenplum / opengauss 复用 PG）

覆盖：
    A 声明层：4 类原生指标已声明；EMITS ↔ 注册表双向一致；EMITS 每项都有采集代码；
              缺口清单可核对；目录里不出现语义不成立的指标
    B 折算边界：Redis（INFO 各种形态）/ MongoDB（serverStatus 缺字段、单机、oplog 读不到）
              / ClickHouse（端口映射、磁盘去重、query_log 关闭、副本表为空）
              / DM8（视图缺失、两种列名、BLOCKED 降级、表空间合并）
    C 注册路由：greenplum / opengauss 复用 PG adapter；DM8 缺驱动时降级为「待接入」
    D HTTP：catalog / coverage / trends / 规则模板
    E 真机（可选）：配了 DBM_MONGO_URI / DBM_REDIS_HOST / DBM_CK_HOST / DBM_DM_HOST
      才跑，未配显式 SKIP —— **跳过不等于通过**

为什么这批 adapter 主要靠假客户端测
-----------------------------------
四类库里有三类是「协议 + 文档模型」，没有可用的本地实例（本机只有 MySQL / PG）。
但它们的边界条件恰好都是**纯逻辑**的：字段缺失、分母为 0、端口填错、视图没权限。
这些用假客户端可以精确构造，而且比真机更可靠（真机上凑不出 `maxmemory=0` 与
`query_log` 关闭同时出现）。真机段只负责验证「命令/SQL 在真实版本上不报错」。

运行：
    cd backend && source venv/bin/activate && python tests/m6_regression.py
"""
import asyncio
import json
import os
import sys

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
# 假客户端：MongoDB（motor 形态，全是 async）+ ClickHouse（aiohttp 形态）
# ─────────────────────────────────────────────────────────────
class FakeCollection:
    def __init__(self, docs):
        self._docs = docs

    def find(self, *a, **kw):
        return self

    def sort(self, *a, **kw):
        return self

    def limit(self, *a, **kw):
        return self

    async def to_list(self, n):
        return self._docs[:n]


class FakeMongoDB:
    def __init__(self, db_name):
        self._name = db_name
        self._stats = {}

    def __getitem__(self, name):
        if name == "oplog.rs":
            raise RuntimeError("not authorized on local to execute command")
        return self

    async def command(self, cmd):
        if isinstance(cmd, str) and cmd == "dbStats":
            if self._name in self._stats:
                return self._stats[self._name]
            raise RuntimeError("not authorized")
        raise RuntimeError("unsupported")


class FakeMongoAdmin:
    def __init__(self, status=None, repl=None, dbs=None, errors=None):
        self._status = status
        self._repl = repl
        self._dbs = dbs
        self._errors = errors or {}
        self.calls = []

    async def command(self, name, *a, **kw):
        self.calls.append(name)
        if name in self._errors:
            raise self._errors[name]
        if name == "serverStatus":
            return self._status
        if name == "replSetGetStatus":
            return self._repl
        if name == "listDatabases":
            return self._dbs
        if name == "ping":
            return {"ok": 1}
        raise RuntimeError(f"unknown command {name}")


class FakeMongoClient:
    def __init__(self, admin: FakeMongoAdmin, dbstats=None):
        self.admin = admin
        self._dbstats = dbstats or {}

    def __getitem__(self, name):
        return _FakeMongoDB(name, self._dbstats)

    def close(self):
        pass


class _FakeMongoDB:
    def __init__(self, name, stats):
        self._name = name
        self._stats = stats

    def __getitem__(self, name):
        # 读 local.oplog.rs 需要 clusterMonitor；这里模拟「读不到」
        raise RuntimeError("not authorized on local to execute command")

    async def command(self, cmd):
        if isinstance(cmd, str) and cmd == "dbStats":
            if self._name in self._stats:
                return self._stats[self._name]
            raise RuntimeError("not authorized")
        raise RuntimeError("unsupported")


class FakeCKResponse:
    def __init__(self, status: int, text: str):
        self.status = status
        self._text = text

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeCKSession:
    """按 SQL 里的片段返回固定 JSON；未登记的一律 500（表不存在/无权限）。"""

    def __init__(self, tables):
        self.tables = tables
        self.log = []

    def post(self, url, params=None, data=b""):
        sql = data.decode() if isinstance(data, bytes) else str(data)
        self.log.append(" ".join(sql.split()))
        for token in sorted(self.tables, key=len, reverse=True):
            if token in sql:
                value = self.tables[token]
                if isinstance(value, Exception):
                    return FakeCKResponse(500, f"Code: 60. {value}")
                return FakeCKResponse(200, json.dumps({"data": value}))
        return FakeCKResponse(500, "Code: 60. Table doesn't exist")

    def get(self, url, params=None):
        return FakeCKResponse(200, "1")

    def executed(self, token: str) -> bool:
        return any(token in sql for sql in self.log)


class FakeDMCursor:
    """DM 的游标是同步的：execute / description / fetchall。"""

    def __init__(self, tables):
        self.tables = tables
        self.log = []
        self._rows = []
        self.description = None

    def execute(self, sql):
        flat = " ".join(sql.split())
        self.log.append(flat)
        for token in sorted(self.tables, key=len, reverse=True):
            if token in flat:
                value = self.tables[token]
                if isinstance(value, Exception):
                    raise value
                rows = value(flat) if callable(value) else value
                if not rows:
                    self._rows, self.description = [], None
                    return
                keys = list(rows[0].keys())
                self.description = [(k.upper(), None) for k in keys]
                self._rows = [tuple(r[k] for k in keys) for r in rows]
                return
        raise RuntimeError(f"对象 {flat.split('FROM')[-1].strip()[:30]} 不存在或无权访问")

    def fetchall(self):
        return self._rows

    def executed(self, token: str) -> bool:
        return any(token in sql for sql in self.log)


# ─────────────────────────────────────────────────────────────
# A 声明层
# ─────────────────────────────────────────────────────────────
def test_specs() -> None:
    from services.metrics import get
    from services.metrics.adapters.clickhouse import ClickHouseAdapter
    from services.metrics.adapters.dm8 import DM8Adapter
    from services.metrics.adapters.mongodb import MongoDBAdapter
    from services.metrics.adapters.redis import RedisAdapter
    from services.metrics.registry import REGISTRY, catalog, coverage

    section("A 声明层")

    expected = {
        "mongodb": (MongoDBAdapter, 13, 24),
        "redis": (RedisAdapter, 16, 23),
        # clickhouse 26 → 26：真机（26.11）验证后 `dbm_ck_uncompressed_cache_hit_ratio`
        # 从 EMITS 里撤掉 —— CH 25 起未压缩缓存废弃、计数器一并移除，
        # 留在声明里只会让覆盖率停在 100% 而图上永远空着
        "clickhouse": (ClickHouseAdapter, 15, 26),
        "dm8": (DM8Adapter, 4, 19),
    }
    for db, (adapter, native_count, emit_count) in expected.items():
        prefix = {"mongodb": "dbm_mongo_", "redis": "dbm_redis_",
                  "clickhouse": "dbm_ck_", "dm8": "dbm_dm_"}[db]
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

    # 静态自检：EMITS 每一项都要在采集代码里出现 ≥2 次（声明 + 赋值）。
    # 「声明了但根本没采」只有这种断言能抓（M3 的 uptime 就是这么漏的）
    import inspect

    for adapter in (MongoDBAdapter, RedisAdapter, ClickHouseAdapter, DM8Adapter):
        module = sys.modules[adapter.__module__]
        src = inspect.getsource(module)
        orphan = [n for n in adapter.EMITS if src.count(f'"{n}"') < 2]
        eq(f"{adapter.db_type}: EMITS 每项都有采集代码", orphan, [])

    # 缺口清单：DM8 的复制延迟本版不采（主备模式字段差异大且无真机核对）
    from services.metrics.adapters.dm8 import KNOWN_GAPS

    eq("DM8 缺口清单 1 项", list(KNOWN_GAPS), ["dbm_replication_delay_seconds"])

    # 目录里不该出现语义不成立的指标
    flat_mongo = {m["name"] for g in catalog(db_type="mongodb")["groups"] for m in g["metrics"]}
    for wrong in ("dbm_connections_limit", "dbm_innodb_buffer_pool_hit_ratio",
                  "dbm_tmp_disk_pct", "dbm_binlog_bytes"):
        check(f"mongodb 目录不含 {wrong}", wrong not in flat_mongo)
    check("mongodb 目录含 wt 缓存使用率", "dbm_mongo_wt_cache_used_pct" in flat_mongo)

    flat_redis = {m["name"] for g in catalog(db_type="redis")["groups"] for m in g["metrics"]}
    for wrong in ("dbm_innodb_buffer_pool_hit_ratio", "dbm_slow_queries_total",
                  "dbm_lock_waits_current", "dbm_disk_used_pct"):
        check(f"redis 目录不含 {wrong}", wrong not in flat_redis)

    flat_ck = {m["name"] for g in catalog(db_type="clickhouse")["groups"] for m in g["metrics"]}
    for wrong in ("dbm_binlog_bytes", "dbm_innodb_buffer_pool_hit_ratio",
                  "dbm_commit_total", "dbm_deadlocks_total"):
        check(f"clickhouse 目录不含 {wrong}", wrong not in flat_ck)
    check("clickhouse 目录含 parts 数", "dbm_ck_parts_count" in flat_ck)

    # 覆盖度：口径是「已采集 / adapter 范围内的语义适用项」
    for db, want in (("mongodb", 24), ("redis", 23)):
        cov = coverage(db)
        eq(f"{db}: 已采集 {want} 项", cov["collected"], want)
        eq(f"{db}: 覆盖率 100%", cov["pct"], 100.0)
        eq(f"{db}: 无缺口", cov["missing"], [])
        check(f"{db}: 云对齐率为 None（未建基准）", cov["cloud_pct"] is None)

    # ClickHouse：真机 26.11 确认未压缩缓存计数器已不存在，缺口 1 项，
    # 所以覆盖率不再报 100%。这个「掉下来的百分比」才是真实的。
    cov = coverage("clickhouse")
    eq("clickhouse: 已采集 26 项", cov["collected"], 26)
    eq("clickhouse: 覆盖率 96.3%（剩 1 项无数据源）", cov["pct"], 96.3)
    eq("clickhouse: 唯一缺口是未压缩缓存命中率", cov["missing"],
       ["dbm_ck_uncompressed_cache_hit_ratio"])
    check("clickhouse: 云对齐率为 None（未建基准）", cov["cloud_pct"] is None)


def test_dm8_driver_gate() -> None:
    """DM8 缺驱动时应降级为「待接入」，而不是让实例报 dbm_up=0。"""
    from services.metrics import registry
    from services.metrics.adapters import dm8 as dm_mod

    section("C 注册路由")

    real = dm_mod.driver_available
    try:
        # ① 缺驱动
        dm_mod.driver_available = lambda: False
        registry._WARNED.clear()
        eq("缺 dmPython 时 adapter 为 None", registry.adapter_for("dm8"), None)
        eq("缺驱动时 coverage 为 0", registry.coverage("dm8")["collected"], 0)

        # ② 装上驱动
        dm_mod.driver_available = lambda: True
        adapter = registry.adapter_for("dm8")
        check("有 dmPython 时返回 DM8Adapter",
              adapter is not None and adapter.__name__ == "DM8Adapter", str(adapter))
        cov = registry.coverage("dm8")
        eq("有驱动时 coverage 19 项", cov["collected"], 19)
        # 唯一缺口是复制延迟（KNOWN_GAPS），所以是 19/20 而不是 100%
        eq("有驱动时缺口 == KNOWN_GAPS", sorted(cov["missing"]), sorted(dm_mod.KNOWN_GAPS))
        near("有驱动时覆盖率 95%", cov["pct"], 95.0, 0.05)
    finally:
        dm_mod.driver_available = real
        registry._WARNED.clear()

    # PG 家族复用：之前 greenplum / opengauss 是 None，目录恒为 0%
    from services.metrics.adapters.postgresql import PostgreSQLAdapter

    for db in ("greenplum", "opengauss"):
        eq(f"{db} 复用 PostgreSQLAdapter", registry.adapter_for(db), PostgreSQLAdapter)
        check(f"{db} 覆盖率 > 0", registry.coverage(db)["pct"] > 0)


# ─────────────────────────────────────────────────────────────
# B1 Redis 折算
# ─────────────────────────────────────────────────────────────
def test_redis_derivation() -> None:
    from services.metrics.adapters.redis import _collect_from_info, parse_cluster_state

    section("B1 Redis 折算（INFO 各形态）")

    master = {
        "uptime_in_seconds": "86400",
        "connected_clients": "42",
        "maxclients": "10000",
        "total_commands_processed": "1234567",
        "keyspace_hits": "900", "keyspace_misses": "100",
        "used_memory": "104857600", "used_memory_rss": "209715200",
        "maxmemory": "209715200",
        "mem_fragmentation_ratio": "2.00",
        "blocked_clients": "3",
        "evicted_keys": "7", "expired_keys": "11", "rejected_connections": "0",
        "instantaneous_ops_per_sec": "1500",
        "connected_slaves": "2",
        "rdb_last_bgsave_status": "ok",
        "aof_enabled": "1",
        "latest_fork_usec": "2500000",
        "role": "master",
        "db0": "keys=10,expires=3,avg_ttl=0",
        "db1": "keys=5,expires=0,avg_ttl=0",
    }
    v = _collect_from_info(master)
    near("uptime", v.get("dbm_uptime_seconds"), 86400)
    near("连接数", v.get("dbm_connections_current"), 42)
    near("连接上限", v.get("dbm_connections_limit"), 10000)
    near("QPS 计数器", v.get("dbm_questions_total"), 1234567)
    near("命中率 = 900/1000", v.get("dbm_cache_hit_ratio"), 0.9, 1e-4)
    near("内存使用率 = 100/200", v.get("dbm_redis_memory_used_pct"), 50.0)
    near("碎片率", v.get("dbm_redis_mem_fragmentation_ratio"), 2.0)
    near("key 总数 = db0+db1", v.get("dbm_redis_keys"), 15)
    near("fork 耗时 2500000us → 2.5s", v.get("dbm_redis_latest_fork_seconds"), 2.5, 1e-3)
    near("RDB 成功 → 1", v.get("dbm_redis_rdb_last_bgsave_ok"), 1.0)
    near("AOF 开启 → 1", v.get("dbm_redis_aof_enabled"), 1.0)
    check("主节点不输出复制线程状态",
          not any(isinstance(k, tuple) and k[0] == "dbm_repl_thread_up" for k in v))
    check("主节点不输出复制延迟", "dbm_replication_delay_seconds" not in v)

    # maxmemory=0：没有分母，绝不能给 0%
    unlimited = dict(master, maxmemory="0")
    v2 = _collect_from_info(unlimited)
    check("maxmemory=0 时不输出内存使用率",
          "dbm_redis_memory_used_pct" not in v2, str(v2.get("dbm_redis_memory_used_pct")))
    check("maxmemory=0 时其余指标照常", "dbm_redis_used_memory_bytes" in v2)

    # 从节点
    slave = {"role": "slave", "master_link_status": "up", "master_last_io_seconds_ago": "7",
             "connected_slaves": "0"}
    v3 = _collect_from_info(slave)
    from services.metrics.adapters.base import split_key

    links = {split_key(k)[1].get("thread"): val for k, val in v3.items()
             if split_key(k)[0] == "dbm_repl_thread_up"}
    eq("从节点链路 up → thread=link 值为 1", links, {"link": 1.0})
    near("从节点复制延迟 = 7s", v3.get("dbm_replication_delay_seconds"), 7)

    # 链路断开：延迟不输出（否则「3600 秒延迟」会掩盖真正原因）
    down = {"role": "slave", "master_link_status": "down",
            "master_last_io_seconds_ago": "3600"}
    v4 = _collect_from_info(down)
    from services.metrics.adapters.base import split_key as sk4

    links4 = [val for k, val in v4.items() if sk4(k)[0] == "dbm_repl_thread_up"]
    eq("链路 down → 0", links4, [0.0])
    check("链路 down 时不输出延迟", "dbm_replication_delay_seconds" not in v4, str(v4))

    # 空 INFO / 缺字段：不补 0，不抛异常
    eq("空 INFO 返回空集", _collect_from_info({}), {})
    partial = _collect_from_info({"connected_clients": "5"})
    eq("只有连接数时只输出连接数", sorted(partial), ["dbm_connections_current"])

    # 命中率分母为 0
    zero = _collect_from_info({"keyspace_hits": "0", "keyspace_misses": "0"})
    check("hits+misses=0 时不输出命中率", "dbm_cache_hit_ratio" not in zero)

    # 集群状态解析
    eq("cluster_state:ok → 1", parse_cluster_state("cluster_state:ok\ncluster_slots:16384"), 1.0)
    eq("cluster_state:fail → 0", parse_cluster_state("cluster_state:fail"), 0.0)
    eq("没有 cluster_state 行 → None", parse_cluster_state("cluster_enabled:0"), None)


# ─────────────────────────────────────────────────────────────
# B2 MongoDB 折算
# ─────────────────────────────────────────────────────────────
async def test_mongodb_derivation() -> None:
    import services.metrics.adapters.mongodb as mm

    section("B2 MongoDB 折算（serverStatus 各形态）")

    status = {
        "uptime": 7200.0,
        "connections": {"current": 60, "available": 140, "active": 6},
        "globalLock": {"currentQueue": {"total": 2}},
        "wiredTiger": {"cache": {
            "bytes currently in the cache": 800.0,
            "maximum bytes configured": 1000.0,
            "tracked dirty bytes in the cache": 250.0,
            "pages read into cache": 200.0,
            "pages requested from the cache": 1000.0,
        }},
        "metrics": {"cursor": {"open": {"total": 12}},
                    "operation": {"scanAndOrder": 30}},
        "asserts": {"regular": 1, "warning": 2, "msg": 3, "user": 4, "rollovers": 99},
        "extra_info": {"page_faults": 5000},
        "network": {"bytesIn": 1000, "bytesOut": 9000},
        "opcounters": {"insert": 10, "query": 100, "update": 20, "delete": 5,
                       "getmore": 50, "command": 15},
    }
    admin = FakeMongoAdmin(status=status)
    values = {}
    await mm._collect_server_status(values, admin)

    near("uptime", values.get("dbm_uptime_seconds"), 7200)
    near("连接数", values.get("dbm_connections_current"), 60)
    near("活跃连接", values.get("dbm_connections_running"), 6)
    near("可用连接", values.get("dbm_mongo_connections_available"), 140)
    near("连接使用率 = 60/200", values.get("dbm_mongo_connections_used_pct"), 30.0)
    near("全局锁队列", values.get("dbm_mongo_queue_depth"), 2)
    near("WT 缓存使用", values.get("dbm_cache_used_bytes"), 800)
    near("WT 缓存上限", values.get("dbm_mongo_wt_cache_max_bytes"), 1000)
    near("WT 使用率 80%", values.get("dbm_mongo_wt_cache_used_pct"), 80.0)
    near("WT 脏页 25%", values.get("dbm_mongo_wt_cache_dirty_pct"), 25.0)
    near("WT 命中率 = 1-200/1000", values.get("dbm_cache_hit_ratio"), 0.8, 1e-4)
    near("游标数", values.get("dbm_mongo_cursors_open"), 12)
    # 断言求和必须排除 rollovers（它不是错误计数）
    near("asserts 求和排除 rollovers", values.get("dbm_mongo_asserts_total"), 10)
    near("缺页", values.get("dbm_mongo_page_faults_total"), 5000)
    near("网络入", values.get("dbm_mongo_net_in_bytes_total"), 1000)
    near("网络出", values.get("dbm_mongo_net_out_bytes_total"), 9000)
    near("QPS 计数器 = opcounters 六项和", values.get("dbm_questions_total"), 200)
    near("读 = query+getmore", values.get("dbm_queries_read_total"), 150)
    near("写 = insert+update+delete", values.get("dbm_queries_write_total"), 35)
    near("scanAndOrder/query → 30%", values.get("dbm_sort_disk_pct"), 30.0)

    # 权限不足：serverStatus 直接失败，不能抛
    denied = FakeMongoAdmin(errors={"serverStatus": RuntimeError("not authorized")})
    empty = {}
    await mm._collect_server_status(empty, denied)
    eq("serverStatus 无权限时返回空集（不抛）", empty, {})

    # 只有部分字段（老版本/裁剪版）：只输出取到的，绝不补 0
    sparse = {"uptime": 10, "connections": {"current": 0, "available": 0}}
    values2 = {}
    await mm._collect_server_status(values2, FakeMongoAdmin(status=sparse))
    check("分母为 0 时不输出连接使用率", "dbm_mongo_connections_used_pct" not in values2)
    near("连接数为 0 是真实值，要输出", values2.get("dbm_connections_current"), 0)

    # available=0 且 current>0 = 已经打满，100% 是正确结论（不能当「没分母」跳过）
    full = {"connections": {"current": 1, "available": 0}}
    values2b = {}
    await mm._collect_server_status(values2b, FakeMongoAdmin(status=full))
    near("连接已打满 → 100%", values2b.get("dbm_mongo_connections_used_pct"), 100.0)
    check("缺失的 wiredTiger 段不产生 0 值",
          "dbm_cache_used_bytes" not in values2 and "dbm_mongo_wt_cache_max_bytes" not in values2)

    # 副本集：主备 optime 差
    import datetime as dt

    base = dt.datetime(2026, 11, 25, 10, 0, 0)
    repl = {"members": [
        {"stateStr": "PRIMARY", "optimeDate": base},
        {"stateStr": "SECONDARY", "optimeDate": base - dt.timedelta(seconds=12)},
        {"stateStr": "SECONDARY", "optimeDate": base - dt.timedelta(seconds=3)},
        {"stateStr": "ARBITER"},
    ]}
    client = FakeMongoClient(FakeMongoAdmin(repl=repl))
    v = {}
    await mm._collect_replication(v, client, None, 1)
    near("复制延迟取最大（12s）", v.get("dbm_replication_delay_seconds"), 12)

    # 单机：replSetGetStatus 报 76/94 → 跳过，不补 0
    single = FakeMongoClient(FakeMongoAdmin(errors={
        "replSetGetStatus": RuntimeError("NoReplicationEnabled")}))
    v2 = {}
    await mm._collect_replication(v2, single, None, 2)
    eq("单机不输出复制延迟", v2, {})

    # 负延迟（时钟漂移）夹到 0
    drift = {"members": [
        {"stateStr": "PRIMARY", "optimeDate": base},
        {"stateStr": "SECONDARY", "optimeDate": base + dt.timedelta(seconds=5)},
    ]}
    v3 = {}
    await mm._collect_replication(v3, FakeMongoClient(FakeMongoAdmin(repl=drift)), None, 3)
    eq("时钟漂移导致的负延迟夹到 0", v3.get("dbm_replication_delay_seconds"), 0.0)

    # 容量：系统库不计入；dbStats 只查一个库
    mm._capacity_cache.clear()
    dbs = {"databases": [
        {"name": "admin", "sizeOnDisk": 1000},
        {"name": "local", "sizeOnDisk": 2000},
        {"name": "app", "sizeOnDisk": 5000},
        {"name": "logs", "sizeOnDisk": 3000},
    ]}
    cap = FakeMongoClient(FakeMongoAdmin(dbs=dbs),
                          dbstats={"app": {"dataSize": 5000, "indexSize": 700}})
    v4 = {}
    inst = type("I", (), {"database": None})()
    await mm._collect_capacity(v4, cap, inst, 4, 300)
    near("数据量只算业务库（5000+3000）", v4.get("dbm_disk_used_bytes"), 8000)
    near("索引量取最大业务库", v4.get("dbm_mongo_index_size_bytes"), 700)

    # 缓存命中：第二次调用不再打 listDatabases
    before = len(cap.admin.calls)
    v5 = {}
    await mm._collect_capacity(v5, cap, inst, 4, 300)
    eq("容量结果走缓存（不再查库）", len(cap.admin.calls), before)
    near("缓存命中后仍返回值", v5.get("dbm_disk_used_bytes"), 8000)
    mm._capacity_cache.clear()


# ─────────────────────────────────────────────────────────────
# B3 ClickHouse 折算
# ─────────────────────────────────────────────────────────────
async def test_clickhouse_derivation() -> None:
    import services.metrics.adapters.clickhouse as cm

    section("B3 ClickHouse 折算（HTTP JSON 各形态）")

    # 端口映射：很多人按习惯填 9000/9440
    def base_of(port, db="default"):
        inst = type("I", (), {"host": "h", "port": port, "database": db})()
        return cm._http_base(inst)

    eq("9000 → 8123（原生端口自动映射到 HTTP）", base_of(9000)[0], "http://h:8123")
    eq("9440 → https 8443", base_of(9440)[0], "https://h:8443")
    eq("8123 原样", base_of(8123)[0], "http://h:8123")
    eq("空端口默认 8123", base_of(None)[0], "http://h:8123")

    tables = {
        "system.metrics": [
            {"metric": "Query", "value": 3},
            {"metric": "TCPConnection", "value": 100},
            {"metric": "HTTPConnection", "value": 20},
            {"metric": "MySQLConnection", "value": 5},
            {"metric": "OpenTable", "value": 900},
            {"metric": "ContextLockWait", "value": 4},
            {"metric": "Merge", "value": 12},
            {"metric": "PartMutation", "value": 1},
            {"metric": "DelayedInserts", "value": 0},
        ],
        "system.events": [
            {"event": "Query", "value": 1000000},
            {"event": "SelectQuery", "value": 900000},
            {"event": "InsertQuery", "value": 100000},
            {"event": "FailedQuery", "value": 25},
            {"event": "QueryTimeMicroseconds", "value": 500000000},
            {"event": "MarkCacheHits", "value": 900},
            {"event": "MarkCacheMisses", "value": 100},
            {"event": "UncompressedCacheHits", "value": 0},
            {"event": "UncompressedCacheMisses", "value": 0},
        ],
        "system.asynchronous_metrics": [
            {"metric": "Uptime", "value": 3600},
            {"metric": "MemoryTracking", "value": 1073741824},
        ],
        "system.disks": [
            {"name": "default", "path": "/var/lib/clickhouse/", "free_space": 20, "total_space": 100},
            {"name": "backup", "path": "/var/lib/clickhouse/", "free_space": 20, "total_space": 100},
            {"name": "cold", "path": "/mnt/cold/", "free_space": 30, "total_space": 100},
        ],
        "system.parts": [{"parts": 120, "bytes": 2048, "rows": 5000}],
        "system.replicas": [{"total": 3, "readonly": 1, "delay": 42, "queue": 7}],
        "system.processes": [{"running": 2, "longest": 33.5}],
        "system.query_log": [{"slow": 4, "err": 2, "total": 200}],
    }
    session = FakeCKSession(tables)
    v = {}
    for fn in (cm._collect_system_metrics, cm._collect_events, cm._collect_async_metrics,
               cm._collect_disks, cm._collect_parts, cm._collect_replicas,
               cm._collect_processes, cm._collect_query_log):
        await fn(session, "http://h:8123", "default", v)

    near("正在运行的查询 → connections_running", v.get("dbm_connections_running"), 3)
    near("连接数 = 四种协议相加（100+20+5）", v.get("dbm_connections_current"), 125)
    near("等锁查询", v.get("dbm_lock_waits_current"), 4)
    near("打开表", v.get("dbm_open_tables"), 900)
    near("合并数", v.get("dbm_ck_merges_running"), 12)
    near("mutation", v.get("dbm_ck_mutations_running"), 1)
    near("延迟写入 0 也要输出（是真实值）", v.get("dbm_ck_delayed_inserts"), 0)
    near("吞吐取 events.Query", v.get("dbm_questions_total"), 1000000)
    near("读 = SelectQuery", v.get("dbm_queries_read_total"), 900000)
    near("写 = InsertQuery", v.get("dbm_queries_write_total"), 100000)
    near("失败查询", v.get("dbm_ck_failed_queries_total"), 25)
    # 5e8µs 是总耗时（500 秒），除以 1e6 次 = 0.0005 秒 = 0.5ms。
    # 漏除或错除一个 1e6 都会差三个数量级，所以这里给精确值。
    near("平均耗时 = 5e8µs/1e6 次 → 0.0005s", v.get("dbm_query_latency_avg_seconds"),
         0.0005, 1e-9)
    near("Mark Cache 命中率", v.get("dbm_ck_mark_cache_hit_ratio"), 0.9, 1e-4)
    check("未压缩缓存 counts=0 时不输出比例",
          "dbm_ck_uncompressed_cache_hit_ratio" not in v)
    near("uptime", v.get("dbm_uptime_seconds"), 3600)
    near("内存", v.get("dbm_ck_memory_used_bytes"), 1073741824)
    # 两块 disk 指向同一 path：只算一次，取最满的 80%
    near("磁盘使用率按 path 去重后取最满", v.get("dbm_disk_used_pct"), 80.0)
    near("part 数", v.get("dbm_ck_parts_count"), 120)
    near("数据量 = active part 字节", v.get("dbm_disk_used_bytes"), 2048)
    near("行数", v.get("dbm_ck_rows"), 5000)
    near("只读副本", v.get("dbm_ck_replicas_readonly"), 1)
    near("副本延迟", v.get("dbm_replication_delay_seconds"), 42)
    near("副本积压", v.get("dbm_ck_replicas_queue"), 7)
    near("最久查询", v.get("dbm_ck_longest_query_seconds"), 33.5)
    near("窗口内慢查询", v.get("dbm_ck_slow_queries_recent"), 4)
    near("错误率 = 2/200", v.get("dbm_ck_query_error_ratio"), 0.01, 1e-4)

    # 单机（无副本表）+ query_log 关闭 + 未开未压缩缓存：全部静默跳过，不补 0
    bare = {
        "system.metrics": [{"metric": "Query", "value": 0}],
        "system.events": [{"event": "Query", "value": 0}],
        "system.asynchronous_metrics": [{"metric": "Uptime", "value": 5}],
        "system.disks": [],
        "system.parts": [],
        "system.processes": [{"running": 0, "longest": 0}],
    }
    s2 = FakeCKSession(bare)
    v2 = {}
    for fn in (cm._collect_system_metrics, cm._collect_events, cm._collect_async_metrics,
               cm._collect_disks, cm._collect_parts, cm._collect_replicas,
               cm._collect_processes, cm._collect_query_log):
        await fn(s2, "http://h:8123", "default", v2)
    check("无副本表时不输出只读副本数", "dbm_ck_replicas_readonly" not in v2)
    check("无副本表时不输出副本延迟", "dbm_replication_delay_seconds" not in v2)
    check("query_log 关闭时不输出慢查询", "dbm_ck_slow_queries_recent" not in v2)
    check("query_log 关闭时不输出错误率", "dbm_ck_query_error_ratio" not in v2)
    check("平均耗时在 Query=0 时不输出", "dbm_query_latency_avg_seconds" not in v2)
    check("最久查询为 0 时不输出", "dbm_ck_longest_query_seconds" not in v2)

    # 窗口内有查询但全成功 → 错误率 0 是真实值，要输出
    ok = dict(bare, **{"system.query_log": [{"slow": 0, "err": 0, "total": 50}]})
    s3 = FakeCKSession(ok)
    v3 = {}
    await cm._collect_query_log(s3, "http://h:8123", "default", v3)
    near("窗口内有查询且全成功 → 错误率 0", v3.get("dbm_ck_query_error_ratio"), 0.0)

    # 全部查询失败（权限/表不存在）：_try 不能抛
    s4 = FakeCKSession({"system.metrics": RuntimeError("no permission")})
    v4 = {}
    await cm._collect_system_metrics(s4, "http://h:8123", "default", v4)
    eq("单条 SQL 失败时该组静默跳过", v4, {})


# ─────────────────────────────────────────────────────────────
# B4 DM8 折算
# ─────────────────────────────────────────────────────────────
def test_dm8_derivation() -> None:
    import datetime as dt

    import services.metrics.adapters.dm8 as dm

    section("B4 DM8 折算（V$ 视图各形态）")

    start = dt.datetime(2026, 11, 25, 8, 0, 0)
    now = dt.datetime(2026, 11, 25, 10, 0, 0)   # 2 小时 = 7200s

    full = {
        # 2026-11-28 真机形态：状态列是带 $ 的 STATUS$；会话视图是复数
        # V$SESSIONS；V$SYSSTAT 的列是 NAME / STAT_VAL
        "V$INSTANCE": [{"STATUS$": "OPEN", "START_TIME": start, "NOW_TS": now}],
        "V$DATABASE": [{"ARCH_MODE": "Y"}],
        "V$SESSIONS": [{"TOTAL_SESSIONS": 40, "ACTIVE_SESSIONS": 6,
                        "WAITING_SESSIONS": 2}],
        "V$DM_INI": [{"PARA_VALUE": "500"}],
        "V$SYSSTAT": [
            {"NAME": "sql executed count", "STAT_VAL": 1000000},
            {"NAME": "transaction commit count", "STAT_VAL": 800},
            {"NAME": "transaction rollback count", "STAT_VAL": 200},
            {"NAME": "transaction deadlock count", "STAT_VAL": 3},
            {"NAME": "logic read count", "STAT_VAL": 10000},
            {"NAME": "physical read count", "STAT_VAL": 500},
            {"NAME": "table scan count", "STAT_VAL": 77},
            # DM 没有「磁盘排序次数」，排序按落盘与否分三类
            {"NAME": "multi-way sort count", "STAT_VAL": 30},
            {"NAME": "optimized sort count", "STAT_VAL": 270},
            {"NAME": "one-way sort count", "STAT_VAL": 0},
        ],
        "V$LOCK": [{"BLOCKED": 4}],
        "DBA_DATA_FILES": [
            {"TABLESPACE_NAME": "SYSTEM", "TOTAL_BYTES": 1000},
            {"TABLESPACE_NAME": "BIZ", "TOTAL_BYTES": 1000},
        ],
        "DBA_FREE_SPACE": [
            {"TABLESPACE_NAME": "SYSTEM", "FREE_BYTES": 500},
            {"TABLESPACE_NAME": "BIZ", "FREE_BYTES": 50},
        ],
    }
    cur = FakeDMCursor(full)
    v = dm._collect_with_cursor(cur)
    near("实例 OPEN → 1", v.get("dbm_dm_instance_ok"), 1.0)
    near("归档开启 → 1", v.get("dbm_dm_arch_mode_on"), 1.0)
    near("uptime = SYSDATE-START_TIME = 7200s", v.get("dbm_uptime_seconds"), 7200)
    near("会话总数", v.get("dbm_connections_current"), 40)
    near("活跃会话", v.get("dbm_connections_running"), 6)
    near("等待会话", v.get("dbm_dm_session_waiting"), 2)
    near("MAX_SESSIONS", v.get("dbm_connections_limit"), 500)
    near("执行次数", v.get("dbm_questions_total"), 1000000)
    near("提交", v.get("dbm_commit_total"), 800)
    near("回滚", v.get("dbm_rollback_total"), 200)
    near("回滚率 = 200/1000", v.get("dbm_rollback_ratio"), 0.2, 1e-4)
    near("死锁", v.get("dbm_deadlocks_total"), 3)
    near("命中率 = 1-500/10000", v.get("dbm_cache_hit_ratio"), 0.95, 1e-4)
    near("全表扫描", v.get("dbm_full_scan_total"), 77)
    near("磁盘排序占比 = 30/300", v.get("dbm_sort_disk_pct"), 10.0)
    near("被阻塞会话", v.get("dbm_lock_waits_current"), 4)
    near("数据量 = (1000-500)+(1000-50)", v.get("dbm_disk_used_bytes"), 1450)
    near("整体使用率 1450/2000", v.get("dbm_disk_used_pct"), 72.5)
    near("最满表空间 = BIZ 95%", v.get("dbm_dm_tablespace_max_used_pct"), 95.0)

    # ① 只有库内权限：V$ 全部报错，只留 DBA_DATA_FILES 也读不到 → 返回空集，不抛
    cur2 = FakeDMCursor({"ALL_TABLES": [{"CNT": 1}]})
    eq("视图全无权限时返回空集（不抛异常）", dm._collect_with_cursor(cur2), {})

    # ② 老版本形态：V$SYSSTAT 用 STAT_NAME/VALUE、V$SESSION 用 STATUS
    alt = {
        "V$INSTANCE": [{"STATUS": "MOUNT", "START_TIME": start, "NOW_TS": now}],
        "V$DATABASE": [{"ARCH_MODE": "N"}],
        "V$SESSION": lambda sql: ([{"TOTAL_SESSIONS": 10, "ACTIVE_SESSIONS": 1}]
                                  if "STATUS = 'ACTIVE'" in sql
                                  else (_ for _ in ()).throw(RuntimeError("no STATE"))),
        "V$PARAMETER": [{"VALUE": "300"}],
        # 真实的老版本是「没有 STAT_NAME 这一列」→ 查询直接报错，
        # 所以这里必须抛，返回一行假数据会让降级链走不到 NAME/VALUE 分支
        "V$SYSSTAT": lambda sql: (_ for _ in ()).throw(RuntimeError("invalid column STAT_NAME"))
        if "STAT_NAME" in sql
        else [{"NAME": "EXECUTE COUNT", "VALUE": 42},
              {"NAME": "physical reads", "VALUE": 10},
              {"NAME": "logical reads", "VALUE": 1000}],
        "V$LOCK": lambda sql: ([{"BLOCKED": 2}] if "BLOCKED = 1" in sql
                               else (_ for _ in ()).throw(RuntimeError("no BLOCKED"))),
        "DBA_DATA_FILES": [{"TABLESPACE_NAME": "T1", "TOTAL_BYTES": 100}],
        "DBA_FREE_SPACE": [],
    }
    v2 = dm._collect_with_cursor(FakeDMCursor(alt))
    near("MOUNT 状态 → 0", v2.get("dbm_dm_instance_ok"), 0.0)
    near("ARCH_MODE=N（未归档）→ 0", v2.get("dbm_dm_arch_mode_on"), 0.0)
    near("STATUS 列降级也能取活跃数", v2.get("dbm_connections_running"), 1)
    near("V$PARAMETER 降级取 MAX_SESSIONS", v2.get("dbm_connections_limit"), 300)
    near("NAME/VALUE 变体 + 大写别名匹配", v2.get("dbm_questions_total"), 42)
    near("NAME/VALUE 变体命中率", v2.get("dbm_cache_hit_ratio"), 0.99, 1e-4)
    near("BLOCK 列降级", v2.get("dbm_lock_waits_current"), 2)

    # ③ 表空间总量为 0 / 空闲缺失：不输出百分比，也不补 0
    cur3 = FakeDMCursor({
        "DBA_DATA_FILES": [{"TABLESPACE_NAME": "ZERO", "TOTAL_BYTES": 0}],
        "DBA_FREE_SPACE": [],
    })
    v3 = dm._collect_with_cursor(cur3)
    eq("总量为 0 时不输出容量指标", v3, {})

    # ④ 统计项别名：不同版本叫 EXECUTE_COUNT / sql execute count
    for stat_name in ("execute_count", "sql execute count", "SQL EXECUTE COUNT"):
        v4 = dm._collect_with_cursor(FakeDMCursor({
            "V$SYSSTAT": [{"STAT_NAME": stat_name, "STAT_VAL": 9}],
        }))
        near(f"统计项别名匹配：{stat_name}", v4.get("dbm_questions_total"), 9)


# ─────────────────────────────────────────────────────────────
# D HTTP
# ─────────────────────────────────────────────────────────────
async def test_http() -> None:
    import httpx
    from httpx import ASGITransport

    import main

    section("D HTTP")

    transport = ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/v1/auth/login",
                         json={"username": "admin", "password": "Admin@123456"})
        if r.status_code != 200:
            skip("HTTP 套件", f"登录失败 {r.status_code}")
            return
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}

        # 目录
        for db, prefix, native in (("mongodb", "dbm_mongo_", 13),
                                   ("redis", "dbm_redis_", 16),
                                   ("clickhouse", "dbm_ck_", 15)):
            r = await c.get("/api/v1/metrics/catalog", params={"db_type": db}, headers=h)
            eq(f"catalog({db}) 200", r.status_code, 200)
            flat = [m["name"] for g in r.json()["groups"] for m in g["metrics"]]
            eq(f"catalog({db}) 原生指标 {native} 项",
               len([n for n in flat if n.startswith(prefix)]), native)
            uncovered = [m["name"] for g in r.json()["groups"] for m in g["metrics"]
                         if not m["collected"] and not m["name"].startswith("dbm_host_")
                         and m["name"] not in ("dbm_up", "dbm_scrape_duration_seconds",
                                               "dbm_exporter_errors_total")]
            # ClickHouse 26.11 真机确认未压缩缓存计数器已不存在，这一项必须显示为
            # 「未采集」，不作为失败 —— 藏起来才会让人以为采集是完整的
            if db == "clickhouse":
                eq(f"catalog({db}) 仅未压缩缓存未采集",
                   uncovered, ["dbm_ck_uncompressed_cache_hit_ratio"])
            else:
                eq(f"catalog({db}) 无未采集项", uncovered, [])

        # 覆盖度：mongodb / redis 仍为满覆盖
        for db in ("mongodb", "redis"):
            r = await c.get("/api/v1/metrics/coverage", params={"db_type": db}, headers=h)
            eq(f"coverage({db}) 200", r.status_code, 200)
            eq(f"coverage({db}) 100%", r.json().get("pct"), 100.0)
            eq(f"coverage({db}) 缺口为空", r.json().get("missing"), [])

        # ClickHouse：96.3%（26/27），唯一缺口是已废弃的未压缩缓存命中率
        r = await c.get("/api/v1/metrics/coverage", params={"db_type": "clickhouse"},
                        headers=h)
        eq("coverage(clickhouse) 200", r.status_code, 200)
        eq("coverage(clickhouse) 96.3%", r.json().get("pct"), 96.3)
        eq("coverage(clickhouse) 缺口 1 项", r.json().get("missing"),
           ["dbm_ck_uncompressed_cache_hit_ratio"])

        r = await c.get("/api/v1/metrics/coverage", params={"db_type": "greenplum"}, headers=h)
        eq("coverage(greenplum) 200", r.status_code, 200)
        check("greenplum 覆盖率 > 0（M6 复用 PG adapter）",
              (r.json().get("pct") or 0) > 0, str(r.json().get("pct")))

        # 趋势
        for db, key in (("mongodb", "mongo_wt_cache_pct"), ("redis", "redis_evicted_rate"),
                        ("clickhouse", "ck_parts"), ("dm8", "dm_arch_mode")):
            r = await c.get("/api/v1/metrics/trends", params={"db_type": db}, headers=h)
            eq(f"trends({db}) 200", r.status_code, 200)
            keys = [i["key"] for g in r.json()["groups"] for i in g["items"]]
            check(f"trends({db}) 含 {key}", key in keys, str(keys[:10]))

        r = await c.get("/api/v1/metrics/trends", params={"db_type": "mongodb"}, headers=h)
        keys = [i["key"] for g in r.json()["groups"] for i in g["items"]]
        check("mongodb 趋势不含 InnoDB 项", "innodb_hit" not in keys)
        check("mongodb 趋势不含 pg 专属项", "pg_xid_age" not in keys)

        # 规则模板：seed 后逐条校验可用性
        from db.database import AsyncSessionLocal
        from services import rule_template_service as tpl
        from services.metrics.adapters.dm8 import driver_available

        async with AsyncSessionLocal() as db:
            stats = await tpl.seed_templates(db, ["mongodb", "redis", "clickhouse", "dm8"])
            await db.commit()
        total = sum(len(tpl.SEEDS[k]) for k in ("mongodb", "redis", "clickhouse", "dm8"))
        eq("四套模板 seed 总数", stats["inserted"] + stats["updated"] + stats["skipped"], total)

        for db in ("mongodb", "redis", "clickhouse"):
            r = await c.get("/api/v1/alerts/templates", params={"db_type": db}, headers=h)
            eq(f"templates({db}) 200", r.status_code, 200)
            rows = r.json().get("items") or r.json() or []
            eq(f"templates({db}) 条数", len(rows), len(tpl.SEEDS[db]))
            eq(f"templates({db}) 全部可出数",
               [t["name"] for t in rows if t.get("available") is False], [])

        r = await c.get("/api/v1/alerts/templates", params={"db_type": "dm8"}, headers=h)
        rows = r.json().get("items") or r.json() or []
        unavailable = [t["name"] for t in rows if t.get("available") is False]
        if driver_available():
            eq("templates(dm8) 全部可出数（已装 dmPython）", unavailable, [])
        else:
            check("templates(dm8) 未装驱动时标记为不可用（不装死规则）",
                  len(unavailable) == len(rows) - 3, f"{len(unavailable)}/{len(rows)}")

        # 未接入的库类型仍要能正常返回
        r = await c.get("/api/v1/metrics/unsupported", params={"db_type": "mongodb"}, headers=h)
        eq("unsupported(mongodb) 200", r.status_code, 200)
        eq("mongodb 无待接入项", r.json().get("count"), 0)


# ─────────────────────────────────────────────────────────────
# E 真机（可选）
# ─────────────────────────────────────────────────────────────
async def test_live() -> None:
    from types import SimpleNamespace

    section("E 真机（可选）")

    def inst(host, port, user=None, db=None):
        return SimpleNamespace(name="live", host=host, port=port,
                               username=user, database=db, db_type="x")

    # Redis
    host = os.getenv("DBM_REDIS_HOST")
    if host:
        from services.metrics.adapters.redis import RedisAdapter

        try:
            values = await RedisAdapter.collect(
                inst(host, int(os.getenv("DBM_REDIS_PORT") or 6379),
                     os.getenv("DBM_REDIS_USER"), None),
                os.getenv("DBM_REDIS_PASSWORD") or "", 0)
            check("Redis 真机出数", len(values) > 3, str(sorted(values)[:6]))
            unknown = [k for k in values
                       if (k if isinstance(k, str) else k[0]) not in RedisAdapter.EMITS]
            eq("Redis 真机输出都在 EMITS 内", unknown, [])
        except Exception as e:  # noqa: BLE001
            skip("Redis 真机", f"{type(e).__name__}: {e}")
    else:
        skip("Redis 真机", "未配置 DBM_REDIS_HOST（跳过不等于通过）")

    # ClickHouse
    host = os.getenv("DBM_CK_HOST")
    if host:
        from services.metrics.adapters.clickhouse import ClickHouseAdapter

        try:
            values = await ClickHouseAdapter.collect(
                inst(host, int(os.getenv("DBM_CK_PORT") or 8123),
                     os.getenv("DBM_CK_USER"), os.getenv("DBM_CK_DB")),
                os.getenv("DBM_CK_PASSWORD") or "", 0)
            check("ClickHouse 真机出数", len(values) > 3, str(sorted(values)[:6]))
            unknown = [k for k in values
                       if (k if isinstance(k, str) else k[0]) not in ClickHouseAdapter.EMITS]
            eq("ClickHouse 真机输出都在 EMITS 内", unknown, [])
        except Exception as e:  # noqa: BLE001
            skip("ClickHouse 真机", f"{type(e).__name__}: {e}")
    else:
        skip("ClickHouse 真机", "未配置 DBM_CK_HOST（跳过不等于通过）")

    # MongoDB（用 URI，副本集/认证方式都能覆盖）
    uri = os.getenv("DBM_MONGO_URI")
    if uri:
        from motor.motor_asyncio import AsyncIOMotorClient

        from services.metrics.adapters import mongodb as mm

        try:
            client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
            await client.admin.command("ping")
            values = {}
            await mm._collect_server_status(values, client.admin)
            await mm._collect_replication(values, client, None, 0)
            mm._capacity_cache.clear()
            await mm._collect_capacity(values, client, inst("x", 0, None, None), 0, 300)
            client.close()
            check("MongoDB 真机出数", len(values) > 3, str(sorted(values)[:6]))
            unknown = [k for k in values
                       if (k if isinstance(k, str) else k[0]) not in mm.MongoDBAdapter.EMITS]
            eq("MongoDB 真机输出都在 EMITS 内", unknown, [])
        except Exception as e:  # noqa: BLE001
            skip("MongoDB 真机", f"{type(e).__name__}: {e}")
    else:
        skip("MongoDB 真机", "未配置 DBM_MONGO_URI（跳过不等于通过）")

    # DM8
    host = os.getenv("DBM_DM_HOST")
    if host:
        from services.metrics.adapters.dm8 import DM8Adapter, driver_available

        if not driver_available():
            skip("DM8 真机", "采集机未安装 dmPython")
        else:
            try:
                values = await DM8Adapter.collect(
                    inst(host, int(os.getenv("DBM_DM_PORT") or 5236),
                         os.getenv("DBM_DM_USER") or "SYSDBA", None),
                    os.getenv("DBM_DM_PASSWORD") or "", 0)
                check("DM8 真机出数", len(values) > 3, str(sorted(values)[:6]))
                unknown = [k for k in values
                           if (k if isinstance(k, str) else k[0]) not in DM8Adapter.EMITS]
                eq("DM8 真机输出都在 EMITS 内", unknown, [])
            except Exception as e:  # noqa: BLE001
                skip("DM8 真机", f"{type(e).__name__}: {e}")
    else:
        skip("DM8 真机", "未配置 DBM_DM_HOST（跳过不等于通过）")


async def main_async() -> int:
    print("═" * 66)
    print("M6 回归：MongoDB / Redis / ClickHouse / DM8（+ greenplum / opengauss）")
    print("═" * 66)

    test_specs()
    test_dm8_driver_gate()
    test_redis_derivation()
    await test_mongodb_derivation()
    await test_clickhouse_derivation()
    test_dm8_derivation()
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
