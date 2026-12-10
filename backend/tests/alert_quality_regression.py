"""告警质量看板回归

守的是「数字看起来合理、其实口径错了」这一类缺陷 —— 质量看板上没有一个数字
会因为算错而报错，它只会安安静静地骗人。所以把口径钉成用例：

A. 分位数与样本不足
   - 空输入返回 None，**不返回 0**（0 秒 MTTR 会被读成「恢复得很快」）
   - 样本 < 5 标 insufficient，但仍给出真实值，不藏
   - coverage_pct 用「有值样本 / 总事件」

B. 时延口径
   - for_seconds=0 的事件 first_hit == fired，检出时延恒为 0：这类样本单独
     计数，不进均值分母，否则「全是立即触发」会让 MTTD 完美等于 0
   - 负时间差（时钟回拨）丢弃并计数，不取绝对值（掰正会掩盖写入侧缺陷）
   - ack 晚于 resolved 的「补点确认」照样算 ack 时延，但单独标注
   - MTTR 只统计 status=resolved
   - aware / naive datetime 混用不得抛 TypeError

C. 误报率分母
   - 未判定事件既不算分子也不算分母；一条没判时误报率是 None，不是 0%
   - 全判为真实 → 0.0%（这与「没人判」必须区分开）

D. 阈值建议
   - 样本 < 3 不给建议
   - gt 规则：误报值上界 × 1.05，且不低于现阈值
   - lt 规则：误报值下界 × 0.95，且不高于现阈值
   - eq 不给建议（改阈值等于换条件）
   - 规则已删 → 无从应用，不出建议

E. 组装
   - 空窗口：daily 仍补齐 window_days 天（全是真实的「当天没事件」，不是查不到）
   - by_rule 的 label 优先用冗余 rule_name，规则删了也能读

F. 真库
   - evaluate_quality 结构完整
   - instance_ids=[] 时返回空集（不能退化成「不加条件查全部」）

运行：
  cd backend && source venv/bin/activate && python tests/alert_quality_regression.py
"""
import asyncio
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.disable(logging.INFO)

from services.alert_quality_service import (  # noqa: E402
    build_quality, compute_false_positive, compute_latencies, daily_trend,
    percentile, suggest_threshold, summarize_durations, _round_sig,
)

PASS, FAIL = [], []

T0 = datetime(2026, 12, 10, 10, 0, 0)


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name:64s} {str(detail)[:60]}")


def ev(eid: int = 1, *, rule_id=None, rule_name=None, level="warning",
       source="rule", status="resolved", metric_value=None,
       fp=None, first_hit=None, fired=None, acked=None, resolved=None,
       instance_id=1, metric="qps"):
    return SimpleNamespace(
        id=eid, rule_id=rule_id, rule_name=rule_name, level=level, source=source,
        status=status, metric=metric, instance_id=instance_id,
        metric_value=metric_value, false_positive=fp,
        first_hit_at=first_hit, fired_at=fired or T0,
        acked_at=acked, resolved_at=resolved,
    )


def rule(rid: int, name: str, operator: str, threshold: float, mode="gt"):
    return SimpleNamespace(
        id=rid, name=name, operator=operator, threshold=threshold,
        instance_id=1, metric="qps", level="warning",
    )


# ── A. 分位数与样本不足 ────────────────────────────────────────

def test_percentile():
    check("A1 空输入返回 None（不是 0）", percentile([], 50) is None)
    check("A2 单值返回自身", percentile([7.0], 90) == 7.0)
    check("A3 [1,2,3,4] P50 = 2.5", percentile([1, 2, 3, 4], 50) == 2.5,
          percentile([1, 2, 3, 4], 50))
    check("A4 [1,2,3,4] P90 = 3.7", percentile([1, 2, 3, 4], 90) == 3.7,
          percentile([1, 2, 3, 4], 90))
    check("A5 乱序输入不影响分位", percentile([4, 1, 3, 2], 50) == 2.5)

    empty = summarize_durations([], 0)
    check("A6 无样本 coverage 为 None 而非 0",
          empty["coverage_pct"] is None and empty["samples"] == 0)
    check("A7 无样本 insufficient=True", empty["insufficient"] is True)

    few = summarize_durations([10, 20, 30], 10)
    check("A8 样本<5 标 insufficient 但仍给均值",
          few["insufficient"] is True and few["avg_seconds"] == 20.0,
          few["avg_seconds"])
    check("A9 coverage = 3/10 = 30%", few["coverage_pct"] == 30.0, few["coverage_pct"])

    many = summarize_durations([1, 2, 3, 4, 5, 6], 6)
    check("A10 样本≥5 不再标 insufficient", many["insufficient"] is False)
    check("A11 max_seconds 正确", many["max_seconds"] == 6.0)


# ── B. 时延口径 ────────────────────────────────────────────────

def test_latency():
    # immediate：first_hit == fired
    e1 = ev(1, first_hit=T0, fired=T0, acked=T0 + timedelta(seconds=60),
            resolved=T0 + timedelta(seconds=300))
    # for_seconds=30：first_hit 比 fired 早 30s
    e2 = ev(2, first_hit=T0 - timedelta(seconds=30), fired=T0,
            acked=T0 + timedelta(seconds=120), resolved=T0 + timedelta(seconds=600))

    lat = compute_latencies([e1, e2])
    check("B1 立即触发样本单列计数", lat["immediate_triggers"] == 1,
          lat["immediate_triggers"])
    check("B2 检出时延只统计 >0 样本（1 条）",
          lat["detect_lag"]["samples"] == 1 and lat["detect_lag"]["p50_seconds"] == 30.0,
          lat["detect_lag"])
    check("B3 确认时延含两条样本",
          lat["ack_latency"]["samples"] == 2 and lat["ack_latency"]["p50_seconds"] == 90.0,
          lat["ack_latency"]["p50_seconds"])
    check("B4 MTTR 两条样本 P50 = 450",
          lat["recover_latency"]["p50_seconds"] == 450.0,
          lat["recover_latency"]["p50_seconds"])

    # 负时间差：fired 早于 first_hit（时钟回拨）
    e3 = ev(3, first_hit=T0, fired=T0 - timedelta(seconds=20))
    lat3 = compute_latencies([e3])
    check("B5 负时间差不进均值", lat3["detect_lag"]["samples"] == 0)
    check("B6 负时间差计入 invalid_timestamp_samples",
          lat3["invalid_timestamp_samples"] == 1, lat3["invalid_timestamp_samples"])

    # ack 晚于 resolved（补点确认）
    e4 = ev(4, first_hit=T0, fired=T0, resolved=T0 + timedelta(seconds=60),
            acked=T0 + timedelta(seconds=600))
    lat4 = compute_latencies([e4])
    check("B7 resolved 之后补点确认仍算 ack 时延",
          lat4["ack_latency"]["samples"] == 1 and lat4["ack_latency"]["p50_seconds"] == 600.0)
    check("B8 补点确认单独计数", lat4["acked_after_resolved"] == 1)

    # MTTR 只认 status=resolved
    e5 = ev(5, status="firing", first_hit=T0, fired=T0,
            resolved=T0 + timedelta(seconds=100))
    lat5 = compute_latencies([e5])
    check("B9 非 resolved 状态不计 MTTR", lat5["recover_latency"]["samples"] == 0)

    # aware / naive 混用
    e6 = ev(6, first_hit=T0.replace(tzinfo=timezone.utc), fired=T0,
            resolved=datetime(2026, 12, 10, 10, 10, 0, tzinfo=timezone.utc))
    try:
        lat6 = compute_latencies([e6])
        ok = lat6["recover_latency"]["samples"] == 1
        detail = lat6["recover_latency"]["p50_seconds"]
    except TypeError as exc:
        ok, detail = False, f"TypeError: {exc}"
    check("B10 aware/naive 混用不抛 TypeError", ok, detail)


# ── C. 误报率分母 ──────────────────────────────────────────────

def test_false_positive():
    none_judged = [ev(i) for i in range(4)]
    fp0 = compute_false_positive(none_judged)
    check("C1 一条没判时误报率是 None（不是 0%）", fp0["fp_rate_pct"] is None,
          fp0["fp_rate_pct"])
    check("C2 未判定数 = 全部", fp0["unjudged"] == 4)
    check("C3 提示语说明无法计算", "无法计算" in (fp0["note"] or ""))

    mixed = ([ev(10, fp=True), ev(11, fp=True)]
             + [ev(i, fp=False) for i in (12, 13, 14)]
             + [ev(i) for i in (15, 16, 17, 18, 19)])
    fpm = compute_false_positive(mixed)
    check("C4 误报率 = 2/5 = 40%", fpm["fp_rate_pct"] == 40.0, fpm["fp_rate_pct"])
    check("C5 未判定 5 条不进分母", fpm["unjudged"] == 5 and fpm["judged"] == 5)
    check("C6 判定覆盖率 = 5/10 = 50%", fpm["judged_coverage_pct"] == 50.0)

    all_true = compute_false_positive([ev(i, fp=False) for i in range(3)])
    check("C7 全判真实 → 0.0%（与「没人判」区分）", all_true["fp_rate_pct"] == 0.0,
          all_true["fp_rate_pct"])


# ── D. 阈值建议 ────────────────────────────────────────────────

def test_suggestion():
    check("D1 样本<3 不给建议", suggest_threshold("gt", 100, [120, 130]) is None)

    s = suggest_threshold("gt", 100, [100.5, 120, 150])
    check("D2 gt：锚点取误报最大值 ×1.05 = 157.5",
          s is not None and s["suggested_threshold"] == 157.5,
          s and s["suggested_threshold"])
    check("D3 gt：建议值高于现阈值",
          s is not None and s["suggested_threshold"] > s["current_threshold"])
    check("D4 可拦截事件数 = 误报样本数", s is not None and s["interceptable_events"] == 3)

    check("D5 误报值恰好等于阈值时也给出上调（×1.05）",
          (suggest_threshold("gt", 100, [100, 100, 100]) or {}).get("suggested_threshold") == 105.0)

    l = suggest_threshold("lt", 10, [9.5, 8.0, 8.2])
    check("D6 lt：锚点取最小值 ×0.95 = 7.6",
          l is not None and l["suggested_threshold"] == 7.6,
          l and l["suggested_threshold"])
    check("D7 lt：建议值低于现阈值",
          l is not None and l["suggested_threshold"] < l["current_threshold"])

    check("D8 eq 不给建议", suggest_threshold("eq", 100, [120, 130, 140]) is None)
    check("D9 含 None 的误报值被忽略后不足 3 条 → 无建议",
          suggest_threshold("gt", 100, [120, 130, None, None]) is None)
    check("D10 有效位数收敛（不出现浮点尾巴）",
          _round_sig(123.45000000000002, 4) == 123.5, _round_sig(123.45000000000002, 4))


# ── E. 组装 ────────────────────────────────────────────────────

def test_build():
    now = datetime(2026, 12, 10, 12, 0, 0)
    q = build_quality([], [rule(1, "QPS 过高", "gt", 100)], 7, now=now)
    check("E1 空窗口 total=0", q["total_events"] == 0)
    check("E2 daily 补齐 7 天", len(q["daily"]) == 7, len(q["daily"]))
    check("E3 补齐的日子 total=0（不是缺行）", all(d["total"] == 0 for d in q["daily"]))
    check("E4 空窗口误报率 None", q["fp_summary"]["fp_rate_pct"] is None)
    check("E5 窗口起止按含今天计算",
          q["window_start"] == "2026-12-04" and q["window_end"] == "2026-12-10",
          f"{q['window_start']}~{q['window_end']}")
    check("E6 检出时延带口径说明", "固定盲区" in (q["detect_lag"]["note"] or ""))

    # 规则维度 label 用冗余 rule_name（规则已删）
    orphan = ev(20, rule_id=99, rule_name="已删除的规则", fp=True, metric_value=130)
    q2 = build_quality([orphan], [], 7, now=now)
    check("E7 规则已删时 label 仍用冗余名",
          q2["by_rule"][0]["label"] == "已删除的规则", q2["by_rule"][0]["label"])
    check("E8 规则已删 → 不出阈值建议", q2["threshold_suggestions"] == [])

    # 有规则且误报样本够 → 出建议
    evs = [ev(30 + i, rule_id=5, rule_name="QPS 过高", fp=True, metric_value=v)
           for i, v in enumerate([110.0, 130.0, 160.0])]
    q3 = build_quality(evs, [rule(5, "QPS 过高", "gt", 100)], 7, now=now)
    check("E9 样本够 → 出 1 条建议", len(q3["threshold_suggestions"]) == 1,
          len(q3["threshold_suggestions"]))
    check("E10 建议带规则名与指标",
          q3["threshold_suggestions"][0]["rule_name"] == "QPS 过高"
          and q3["threshold_suggestions"][0]["metric"] == "qps")

    # 按级别分桶
    q4 = build_quality([ev(40, level="critical", fp=True), ev(41, level="warning")],
                       [], 7, now=now)
    lvl = {r["key"]: r for r in q4["by_level"]}
    check("E11 分级别桶齐备", set(lvl) == {"critical", "warning"}, set(lvl))
    check("E12 桶内未判定数正确", lvl["warning"]["unjudged"] == 1)

    # daily_trend 跨月边界
    rows = daily_trend([ev(50, fired=datetime(2026, 12, 1, 9, 0, 0))],
                       datetime(2026, 11, 29), datetime(2026, 12, 1))
    check("E13 跨月补零 3 行且末行为 1 条",
          len(rows) == 3 and rows[-1]["total"] == 1, [r["date"] for r in rows])


# ── F. 真库 ────────────────────────────────────────────────────

async def test_db():
    from db.database import AsyncSessionLocal
    from services.alert_quality_service import evaluate_quality

    async with AsyncSessionLocal() as db:
        data = await evaluate_quality(db, window_days=30)
        for key in ("window_days", "fp_summary", "detect_lag", "ack_latency",
                    "recover_latency", "daily", "by_rule", "threshold_suggestions"):
            check(f"F1 结构含 {key}", key in data)
        check("F2 窗口天数回显", data["window_days"] == 30)

        empty = await evaluate_quality(db, window_days=30, instance_ids=[])
        check("F3 空权限集返回 0 事件（不查全量）", empty["total_events"] == 0,
              empty["total_events"])


async def test_suggestion_db():
    """误报样本 → 阈值建议这条链路真正走库时也是通的。

    纯函数用例（E9）只证明「给对了输入能算出来」，证明不了「库里的数据能喂进去」——
    rule_id 关联、metric_value 取值、规则是否还在，任何一环错都只会让建议列表
    安静地空着，页面上看不出异常。
    """
    from sqlalchemy import delete, select

    from db.database import AsyncSessionLocal
    from models.alert import AlertEvent, AlertRule
    from models.instance import DbInstance
    # users 表必须先注册进 metadata：alert_rules.created_by / alert_events.acked_by
    # 的外键指向它，只 import alert 模型时 flush 会抛 NoReferencedTableError
    from models.user import User  # noqa: F401
    from services.alert_quality_service import evaluate_quality

    async with AsyncSessionLocal() as db:
        inst = (await db.execute(select(DbInstance).limit(1))).scalars().first()
        if inst is None:
            check("F4 阈值建议走库（无实例可挂载，跳过）", True, "SKIP")
            return

        rule = AlertRule(
            name="__qtest_qps__", instance_id=inst.id, metric="qps", operator="gt",
            threshold=100.0, level="warning", enabled=False,
        )
        db.add(rule)
        await db.flush()

        now = datetime.now()
        for v in (110.0, 130.0, 160.0):
            db.add(AlertEvent(
                rule_id=rule.id, rule_name=rule.name, instance_id=inst.id, metric="qps",
                metric_value=v, threshold=100.0, level="warning", status="resolved",
                source="rule", dedup_key=f"qtest:{rule.id}:{v}",
                fired_at=now, first_hit_at=now, resolved_at=now,
                false_positive=True, notified=False,
            ))
        await db.commit()

        try:
            data = await evaluate_quality(db, window_days=7)
            hit = [s for s in data["threshold_suggestions"] if s["rule_id"] == rule.id]
            check("F4 误报样本能推出该规则的建议", len(hit) == 1, len(hit))
            if hit:
                check("F5 建议阈值 = 最大误报值 ×1.05",
                      hit[0]["suggested_threshold"] == 168.0, hit[0]["suggested_threshold"])
                check("F6 可拦截数 = 3", hit[0]["interceptable_events"] == 3)
        finally:
            await db.execute(delete(AlertEvent).where(
                AlertEvent.dedup_key.like("qtest:%")))
            await db.execute(delete(AlertRule).where(AlertRule.id == rule.id))
            await db.commit()


async def main_async():
    print("=" * 78)
    print("告警质量看板回归")
    print("=" * 78)

    test_percentile()
    test_latency()
    test_false_positive()
    test_suggestion()
    test_build()

    try:
        await test_db()
    except Exception as e:  # noqa: BLE001
        check("真库（元数据库不可用）", False, f"{type(e).__name__}: {e}")

    try:
        await test_suggestion_db()
    except Exception as e:  # noqa: BLE001
        check("真库阈值建议链路", False, f"{type(e).__name__}: {e}")

    try:
        from db.database import engine
        await engine.dispose()
    except Exception:  # noqa: BLE001
        pass

    print("\n" + "═" * 78)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("\n失败明细：")
        for f in FAIL:
            print(f"  ✗ {f}")
    print("═" * 78)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async()))
