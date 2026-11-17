"""
SLO（服务等级目标）与错误预算（Step 25）

为什么需要它：告警规则回答「现在有没有超阈值」，SLO 回答「这个月还剩多少可靠性
预算」。前者是瞬时判断，后者是累计判断 —— 没有错误预算，团队只能在
「救火 → 恢复 → 等下一次救火」之间循环，永远无法回答「现在能不能发布」。

SLI 只用已有指标，不新增采集：

| sli_type | SLI 表达式 | 含义 |
|---|---|---|
| `availability` | `avg_over_time(dbm_up[w])` | 采集样本级可用率（VM 每 15s 一个样本） |
| `slow_query_ratio` | `1 - increase(slow)/increase(questions)` | 快查询占比（仅 MySQL 系有效） |

**燃烧率（burn rate）** = 当前错误率 / 错误预算率。1x 表示「按这个速度正好在窗口
末尾用完预算」，14.4x 表示「1 小时就烧掉 2% 的 30 天预算」。

**多窗口告警**（Google SRE Workbook）：长窗口判断「已经烧了多少」，短窗口判断
「现在还在不在烧」，两者同时超阈值才报 —— 只看长窗口，一次瞬时抖动就能把值班人
叫起来；只看短窗口，隔几小时烧一点的小火永远攒不到可见阈值。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.alert import AlertEvent
from models.instance import DbInstance
from models.slo import SloDefinition
from services.alert_service import AlertService
from services.vm_client import VMClient, VMClientError

logger = logging.getLogger(__name__)

JOB_ID = "slo_evaluator"
INTERVAL_SECONDS = 300          # 5 分钟一轮：SLO 是累计指标，不需要秒级判定

# ── SLI 类型登记表 ──────────────────────────────────────────────
# 新增一种 SLI：这里加一条 + build_sli_promql 加一个分支，其余逻辑不用动
SLI_TYPES: Dict[str, Dict[str, Any]] = {
    "availability": {
        "title": "可用性",
        "unit": "%",
        "default_target": 99.9,
        "worse_is_low": True,
        "desc": "采集样本中 dbm_up=1 的占比；等价于「时间可用率」。"
                "采集器整体失联的时段不计入分母（无样本 ≠ 宕机），这是本实现的已知边界。",
    },
    "slow_query_ratio": {
        "title": "快查询占比",
        "unit": "%",
        "default_target": 99.0,
        "worse_is_low": True,
        "desc": "非慢查询占全部查询的比例，依赖 slow_queries_total / questions_total 两个计数器；"
                "仅 MySQL 系实例可用。",
    },
}

# 多窗口多燃烧率：长窗口看趋势，短窗口看是否仍在持续
BURN_TIERS: List[Dict[str, Any]] = [
    {"long": "1h", "short": "5m",  "threshold": 14.4, "level": "critical", "budget_pct": 2.0},
    {"long": "6h", "short": "30m", "threshold": 6.0,  "level": "warning",  "budget_pct": 5.0},
    {"long": "3d", "short": "6h",  "threshold": 1.0,  "level": "info",     "budget_pct": 10.0},
]

LEVEL_ORDER = {"exhausted": 4, "critical": 3, "warning": 2, "info": 1, "healthy": 0}


def _now() -> datetime:
    """本地朴素时间：与 alert_events 列（MySQL DATETIME 无时区）口径一致"""
    return datetime.now()


# ── PromQL 构造（纯函数，便于单测）────────────────────────────

def build_sli_promql(sli_type: str, instance_id: int, window: str) -> str:
    """按 SLI 类型与窗口构造 PromQL。未知类型抛 KeyError，由端点转 400。"""
    if sli_type not in SLI_TYPES:
        raise KeyError(sli_type)

    if sli_type == "availability":
        return f'avg_over_time(dbm_up{{instance_id="{instance_id}"}}[{window}])'

    # 快查询占比：分子分母都用 increase()，避免「两个瞬时速率相除」被采样抖动放大
    return (
        f'1 - (increase(dbm_slow_queries_total{{instance_id="{instance_id}"}}[{window}])'
        f' / clamp_min(increase(dbm_questions_total{{instance_id="{instance_id}"}}[{window}]), 0.001))'
    )


def burn_rate(error_rate: float, target_pct: float) -> Optional[float]:
    """燃烧率 = 错误率 / 错误预算率。target=100 时预算为 0，无法定义燃烧率。"""
    budget = 1.0 - float(target_pct) / 100.0
    if budget <= 0:
        return None
    return max(0.0, error_rate) / budget


def classify(burn_long: Optional[float], burn_short: Optional[float],
             threshold: float) -> bool:
    """长窗口与短窗口同时超阈值才算命中（缺任一侧数据 → 不判定，避免误报）"""
    if burn_long is None or burn_short is None:
        return False
    return burn_long >= threshold and burn_short >= threshold


class SloService:
    """SLO 目标的增删改查 + 实时状态计算 + 燃烧率告警"""

    # ── CRUD ────────────────────────────────────────────────────

    @staticmethod
    async def list_definitions(db: AsyncSession,
                               instance_ids: Optional[Sequence[int]] = None) -> List[SloDefinition]:
        stmt = select(SloDefinition).order_by(SloDefinition.instance_id, SloDefinition.sli_type)
        if instance_ids is not None:
            if not instance_ids:
                return []
            stmt = stmt.where(SloDefinition.instance_id.in_(list(instance_ids)))
        return list((await db.execute(stmt)).scalars().all())

    @staticmethod
    async def get(db: AsyncSession, slo_id: int) -> Optional[SloDefinition]:
        return (await db.execute(
            select(SloDefinition).where(SloDefinition.id == slo_id)
        )).scalars().first()

    @staticmethod
    async def get_by_key(db: AsyncSession, instance_id: int,
                         sli_type: str) -> Optional[SloDefinition]:
        return (await db.execute(
            select(SloDefinition).where(
                SloDefinition.instance_id == instance_id,
                SloDefinition.sli_type == sli_type,
            )
        )).scalars().first()

    @staticmethod
    async def upsert(db: AsyncSession, payload: Dict[str, Any],
                     user_id: Optional[int] = None) -> SloDefinition:
        """按 (instance_id, sli_type) 幂等写入；已存在则更新目标值"""
        sli_type = payload.get("sli_type") or "availability"
        if sli_type not in SLI_TYPES:
            raise KeyError(sli_type)

        slo = await SloService.get_by_key(db, int(payload["instance_id"]), sli_type)

        # 注意：不能用 `payload.get("target") or 默认值` —— 0 是合法传入值，
        # 被 falsy 短路成默认值后「目标 0%」会静默变成 99.9%，属于最危险的那种默认。
        target_raw = payload.get("target")
        target = float(target_raw if target_raw is not None
                       else SLI_TYPES[sli_type]["default_target"])
        if not 0 < target < 100:
            raise ValueError("target 必须在 (0, 100) 之间，百分比口径如 99.9")

        window_raw = payload.get("window_days")
        window_days = int(window_raw if window_raw is not None else 30)
        if not 1 <= window_days <= 90:
            raise ValueError("window_days 必须在 1-90 之间")

        enabled = payload.get("enabled")
        enabled = True if enabled is None else bool(enabled)

        if slo is None:
            slo = SloDefinition(
                instance_id=int(payload["instance_id"]),
                sli_type=sli_type,
                name=payload.get("name") or SLI_TYPES[sli_type]["title"],
                target=target,
                window_days=window_days,
                enabled=enabled,
                created_by=user_id,
            )
            db.add(slo)
        else:
            slo.target = target
            slo.window_days = window_days
            slo.enabled = enabled
            if payload.get("name") is not None:
                slo.name = payload["name"]

        await db.flush()
        return slo

    @staticmethod
    async def delete(db: AsyncSession, slo: SloDefinition) -> None:
        await db.delete(slo)
        await db.flush()

    # ── 状态计算 ────────────────────────────────────────────────

    @staticmethod
    async def _sli(slo: SloDefinition, window: str,
                   cache: Dict[str, Optional[float]]) -> Optional[float]:
        """取某个窗口的 SLI（0-1）。无数据返回 None —— 与「SLI=0（全挂）」严格区分。"""
        if window in cache:
            return cache[window]
        promql = build_sli_promql(slo.sli_type, slo.instance_id, window)
        series = await VMClient.query(promql)
        value: Optional[float] = None
        if series:
            try:
                value = float(series[0]["value"][1])
            except (KeyError, IndexError, TypeError, ValueError):
                value = None
        if value is not None:
            # NaN / Inf 是 VM 的「无有效值」表达，按无数据处理
            if value != value or value in (float("inf"), float("-inf")):
                value = None
            else:
                value = min(1.0, max(0.0, value))     # 收敛浮点误差（1.0000001 → 1.0）
        cache[window] = value
        return value

    @classmethod
    async def compute_status(cls, slo: SloDefinition,
                             instance_name: Optional[str] = None) -> Dict[str, Any]:
        """现算一条 SLO 的当前状态（不回写数据库，避免预算数据过期）"""
        target = float(slo.target or SLI_TYPES.get(slo.sli_type, {}).get("default_target", 99.9))
        budget = 1.0 - target / 100.0
        budget_window = f"{slo.window_days}d"
        cache: Dict[str, Optional[float]] = {}

        base: Dict[str, Any] = {
            "slo_id": slo.id,
            "instance_id": slo.instance_id,
            "instance_name": instance_name,
            "sli_type": slo.sli_type,
            "sli_title": SLI_TYPES.get(slo.sli_type, {}).get("title", slo.sli_type),
            "name": slo.name,
            "target": target,
            "window_days": slo.window_days,
            "enabled": slo.enabled,
            "checked_at": _now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        sli = await cls._sli(slo, budget_window, cache)
        if sli is None:
            return {**base, "state": "no_data", "sli": None, "budget": budget,
                    "burn": {}, "tiers": [], "budget_remaining_pct": None,
                    "message": f"近 {slo.window_days} 天无采集样本，无法计算 SLI"
                               "（实例未纳管采集或时序库刚清空）"}

        error_rate = max(0.0, 1.0 - sli)
        burn_window = burn_rate(error_rate, target)
        consumed = None if burn_window is None else error_rate / budget
        remaining_pct = None if consumed is None else (1.0 - consumed) * 100.0

        tiers: List[Dict[str, Any]] = []
        burn_map: Dict[str, Optional[float]] = {budget_window: burn_window}
        state = "healthy"
        worst: Optional[Dict[str, Any]] = None

        for tier in BURN_TIERS:
            sli_long = await cls._sli(slo, tier["long"], cache)
            sli_short = await cls._sli(slo, tier["short"], cache)
            b_long = None if sli_long is None else burn_rate(1.0 - sli_long, target)
            b_short = None if sli_short is None else burn_rate(1.0 - sli_short, target)
            burn_map[tier["long"]] = b_long
            burn_map[tier["short"]] = b_short

            breached = classify(b_long, b_short, tier["threshold"])
            tiers.append({
                "long": tier["long"],
                "short": tier["short"],
                "threshold": tier["threshold"],
                "level": tier["level"],
                "burn_long": None if b_long is None else round(b_long, 2),
                "burn_short": None if b_short is None else round(b_short, 2),
                "breached": breached,
            })
            # 取最严重的一档；tiers 已按严重度降序排列
            if breached and worst is None:
                worst = tier

        if remaining_pct is not None and remaining_pct <= 0:
            state = "exhausted"
        elif worst is not None:
            state = worst["level"]

        # ── 文案 ──
        title = SLI_TYPES.get(slo.sli_type, {}).get("title", slo.sli_type)
        if state == "exhausted":
            msg = (f"{title} {sli * 100:.3f}% 已低于目标 {target}%，"
                   f"{slo.window_days} 天错误预算全部用完 —— 冻结非必要变更")
        elif worst is not None:
            msg = (f"{title} {sli * 100:.3f}%（目标 {target}%），{worst['long']} 燃烧率 "
                   f"{burn_map.get(worst['long']) or 0:.1f}x ≥ 阈值 {worst['threshold']}x，"
                   f"按此速度约 {worst['budget_pct']}% 预算/小时被消耗")
        else:
            msg = (f"{title} {sli * 100:.3f}%（目标 {target}%），"
                   f"预算剩余 {remaining_pct if remaining_pct is not None else 0:.1f}%")

        # 预计耗尽时间：按当前 1h 燃烧率外推（有时才给，避免拿长期均值瞎算）
        hours_left = None
        burn_1h = burn_map.get("1h")
        if burn_1h and remaining_pct is not None and remaining_pct > 0:
            hours_left = round(remaining_pct / 100.0 * slo.window_days * 24 / burn_1h, 1)

        return {
            **base,
            "state": state,
            "sli": round(sli * 100, 4),
            "error_rate_pct": round(error_rate * 100, 4),
            "budget_pct": round(budget * 100, 4),
            "burn": {k: (None if v is None else round(v, 2)) for k, v in burn_map.items()},
            "burn_1h": None if burn_1h is None else round(burn_1h, 2),
            "budget_remaining_pct": None if remaining_pct is None else round(remaining_pct, 2),
            "hours_to_exhaust": hours_left,
            "tiers": tiers,
            "message": msg,
        }

    # ── 告警评估 ────────────────────────────────────────────────

    @classmethod
    async def evaluate_once(cls, session_factory) -> Dict[str, int]:
        """一轮评估：命中燃烧率阈值的 SLO 建事件，恢复的关事件"""
        stats = {"checked": 0, "alerted": 0, "resolved": 0, "no_data": 0, "errors": 0}
        async with session_factory() as db:
            slos = [s for s in await cls.list_definitions(db) if s.enabled]
            if not slos:
                return stats

            names = await cls._instance_names(db, [s.instance_id for s in slos])
            channels = [c for c in await AlertService.list_channels(db) if c.enabled]

            for slo in slos:
                stats["checked"] += 1
                try:
                    st = await cls.compute_status(slo, names.get(slo.instance_id))
                except VMClientError as e:
                    stats["errors"] += 1
                    logger.warning("SLO %s 状态计算失败（VM 不可用）: %s", slo.id, e)
                    continue
                except Exception as e:  # noqa: BLE001  单条 SLO 异常不拖垮整轮
                    stats["errors"] += 1
                    logger.error("SLO %s 状态计算异常: %s", slo.id, e, exc_info=True)
                    continue

                if st["state"] == "no_data":
                    # 无数据 != 已恢复：不动事件（与规则评估器口径一致）
                    stats["no_data"] += 1
                    continue

                key = f"slo:{slo.id}"
                breaching = st["state"] in ("critical", "warning", "info", "exhausted")

                if not breaching:
                    n = await AlertService.resolve_active_by_key(db, key)
                    if n:
                        stats["resolved"] += n
                        logger.info("SLO %s 燃烧率回落，关闭 %s 条事件", slo.id, n)
                    continue

                level = "critical" if st["state"] in ("critical", "exhausted") else st["state"]
                threshold = next((t["threshold"] for t in st["tiers"] if t["breached"]), None)

                active = await AlertService.get_active_event(db, key)
                if active is not None:
                    active.metric_value = st["burn_1h"]
                    if threshold is not None:
                        active.threshold = threshold
                    active.level = level
                    active.message = st["message"]
                    continue

                now = _now()
                event = AlertEvent(
                    rule_id=None,
                    rule_name=f"SLO · {st['name'] or st['sli_title']}",
                    instance_id=slo.instance_id,
                    instance_name=st["instance_name"],
                    metric=slo.sli_type,
                    metric_value=st["burn_1h"],
                    threshold=threshold,
                    level=level,
                    message=st["message"],
                    status="firing",
                    source="slo",
                    dedup_key=key,
                    fired_at=now,
                    first_hit_at=now,
                    notified=False,
                )
                db.add(event)
                await db.flush()
                stats["alerted"] += 1

                # 通知失败只记日志，绝不阻断告警流程
                if channels:
                    try:
                        from services.notify_service import notify_event
                        ok = await notify_event(channels, event)
                        event.notified = ok > 0
                    except Exception as e:  # noqa: BLE001
                        logger.warning("SLO 事件 %s 通知异常: %s", event.id, e)

            await db.commit()
        return stats

    @staticmethod
    async def _instance_names(db: AsyncSession,
                              instance_ids: Sequence[int]) -> Dict[int, str]:
        ids = list(dict.fromkeys(instance_ids))
        if not ids:
            return {}
        rows = (await db.execute(
            select(DbInstance.id, DbInstance.name).where(DbInstance.id.in_(ids))
        )).all()
        return {int(r[0]): r[1] for r in rows}

    # ── 调度注册 ────────────────────────────────────────────────

    @classmethod
    def start(cls, session_factory, interval_seconds: int = INTERVAL_SECONDS) -> bool:
        """注册到既有 AsyncIOScheduler（与定时 SQL 任务、告警评估共用）"""
        try:
            from services.scheduler_service import get_scheduler
            sched = get_scheduler()

            async def _job():
                try:
                    stats = await cls.evaluate_once(session_factory)
                    if stats["alerted"] or stats["resolved"]:
                        logger.info("SLO 评估: %s", stats)
                except Exception as e:  # noqa: BLE001
                    logger.error("SLO 评估轮次异常: %s", e, exc_info=True)

            sched.add_job(
                _job,
                trigger="interval",
                seconds=interval_seconds,
                id=JOB_ID,
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("SLO 评估器注册失败（不影响主服务）: %s", e)
            return False
