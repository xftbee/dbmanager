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
- **风暴合并**（Step 21）：同一拓扑子树 10 分钟内 firing ≥ 3 条时，合并成 1 条
  集群级事件（source=topology，挂在子树根上），子事件 status 置 suppressed。
  子事件被 `[已合并→#id]` 前缀标记，恢复时由 `release_storm` 统一关闭。
- 时间口径：全部使用**本地朴素时间** `datetime.now()`。MySQL DATETIME 无时区，
  若这里写 UTC 会出现「事件时间比界面早 8 小时、RCA 窗口匹配不上」的静默错误。
"""
import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import select, func, and_, or_, desc
from sqlalchemy.ext.asyncio import AsyncSession

from models.alert import AlertRule, AlertEvent, AlertChannel, MetricTarget
from services.vm_client import TREND_METRICS

logger = logging.getLogger(__name__)

VALID_OPERATORS = {"gt", "gte", "lt", "lte", "eq"}
VALID_LEVELS = {"critical", "warning", "info"}
# suppressed 也算「未关闭」：被风暴合并吞掉的子事件若不算 active，
# 下一轮评估会为同一 dedup_key 新建一条事件，每 30 秒刷一条，反而制造噪声
ACTIVE_STATUSES = ("pending", "firing", "ack", "suppressed")

# 风暴合并参数（Step 21）：同子树 10 分钟内 ≥3 条 firing 即认为是一次集群级故障
STORM_WINDOW_MINUTES = 10
STORM_MIN_EVENTS = 3
LEVEL_RANK = {"info": 1, "warning": 2, "critical": 3}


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
        ev.acked_at = datetime.now()
        # 有人接手就不再往上叫 —— 「已经处理了还在给上级打电话」是升级最招人烦的失效模式
        from services.escalation_service import STATE_STOP_ACK, stop_state
        stop_state(ev, STATE_STOP_ACK)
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
        ev.resolved_at = datetime.now()
        if ev.acked_by is None:
            ev.acked_by = user_id
            ev.acked_at = ev.resolved_at
        from services.escalation_service import STATE_STOP_RESOLVED, stop_state
        stop_state(ev, STATE_STOP_RESOLVED)
        await db.flush()
        return ev

    @staticmethod
    async def resolve_active_by_key(db: AsyncSession, dedup_key: str) -> int:
        """条件恢复时批量关闭该 key 下所有未关闭事件"""
        # suppressed 也在 ACTIVE_STATUSES 里：子事件被风暴合并吞掉后若条件恢复，
        # 同样要一起关闭，否则会永远停在 suppressed
        stmt = select(AlertEvent).where(
            AlertEvent.dedup_key == dedup_key,
            AlertEvent.status.in_(ACTIVE_STATUSES),
        )
        events = list((await db.execute(stmt)).scalars().all())
        now = datetime.now()
        for ev in events:
            ev.status = "resolved"
            ev.resolved_at = now
        await db.flush()
        return len(events)

    @staticmethod
    async def stats(db: AsyncSession) -> Dict[str, int]:
        """概览统计：各状态事件数 + 启用规则数"""
        out: Dict[str, int] = {}
        for st in ("pending", "firing", "ack", "resolved", "suppressed"):
            stmt = select(func.count()).select_from(AlertEvent).where(AlertEvent.status == st)
            out[st] = (await db.execute(stmt)).scalar() or 0
        stmt = select(func.count()).select_from(AlertRule).where(AlertRule.enabled.is_(True))
        out["active_rules"] = (await db.execute(stmt)).scalar() or 0
        return out

    # ── 风暴合并（Step 21）──────────────────────────────────────

    @staticmethod
    def _storm_level(levels: Sequence[str]) -> str:
        return max(levels or ["warning"], key=lambda x: LEVEL_RANK.get(x, 2))

    @classmethod
    async def merge_storm(
        cls,
        db: AsyncSession,
        instance_id: int,
        now: Optional[datetime] = None,
        window_minutes: int = STORM_WINDOW_MINUTES,
        min_events: int = STORM_MIN_EVENTS,
        windows: Optional[Sequence[Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        判定并执行一次风暴合并。

        只有「同一拓扑子树」内短时间集中触发才算风暴：单库自己 10 分钟内多条告警
        属于正常的规则组合，不需要合并；而主库挂了带着 5 个从库一起告警，
        本质是 1 个故障 —— 这才是要收敛的对象。

        `windows` 为维护窗口列表（由评估器每轮加载一次传入）。父事件也要判定静默：
        否则「子告警全被窗口压住、合并后的集群级事件却照样推送」，
        维护窗口就白配了。

        返回 None 表示未触发；否则返回合并结果（含父事件 id、被抑制的子事件 id）。
        """
        from models.instance import DbInstance
        from services.maintenance_service import (
            apply_silence, find_active_window, load_enabled_windows,
        )
        from services.topology_service import TopologyService

        now = now or datetime.now()
        if windows is None:
            windows = await load_enabled_windows(db)

        root = await TopologyService.get_root(db, instance_id)
        subtree = [root] + await TopologyService.get_subtree(db, root)
        if len(subtree) < 2:
            return None           # 没有拓扑关系，各自独立告警

        since = now - timedelta(minutes=window_minutes)
        stmt = (
            select(AlertEvent)
            .where(
                AlertEvent.instance_id.in_(subtree),
                AlertEvent.status == "firing",
                AlertEvent.fired_at >= since,
                AlertEvent.source != "topology",   # 父事件不参与二次计数
            )
            .order_by(desc(AlertEvent.fired_at))
        )
        children = list((await db.execute(stmt)).scalars().all())
        if len(children) < min_events:
            return None

        root_inst = await db.get(DbInstance, root)
        root_name = (root_inst.name if root_inst else f"#{root}")
        level = cls._storm_level([c.level for c in children])
        # 10 分钟一桶：同一窗口内重复评估复用同一条父事件，不重复刷屏
        bucket = f"{now:%Y%m%d%H}-{now.minute // 10}"
        dedup_key = f"storm:{root}:{bucket}"

        existing = await cls.get_active_event(db, dedup_key)
        if existing is not None:
            existing.metric_value = float(len(children))
            existing.level = cls._storm_level([existing.level, level])
            if all(c.silenced for c in children) and not existing.silenced:
                # 子事件原本都是被窗口压住的，合并后也不该突然变响
                existing.silenced = True
                existing.silence_reason = children[0].silence_reason
            await db.flush()
            suppressed = await cls._suppress_children(db, children, existing.id)
            return {"merged": True, "deduplicated": True, "parent_id": existing.id,
                    "suppressed": suppressed, "notified": 0, "instance_ids": subtree}

        names = "、".join(sorted({(c.instance_name or f"#{c.instance_id}") for c in children}))
        message = (
            f"集群「{root_name}」{window_minutes} 分钟内 {len(children)} 条告警同时触发"
            f"（实例：{names}）。疑似单点故障扩散，已合并为 1 条集群级事件，"
            f"子告警状态置 suppressed。建议先查根节点 {root_name}。"
        )
        parent = AlertEvent(
            rule_id=None,
            rule_name="集群级告警合并",
            instance_id=root,
            instance_name=root_name,
            metric="cluster_alert",
            metric_value=float(len(children)),
            threshold=float(min_events),
            level=level,
            message=message,
            status="firing",
            source="topology",
            dedup_key=dedup_key,
            fired_at=now,
            first_hit_at=now,
            notified=False,
        )
        # 两种静默来源：根节点命中窗口，或所有子事件本来就都被压住了
        if all(c.silenced for c in children):
            parent.silenced = True
            parent.silence_reason = children[0].silence_reason
        else:
            apply_silence(parent, find_active_window(windows, root, "cluster_alert", level, now))

        db.add(parent)
        await db.flush()

        suppressed = await cls._suppress_children(db, children, parent.id)
        parent.message = message + f"（子事件：{', '.join('#%s' % i for i in suppressed)}）"

        notified = 0 if parent.silenced else await cls._notify_storm(db, parent, children)
        logger.warning("风暴合并：root=%s 合并 %s 条 → 事件 #%s（level=%s，通知 %s%s）",
                       root, len(suppressed), parent.id, level, notified,
                       "，已静默" if parent.silenced else "")
        return {"merged": True, "deduplicated": False, "parent_id": parent.id,
                "suppressed": suppressed, "notified": notified, "instance_ids": subtree,
                "silenced": bool(parent.silenced)}

    @staticmethod
    async def _suppress_children(db: AsyncSession, children: Sequence[AlertEvent],
                                 parent_id: int) -> List[int]:
        """把子事件置 suppressed 并打上父事件标记（幂等：已抑制的跳过）"""
        out: List[int] = []
        for ev in children:
            if ev.status == "suppressed":
                continue
            ev.status = "suppressed"
            prefix = f"[已合并→#{parent_id}] "
            if not (ev.message or "").startswith("[已合并"):
                ev.message = prefix + (ev.message or "")
            out.append(ev.id)
        await db.flush()
        return out

    @staticmethod
    async def _notify_storm(db: AsyncSession, parent: AlertEvent,
                            children: Sequence[AlertEvent]) -> int:
        """用子事件所属规则的渠道合集推送父事件（同一渠道只推一次）"""
        from services.notify_service import notify_event

        rule_ids = [c.rule_id for c in children if c.rule_id]
        if not rule_ids:
            return 0
        rules = list((await db.execute(
            select(AlertRule).where(AlertRule.id.in_(rule_ids))
        )).scalars().all())
        channel_ids: List[int] = []
        for r in rules:
            for cid in AlertService.parse_channel_ids(r.channel_ids):
                if cid not in channel_ids:
                    channel_ids.append(cid)
        if not channel_ids:
            return 0
        channels = list((await db.execute(
            select(AlertChannel).where(AlertChannel.id.in_(channel_ids),
                                       AlertChannel.enabled.is_(True))
        )).scalars().all())
        if not channels:
            return 0
        try:
            ok = await notify_event(channels, parent)
            parent.notified = ok > 0
            return ok
        except Exception as e:  # noqa: BLE001 - 通知失败不影响事件落库
            logger.warning("集群事件通知异常: %s", e)
            return 0

    @classmethod
    async def merge_storms_for(cls, db: AsyncSession, instance_ids: Sequence[int],
                               now: Optional[datetime] = None,
                               windows: Optional[Sequence[Any]] = None) -> List[Dict[str, Any]]:
        """一轮评估结束后，对涉及的每个子树根各判定一次（避免逐条规则重复判定）"""
        from services.topology_service import TopologyService

        roots: List[int] = []
        for iid in instance_ids:
            try:
                root = await TopologyService.get_root(db, iid)
            except Exception:  # noqa: BLE001 - 拓扑异常绝不能打断告警主流程
                root = iid
            if root not in roots:
                roots.append(root)

        out: List[Dict[str, Any]] = []
        for root in roots:
            try:
                res = await cls.merge_storm(db, root, now=now, windows=windows)
            except Exception as e:  # noqa: BLE001
                logger.warning("风暴合并失败 root=%s: %s", root, e)
                continue
            if res:
                out.append(res)
        return out

    @classmethod
    async def release_storm(cls, db: AsyncSession, instance_id: int) -> int:
        """
        子树内已无 firing 事件时关闭集群级事件（并释放被抑制的子事件）。

        没有这一步，父事件会一直 firing：它自己不对应任何规则，没人会去关它。
        """
        from services.topology_service import TopologyService

        root = await TopologyService.get_root(db, instance_id)
        subtree = [root] + await TopologyService.get_subtree(db, root)
        remain = (await db.execute(
            select(func.count()).select_from(AlertEvent).where(
                AlertEvent.instance_id.in_(subtree),
                AlertEvent.status == "firing",
                AlertEvent.source != "topology",
            )
        )).scalar() or 0
        if remain:
            return 0

        storms = list((await db.execute(
            select(AlertEvent).where(
                AlertEvent.instance_id == root,
                AlertEvent.source == "topology",
                AlertEvent.status.in_(("firing", "ack", "pending")),
            )
        )).scalars().all())
        if not storms:
            return 0

        now = datetime.now()
        for ev in storms:
            ev.status = "resolved"
            ev.resolved_at = now
        # 被合并的子事件一并收尾，避免长期停在 suppressed
        suppressed_rows = list((await db.execute(
            select(AlertEvent).where(AlertEvent.instance_id.in_(subtree),
                                     AlertEvent.status == "suppressed")
        )).scalars().all())
        for ev in suppressed_rows:
            ev.status = "resolved"
            ev.resolved_at = now
        await db.flush()
        return len(storms)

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
