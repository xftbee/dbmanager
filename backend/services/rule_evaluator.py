"""
告警规则评估器

每 30 秒执行一轮：
    取启用规则 → 查 VM 即时值 → 比较阈值 → for 时长判定 → 建/转/关事件 → 通知

`for` 语义（防抖动误报）
------------------------
1. 首次满足阈值：建 status=pending 事件，记录 first_hit_at
2. 持续满足且 now - first_hit_at >= for_seconds：转 firing 并通知
3. 中途不满足：把该 dedup_key 下所有未关闭事件置为 resolved（自动恢复）
4. firing/ack 期间条件持续满足：不重复建事件、不重复通知（避免告警风暴）

设计原则
--------
- 评估器自身异常绝不外抛，单条规则失败只记日志继续下一条（某实例连不上不该拖垮整轮）
- 单轮整体超时保护：VM 查询本身有 5s 超时，规则数多时按顺序评估即可
- 所有通知失败不影响事件落库（先落库再通知）
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select

from models.alert import AlertRule, AlertChannel, AlertEvent, MetricTarget
from services.alert_service import AlertService
from services.notify_service import notify_event
from services.vm_client import VMClient, VMClientError, build_trend_promql

logger = logging.getLogger(__name__)

JOB_ID = "aiops_rule_evaluator"
INTERVAL_SECONDS = 30


def _compare(value: float, operator: str, threshold: float) -> bool:
    if operator == "gt":
        return value > threshold
    if operator == "gte":
        return value >= threshold
    if operator == "lt":
        return value < threshold
    if operator == "lte":
        return value <= threshold
    if operator == "eq":
        return abs(value - threshold) < 1e-9
    return False


def _now() -> datetime:
    """本地朴素时间：与 alert_events 列（MySQL DATETIME 无时区）口径一致。

    之前写 UTC 会让事件时间比界面早 8 小时，RCA 的窗口查询直接匹配不上。
    """
    return datetime.now()


def _as_naive(dt: Optional[datetime]) -> Optional[datetime]:
    """MySQL DATETIME 读回可能是 naive，也可能带 tz；统一成本地朴素时间"""
    if dt is None:
        return None
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


class RuleEvaluator:
    """规则评估器（无状态，所有状态在 DB）"""

    @classmethod
    async def evaluate_once(cls, session_factory) -> Dict[str, int]:
        """执行一轮评估，返回统计。session_factory = AsyncSessionLocal"""
        result = {"rules": 0, "matched": 0, "created": 0, "fired": 0, "resolved": 0, "notified": 0, "errors": 0}

        async with session_factory() as db:
            # 取启用规则 + 采集清单（target 被禁用则跳过该实例的规则）
            rules: List[AlertRule] = list(
                (await db.execute(select(AlertRule).where(AlertRule.enabled.is_(True)))).scalars().all()
            )
            if not rules:
                return result

            targets = {
                t.instance_id: t
                for t in (await db.execute(select(MetricTarget))).scalars().all()
            }

            to_notify: List[Tuple[AlertRule, AlertEvent]] = []
            fired_instances: List[int] = []
            resolved_instances: List[int] = []

            for rule in rules:
                target = targets.get(rule.instance_id)
                if target is not None and not target.enabled:
                    continue
                result["rules"] += 1
                try:
                    act = await cls._evaluate_rule(db, rule, to_notify)
                    for k in ("matched", "created", "fired", "resolved"):
                        if act.get(k):
                            result[k] += act[k]
                    if act.get("fired"):
                        fired_instances.append(rule.instance_id)
                    if act.get("resolved"):
                        resolved_instances.append(rule.instance_id)
                except VMClientError as e:
                    result["errors"] += 1
                    logger.warning("规则 %s 评估失败（VM 不可用）: %s", rule.id, e)
                except Exception as e:
                    result["errors"] += 1
                    logger.error("规则 %s 评估异常: %s", rule.id, e, exc_info=True)

            # 风暴合并必须在通知之前：否则同一轮里前几条已经推给值班人，
            # 「合并成 1 条」就只是一句空话（Webhook 实际收到 3 条）。
            if fired_instances:
                await AlertService.merge_storms_for(db, fired_instances)

            for rule, event in to_notify:
                if event.status == "suppressed":     # 已被集群事件覆盖，不再单发
                    continue
                result["notified"] += await cls._notify(db, rule, event)

            # 子树内已无 firing：收尾集群级事件，避免父事件永远 firing
            for iid in dict.fromkeys(resolved_instances):
                try:
                    await AlertService.release_storm(db, iid)
                except Exception as e:  # noqa: BLE001
                    logger.warning("集群事件收尾失败 %s: %s", iid, e)

            await db.commit()

        return result

    @classmethod
    async def _evaluate_rule(cls, db, rule: AlertRule,
                             to_notify: List[Tuple[AlertRule, AlertEvent]]) -> Dict[str, int]:
        """评估单条规则，返回本轮动作计数"""
        act = {"matched": 0, "created": 0, "fired": 0, "resolved": 0, "notified": 0}

        promql = build_trend_promql(rule.metric, rule.instance_id)
        series = await VMClient.query(promql)
        if not series:
            # 无数据：不确定状态，不动事件（避免把"采集中断"误判成"已恢复"）
            return act

        try:
            value = float(series[0]["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            return act

        matched = _compare(value, rule.operator, float(rule.threshold))
        dedup_key = AlertService.build_dedup_key(rule.id, rule.instance_id, rule.metric)

        if not matched:
            n = await AlertService.resolve_active_by_key(db, dedup_key)
            if n:
                act["resolved"] = n
                logger.info("规则 %s 条件恢复，关闭 %s 条事件", rule.id, n)
            return act

        act["matched"] = 1
        active = await AlertService.get_active_event(db, dedup_key)

        if active is None:
            # 首次满足
            now = _now()
            immediate = (rule.for_seconds or 0) <= 0
            event = AlertEvent(
                rule_id=rule.id,
                rule_name=rule.name,
                instance_id=rule.instance_id,
                instance_name=await cls._instance_name(db, rule.instance_id),
                metric=rule.metric,
                metric_value=value,
                threshold=float(rule.threshold),
                level=rule.level,
                message=cls._build_text(rule, value),
                status="firing" if immediate else "pending",
                source="rule",
                dedup_key=dedup_key,
                fired_at=now,
                first_hit_at=now,
                notified=False,
            )
            db.add(event)
            await db.flush()
            act["created"] = 1
            if immediate:
                act["fired"] = 1
                to_notify.append((rule, event))   # 延迟到风暴合并之后再通知
            return act

        # 已有未关闭事件
        active.metric_value = value
        if active.status == "pending":
            first_hit = _as_naive(active.first_hit_at) or _as_naive(active.fired_at) or _now()
            if (_now() - first_hit).total_seconds() >= (rule.for_seconds or 0):
                active.status = "firing"
                active.fired_at = _now()
                await db.flush()
                act["fired"] = 1
                to_notify.append((rule, active))
        # firing / ack 状态：不重复通知，避免告警风暴
        return act

    @staticmethod
    def _build_text(rule: AlertRule, value: float) -> str:
        from services.vm_client import TREND_METRICS
        title = TREND_METRICS.get(rule.metric, {}).get("title", rule.metric)
        unit = TREND_METRICS.get(rule.metric, {}).get("unit", "")
        op_txt = {"gt": ">", "gte": "≥", "lt": "<", "lte": "≤", "eq": "="}.get(rule.operator, rule.operator)
        return f"{title} 当前 {value:.4g}{unit}，条件 {op_txt} {rule.threshold}{unit} 持续 {(rule.for_seconds or 0)}s"

    @staticmethod
    async def _instance_name(db, instance_id: int) -> str:
        from models.instance import DbInstance
        inst = await db.get(DbInstance, instance_id)
        return (inst.name if inst else "") or f"#{instance_id}"

    @classmethod
    async def _notify(cls, db, rule: AlertRule, event: AlertEvent) -> int:
        """按规则配置的渠道推送，返回成功渠道数；失败不影响事件落库"""
        ids = AlertService.parse_channel_ids(rule.channel_ids)
        if not ids:
            return 0
        stmt = select(AlertChannel).where(
            AlertChannel.id.in_(ids), AlertChannel.enabled.is_(True)
        )
        channels = list((await db.execute(stmt)).scalars().all())
        if not channels:
            return 0
        try:
            ok = await notify_event(channels, event)
            event.notified = ok > 0
            logger.info("规则 %s 事件 %s 通知：%s/%s 成功", rule.id, event.id, ok, len(channels))
            return ok
        except Exception as e:
            logger.warning("规则 %s 通知异常: %s", rule.id, e)
            return 0

    # ── 调度注册 ────────────────────────────────────────────────

    @classmethod
    def start(cls, session_factory, interval_seconds: int = INTERVAL_SECONDS) -> bool:
        """注册到既有 AsyncIOScheduler（与定时 SQL 任务共用调度器）"""
        try:
            from services.scheduler_service import get_scheduler
            sched = get_scheduler()

            async def _job():
                try:
                    stats = await cls.evaluate_once(session_factory)
                    if stats["created"] or stats["fired"] or stats["resolved"]:
                        logger.info("告警评估: %s", stats)
                except Exception as e:
                    logger.error("告警评估轮次异常: %s", e, exc_info=True)

            sched.add_job(
                _job,
                trigger="interval",
                seconds=interval_seconds,
                id=JOB_ID,
                replace_existing=True,
                max_instances=1,          # 上一轮没跑完不叠加
                coalesce=True,            # 错过的合并成一次，不补跑
            )
            return True
        except Exception as e:
            logger.warning("告警评估器注册失败（不影响主服务）: %s", e)
            return False

    @classmethod
    def stop(cls) -> None:
        try:
            from services.scheduler_service import get_scheduler
            job = get_scheduler().get_job(JOB_ID)
            if job:
                job.remove()
        except Exception:
            pass
