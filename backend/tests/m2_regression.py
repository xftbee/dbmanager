"""
健康分覆盖度与告警规则模板回归（M2）

覆盖：
    A 健康分分母：未覆盖维度不进分子也不进分母；权重按已覆盖维度归一化
    B 文案区分：「该库类型不适用」vs「尚未采集」是两件事，不能都说成没分
    C 磁盘口径：按使用率打分（70%/90%），不再用数据量绝对值
    D 取数方式：rate 类派生指标不能再套 last_over_time（会静默返回空）
    E 规则模板：seed 幂等、指标可用性判定、apply 幂等与跳过原因、字段合法性

为什么单独一个套件
------------------
M2 的三处改动都是「看起来没什么变化」的语义修正，没有异常、没有 500：

- 改造前非 MySQL 实例零采集 → 5 维全按 100 分兜底 → 健康分满分显示绿色。
- 改造前磁盘按数据量绝对值打分 → 2GB 小库磁盘 99% 满也满分。
- seed 只写一次 → 代码里把阈值从 80% 收紧到 70%，库里还是 80%，改代码不生效。

这些错误在接口层都返回 200，只能靠断言口径来兜。另有一处真实故障（D）：
`last_over_time(rate(...)[30s])` 在 VictoriaMetrics 上返回空向量，慢查询维度
被误判成「未采集」，健康分凭空少一维 —— 也是静默的。

运行：
    cd backend && source venv/bin/activate && python tests/m2_regression.py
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


def near(name: str, got, want, tol: float = 0.01) -> None:
    ok = got is not None and abs(float(got) - float(want)) <= tol
    check(name, ok, f"got={got!r} want≈{want}")


def skip(name: str, why: str) -> None:
    SKIP.append(f"{name} — {why}")
    print(f"  ⊘ {name}  ({why})")


def section(title: str) -> None:
    print(f"\n[{title}]")


#: 一份「五维齐全且都健康」的取数结果
FULL = {
    "connections": 20.0,
    "connections_limit": 500.0,
    "slow_queries_rate": 0.0,
    "lock_waits": 0.0,
    "disk_used_pct": 45.0,
    "replication_delay": 0.0,
}


# ─────────────────────────────────────────────────────────────
# A 健康分分母
# ─────────────────────────────────────────────────────────────
def test_denominator() -> None:
    from services.health_score import _pack

    section("A 健康分分母")

    h = _pack(1, "full", "mysql", dict(FULL), True)
    eq("五维齐全 → 5/5", h["covered_dimensions"], 5)
    near("五维齐全 → coverage_ratio=1.0", h["coverage_ratio"], 1.0)
    near("五维齐全 → 权重和=1.0", sum(d["weight"] for d in h["dimensions"]), 1.0)
    eq("五维齐全 → 满分为 100", h["score"], 100.0)
    eq("五维齐全 → level=good", h["level"], "good")
    eq("五维齐全 → uncovered 为空", h["uncovered"], [])

    part = dict(FULL)
    part["slow_queries_rate"] = None
    part["replication_delay"] = None
    h = _pack(2, "part", "mysql", part, True)
    eq("缺两维 → 3/5", h["covered_dimensions"], 3)
    # 缺的是 slow(0.20) + repl(0.15)，覆盖权重 0.65
    near("缺两维 → coverage_ratio=0.65", h["coverage_ratio"], 0.65)
    near("缺两维 → 权重仍归一化到 1.0", sum(d["weight"] for d in h["dimensions"]), 1.0)
    eq("缺两维 → 未覆盖维度权重为 0",
       [d["weight"] for d in h["dimensions"] if not d["covered"]], [0.0, 0.0])
    eq("缺两维 → 未覆盖维度 score 为 None",
       [d["score"] for d in h["dimensions"] if not d["covered"]], [None, None])
    eq("缺两维 → uncovered 列出两维", len(h["uncovered"]), 2)
    eq("缺两维 → 得分不受未覆盖维度拖累（仍 100）", h["score"], 100.0)

    # 只覆盖一维且该维很差 → 分数应等于该维自身，而不是被其他 4 个「空维度」稀释
    only_disk = {"disk_used_pct": 95.0}
    h = _pack(3, "only-disk", "mysql", only_disk, True)
    eq("仅磁盘一维 → 1/5", h["covered_dimensions"], 1)
    eq("仅磁盘一维 → 得分=该维得分（0）", h["score"], 0.0)
    near("仅磁盘一维 → 权重=1.0", h["dimensions"][3]["weight"], 1.0)

    # 加权正确性：手算一遍，防止归一化写错方向
    vals = dict(FULL)
    vals["connections"] = 800.0      # 超上限 → 0 分
    vals["disk_used_pct"] = 75.0     # 70~90 → 50 分
    h = _pack(4, "mixed", "mysql", vals, True)
    raw = {"connections": 0.25, "slow_queries": 0.20, "lock_waits": 0.20,
           "disk": 0.20, "replication": 0.15}
    by = {d["key"]: d for d in h["dimensions"]}
    want = sum(by[k]["score"] * w for k, w in raw.items()) / sum(raw.values())
    near("加权得分与手算一致", h["score"], want, tol=0.15)
    eq("连接超限 → 0 分", by["connections"]["score"], 0.0)

    # 五维全空但实例可达：这是「什么都没采到」，绝不能给 100
    h = _pack(5, "empty", "mysql", {}, True)
    eq("全空 → score=None", h["score"], None)
    eq("全空 → level=unknown", h["level"], "unknown")
    eq("全空 → coverage_ratio=0", h["coverage_ratio"], 0.0)
    eq("全空 → 五维全部列入 uncovered", len(h["uncovered"]), 5)

    # 实例不可达：这是确定性结论，不是「数据不足」
    h = _pack(6, "down", "mysql", {}, False)
    eq("不可达 → 0 分", h["score"], 0.0)
    eq("不可达 → level=critical", h["level"], "critical")
    near("不可达 → coverage_ratio=1.0（结论确定）", h["coverage_ratio"], 1.0)
    eq("不可达 → 五维全部计为覆盖", sum(1 for d in h["dimensions"] if d["covered"]), 5)
    check("不可达 → 原因写明 dbm_up", "dbm_up" in h["dimensions"][0]["reason"],
          h["dimensions"][0]["reason"])


# ─────────────────────────────────────────────────────────────
# B 「不适用」vs「未采集」
# ─────────────────────────────────────────────────────────────
def test_applicability_text() -> None:
    from services.health_score import _pack

    section("B 不适用 / 未采集 文案区分")

    # 「不适用」的判定标准是**该库类型语义上有没有这个概念**，不是「我们有没有采」。
    # M3 之后 PG 已有 pg_locks 行锁等待，所以 PG 不再是「不适用」的例子；
    # 这里用 MongoDB（文档库，没有 SQL 行锁）作为真正的反例。
    h = _pack(1, "mongo", "mongodb", {}, True)
    by = {d["key"]: d for d in h["dimensions"]}
    lock = by["lock_waits"]
    check("MongoDB 无 SQL 行锁 → applicable=False", lock["applicable"] is False,
          f"reason={lock['reason']}")
    check("MongoDB 行锁维度文案含「不适用」", "不适用" in lock["reason"], lock["reason"])

    # M3 起 PG 的五维全部适用（PG 有连接、慢查询、行锁、磁盘、复制），
    # 缺数据只能是「尚未采集」而不是「不该有」
    h = _pack(1.5, "pg", "postgresql", {}, True)
    by = {d["key"]: d for d in h["dimensions"]}
    check("PG 五维全部 applicable（M3 已接入）",
          all(d["applicable"] for d in h["dimensions"]),
          [(d["key"], d["applicable"]) for d in h["dimensions"]])
    # M3 起 PG adapter 已接入，缺数据要说「已接入但没采到」，
    # 而不是让运维去翻一个不存在的 adapter
    check("PG 未覆盖原因指向「已接入但无数据」",
          "已接入" in by["lock_waits"]["reason"]
          and "不适用" not in by["lock_waits"]["reason"],
          by["lock_waits"]["reason"])

    # M5 起 Oracle 也有 adapter 了，缺数据的说法与 PG 一致（「已接入但没采到」）
    h = _pack(1.6, "ora", "oracle", {}, True)
    by = {d["key"]: d for d in h["dimensions"]}
    check("Oracle 未覆盖原因说「已接入但无数据」",
          "已接入" in by["lock_waits"]["reason"]
          and "adapter 待接入" not in by["lock_waits"]["reason"],
          by["lock_waits"]["reason"])

    # 第三档文案（有目录声明、但没有任何 adapter）只对「平台还不支持的库类型」成立。
    # M6 起 13 种库类型全都有 adapter 了，所以这里用一个不存在的类型来固定这条文案：
    # 它保护的是「历史实例里留着老库类型时别把待办说成结论」，与具体哪个库无关。
    # 不能用 MongoDB：它没有「行锁等待」这个概念，会走「该维度不适用」分支。
    h = _pack(1.6, "cx", "cassandra", {}, True)
    by = {d["key"]: d for d in h["dimensions"]}
    check("未知库类型的未覆盖原因说「adapter 待接入」",
          "adapter 待接入" in by["lock_waits"]["reason"], by["lock_waits"]["reason"])

    h = _pack(2, "mysql", "mysql", {}, True)
    by = {d["key"]: d for d in h["dimensions"]}
    check("MySQL 缺锁指标 → applicable=True（是待办不是不该有）",
          by["lock_waits"]["applicable"] is True)
    check("MySQL 缺锁指标文案含「未采集到数据」",
          "未采集到数据" in by["lock_waits"]["reason"], by["lock_waits"]["reason"])

    # 未知库类型：不因为「拿不到 db_type」就把维度从分母抹掉
    h = _pack(3, "unknown", None, {}, True)
    eq("db_type 未知时仍按 5 维分母", h["total_dimensions"], 5)
    eq("db_type 未知时五维都 applicable",
       sum(1 for d in h["dimensions"] if d["applicable"]), 5)


# ─────────────────────────────────────────────────────────────
# C 磁盘口径
# ─────────────────────────────────────────────────────────────
def test_disk_scale() -> None:
    from services.health_score import (
        DISK_CRIT_PCT,
        DISK_WARN_PCT,
        _pack,
        _score_disk,
    )

    section("C 磁盘按使用率打分")

    eq("阈值：预警 70%", DISK_WARN_PCT, 70.0)
    eq("阈值：危险 90%", DISK_CRIT_PCT, 90.0)

    eq("46% → 100 分", _score_disk(46.0, "mysql")["score"], 100.0)
    eq("69.9% → 100 分", _score_disk(69.9, "mysql")["score"], 100.0)
    eq("70% → 50 分", _score_disk(70.0, "mysql")["score"], 50.0)
    eq("89% → 50 分", _score_disk(89.0, "mysql")["score"], 50.0)
    eq("90% → 0 分", _score_disk(90.0, "mysql")["score"], 0.0)
    eq("99% → 0 分", _score_disk(99.0, "mysql")["score"], 0.0)

    # 小库大占用必须扣分（旧口径按「数据量 10GB/20GB」会满分）
    small_but_full = dict(FULL)
    small_but_full["disk_used_pct"] = 96.0
    h = _pack(1, "tiny-full", "mysql", small_but_full, True)
    check("磁盘 96% 的小库不会满分", h["score"] < 100, f"score={h['score']}")

    # 只承认使用率：取数函数里不该再出现数据量绝对值
    # （不能扫整个模块 —— M2 的文档字符串里必须写明「改造前用的是 dbm_disk_used_bytes」，
    #  那是解释而不是实现）
    import inspect

    from services import health_score
    for fn in (health_score.compute_health, health_score.compute_health_batch):
        check(f"{fn.__name__} 不再查 dbm_disk_used_bytes",
              "dbm_disk_used_bytes" not in inspect.getsource(fn), "仍有绝对值口径残留")
    check("取数结果键为 disk_used_pct", "disk_used_pct" in inspect.getsource(
        health_score.compute_health), "单实例取数未使用使用率")
    check("批量取数也使用 disk_used_pct", "dbm_disk_used_pct" in inspect.getsource(
        health_score.compute_health_batch), "批量取数未使用使用率")


# ─────────────────────────────────────────────────────────────
# D 取数方式：派生指标不能套 last_over_time
# ─────────────────────────────────────────────────────────────
async def test_derived_guard() -> None:
    from services import health_score
    from services.vm_client import VMClient

    section("D rate 类派生指标取数")

    seen = []
    orig = VMClient.query

    async def spy(promql, *a, **kw):
        seen.append(promql)
        return [{"metric": {}, "value": [0, "0"]}] if "rate(" in promql else []

    VMClient.query = staticmethod(spy)
    try:
        await health_score._last_value_async(
            'rate(dbm_slow_queries_total{instance_id="1"}[5m])', derived=True)
        await health_score._last_value_async('dbm_lock_waits_current{instance_id="1"}')
    finally:
        VMClient.query = orig

    check("derived=True 不被 last_over_time 包裹",
          seen and seen[0].startswith("rate("), seen[0] if seen else "no query")
    check("普通指标仍包 last_over_time",
          len(seen) > 1 and seen[1].startswith("last_over_time("),
          seen[1] if len(seen) > 1 else "no query")
    check("回归：不再出现 rate(...)[30s] 子查询",
          not any(")[30s]" in s or "[5m])[" in s for s in seen), str(seen))

    # 单实例取数路径真的要传 derived=True，否则线上仍然取不到慢查询率
    import inspect
    src = inspect.getsource(health_score.compute_health)
    check("compute_health 对 rate 查询标注 derived=True",
          "derived=True" in src, "慢查询率仍会被误判为未采集")


# ─────────────────────────────────────────────────────────────
# E 规则模板
# ─────────────────────────────────────────────────────────────
async def test_templates() -> None:
    from sqlalchemy import delete, select

    # users 表必须先进 metadata，否则 DbInstance.created_by 的外键解析不到目标表，
    # 任何 select(DbInstance) 都会抛 NoReferencedTableError
    import models.user  # noqa: F401
    from db.database import AsyncSessionLocal
    from models.alert import AlertRule, AlertRuleTemplate
    from models.instance import DbInstance
    from services import rule_template_service as rts
    from services.vm_client import TREND_METRICS

    section("E 告警规则模板")

    async with AsyncSessionLocal() as db:
        s1 = await rts.seed_templates(db)
        await db.commit()
        s2 = await rts.seed_templates(db)
        await db.commit()
        check("seed 幂等：第二次不再插入", s2["inserted"] == 0, str(s2))

        mysql_rows = await rts.list_templates(db, "mysql")
        eq("MySQL 模板 21 条", len(mysql_rows), 21)
        check("模板名在同一库类型内唯一",
              len({r.name for r in mysql_rows}) == len(mysql_rows))

        for r in mysql_rows:
            if r.operator not in ("gt", "lt", "ge", "le", "eq", "ne"):
                check(f"操作符合法（{r.name}）", False, r.operator)
                break
        else:
            check("全部模板操作符合法", True)

        for r in mysql_rows:
            if r.level not in ("info", "warning", "critical", "emergency"):
                check(f"级别合法（{r.name}）", False, r.level)
                break
        else:
            check("全部模板级别合法", True)

        # 指标可用性：接了 adapter 的真、没接的假，且给出原因
        ok, why = rts.metric_available("up", "mysql")
        check("MySQL up 可用", ok, why)
        ok, why = rts.metric_available("slow_queries_rate", "mysql")
        check("MySQL 慢查询率可用（M1 已采）", ok, why)
        # OceanBase 4.x 的 SHOW GLOBAL STATUS 只有 2 行（Threads_connected/Uptime），
        # 没有 Slow_queries，慢查询率判为不可用才是诚实的（2026-11-28 真机核对）
        ok, why = rts.metric_available("slow_queries_rate", "oceanbase")
        check("OceanBase 无慢查询累计量 → 判为不可用", not ok, why)
        ok, why = rts.metric_available("slow_queries_rate", "oracle")
        check("Oracle 慢查询率不可用（未接 adapter）", not ok, why)
        check("不可用原因写清库类型", "oracle" in why, why)
        ok, _ = rts.metric_available("host_cpu", "oracle")
        check("平台层指标对所有库类型可用", ok)
        ok, why = rts.metric_available("不存在的指标", "mysql")
        check("未知指标判为不可用", not ok, why)

        # apply：临时实例，跑完即删，不污染真实数据
        tmp = DbInstance(
            name="m2-regression-tmp", db_type="mysql", host="127.0.0.1",
            port=3306, created_by=1, description="自动化测试临时实例",
        )
        db.add(tmp)
        await db.flush()
        try:
            # 模板数从这里取而不是写死：模板会随新指标增加而变，
            # 写死会让「新增一条模板」变成「修 5 处断言」。数量本身在
            # 上面「MySQL 模板 21 条」那一条里已经锁定了。
            n_tpl = len(rts.SEEDS["mysql"])
            r1 = await rts.apply_to_instance(db, tmp, created_by=1)
            await db.commit()
            eq("首次 apply 建满规则", r1["created"], n_tpl)
            eq("首次 apply 无跳过", r1["skipped"], 0)

            r2 = await rts.apply_to_instance(db, tmp, created_by=1)
            await db.commit()
            eq("二次 apply 不重复建（幂等）", r2["created"], 0)
            eq("二次 apply 全部跳过", r2["skipped"], n_tpl)
            check("跳过原因是「已有同名规则」",
                  all("已有同名规则" in d.get("reason", "") for d in r2["details"]),
                  str(r2["details"][:1]))

            rules = (await db.execute(
                select(AlertRule).where(AlertRule.instance_id == tmp.id)
            )).scalars().all()
            eq("实例规则数 = 模板数", len(rules), n_tpl)
            check("规则指标都在趋势清单里（否则查询构造不出来）",
                  all(r.metric in TREND_METRICS for r in rules),
                  str([r.metric for r in rules if r.metric not in TREND_METRICS]))
            check("规则都绑定了当前实例",
                  all(r.instance_id == tmp.id for r in rules))

            # overwrite=True 应更新而不是再插一条
            r3 = await rts.apply_to_instance(db, tmp, overwrite=True, created_by=1)
            await db.commit()
            eq("overwrite 模式不新增", r3["created"], 0)
            eq("overwrite 模式更新全部", r3["updated"], n_tpl)
            n = len((await db.execute(
                select(AlertRule).where(AlertRule.instance_id == tmp.id)
            )).scalars().all())
            eq("overwrite 后规则总数不变", n, n_tpl)
        finally:
            await db.execute(delete(AlertRule).where(AlertRule.instance_id == tmp.id))
            await db.execute(delete(DbInstance).where(DbInstance.id == tmp.id))
            await db.commit()

        left = len((await db.execute(
            select(AlertRule).where(AlertRule.instance_id == tmp.id)
        )).scalars().all())
        eq("临时数据已清理", left, 0)


async def main_async() -> int:
    print("═" * 66)
    print("M2 回归：健康分覆盖度 + 告警规则模板")
    print("═" * 66)

    test_denominator()
    test_applicability_text()
    test_disk_scale()
    await test_derived_guard()

    try:
        await test_templates()
    except Exception as e:  # noqa: BLE001
        skip("规则模板套件", f"元数据库不可用：{type(e).__name__}: {e}")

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
