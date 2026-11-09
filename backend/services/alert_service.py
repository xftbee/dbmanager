"""
告警服务：规则 CRUD、事件生命周期、告警抑制

职责边界
--------
- 本模块**只做数据与状态机**，不做指标求值（求值在 rule_evaluator.py）
  与消息投递（投递在 notify_service.py），避免循环依赖。
- 事件状态机：pending → firing → ack → resolved
    pending  条件首次满足，等待 for_seconds 持续判定（瞬时抖动会被丢弃）
    firing   已确认成立，可通知
    ack      人工确认，停止重复通知
    resolved 条件恢复或人工关闭
- 抑制：同一 dedup_key 存在未关闭事件（pending/firing/ack）时不再新建，
  且 firing 事件在 cooldown_minutes 内不重复通知。
"""
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import select, func, and_, or_, desc
from sqlalchemy.ext.asyncio import AsyncSession

from models.alert import AlertRule, AlertEvent, AlertChannel, MetricTarget
from services.vm_client import TREND_METRICS

logger = logging.getLogger(__name__)

VALID_OPERATORS = {"gt", "gte", "lt", "lte", "eq"}
VALID_LEVELS = {"critical", "warning", "info"}
ACTIVE_STATUSES = ("pending", "firing", "ack")


class AlertService:

    # ── 规则 ────────────────────────────────────────────────────

    @staticmethod
    def validate_rule_payload(metric: str, operator: str, level: str) -> Optional[str]:
        """返回错误信息，None 表示合法"""
        if metric not in TREND_METRICS:
            return f"不支持的指标: {metric}，可选: {sorted(TREND_METRICS)}"
        if operator not in VALID_OPERATORS:
            return f"不支持的比较符: {operator}，可选: {sorted(VALID_OPERATORS)}"
        if level not in VALID_LEVELS:
            return f"不支持的级别: {level}，可选: {sorted(VALID_LEVELS)}"
        return None

    @staticmethod
    async def list_rules(
        db: AsyncSession,
        instance_id: Optional[int] = None,
        enabled: Optional[bool] = None,
    ) -> List[AlertRule]:
        stmt = select(AlertRule).order_by(AlertRule.id.desc())
        if instance_id is not None:
            stmt = stmt.where(AlertRule.instance_id == instance_id)
        if enabled is not None:
            stmt = stmt.where(AlertRule.enabled == enabled)
        return list((await db.execute(stmt)).scalars().all())

    @staticmethod
    async def get_rule(db: AsyncSession, rule_id: int) -> Optional[AlertRule]:
        return await db.get(AlertRule, rule_id)

    @staticmethod
    def parse_channel_ids(raw: Optional[str]) -> List[int]:
        if not raw:
            return []
        try:
            val = json.loads(raw)
            return [int(x) for x in val] if isinstance(val, list) else []
        except (ValueError, TypeError):
            return []

    # ── 事件 ────────────────────────────────────────────────────

    @staticmethod
    def build_dedup_key(rule_id: Optional[int], instance_id: int, metric: str,
                        source: str = "rule") -> str:
        if source == "baseline":
            return f"baseline:{instance_id}:{metric}"
        return f"{rule_id}:{instance_id}:{metric}"

    @staticmethod
    async def get_active_event(db: AsyncSession, dedup_key: str) -> Optional[AlertEvent]:
        """同 dedup_key 下未关闭的事件（用于抑制）"""
        stmt = (
            select(AlertEvent)
            .where(AlertEvent.dedup_key == dedup_key,
                   AlertEvent.status.in_(ACTIVE_STATUSES))
            .order_by(desc(AlertEvent.id))
            .limit(1)
        )
        return (await db.execute(stmt)).scalars().first()

    @staticmethod
    async def list_events(
        db: AsyncSession,
        status: Optional[str] = None,
        level: Optional[str] = None,
        instance_id: Optional[int] = None,
        source: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        conds = []
        if status:
            conds.append(AlertEvent.status == status)
        if level:
            conds.append(AlertEvent.level == level)
        if instance_id is not None:
            conds.append(AlertEvent.instance_id == instance_id)
        if source:
            conds.append(AlertEvent.source == source)
        where = and_(*conds) if conds else None

        count_stmt = select(func.count()).select_from(AlertEvent)
        if where is not None:
            count_stmt = count_stmt.where(where)
        total = (await db.execute(count_stmt)).scalar() or 0

        stmt = select(AlertEvent).order_by(desc(AlertEvent.fired_at), desc(AlertEvent.id))
        if where is not None:
            stmt = stmt.where(where)
        stmt = stmt.offset(max(0, (page - 1) * page_size)).limit(page_size)
        items = list((await db.execute(stmt)).scalars().all())

        return {"items": items, "total": total, "page": page, "page_size": page_size}

    @staticmethod
    async def ack_event(db: AsyncSession, event_id: int, user_id: int) -> AlertEvent:
        ev = await db.get(AlertEvent, event_id)
        if not ev:
            raise ValueError("告警事件不存在")
        if ev.status == "resolved":
            raise ValueError("事件已关闭，无法确认")
        ev.status = "ack"
        ev.acked_by = user_id
        ev.acked_at = datetime.now(timezone.utc)
        await db.flush()
        return ev

    @staticmethod
    async def resolve_event(db: AsyncSession, event_id: int, user_id: int) -> AlertEvent:
        ev = await db.get(AlertEvent, event_id)
        if not ev:
            raise ValueError("告警事件不存在")
        if ev.status == "resolved":
            return ev
        ev.status = "resolved"
        ev.resolved_at = datetime.now(timezone.utc)
        if ev.acked_by is None:
            ev.acked_by = user_id
            ev.acked_at = ev.resolved_at
        await db.flush()
        return ev

    @staticmethod
    async def resolve_active_by_key(db: AsyncSession, dedup_key: str) -> int:
        """条件恢复时批量关闭该 key 下所有未关闭事件"""
        stmt = select(AlertEvent).where(
            AlertEvent.dedup_key == dedup_key,
            AlertEvent.status.in_(ACTIVE_STATUSES),
        )
        events = list((await db.execute(stmt)).scalars().all())
        now = datetime.now(timezone.utc)
        for ev in events:
            ev.status = "resolved"
            ev.resolved_at = now
        await db.flush()
        return len(events)

    @staticmethod
    async def stats(db: AsyncSession) -> Dict[str, int]:
        """概览统计：各状态事件数 + 启用规则数"""
        out: Dict[str, int] = {}
        for st in ("pending", "firing", "ack", "resolved"):
            stmt = select(func.count()).select_from(AlertEvent).where(AlertEvent.status == st)
            out[st] = (await db.execute(stmt)).scalar() or 0
        stmt = select(func.count()).select_from(AlertRule).where(AlertRule.enabled.is_(True))
        out["active_rules"] = (await db.execute(stmt)).scalar() or 0
        return out

    # ── 渠道 ────────────────────────────────────────────────────

    @staticmethod
    async def list_channels(db: AsyncSession) -> List[AlertChannel]:
        stmt = select(AlertChannel).order_by(AlertChannel.id)
        return list((await db.execute(stmt)).scalars().all())

    @staticmethod
    async def get_channel(db: AsyncSession, channel_id: int) -> Optional[AlertChannel]:
        return await db.get(AlertChannel, channel_id)

    # ── 采集清单 ────────────────────────────────────────────────

    @staticmethod
    async def ensure_targets(db: AsyncSession, instance_ids: Sequence[int]) -> None:
        """确保每个实例都有采集清单记录（默认启用）"""
        if not instance_ids:
            return
        stmt = select(MetricTarget.instance_id).where(MetricTarget.instance_id.in_(instance_ids))
        existing = set((await db.execute(stmt)).scalars().all())
        for iid in instance_ids:
            if iid not in existing:
                db.add(MetricTarget(instance_id=iid, enabled=True, interval_seconds=15))
        await db.flush()

    @staticmethod
    async def list_targets(db: AsyncSession) -> List[MetricTarget]:
        stmt = select(MetricTarget).order_by(MetricTarget.instance_id)
        return list((await db.execute(stmt)).scalars().all())
