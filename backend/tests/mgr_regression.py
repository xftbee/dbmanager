"""MGR（MySQL Group Replication）采集回归。

覆盖：
    A 判定层：普通 MySQL 不输出任何 MGR 指标；ONLINE 组 / 失去多数派 / 游离节点
              / RECOVERING 自身 四种形态各自输出什么
    B 队列层：认证队列各项；NULL 字段跳过而不补 0；查询失败只留成员指标
    C 多数派：1/2/3/5 成员的各种 ONLINE 组合，验证 floor(n/2)+1 口径
    D 标签：member_up 按成员拆分 series，不塌缩
    E 声明层：11 个指标已注册、EMITS 双向一致、kind/category 正确
    F 门禁：db_type != mysql 时一条都不输出
    G 组合判据：游离 + 可写 → 危险状态能被表达出来
    H 通知面：TREND_METRICS 键、规则模板、promql 可构造
    I 真机（可选）：配了 DBM_MGR_HOST 才跑，未配显式 SKIP

为什么用假游标而不是连真机
--------------------------
本次要覆盖的核心是「视图形态 → 指标」的映射关系：0 行、1 行 NULL、N 行混合状态。
这些形态在真机上只能靠反复踢节点才能重现（而且会破坏集群），假游标可以精确构造。
真机段只验证「SQL 在 8.0.42 上不报错、数值与手工查询一致」。

三种形态的实测依据（2026-11-29 在 101.132.100.253 上取）：
    普通 MySQL 8.4.8       → replication_group_members 返回 0 行
    MGR 节点（组复制已启） → N 行，MEMBER_HOST 有值
    MGR 节点（组复制未启） → 1 行，MEMBER_HOST 为 NULL

运行：
    cd backend && source venv/bin/activate && python tests/mgr_regression.py
"""
import asyncio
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


def skip(name: str, why: str) -> None:
    SKIP.append(f"{name} — {why}")
    print(f"  ⊘ {name}  ({why})")


def section(title: str) -> None:
    print(f"\n── {title} " + "─" * max(0, 58 - len(title)))


# ─────────────────────────────────────────────────────────────
# 假游标
# ─────────────────────────────────────────────────────────────

class FakeCursor:
    """按 SQL 关键字返回预设结果。

    `members` / `stats` 传 None 表示「该查询抛异常」，用来模拟
    5.7 无 performance_schema 表、或账号无权限的降级路径。
    """

    def __init__(self, members=None, stats=None, server_uuid="uuid-mgr1",
                 members_raises=False, stats_raises=False, uuid_raises=False):
        self.members = members
        self.stats = stats
        self.server_uuid = server_uuid
        self.members_raises = members_raises
        self.stats_raises = stats_raises
        self.uuid_raises = uuid_raises
        self._sql = ""
        self.queries = []

    async def execute(self, sql):
        self._sql = sql
        self.queries.append(sql)

    async def fetchall(self):
        if "replication_group_members" in self._sql:
            if self.members_raises:
                raise RuntimeError("Table 'performance_schema.replication_group_members' doesn't exist")
            return self.members or []
        return []

    async def fetchone(self):
        if "@@server_uuid" in self._sql:
            if self.uuid_raises:
                raise RuntimeError("no privilege")
            return (self.server_uuid,)
        if "replication_group_member_stats" in self._sql:
            if self.stats_raises:
                raise RuntimeError("no privilege")
            return self.stats
        return None


def members_3_online():
    return [
        ("uuid-mgr1", "mgr1", "ONLINE", "PRIMARY"),
        ("uuid-mgr2", "mgr2", "ONLINE", "SECONDARY"),
        ("uuid-mgr3", "mgr3", "ONLINE", "SECONDARY"),
    ]


def stats_normal():
    # VIEW_ID, QUEUE, CONFLICTS, APPLIER_QUEUE, LOCAL_ROLLBACK
    return (17958556827987535, 0, 0, 0, 0)


async def collect(cursor, db_type="mysql"):
    from services.metrics.adapters.mysql import _collect_mgr
    values = {}
    await _collect_mgr(cursor, values, db_type)
    return values


def mgr_keys(values):
    return sorted(str(k) for k in values if "mgr" in str(k))


# ─────────────────────────────────────────────────────────────
# A 判定层
# ─────────────────────────────────────────────────────────────

async def test_detect() -> None:
    section("A 判定层：视图形态 → 指标")

    v = await collect(FakeCursor([]))
    eq("普通 MySQL（0 行）不输出任何 MGR 指标", mgr_keys(v), [])

    v = await collect(FakeCursor(members_raises=True))
    eq("5.7 无该表（查询异常）静默跳过", v, {})

    v = await collect(FakeCursor(members_3_online(), stats_normal()))
    eq("3 节点全 ONLINE → is_member=1", v.get("dbm_mysql_mgr_is_member"), 1.0)
    eq("3 节点全 ONLINE → members_online=3", v.get("dbm_mysql_mgr_members_online"), 3.0)
    eq("3 节点全 ONLINE → view_size=3", v.get("dbm_mysql_mgr_view_size"), 3.0)
    eq("3 节点全 ONLINE → majority_ok=1", v.get("dbm_mysql_mgr_majority_ok"), 1.0)

    # 本次真机事件的原样复现：自己 ONLINE，另两个 UNREACHABLE
    lost = [
        ("uuid-mgr1", "mgr1", "ONLINE", "PRIMARY"),
        ("uuid-mgr2", "mgr2", "UNREACHABLE", "SECONDARY"),
        ("uuid-mgr3", "mgr3", "UNREACHABLE", "SECONDARY"),
    ]
    v = await collect(FakeCursor(lost, stats_normal()))
    eq("失去多数派 → members_online=1", v.get("dbm_mysql_mgr_members_online"), 1.0)
    eq("失去多数派 → view_size 仍是 3", v.get("dbm_mysql_mgr_view_size"), 3.0)
    eq("失去多数派 → majority_ok=0", v.get("dbm_mysql_mgr_majority_ok"), 0.0)
    eq("失去多数派 → 自己仍在组内", v.get("dbm_mysql_mgr_is_member"), 1.0)

    # 游离节点：实测 MySQL 用「1 行 MEMBER_HOST 为 NULL」表示未加入任何组
    orphan = [(None, None, "OFFLINE", None)]
    v = await collect(FakeCursor(orphan, stats_normal()))
    eq("游离节点 → view_size=0", v.get("dbm_mysql_mgr_view_size"), 0.0)
    eq("游离节点 → members_online=0", v.get("dbm_mysql_mgr_members_online"), 0.0)
    eq("游离节点 → is_member=0", v.get("dbm_mysql_mgr_is_member"), 0.0)
    eq("游离节点 → majority_ok=0", v.get("dbm_mysql_mgr_majority_ok"), 0.0)
    check("游离节点不采认证队列（避免用陈旧值）",
          "dbm_mysql_mgr_view_id" not in v and "dbm_mysql_mgr_queue_transactions" not in v,
          str(mgr_keys(v)))
    check("游离节点不输出 member_up", not any("member_up" in str(k) for k in v))

    # 自己在 RECOVERING：视图有效，但不该被算成「在组内」
    recovering = [
        ("uuid-mgr1", "mgr1", "RECOVERING", "SECONDARY"),
        ("uuid-mgr2", "mgr2", "ONLINE", "PRIMARY"),
        ("uuid-mgr3", "mgr3", "ONLINE", "SECONDARY"),
    ]
    v = await collect(FakeCursor(recovering, stats_normal(), server_uuid="uuid-mgr1"))
    eq("自己 RECOVERING → is_member=0", v.get("dbm_mysql_mgr_is_member"), 0.0)
    eq("自己 RECOVERING → 别人仍计在线", v.get("dbm_mysql_mgr_members_online"), 2.0)
    eq("自己 RECOVERING → 2/3 仍达多数派", v.get("dbm_mysql_mgr_majority_ok"), 1.0)

    # server_uuid 取不到时不能默认「是我」——那会把游离节点误判成在组内
    v = await collect(FakeCursor(members_3_online(), stats_normal(), uuid_raises=True))
    eq("取不到 server_uuid → is_member=0（宁缺勿错）",
       v.get("dbm_mysql_mgr_is_member"), 0.0)


# ─────────────────────────────────────────────────────────────
# B 队列层
# ─────────────────────────────────────────────────────────────

async def test_stats() -> None:
    section("B 队列层")

    v = await collect(FakeCursor(members_3_online(), (17958556827987535, 12, 3, 7, 1)))
    eq("view_id", v.get("dbm_mysql_mgr_view_id"), float(17958556827987535))
    eq("认证队列积压", v.get("dbm_mysql_mgr_queue_transactions"), 12.0)
    eq("认证冲突累计", v.get("dbm_mysql_mgr_conflicts_total"), 3.0)
    eq("待 apply 队列", v.get("dbm_mysql_mgr_applier_queue"), 7.0)
    eq("本地回滚累计", v.get("dbm_mysql_mgr_local_rollback_total"), 1.0)

    v = await collect(FakeCursor(members_3_online(), (123, None, None, None, None)))
    eq("VIEW_ID 有值时照常输出", v.get("dbm_mysql_mgr_view_id"), 123.0)
    check("NULL 字段跳过而不补 0",
          all(k not in v for k in (
              "dbm_mysql_mgr_queue_transactions", "dbm_mysql_mgr_conflicts_total",
              "dbm_mysql_mgr_applier_queue", "dbm_mysql_mgr_local_rollback_total")),
          str(mgr_keys(v)))

    v = await collect(FakeCursor(members_3_online(), stats_raises=True))
    eq("stats 查询失败 → 成员指标仍在", v.get("dbm_mysql_mgr_members_online"), 3.0)
    check("stats 查询失败 → 队列指标不出现",
          "dbm_mysql_mgr_view_id" not in v and "dbm_mysql_mgr_queue_transactions" not in v)

    v = await collect(FakeCursor(members_3_online(), None))
    check("stats 返回 None → 不崩、不补值", "dbm_mysql_mgr_view_id" not in v)


# ─────────────────────────────────────────────────────────────
# C 多数派口径
# ─────────────────────────────────────────────────────────────

async def test_quorum() -> None:
    section("C 多数派口径 floor(n/2)+1")

    cases = [
        (1, 1, 1.0, "单成员组（force_members 后）仍可写"),
        (1, 2, 0.0, "2 成员 1 在线 → 不是多数派"),
        (2, 2, 1.0, "2 成员 2 在线 → 多数派"),
        (2, 3, 1.0, "3 成员 2 在线 → 多数派（2 > 1.5，3 节点容错 1 个）"),
        (3, 3, 1.0, "3 成员 3 在线 → 多数派"),
        (2, 5, 0.0, "5 成员 2 在线 → 不是多数派"),
        (3, 5, 1.0, "5 成员 3 在线 → 多数派"),
        (4, 5, 1.0, "5 成员 4 在线 → 多数派"),
    ]
    for online, total, want, label in cases:
        rows = []
        for i in range(total):
            state = "ONLINE" if i < online else "UNREACHABLE"
            rows.append((f"uuid-mgr{i+1}", f"mgr{i+1}", state,
                         "PRIMARY" if i == 0 else "SECONDARY"))
        v = await collect(FakeCursor(rows, stats_normal()))
        eq(label, v.get("dbm_mysql_mgr_majority_ok"), want)


# ─────────────────────────────────────────────────────────────
# D 标签
# ─────────────────────────────────────────────────────────────

async def test_labels() -> None:
    section("D 标签")

    v = await collect(FakeCursor(members_3_online(), stats_normal()))
    from services.metrics.adapters.base import labeled
    for host, role in (("mgr1", "PRIMARY"), ("mgr2", "SECONDARY"), ("mgr3", "SECONDARY")):
        eq(f"member_up{{{host}/{role}}}=1",
           v.get(labeled("dbm_mysql_mgr_member_up", member=host, role=role)), 1.0)

    mixed = [
        ("uuid-mgr1", "mgr1", "ONLINE", "PRIMARY"),
        ("uuid-mgr2", "mgr2", "UNREACHABLE", "SECONDARY"),
    ]
    v = await collect(FakeCursor(mixed, stats_normal()))
    eq("UNREACHABLE 成员 up=0",
       v.get(labeled("dbm_mysql_mgr_member_up", member="mgr2", role="SECONDARY")), 0.0)
    n_up = sum(1 for k in v if str(k).startswith("('dbm_mysql_mgr_member_up'"))
    eq("两个成员 → 两条 member_up series", n_up, 2)


# ─────────────────────────────────────────────────────────────
# E 声明层
# ─────────────────────────────────────────────────────────────

MGR_SPECS = (
    "dbm_mysql_mgr_is_member", "dbm_mysql_mgr_members_online",
    "dbm_mysql_mgr_view_size", "dbm_mysql_mgr_majority_ok",
    "dbm_mysql_mgr_member_up", "dbm_mysql_mgr_queue_transactions",
    "dbm_mysql_mgr_applier_queue", "dbm_mysql_mgr_conflicts_total",
    "dbm_mysql_mgr_local_rollback_total", "dbm_mysql_mgr_view_id",
    "dbm_mysql_super_read_only",
)


def test_declaration() -> None:
    section("E 声明层")

    from services.metrics import registry
    from services.metrics.adapters.mysql import MySQLAdapter

    missing = [n for n in MGR_SPECS if n not in registry.REGISTRY]
    eq("11 个指标全部注册", missing, [])

    not_emitted = [n for n in MGR_SPECS if n not in MySQLAdapter.EMITS]
    eq("全部在 EMITS 里声明", not_emitted, [])

    dup = [n for n in MGR_SPECS if list(MySQLAdapter.EMITS).count(n) != 1]
    eq("EMITS 无重复声明", dup, [])

    bad_cat = [n for n in MGR_SPECS
               if registry.REGISTRY[n].category not in ("replication", "availability")]
    eq("category 落在 replication/availability", bad_cat, [])

    eq("conflicts_total 是 counter",
       registry.REGISTRY["dbm_mysql_mgr_conflicts_total"].kind, "counter")
    eq("local_rollback_total 是 counter",
       registry.REGISTRY["dbm_mysql_mgr_local_rollback_total"].kind, "counter")
    eq("majority_ok 是 gauge",
       registry.REGISTRY["dbm_mysql_mgr_majority_ok"].kind, "gauge")

    only_mysql = [n for n in MGR_SPECS
                  if registry.REGISTRY[n].db_types != ("mysql",)]
    eq("只在 mysql 上声明", only_mysql, [])

    no_note = [n for n in MGR_SPECS if not registry.REGISTRY[n].note]
    eq("每条都写了口径说明", no_note, [])

    # 状态类指标不该被误标成 counter（否则 rate() 会算出无意义的斜率）
    state_metrics = [n for n in MGR_SPECS
                     if n in ("dbm_mysql_mgr_is_member", "dbm_mysql_mgr_majority_ok",
                              "dbm_mysql_mgr_members_online", "dbm_mysql_mgr_view_size",
                              "dbm_mysql_mgr_member_up")
                     and registry.REGISTRY[n].kind != "gauge"]
    eq("状态类指标均为 gauge", state_metrics, [])


# ─────────────────────────────────────────────────────────────
# F 门禁
# ─────────────────────────────────────────────────────────────

async def test_gate() -> None:
    section("F db_type 门禁")

    for t in ("tidb", "starrocks", "doris", "oceanbase", "postgresql"):
        v = await collect(FakeCursor(members_3_online(), stats_normal()), db_type=t)
        eq(f"{t} 不输出 MGR 指标（协议相同但语义不同）", v, {})


# ─────────────────────────────────────────────────────────────
# G 组合判据
# ─────────────────────────────────────────────────────────────

async def test_orphan_writable() -> None:
    section("G 组合判据：游离 + 可写")

    from services.metrics.adapters.mysql import _flag

    eq("_flag('ON')=1", _flag("ON"), 1.0)
    eq("_flag('OFF')=0", _flag("OFF"), 0.0)
    eq("_flag('1')=1（有的版本给 1）", _flag("1"), 1.0)
    eq("_flag('0')=0", _flag("0"), 0.0)
    eq("_flag('TRUE')=1", _flag("TRUE"), 1.0)
    eq("_flag(None)=None（缺失不补 0）", _flag(None), None)

    # 危险状态：不在组内 + super_read_only=0 → 两个信号同时成立
    v = await collect(FakeCursor([(None, None, "OFFLINE", None)], stats_normal()))
    is_member = v.get("dbm_mysql_mgr_is_member")
    sro = _flag("OFF")
    check("游离且可写：两个判据同时成立 → 可被规则检出",
          is_member == 0.0 and sro == 0.0, f"is_member={is_member} sro={sro}")

    # 安全状态：正常主库 is_member=1，不会误触发
    v2 = await collect(FakeCursor(members_3_online(), stats_normal()))
    check("正常主库不会被误判为游离可写",
          not (v2.get("dbm_mysql_mgr_is_member") == 0.0 and _flag("OFF") == 0.0))


# ─────────────────────────────────────────────────────────────
# H 通知面
# ─────────────────────────────────────────────────────────────

def test_surfaces() -> None:
    section("H 趋势 / 模板 / promql")

    from services.vm_client import TREND_METRICS, build_trend_promql

    for key in ("mgr_members_online", "mgr_majority_ok", "mgr_applier_queue",
                "mgr_queue_transactions", "mgr_orphan_writable"):
        check(f"TREND_METRICS 有 {key}", key in TREND_METRICS, "")

    # 每个 MGR 趋势项都要能构造出 promql，且带 instance_id 过滤
    for key in ("mgr_members_online", "mgr_majority_ok", "mgr_applier_queue",
                "mgr_queue_transactions", "mgr_orphan_writable"):
        try:
            q = build_trend_promql(key, 42)
            ok = 'instance_id="42"' in q
        except Exception as e:  # noqa: BLE001
            ok = False
            q = f"<{e}>"
        check(f"{key} 能构造 promql", ok, q)

    # 游离可写必须两个条件都命中，否则会误伤正常停机或正常主库
    q = build_trend_promql("mgr_orphan_writable", 7)
    check("游离可写 promql 含 is_member==0", "dbm_mysql_mgr_is_member" in q, q)
    check("游离可写 promql 含 super_read_only==0", "dbm_mysql_super_read_only" in q, q)
    check("游离可写 promql 用 and 连接", " and " in q, q)

    from services import rule_template_service as rts
    names = {r["name"] for r in rts.SEEDS["mysql"]}
    for n in ("MGR 失去多数派", "MGR 游离节点仍可写", "MGR 认证队列积压"):
        check(f"MySQL 模板含「{n}」", n in names, "")

    # 模板里的 metric 键必须都能在 TREND_METRICS 定位，否则规则装了永远不触发
    bad = [r["metric"] for r in rts.SEEDS["mysql"] if r["metric"] not in TREND_METRICS]
    eq("所有 MySQL 模板 metric 都在 TREND_METRICS", bad, [])

    eq("MySQL 模板总数 21", len(rts.SEEDS["mysql"]), 21)

    lv = {r["name"]: r["level"] for r in rts.SEEDS["mysql"]}
    eq("失去多数派是 critical", lv.get("MGR 失去多数派"), "critical")
    eq("游离可写是 critical", lv.get("MGR 游离节点仍可写"), "critical")
    eq("队列积压是 warning", lv.get("MGR 认证队列积压"), "warning")


# ─────────────────────────────────────────────────────────────
# I 真机（可选）
# ─────────────────────────────────────────────────────────────

async def test_live() -> None:
    section("I 真机（可选）")

    host = os.environ.get("DBM_MGR_HOST")
    if not host:
        skip("MGR 真机采集", "未配置 DBM_MGR_HOST")
        return

    port = int(os.environ.get("DBM_MGR_PORT", "3308"))
    user = os.environ.get("DBM_MGR_USER", "root")
    pwd = os.environ.get("DBM_MGR_PASSWORD", "")

    from types import SimpleNamespace
    from services.metrics.adapters.mysql import MySQLAdapter

    conn = SimpleNamespace(host=host, port=port, username=user, db_type="mysql")
    try:
        v = await MySQLAdapter.collect(conn, pwd, instance_id=9001)
    except Exception as e:  # noqa: BLE001
        skip("MGR 真机采集", f"连接失败：{e}")
        return

    eq("真机 → is_member=1", v.get("dbm_mysql_mgr_is_member"), 1.0)
    check("真机 → members_online ≥ 1", (v.get("dbm_mysql_mgr_members_online") or 0) >= 1)
    check("真机 → view_size ≥ members_online",
          (v.get("dbm_mysql_mgr_view_size") or 0) >= (v.get("dbm_mysql_mgr_members_online") or 0))
    check("真机 → majority_ok=1", v.get("dbm_mysql_mgr_majority_ok") == 1.0)
    check("真机 → 有 member_up series",
          any("member_up" in str(k) for k in v))


# ─────────────────────────────────────────────────────────────

async def main() -> int:
    print("═" * 66)
    print("MGR 采集回归")
    print("═" * 66)

    await test_detect()
    await test_stats()
    await test_quorum()
    await test_labels()
    test_declaration()
    await test_gate()
    await test_orphan_writable()
    test_surfaces()
    await test_live()

    print("\n" + "═" * 66)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项，跳过 {len(SKIP)} 项")
    if FAIL:
        print("\n失败明细：")
        for f in FAIL:
            print(f"  ✗ {f}")
    if SKIP:
        print("\n跳过明细：")
        for s in SKIP:
            print(f"  ⊘ {s}")
    print("═" * 66)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
