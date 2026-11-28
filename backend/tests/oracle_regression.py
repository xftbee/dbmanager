"""
Oracle 采集回归（M5）

覆盖：
    A 声明层：17 项 Oracle 原生指标、EMITS 与注册表双向一致、静态「声明了没采」检查
    B 折算逻辑：假游标喂固定行 —— 单位换算、分母为 0、权限不足、DG 间隔解析、缓存
    C HTTP：catalog / coverage / trends / 规则模板对 oracle 的返回
    D 真机（可选）：配置 DBM_ORA_* 时连真实库，未配置显式 SKIP

为什么这个套件有 B 段这么多边界
------------------------------
Oracle 的采集失败**几乎都不是异常**，而是「少几个指标」：

- `DBA_TABLESPACE_USAGE_METRICS` 要 SELECT_CATALOG_ROLE，云上托管实例常不给；
- `V$SYSMETRIC` 在部分版本/权限下读不到，AAS 与命中率就没有源；
- `V$DATAGUARD_STATS` 在非 DG 环境返回 0 行（不是报错）；
- `V$RESOURCE_LIMIT.limit_value` 是 VARCHAR2，可能是 `UNLIMITED`。

这些分支如果只在真机上试，观测成本极高（要准备一台限权账号的库）。所以采集主体
`_collect_with_cursor()` 只依赖 cursor，假游标可以精确构造每一种降级，并断言
「剩下的指标照常出数」—— 这正是 M3 在 PG 上缺的那类测试：当时 `idx_blks_*`
一列写错，整条 SQL 报错被 except 吞掉，一次丢 5 个指标而界面毫无提示。

运行：
    cd backend && source venv/bin/activate && python tests/oracle_regression.py
    真机：DBM_ORA_HOST=... DBM_ORA_PORT=1521 DBM_ORA_USER=system \
          DBM_ORA_PASSWORD=... DBM_ORA_DB=ORCLPDB1 python tests/oracle_regression.py
"""
import asyncio
import os
import sys

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.disable(logging.INFO)
logging.getLogger("services.metrics.adapters.oracle").setLevel(logging.CRITICAL)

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
# 假游标：同步版（oracledb 是同步驱动，这里也就不用 async）
# ─────────────────────────────────────────────────────────────
class FakeCursor:
    """`tables` 的键是必须出现在 SQL 里的片段（按长度降序匹配，保证
    `v$sgastat` 先于 `v$sga` 命中）；值可以是行列表或 callable(sql)；
    抛异常表示「该视图不存在 / 无权限」。"""

    def __init__(self, tables):
        self.tables = tables
        self.log = []
        self._rows = []
        self.description = None

    def _resolve(self, sql: str):
        for token in sorted(self.tables, key=len, reverse=True):
            if token in sql:
                value = self.tables[token]
                return value(sql) if callable(value) else value
        raise RuntimeError("ORA-00942: table or view does not exist")

    def execute(self, sql):
        flat = " ".join(sql.split())
        self.log.append(flat)
        rows = self._resolve(flat)
        # 真实 oracledb 返回**元组**行 + description 给列名，采集代码按
        # description 顺序 zip 成 dict。假游标必须一致，否则测的是另一套解析逻辑
        cols = list(rows[0].keys()) if rows else []
        self.description = [(k.upper(), None) for k in cols]
        self._rows = [tuple(r[c] for c in cols) for r in rows]

    def fetchall(self):
        return self._rows

    def close(self):
        pass

    def executed(self, token: str) -> bool:
        return any(token in sql for sql in self.log)


def _rows(*dicts):
    return list(dicts)


# ─────────────────────────────────────────────────────────────
# A 声明层
# ─────────────────────────────────────────────────────────────
def test_specs() -> None:
    from services.metrics import REGISTRY, adapter_for, catalog, coverage, get
    from services.metrics.specs.oracle import ORACLE_METRICS

    section("A 声明层")

    a = adapter_for("oracle")
    check("Oracle adapter 已实现（M5）", a is not None)
    eq("adapter db_type", a.db_type, "oracle")
    check("不再是 MySQLAdapter 复用", a.__name__ == "OracleAdapter", a.__name__)

    eq("EMITS 38 项（21 标准 + 17 原生）", len(a.EMITS), 38)
    eq("EMITS 无重复", len(set(a.EMITS)), len(a.EMITS))
    eq("EMITS 全部在注册表", [n for n in a.EMITS if n not in REGISTRY], [])
    eq("EMITS 均声明支持 oracle", [n for n in a.EMITS if not get(n).supports("oracle")], [])

    native = [s.name for s in ORACLE_METRICS]
    eq("原生层指标数 17", len(native), 17)
    for n in native:
        check(f"{n} 标记为 native", get(n).native is True)
        eq(f"{n} 只支持 oracle", tuple(get(n).db_types), ("oracle",))
        check(f"{n} 出现在 EMITS", n in a.EMITS)

    # 静态断言：EMITS 每项都要在采集代码里出现 ≥2 次（声明 + 赋值）。
    # M3 的 dbm_uptime_seconds 就是「声明了但根本没写采集代码」，只有这条能抓
    import inspect

    import services.metrics.adapters.oracle as omod
    src = inspect.getsource(omod)
    orphan = [n for n in a.EMITS if src.count(f'"{n}"') < 2]
    eq("EMITS 每一项都有采集代码（无「声明了但没采」）", orphan, [])

    # 指标名里的库前缀必须仍是事实：Oracle adapter 不得输出别的库的原生指标
    for wrong_prefix in ("dbm_mysql_", "dbm_pg_", "dbm_ob_"):
        check(f"adapter 不输出 {wrong_prefix}*", f'"{wrong_prefix}' not in src)

    # 口径：21 项标准 + 17 项原生 = 38 项 adapter 范围，全部实现 → 100%
    cov = coverage("oracle")
    eq("adapter 范围 38 项", cov["applicable"] - cov["collected_platform"], 38)
    eq("已采 38 项", cov["collected"], 38)
    eq("Oracle 覆盖率 100%", cov["pct"], 100.0)
    eq("缺口清单为空", sorted(cov["missing"]), sorted(a.KNOWN_GAPS))
    check("未建云基线 → 云对齐率为 None（不显示成 100%）", cov["cloud_pct"] is None,
          f"{cov['cloud_pct']}")

    # 目录里不该出现语义不成立的指标（InnoDB / binlog / 表缓存 这类）
    cat = catalog(db_type="oracle")
    flat = {m["name"] for g in cat["groups"] for m in g["metrics"]}
    for wrong in ("dbm_innodb_buffer_pool_hit_ratio", "dbm_binlog_bytes",
                  "dbm_cache_dirty_pct", "dbm_table_cache_hit_ratio",
                  "dbm_conn_errors_total", "dbm_repl_thread_up",
                  "dbm_queries_read_total", "dbm_tmp_disk_pct"):
        check(f"Oracle 目录不含 {wrong}", wrong not in flat)
    for right in ("dbm_ora_aas", "dbm_ora_sga_bytes", "dbm_ora_undo_used_pct",
                  "dbm_cache_hit_ratio", "dbm_deadlocks_total"):
        check(f"Oracle 目录含 {right}", right in flat)


# ─────────────────────────────────────────────────────────────
# B 折算逻辑
# ─────────────────────────────────────────────────────────────
def _base_tables(**over):
    """一套「健康 Oracle」的视图集合，可逐项覆盖。"""
    tables = {
        # 19c 的 PDB 里 V$INSTANCE **没有 OPEN_MODE 列**（真机 ORA-00904），
        # open_mode 只能从 V$DATABASE 取 —— 假游标也照这个形态给
        "v$instance": _rows({"status": "OPEN", "uptime_seconds": 3600}),
        "v$database": _rows({"open_mode": "READ WRITE"}),
        "v$session": _rows({"total_cnt": 120, "active_cnt": 8,
                            "blocked_cnt": 2, "max_block": 45}),
        "v$resource_limit": _rows(
            {"resource_name": "sessions", "current_utilization": 100,
             "max_utilization": 130, "limit_value": "300"},
            {"resource_name": "processes", "current_utilization": 200,
             "max_utilization": 210, "limit_value": "400"},
        ),
        # 两条 SQL 都提到 db_block_size：`_block_size` 用 `name = '...'`，
        # `_fetch_params` 用 `name IN (...)`，必须精确区分
        "v$parameter": lambda sql: (
            _rows({"value": "8192"}) if "name = 'db_block_size'" in sql
            else _rows({"name": "sessions", "value": "300"},
                       {"name": "processes", "value": "400"},
                       {"name": "open_cursors", "value": "300"},
                       {"name": "db_block_size", "value": "8192"})
        ),
        "v$sysstat": _rows(
            {"name": "execute count", "value": 1_000_000},
            {"name": "user commits", "value": 50_000},
            {"name": "user rollbacks", "value": 5_000},
            {"name": "enqueue deadlocks", "value": 3},
            # 19c 没有 `enqueue time` 这个统计项（真机只有 requests/waits/
            # deadlocks/conversions/releases/timeouts），等待时长改从
            # V$SYSTEM_EVENT 的 Concurrency 类取
            {"name": "enqueue waits", "value": 100},
            {"name": "table scans (long tables)", "value": 800},
            {"name": "sorts (disk)", "value": 20},
            {"name": "sorts (memory)", "value": 80},
            {"name": "parse count (hard)", "value": 300},
            {"name": "parse count (total)", "value": 3_000},
            {"name": "redo size", "value": 123_456_789},
            {"name": "DB time", "value": 500_000_000},      # 微秒
            {"name": "user calls", "value": 1_000_000},
            {"name": "session logical reads", "value": 1_000_000},
            {"name": "physical reads", "value": 10_000},
            {"name": "CPU used by this session", "value": 4_000},  # 1/100 秒
            {"name": "opened cursors current", "value": 150},
        ),
        # 锁等待：Concurrency 等待类，time_waited_micro 是微秒
        "v$system_event": _rows({"waits": 100, "micro": 123_450_000}),
        # DB CPU 占比的正确口径：DB CPU / DB time，两者都是微秒
        "v$sys_time_model": _rows(
            {"stat_name": "DB time", "value": 500_000_000},
            {"stat_name": "DB CPU", "value": 40_000_000},
        ),
        "v$sysmetric": _rows(
            {"metric_name": "Average Active Sessions", "value": 3.5},
            {"metric_name": "Database CPU Time Ratio", "value": 92.5},
            {"metric_name": "Buffer Cache Hit Ratio", "value": 99.5},
        ),
        # 列名是 BYTES 不是 VALUE（真机 ORA-00904: "VALUE"）
        "v$sgastat": _rows({"bytes": 5_000_000}),
        "v$sga": _rows({"name": "Fixed Size", "value": 1_000_000},
                       {"name": "Variable Size", "value": 2_000_000}),
        "v$pgastat": _rows({"value": 12_345_678}),
        "dba_tablespace_usage_metrics": _rows(
            {"tablespace_name": "SYSTEM", "used_percent": 50,
             "used_space": 50, "tablespace_size": 100},
            {"tablespace_name": "UNDO_T1", "used_percent": 30,
             "used_space": 30, "tablespace_size": 100},
            {"tablespace_name": "USERS", "used_percent": 95,
             "used_space": 95, "tablespace_size": 100},
        ),
        "v$librarycache": _rows({"hits": 9_900, "gets": 10_000}),
        # 磁盘使用率的分母：实际已分配的数据文件字节（不是 autoextend 上限）
        "dba_data_files": _rows({"total_bytes": 300 * 8192}),
        "v$process": _rows({"cnt": 200}),
        "v$dataguard_stats": _rows({"name": "apply lag", "value": "+00 00:00:12"},
                                   {"name": "transport lag", "value": "+00 00:00:05"}),
        "dba_objects": _rows({"cnt": 7}),
        "dba_outstanding_alerts": _rows({"cnt": 2}),
    }
    tables.update(over)
    return tables


def _run(tables, instance_id: int = 990001, disk_ttl: int = 300):
    import services.metrics.adapters.oracle as omod

    cur = FakeCursor(tables)
    return omod._collect_with_cursor(cur, instance_id, disk_ttl), cur


def _reset_cache():
    import services.metrics.adapters.oracle as omod
    omod._tablespace_cache.clear()


def test_derivation() -> None:
    import services.metrics.adapters.oracle as omod
    from services.metrics.adapters.oracle import _interval_seconds

    section("B 折算逻辑（假游标）")
    _reset_cache()
    values, cur = _run(_base_tables())

    # ── 基本出数 ──
    near("uptime = 3600s（由库内 SYSDATE 相减）", values.get("dbm_uptime_seconds"), 3600)
    eq("status=OPEN → instance_open=1", values.get("dbm_ora_instance_open"), 1.0)
    eq("连接数 = 120", values.get("dbm_connections_current"), 120)
    eq("活跃会话 = 8", values.get("dbm_connections_running"), 8)
    eq("上限 = sessions limit 300", values.get("dbm_connections_limit"), 300)
    eq("历史峰值 = max_utilization 130", values.get("dbm_connections_max_used"), 130)
    near("进程使用率 = 200/400", values.get("dbm_ora_process_usage_pct"), 50.0)

    # ── 吞吐/事务/锁的单位换算 ──
    eq("execute count → questions", values.get("dbm_questions_total"), 1_000_000)
    eq("commit", values.get("dbm_commit_total"), 50_000)
    eq("rollback", values.get("dbm_rollback_total"), 5_000)
    # 0~1，不乘 100：promql 里已经 `dbm_rollback_ratio * 100`
    near("回滚率 = 5000/55000（0~1）", values.get("dbm_rollback_ratio"), 0.0909, 0.001)
    eq("死锁", values.get("dbm_deadlocks_total"), 3)
    # 锁等待来自 V$SYSTEM_EVENT 的 Concurrency 等待类，time_waited_micro 是微秒
    near("锁等待时长 = Concurrency 123.45e6µs → 123.45s",
         values.get("dbm_lock_wait_seconds_total"), 123.45)
    near("锁平均等待 = 123.45/100", values.get("dbm_lock_wait_avg_seconds"), 1.2345, 0.001)
    eq("全表扫描", values.get("dbm_full_scan_total"), 800)
    near("磁盘排序占比 = 20/(20+80)", values.get("dbm_sort_disk_pct"), 20.0)
    near("硬解析占比 = 300/3000", values.get("dbm_ora_hard_parse_ratio"), 0.1)
    eq("redo 字节", values.get("dbm_ora_redo_bytes_total"), 123_456_789)
    # DB time 是微秒（5e8µs = 500 秒），user calls 是次数（1e6）
    # → 500s / 1e6 = 0.0005s = 0.5ms。少乘或漏除一个 1e6 都会差三个数量级
    near("平均响应时间 = 5e8µs/1e6 次 = 0.0005s（0.5ms）",
         values.get("dbm_query_latency_avg_seconds"), 0.0005, 1e-6)
    near("游标使用率 = 150/300", values.get("dbm_ora_open_cursors_used_pct"), 50.0)

    # ── 阻塞链 ──
    eq("阻塞会话数 = 2", values.get("dbm_ora_blocked_sessions"), 2)
    eq("标准层 lock_waits 同源 = 2", values.get("dbm_lock_waits_current"), 2)
    eq("最长阻塞 = 45s", values.get("dbm_ora_max_block_seconds"), 45)

    # ── V$SYSMETRIC 优先 ──
    near("AAS 取自 V$SYSMETRIC", values.get("dbm_ora_aas"), 3.5)
    near("DB CPU 占比取自 V$SYSMETRIC", values.get("dbm_ora_db_cpu_pct"), 92.5)
    near("命中率 99.5% → 0.995（除以 100）", values.get("dbm_cache_hit_ratio"), 0.995, 0.0005)

    # ── 内存 ──
    eq("SGA = 1000000+2000000", values.get("dbm_ora_sga_bytes"), 3_000_000)
    eq("buffer cache = 5000000", values.get("dbm_cache_used_bytes"), 5_000_000)
    eq("PGA allocated", values.get("dbm_ora_pga_allocated_bytes"), 12_345_678)

    # ── 表空间：块 × block_size ──
    eq("已用字节 = (50+30+95)*8192", values.get("dbm_disk_used_bytes"), 175 * 8192)
    near("使用率 = 175/300", values.get("dbm_disk_used_pct"), 58.33, 0.02)
    near("最满表空间 = 95%", values.get("dbm_ora_tablespace_max_used_pct"), 95.0)
    near("UNDO 使用率 = 30%", values.get("dbm_ora_undo_used_pct"), 30.0)

    # ── 命中率与 DG ──
    near("Library Cache 命中率", values.get("dbm_ora_library_cache_hit_ratio"), 0.99)
    near("apply lag 12s → 标准层 replication_delay",
         values.get("dbm_replication_delay_seconds"), 12.0)
    near("transport lag 5s → 原生层", values.get("dbm_ora_dg_transport_lag_seconds"), 5.0)
    eq("失效对象", values.get("dbm_ora_invalid_objects"), 7)
    eq("未处理告警", values.get("dbm_ora_outstanding_alerts"), 2)

    # ── 全量覆盖：这套视图下应当 38 项全出 ──
    eq("健康实例出数 38 项（= EMITS）", len(values), 38)
    eq("无负值", [k for k, v in values.items() if v < 0], [])

    # ── 视图缺失/无权限：整体不崩，只是少指标 ──
    _reset_cache()
    empty, _ = _run({})
    eq("所有视图都不可读 → 返回空 dict 而不抛异常", empty, {})

    # ── V$SYSMETRIC 不可读：命中率与 CPU 占比降级，AAS 不输出 ──
    _reset_cache()
    tb = _base_tables()
    tb.pop("v$sysmetric")
    v2, _ = _run(tb)
    near("无 SYSMETRIC：命中率从 logical/physical 折算 = 0.99",
         v2.get("dbm_cache_hit_ratio"), 0.99, 0.001)
    near("无 SYSMETRIC：DB CPU 用 V$SYS_TIME_MODEL 折算 = 40e6/500e6 = 8%",
         v2.get("dbm_ora_db_cpu_pct"), 8.0, 0.05)
    check("无 SYSMETRIC：AAS 不输出（单次采样拿不到速率）", "dbm_ora_aas" not in v2)
    eq("无 SYSMETRIC：其余指标照常", len(v2), 37)

    # ── V$SYSSTAT 不可读（无 SELECT_CATALOG_ROLE）：只出会话/表空间类 ──
    _reset_cache()
    tb = _base_tables()
    tb["v$sysstat"] = []
    v3, _ = _run(tb)
    check("无 SYSSTAT：不输出 questions", "dbm_questions_total" not in v3)
    # 锁等待已改从 V$SYSTEM_EVENT 取，不再依赖 V$SYSSTAT
    eq("无 SYSSTAT：锁等待时长照常（来自 V$SYSTEM_EVENT）",
       v3.get("dbm_lock_wait_seconds_total"), 123.45)
    check("无 SYSSTAT：会话数照常", v3.get("dbm_connections_current") == 120)
    check("无 SYSSTAT：AAS 照常（来自 SYSMETRIC）", v3.get("dbm_ora_aas") == 3.5)

    # ── 非 DG 环境：V$DATAGUARD_STATS 返回 0 行 ──
    _reset_cache()
    tb = _base_tables()
    tb["v$dataguard_stats"] = []
    v4, _ = _run(tb)
    check("非 DG：不输出 replication_delay", "dbm_replication_delay_seconds" not in v4)
    check("非 DG：不输出 transport lag", "dbm_ora_dg_transport_lag_seconds" not in v4)
    eq("非 DG：少 2 项，其余 36 项照常", len(v4), 36)

    # ── DG 值为 0（主库有行但无备库）→ 输出 0，与「查不到」区分 ──
    _reset_cache()
    tb = _base_tables()
    tb["v$dataguard_stats"] = _rows({"name": "apply lag", "value": "+00 00:00:00"})
    v5, _ = _run(tb)
    eq("apply lag = 0 要输出 0（不是不输出）",
       v5.get("dbm_replication_delay_seconds"), 0.0)

    # ── DG 值为空（备库 MRP 没起来）→ 不输出 ──
    _reset_cache()
    tb = _base_tables()
    tb["v$dataguard_stats"] = _rows({"name": "apply lag", "value": None})
    v6, _ = _run(tb)
    check("apply lag 为 NULL：不输出（而不是 0）", "dbm_replication_delay_seconds" not in v6)

    # ── 负延迟（备库时钟领先）→ 夹到 0 ──
    _reset_cache()
    tb = _base_tables()
    tb["v$dataguard_stats"] = _rows({"name": "transport lag", "value": "-00 00:00:05"})
    v7, _ = _run(tb)
    eq("负延迟夹到 0", v7.get("dbm_ora_dg_transport_lag_seconds"), 0.0)

    # ── interval 解析的多种形态 ──
    eq("解析 '+00 00:00:12'", _interval_seconds("+00 00:00:12"), 12.0)
    eq("解析 '1 02:03:04'", _interval_seconds("1 02:03:04"), 86400 + 7384)
    eq("解析纯数字 '12'", _interval_seconds("12"), 12.0)
    eq("解析 None", _interval_seconds(None), None)
    eq("解析空串", _interval_seconds(""), None)

    # ── limit_value = UNLIMITED → 回退到参数 ──
    _reset_cache()
    tb = _base_tables()
    tb["v$resource_limit"] = _rows({"resource_name": "sessions",
                                    "current_utilization": 100,
                                    "max_utilization": 130,
                                    "limit_value": "UNLIMITED"})
    v8, _ = _run(tb)
    eq("limit_value=UNLIMITED → 用 sessions 参数 300",
       v8.get("dbm_connections_limit"), 300)
    # V$RESOURCE_LIMIT 在 PDB 里可能一行都不返回（真机 19c 实测 0 行，不报错），
    # 此时当前进程数改用 V$PROCESS 现数，上限取 V$PARAMETER.processes
    near("processes 行缺失 → 用 V$PROCESS 200 / 参数 400 降级",
         v8.get("dbm_ora_process_usage_pct"), 50.0)

    # ── 分母为 0 / 状态异常 ──
    _reset_cache()
    tb = _base_tables()
    tb["v$sysstat"] = _rows(
        {"name": "sorts (disk)", "value": 0}, {"name": "sorts (memory)", "value": 0},
        {"name": "parse count (hard)", "value": 5}, {"name": "parse count (total)", "value": 0},
        {"name": "user commits", "value": 0}, {"name": "user rollbacks", "value": 0},
    )
    v9, _ = _run(tb)
    for absent in ("dbm_sort_disk_pct", "dbm_ora_hard_parse_ratio", "dbm_rollback_ratio",
                   "dbm_query_latency_avg_seconds", "dbm_ora_open_cursors_used_pct"):
        check(f"分母为 0 时不输出 {absent}", absent not in v9)

    _reset_cache()
    tb = _base_tables()
    tb["v$instance"] = _rows({"status": "MOUNTED", "open_mode": "MOUNTED",
                              "uptime_seconds": -5})
    v10, _ = _run(tb)
    eq("MOUNTED → instance_open=0（端口通但业务全报 ORA-01034）",
       v10.get("dbm_ora_instance_open"), 0.0)
    check("负 uptime 不输出", "dbm_uptime_seconds" not in v10)

    _reset_cache()
    tb = _base_tables()
    tb["v$session"] = _rows({"total_cnt": 10, "active_cnt": 1,
                             "blocked_cnt": 0, "max_block": 0})
    v11, _ = _run(tb)
    eq("无阻塞 → blocked=0 照常输出", v11.get("dbm_ora_blocked_sessions"), 0.0)
    check("无阻塞 → 最长阻塞不输出（0 无意义）", "dbm_ora_max_block_seconds" not in v11)

    # ── 表空间全空 / 权限不足 ──
    _reset_cache()
    tb = _base_tables()
    tb["dba_tablespace_usage_metrics"] = _rows({"tablespace_name": "USERS",
                                                "used_percent": 0,
                                                "used_space": 0,
                                                "tablespace_size": 0})
    v12, _ = _run(tb)
    check("表空间全空 → 不输出 disk_used_bytes", "dbm_disk_used_bytes" not in v12)
    check("表空间全空 → 不输出 disk_used_pct", "dbm_disk_used_pct" not in v12)

    _reset_cache()
    tb = _base_tables()
    tb["dba_objects"] = lambda sql: (_ for _ in ()).throw(RuntimeError("ORA-00942"))
    tb["dba_outstanding_alerts"] = lambda sql: (_ for _ in ()).throw(RuntimeError("ORA-00942"))
    v13, _ = _run(tb)
    check("DBA_ 视图无权限 → 不输出失效对象", "dbm_ora_invalid_objects" not in v13)
    check("DBA_ 视图无权限 → 不输出告警数", "dbm_ora_outstanding_alerts" not in v13)
    eq("DBA_ 视图无权限 → 其余 36 项照常", len(v13), 36)

    # ── 表空间缓存：第二次采集不再打扰数据字典 ──
    _reset_cache()
    tb = _base_tables()
    v14, cur14 = _run(tb, instance_id=990002)
    check("首次采集查了表空间视图", cur14.executed("dba_tablespace_usage_metrics"))
    v15, cur15 = _run(tb, instance_id=990002)
    check("缓存期内不再查表空间视图", not cur15.executed("dba_tablespace_usage_metrics"))
    eq("缓存命中仍给出 disk_used_bytes",
       v15.get("dbm_disk_used_bytes"), v14.get("dbm_disk_used_bytes"))
    check("缓存命中仍给出最满表空间",
          v15.get("dbm_ora_tablespace_max_used_pct") == 95.0)

    # ── 缓存过期后重新查 ──
    v16, cur16 = _run(tb, instance_id=990002, disk_ttl=0)
    check("disk_ttl=0 时重新查表空间", cur16.executed("dba_tablespace_usage_metrics"))

    # ── uptime 必须由库内相减，不能拿 Python 时间去减 ──
    import inspect as _inspect
    src = open(omod.__file__, encoding="utf-8").read()
    check("uptime 使用 SYSDATE - startup_time", "SYSDATE - startup_time" in src)
    # 只看 _collect_instance 的函数体：模块顶部的 docstring 里为了解释这个坑
    # 提到了 datetime.now()，用整文件搜索会误报
    fn_src = _inspect.getsource(omod._collect_instance)
    check("uptime 采集函数内不用 Python 时间相减", "datetime" not in fn_src, fn_src[:80])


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

        r = await c.get("/api/v1/metrics/catalog", params={"db_type": "oracle"}, headers=h)
        eq("catalog 200", r.status_code, 200)
        flat = [m["name"] for g in r.json()["groups"] for m in g["metrics"]]
        eq("catalog 含 17 个 Oracle 原生指标",
           len([n for n in flat if n.startswith("dbm_ora_")]), 17)
        uncovered = [m["name"] for g in r.json()["groups"] for m in g["metrics"]
                     if not m["collected"] and not m["name"].startswith("dbm_host_")]
        eq("catalog 无未采集项", uncovered, [])

        r = await c.get("/api/v1/metrics/coverage", params={"db_type": "oracle"}, headers=h)
        eq("coverage 200", r.status_code, 200)
        body = r.json()
        eq("Oracle 覆盖率 100%", body.get("pct"), 100.0)
        eq("coverage 无缺口", body.get("missing"), [])
        eq("Oracle 适用 49 项（38 采集 + 11 平台）", body.get("applicable"), 49)

        r = await c.get("/api/v1/metrics/trends", params={"db_type": "oracle"}, headers=h)
        eq("trends 200", r.status_code, 200)
        keys = [i["key"] for g in r.json()["groups"] for i in g["items"]]
        for want in ("ora_aas", "ora_sga", "ora_tablespace_max", "ora_instance_open",
                     "cache_hit_ratio"):
            check(f"trends 含 {want}", want in keys, str(keys[:10]))
        check("trends 不含 MySQL 专属项", "buffer_pool_hit_ratio" not in keys)
        check("trends 不含 InnoDB 脏页", "cache_dirty_pct" not in keys)
        check("trends 不含 PG 专属项", "pg_xid_age" not in keys)
        check("trends 不含 OB 专属项", "ob_memstore_pct" not in keys)

        # 规则模板：Oracle 模板里的指标必须都能出数，否则装进去就是死规则
        from db.database import AsyncSessionLocal
        from services import rule_template_service as tpl_service

        async with AsyncSessionLocal() as db:
            await tpl_service.seed_templates(db, ["oracle"])
            await db.commit()

        r = await c.get("/api/v1/alerts/templates", params={"db_type": "oracle"}, headers=h)
        if r.status_code == 200:
            rows = r.json().get("items") or r.json() or []
            unavailable = [t["name"] for t in rows if t.get("available") is False]
            eq("Oracle 规则模板全部可出数（无死规则）", unavailable, [])
            eq("Oracle 规则模板 29 条", len(rows), 29)
        else:
            skip("规则模板接口", f"HTTP {r.status_code}")

        # 实例类型必须能被后端识别（前端下拉加了 oracle，后端映射表也要有）
        r = await c.post("/api/v1/instances", headers=h, json={
            "name": "regr-ora-created", "db_type": "oracle",
            "host": "127.0.0.1", "port": 1521, "database": "ORCLPDB1",
            "username": "system", "password": "x", "color": "#C74634",
        })
        check("创建 oracle 类型实例被接受", r.status_code in (200, 201),
              f"HTTP {r.status_code} {r.text[:120]}")
        if r.status_code in (200, 201):
            iid = r.json()["id"]
            r2 = await c.post(f"/api/v1/instances/{iid}/test", headers=h)
            check("oracle 实例可走连接测试接口（未装驱动/不可达返回失败但不 500）",
                  r2.status_code in (200, 400), f"HTTP {r2.status_code}")
            await c.delete(f"/api/v1/instances/{iid}", headers=h)


# ─────────────────────────────────────────────────────────────
# D 真机（可选）
# ─────────────────────────────────────────────────────────────
async def test_live() -> None:
    section("D 真机（可选）")

    host = os.getenv("DBM_ORA_HOST")
    if not host:
        skip("真机采集", "未配置 DBM_ORA_HOST（跳过不等于通过）")
        return

    from types import SimpleNamespace

    from services.metrics.adapters.oracle import OracleAdapter

    inst = SimpleNamespace(
        host=host,
        port=int(os.getenv("DBM_ORA_PORT", "1521")),
        username=os.getenv("DBM_ORA_USER", "system"),
        database=os.getenv("DBM_ORA_DB", ""),
        db_type="oracle",
    )
    try:
        values = await OracleAdapter.collect(inst, os.getenv("DBM_ORA_PASSWORD", ""), 990099)
    except Exception as e:  # noqa: BLE001
        skip("真机采集", f"连接失败：{str(e)[:80]}")
        return

    check("真机采集返回非空", len(values) > 0, f"{len(values)} 项")
    for name in ("dbm_connections_current", "dbm_ora_instance_open"):
        check(f"真机出数：{name}", name in values, str(sorted(str(k) for k in values)[:10]))
    unknown = [k for k in values
               if (k if isinstance(k, str) else k[0]) not in OracleAdapter.EMITS]
    eq("真机输出的指标都在 EMITS 中", unknown, [])
    check("真机无负值", all(float(x) >= 0 for x in values.values()), "存在负值")
    print(f"    真机出数 {len(values)}/{len(OracleAdapter.EMITS)} 项："
          f"{sorted(str(k) for k in values)[:8]}")
    missing = [n for n in OracleAdapter.EMITS if n not in values]
    if missing:
        print(f"    未出数（多为权限/非 DG/无下游复制）：{missing}")


async def main_async() -> int:
    print("═" * 66)
    print("M5 回归：Oracle 采集适配器")
    print("═" * 66)

    test_specs()
    test_derivation()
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
