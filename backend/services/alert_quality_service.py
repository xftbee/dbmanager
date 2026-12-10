"""
告警质量看板：检出/确认/恢复时延 + 误报率 + 阈值回灌建议

为什么单独一个服务
------------------
`alert_service.py` 管的是「事件怎么产生、怎么关」，本模块管的是「事件产生得
好不好」。两者读同一张表但问题完全不同，混在一起会让状态机逻辑被统计逻辑污染。

四个指标的口径（**这是本模块最重要的部分**）
--------------------------------------------
1. 检出时延（近似 MTTD）= fired_at - first_hit_at
   first_hit_at 是评估器**第一次看到指标越界**的时刻，fired_at 是事件真正转为
   firing 的时刻。两者之差 = 规则 for_seconds 门槛吃掉的时间。
   注意这不是教科书意义上的 MTTD：真实 MTTD 要从「故障实际发生」算起，而我们
   只有指标采样的视角，因此相对真实故障还有 0 ~ (采样间隔 15s + 评估周期 30s)
   的固定盲区。接口里用 `note` 显式声明这个上界，不假装是精确值。
   for_seconds=0 的规则两者相等，恒为 0 秒 —— 这类样本单独计数（`immediate_samples`），
   不计入均值分母，否则「全是立即触发的规则」会让 MTTD 看起来完美地等于 0。

2. 确认时延（MTTA）= acked_at - fired_at
   只有 firing 之后被人 ack 过的事件才有值。ack 可能发生在 resolved 之后
   （先自己恢复了再有人点确认），此时时延仍然按 fired→acked 算，但会单独标注
   `acked_after_resolved` 计数，避免把「补点确认」当成响应速度。

3. 恢复时延（MTTR）= resolved_at - fired_at
   只统计 status=resolved 且两个时间都在的样本。

4. 误报率 = 判为误报数 / 已判定数
   分母**只算人真的判过的**（false_positive IS NOT NULL）。未判定的事件既不算
   分子也不算分母，单列 `unjudged`。用「总数作分母」是质量看板最常见的自欺：
   没人看的告警会显得全都准。同时给出 `judged_coverage_pct`，让读者知道这个
   误报率建立在多大比例的事件上。

统计一律用中位数（P50）+ P90，不用平均值单独下结论：长尾（一个卡了三天的
事件）能把均值拉到毫无意义的量级，中位数不会。

阈值回灌
--------
误报样本的 `metric_value` 就是「实际值明明没到阈值却被判定为异常」的证据。
对 gt/gte 规则，取误报样本的最大值 × 1.05（且不低于现值）作为建议阈值，
保证历史误报样本全部落在新阈值之下；lt/lte 反之取最小值 × 0.95。
样本少于 `MIN_FP_SAMPLES` 不给建议 —— 3 条样本的 P95 是噪声，不是结论。
建议只是建议，应用仍走 `PUT /alerts/rules/{id}` 的人工动作。
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.alert import AlertEvent, AlertRule

logger = logging.getLogger(__name__)

DEFAULT_WINDOW_DAYS = 30
MAX_WINDOW_DAYS = 365
MIN_FP_SAMPLES = 3          # 少于 3 条误报样本不给阈值建议
MIN_LATENCY_SAMPLES = 5     # 少于 5 条时延样本时，分位数标注为「样本不足」

LEVELS = ("critical", "warning", "info")


# ── 纯函数：分位与时长统计 ────────────────────────────────────

def percentile(values: Sequence[float], p: float) -> Optional[float]:
    """线性插值分位数（p 取 0-100）。空输入返回 None，不返回 0。"""
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    p = max(0.0, min(100.0, float(p)))
    pos = (len(vals) - 1) * p / 100.0
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return vals[lo]
    return vals[lo] + (vals[hi] - vals[lo]) * (pos - lo)


def _round(x: Optional[float], ndigits: int = 1) -> Optional[float]:
    if x is None:
        return None
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return None
    return round(float(x), ndigits)


def _seconds(delta: Optional[timedelta]) -> Optional[float]:
    if delta is None:
        return None
    return delta.total_seconds()


def _sub_later(later: Optional[datetime], earlier: Optional[datetime]) -> Optional[timedelta]:
    """later - earlier；任一侧缺失或为负数（时钟回拨）一律返回 None。

    负数必须丢弃而不是取绝对值：时间差为负说明事件时间戳本身有问题，
    把它掰正会让统计看起来很漂亮，但掩盖了写入侧的缺陷。
    """
    if later is None or earlier is None:
        return None
    delta = later - earlier
    if delta.total_seconds() < 0:
        return None
    return delta


def summarize_durations(values: Sequence[Optional[float]],
                        total_events: int,
                        min_samples: int = MIN_LATENCY_SAMPLES) -> Dict[str, Any]:
    """把一组秒数汇总成 avg / p50 / p90 / max，并给出样本覆盖率。

    `samples < min_samples` 时 `insufficient=True`，但 avg/p50 仍然返回真实值
    （有几条说几条），只是前端要显示「样本不足」而不是把它当结论。
    """
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return {
            "samples": 0, "coverage_pct": None, "insufficient": True,
            "avg_seconds": None, "p50_seconds": None, "p90_seconds": None,
            "max_seconds": None,
        }
    coverage = (len(vals) / total_events * 100.0) if total_events else None
    return {
        "samples": len(vals),
        "coverage_pct": _round(coverage),
        "insufficient": len(vals) < min_samples,
        "avg_seconds": _round(sum(vals) / len(vals)),
        "p50_seconds": _round(percentile(vals, 50)),
        "p90_seconds": _round(percentile(vals, 90)),
        "max_seconds": _round(max(vals)),
    }


def compute_latencies(events: Sequence[Any]) -> Dict[str, Any]:
    """从事件对象序列算出四个时延块。事件只需具备下列属性（ORM 或假对象均可）。"""
    total = len(events)
    detect: List[Optional[float]] = []
    ack: List[Optional[float]] = []
    mttr: List[Optional[float]] = []
    immediate = 0          # for_seconds=0：fired 与 first_hit 同刻，无检出延迟可言
    acked_after_resolved = 0
    neg_or_missing = 0

    for ev in events:
        first_hit = _naive(getattr(ev, "first_hit_at", None))
        fired = _naive(getattr(ev, "fired_at", None))
        acked = _naive(getattr(ev, "acked_at", None))
        resolved = _naive(getattr(ev, "resolved_at", None))

        if first_hit is not None and fired is not None:
            d = _sub_later(fired, first_hit)
            if d is None:
                neg_or_missing += 1
            elif d.total_seconds() == 0:
                immediate += 1
            else:
                detect.append(d.total_seconds())
        else:
            neg_or_missing += 1

        if acked is not None and fired is not None:
            d = _sub_later(acked, fired)
            if d is not None:
                ack.append(d.total_seconds())
                if resolved is not None and acked >= resolved:
                    acked_after_resolved += 1

        if resolved is not None and fired is not None and getattr(ev, "status", "resolved") == "resolved":
            d = _sub_later(resolved, fired)
            if d is not None:
                mttr.append(d.total_seconds())

    return {
        "detect_lag": summarize_durations(detect, total),
        "ack_latency": summarize_durations(ack, total),
        "recover_latency": summarize_durations(mttr, total),
        "immediate_triggers": immediate,
        # 时间戳缺失或为负的样本数：>0 说明写入侧有问题，应当排查而不是忽略
        "invalid_timestamp_samples": neg_or_missing,
        "acked_after_resolved": acked_after_resolved,
    }


def compute_false_positive(events: Sequence[Any]) -> Dict[str, Any]:
    """误报率：分母只含已判定样本。"""
    total = len(events)
    fp = sum(1 for e in events if getattr(e, "false_positive", None) is True)
    tp = sum(1 for e in events if getattr(e, "false_positive", None) is False)
    judged = fp + tp
    unjudged = total - judged
    rate = (fp / judged * 100.0) if judged else None
    return {
        "total": total,
        "judged": judged,
        "false_positive": fp,
        "true_positive": tp,
        "unjudged": unjudged,
        "fp_rate_pct": _round(rate),
        "judged_coverage_pct": _round((judged / total * 100.0) if total else None),
        "note": (
            "误报率 = 误报 / 已判定，未判定事件既不算分子也不算分母。"
            if judged else
            "窗口内没有已判定事件，误报率无法计算（不是 0%）。"
        ),
    }


def group_by(events: Sequence[Any], key_fn, label_fn=None,
             limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """按任意维度分桶并各自算误报率与时延。"""
    buckets: Dict[Any, List[Any]] = {}
    for ev in events:
        buckets.setdefault(key_fn(ev), []).append(ev)

    out: List[Dict[str, Any]] = []
    for key, group in buckets.items():
        fp = compute_false_positive(group)
        lat = compute_latencies(group)
        out.append({
            "key": key,
            "label": (label_fn(key) if label_fn else str(key)),
            "total": fp["total"],
            "judged": fp["judged"],
            "false_positive": fp["false_positive"],
            "unjudged": fp["unjudged"],
            "fp_rate_pct": fp["fp_rate_pct"],
            "p50_recover_seconds": lat["recover_latency"]["p50_seconds"],
            "p50_ack_seconds": lat["ack_latency"]["p50_seconds"],
        })
    out.sort(key=lambda x: (-(x["false_positive"] or 0), -(x["total"] or 0)))
    return out[:limit] if limit else out


def daily_trend(events: Sequence[Any], start: date, end: date) -> List[Dict[str, Any]]:
    """逐日事件数 / 误报数。**没有事件的日子也补 0 行**：

    趋势图的目的是看「哪几天炸了」和「哪天安静」，缺日会让折线跳空、
    把两天的距离画成相邻。这里的 0 是真实的「当天确实没有事件」，
    与「查不到数据所以补 0」是两回事。

    start/end 允许传 datetime：date 是 datetime 的父类，isinstance 判不出来，
    不先归一的话 `date.isoformat()` 会带上 00:00:00，前端按 'YYYY-MM-DD' 分组会全部落空。
    """
    if isinstance(start, datetime):
        start = start.date()
    if isinstance(end, datetime):
        end = end.date()

    buckets: Dict[date, Dict[str, int]] = {}
    for ev in events:
        fired = _naive(getattr(ev, "fired_at", None))
        if fired is None:
            continue
        d = fired.date()
        row = buckets.setdefault(d, {"total": 0, "false_positive": 0, "true_positive": 0})
        row["total"] += 1
        fv = getattr(ev, "false_positive", None)
        if fv is True:
            row["false_positive"] += 1
        elif fv is False:
            row["true_positive"] += 1

    out: List[Dict[str, Any]] = []
    cur = start
    while cur <= end:
        row = buckets.get(cur, {"total": 0, "false_positive": 0, "true_positive": 0})
        out.append({"date": cur.isoformat(), **row})
        cur += timedelta(days=1)
    return out


# ── 阈值建议 ──────────────────────────────────────────────────

def _round_sig(x: float, sig: int = 4) -> float:
    """保留有效位数，避免建议阈值出现 87.30000000000001 这种数。"""
    if x == 0:
        return 0.0
    digits = sig - int(math.floor(math.log10(abs(x)))) - 1
    return round(x, max(0, min(digits, 10)))


def suggest_threshold(operator: str, current_threshold: float,
                      fp_values: Sequence[Optional[float]],
                      min_samples: int = MIN_FP_SAMPLES) -> Optional[Dict[str, Any]]:
    """基于误报样本的 metric_value 给出阈值调整建议；不建议时返回 None。

    - gt/gte：所有误报样本都满足「实际值 < 当前阈值」，说明闸门开得太低。
      取误报最大值 × 1.05，且不低于当前阈值，保证历史误报全部被拦掉。
    - lt/lte：对称，取误报最小值 × 0.95，且不高于当前阈值。
    - eq：阈值相等语义下调整阈值等于换条件，不给建议（应改规则）。
    """
    if operator not in ("gt", "gte", "lt", "lte"):
        return None
    vals = [float(v) for v in fp_values if v is not None]
    if len(vals) < min_samples:
        return None

    current = float(current_threshold)
    if operator in ("gt", "gte"):
        anchor = max(vals)
        suggested = _round_sig(max(current, anchor * 1.05))
        if suggested <= current:
            return None       # 误报值已高于阈值，说明不是阈值问题
    else:
        anchor = min(vals)
        suggested = _round_sig(min(current, anchor * 0.95))
        if suggested >= current:
            return None

    op_txt = {"gt": ">", "gte": "≥", "lt": "<", "lte": "≤"}[operator]
    return {
        "current_threshold": current,
        "suggested_threshold": suggested,
        "anchor_value": _round_sig(anchor, 4),
        "samples": len(vals),
        # 应用后这段时间内这些误报都会被拦掉，是最直观的收益口径
        "interceptable_events": len(vals),
        "reason": (
            f"{len(vals)} 条误报的实际值最高 {_round_sig(anchor, 4)}，"
            f"仍满足「{op_txt} {_round_sig(current, 4)}」；"
            f"阈值提到 {_round_sig(suggested, 4)} 可拦下这批误报"
        ) if operator in ("gt", "gte") else (
            f"{len(vals)} 条误报的实际值最低 {_round_sig(anchor, 4)}，"
            f"仍满足「{op_txt} {_round_sig(current, 4)}」；"
            f"阈值降到 {_round_sig(suggested, 4)} 可拦下这批误报"
        ),
    }


# ── 组装 ──────────────────────────────────────────────────────

def _naive(dt: Optional[datetime]) -> Optional[datetime]:
    """统一成本地朴素时间：MySQL DATETIME 无时区，混入 aware 会直接抛 TypeError。"""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone().replace(tzinfo=None)
    return dt


async def load_events(db: AsyncSession, since: datetime,
                      instance_ids: Optional[Iterable[int]] = None) -> List[AlertEvent]:
    stmt = select(AlertEvent).where(AlertEvent.fired_at >= since)
    if instance_ids is not None:
        ids = list(instance_ids)
        if not ids:
            return []           # 无权限 = 无数据，不能退化成「不加条件查全部」
        stmt = stmt.where(AlertEvent.instance_id.in_(ids))
    stmt = stmt.order_by(AlertEvent.fired_at)
    return list((await db.execute(stmt)).scalars().all())


def build_quality(events: Sequence[AlertEvent],
                  rules: Sequence[AlertRule],
                  window_days: int,
                  now: Optional[datetime] = None) -> Dict[str, Any]:
    """纯函数：事件 + 规则 → 看板数据。不碰数据库，便于单测。"""
    now = _naive(now) or datetime.now()
    end = now.date()
    start = end - timedelta(days=max(1, window_days) - 1)

    lat = compute_latencies(events)
    fp = compute_false_positive(events)

    rule_map = {r.id: r for r in rules}
    # 规则维度：按 rule_id 分桶，label 用冗余的 rule_name（规则删了也能读）
    by_rule = group_by(
        [e for e in events if getattr(e, "rule_id", None) is not None],
        key_fn=lambda e: e.rule_id,
        label_fn=lambda rid: (
            (rule_map.get(rid).name if rule_map.get(rid) else None)
            or next((e.rule_name for e in events if e.rule_id == rid and e.rule_name), None)
            or f"规则#{rid}"
        ),
    )

    # 阈值建议：只对仍存在的规则给，规则已删则无从应用
    suggestions: List[Dict[str, Any]] = []
    for row in by_rule:
        rule = rule_map.get(row["key"])
        if rule is None:
            continue
        fp_vals = [
            e.metric_value for e in events
            if e.rule_id == rule.id and e.false_positive is True and e.metric_value is not None
        ]
        sug = suggest_threshold(rule.operator, float(rule.threshold), fp_vals)
        if sug is None:
            continue
        suggestions.append({
            "rule_id": rule.id,
            "rule_name": rule.name,
            "instance_id": rule.instance_id,
            "metric": rule.metric,
            "operator": rule.operator,
            "level": rule.level,
            "fp_in_window": len(fp_vals),
            **sug,
        })
    suggestions.sort(key=lambda x: -x["interceptable_events"])

    return {
        "window_days": window_days,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "total_events": len(events),
        # 顶层叫 fp_summary 而不是 false_positive：事件上的 false_positive 是
        # 三元判定，这里的是一整块统计，同名会让前端读错字段。
        "fp_summary": fp,
        "detect_lag": {
            **lat["detect_lag"],
            "note": (
                "检出时延 = 事件触发 - 首次看到指标越界，含规则 for_seconds 门槛。"
                "相对故障真实发生时刻还有 0~45s 的固定盲区（采样 15s + 评估周期 30s），"
                "精确 MTTD 需要业务侧故障时间戳，当前不覆盖。"
            ),
            "immediate_triggers": lat["immediate_triggers"],
        },
        "ack_latency": {
            **lat["ack_latency"],
            "note": "已确认事件 = acked_at - fired_at；含 resolved 之后补点确认的样本。",
            "acked_after_resolved": lat["acked_after_resolved"],
        },
        "recover_latency": {
            **lat["recover_latency"],
            "note": "已恢复事件 = resolved_at - fired_at。",
        },
        "invalid_timestamp_samples": lat["invalid_timestamp_samples"],
        "by_level": group_by(events, key_fn=lambda e: e.level),
        "by_source": group_by(events, key_fn=lambda e: e.source),
        "by_rule": by_rule,
        "daily": daily_trend(events, start, end),
        "threshold_suggestions": suggestions,
        "min_fp_samples": MIN_FP_SAMPLES,
    }


async def evaluate_quality(db: AsyncSession, window_days: int = DEFAULT_WINDOW_DAYS,
                           instance_ids: Optional[Iterable[int]] = None,
                           now: Optional[datetime] = None) -> Dict[str, Any]:
    now = _naive(now) or datetime.now()
    since = now - timedelta(days=max(1, window_days))
    events = await load_events(db, since, instance_ids)
    rules = list((await db.execute(select(AlertRule))).scalars().all())
    return build_quality(events, rules, window_days, now=now)
