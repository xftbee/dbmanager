"""
告警升级执行器

一句话：**firing 之后没人确认，就按策略一级一级往上叫。**

核心口径
--------
1. 到期时刻一律按 `started_at + steps[i].delay_minutes` 算**绝对时刻**，
   不做「上一级 + 间隔」的累加。累加会让每轮 30s 的执行抖动不断累积，
   最后「15 分钟后升级」实际变成 22 分钟；停机恢复后更是要重算一遍。
2. **停机跨级只发当前这一级**。服务停了 2 小时，回来时可能已经过了 4 个步骤；
   把 4 条同一故障的重复内容一次推给值班人，等于把升级变成刷屏。
   应对：算出现在该处于第几级，中间那些记为 `missed`（事实留痕，不补发）。
3. **确认即停**。任何人 ack / resolve 之后不再往上级叫 —— 「已经有人接手的
   故障还在打上级电话」是排班系统最招人烦的失效模式。
4. **静默事件不升级**。维护窗口内本来就不打扰；窗口结束补发时把时间基准
   重置为补发时刻，前几级的延迟不会被窗口时长白白吃掉。
5. **目标解析不到人也要往下走**。排班未开始 / 成员已停用 / 策略里的用户被删，
   记 `unresolved_target` 后继续下一级 —— 卡在这一级等于整条升级链失效。
6. **同一批人不重复推**。连续两级都指向同一个人（或同一渠道），
   第二级记 `duplicate_target` 不发送；否则「升级」在当事人看来只是同一条消息发两遍。

执行器自身异常绝不外抛，单条事件失败只记日志继续下一条。
"""
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import select, update

from models.alert import AlertChannel, AlertEvent, AlertRule
from models.oncall import (
    AlertEscalationLog, EscalationPolicy, OncallOverride, OncallSchedule,
)
from models.user import User
from services import oncall_service as oc
from services.notify_service import notify_event

logger = logging.getLogger(__name__)

JOB_ID = "escalation_scan"
INTERVAL_SECONDS = 30

STATE_RUNNING = "running"
STATE_EXHAUSTED = "exhausted"
STATE_STOP_ACK = "stopped_ack"
STATE_STOP_RESOLVED = "stopped_resolved"
STATE_STOP_SILENCED = "stopped_silenced"
STATE_POLICY_UNAVAILABLE = "policy_unavailable"


# ── 纯函数：什么时候该发第几级 ──────────────────────────────────────

def step_due_at(steps: Sequence[Dict[str, Any]], started_at: datetime,
                index: int) -> Optional[datetime]:
    if index < 0 or index >= len(steps):
        return None
    try:
        delay = int(steps[index].get("delay_minutes") or 0)
    except (TypeError, ValueError):
        delay = 0
    return started_at + timedelta(minutes=max(delay, 0))


def due_step_index(steps: Sequence[Dict[str, Any]], started_at: datetime,
                   now: datetime) -> Optional[int]:
    """现在已经到期的**最大**步骤下标；一级都没到期 → None"""
    idx = None
    for i in range(len(steps)):
        due = step_due_at(steps, started_at, i)
        if due is not None and now >= due:
            idx = i
    return idx


def plan_actions(steps: Sequence[Dict[str, Any]], executed: int,
                 started_at: datetime, now: datetime) -> Tuple[Optional[int], List[int]]:
    """返回 (本轮应发送的步骤下标 | None, 被跳过的步骤下标列表)

    被跳过的就是「停机期间到期的中间级」：留痕但不补发。
    """
    target = due_step_index(steps, started_at, now)
    if target is None:
        return None, []
    if target < executed:            # 该级已发过
        return None, []
    return target, list(range(executed, target))


def init_state(event: Any, steps: Sequence[Dict[str, Any]], base_at: datetime) -> None:
    """给事件挂上升级状态（事件创建/补发时调用）"""
    event.escalation_step = 0
    event.escalation_started_at = base_at
    event.escalation_due_at = step_due_at(steps, base_at, 0)
    event.escalation_state = STATE_RUNNING if steps else STATE_EXHAUSTED


def stop_state(event: Any, reason: str) -> None:
    """停止升级：只改仍在 running 的事件，已停的保持原样（保留首次停止原因）"""
    if (event.escalation_state or "") != STATE_RUNNING:
        return
    event.escalation_state = reason
    event.escalation_due_at = None


# ── 目标解析 ────────────────────────────────────────────────────────


class EscalationService:

    # ── 事件挂载 ──────────────────────────────────────────────────

    @classmethod
    async def attach(cls, db, event, policy_id: Optional[int],
                     base_at: Optional[datetime] = None,
                     already_notified: bool = False) -> str:
        """给事件挂上升级状态。base_at 缺省用 fired_at。

        三件事必须一起做：策略快照到事件、时间基准就位、第一级到期时刻算出来。
        少任何一件，执行器都会要么永远扫不到它，要么把它当成「已过期」直接跳到末级。

        `already_notified=True` 表示「第 0 级刚才已经发过了」（维护窗口结束补发就是
        这种情况：补发本身把消息送到了规则渠道）。此时从第 1 级起算，否则第 0 级
        会在补发的同一分钟里把同一份内容再推一遍。
        """
        if not policy_id:
            return ""
        policy = await db.get(EscalationPolicy, int(policy_id))
        steps = oc.parse_steps(policy.steps) if policy else []
        if policy is None:
            # 策略不存在：**不要把悬空的 id 写进事件**（外键会炸，或更糟 ——
            # 关掉外键检查的环境里留下一个永远解析不了的引用）。
            event.escalation_policy_id = None
            event.escalation_step = 0
            event.escalation_started_at = None
            event.escalation_due_at = None
            event.escalation_state = STATE_POLICY_UNAVAILABLE
            return STATE_POLICY_UNAVAILABLE
        event.escalation_policy_id = int(policy_id)
        if not policy.enabled or not steps:
            # 配置了但不可用（策略被删/停用/步骤清空）：明确标状态，
            # 而不是留一个 running 让执行器每轮空转
            event.escalation_step = 0
            event.escalation_started_at = None
            event.escalation_due_at = None
            event.escalation_state = STATE_POLICY_UNAVAILABLE
            return STATE_POLICY_UNAVAILABLE
        base = oc.as_naive(base_at) or oc.as_naive(event.fired_at) or datetime.now()
        init_state(event, steps, base)
        if already_notified:
            if len(steps) > 1:
                event.escalation_step = 1
                event.escalation_due_at = step_due_at(steps, base, 1)
            else:
                event.escalation_step = len(steps)
                event.escalation_due_at = None
                event.escalation_state = STATE_EXHAUSTED
        return STATE_RUNNING

    # ── 主循环 ────────────────────────────────────────────────────

    @classmethod
    def start(cls, session_factory) -> bool:
        from core.config import settings
        if not getattr(settings, "ESCALATION_ENABLED", True):
            logger.info("告警升级已关闭（ESCALATION_ENABLED=false）")
            return False
        try:
            from services.scheduler_service import get_scheduler
            sched = get_scheduler()
            cls._factory = session_factory

            async def _job():
                try:
                    stats = await cls.scan_once(session_factory)
                    if any(stats.get(k) for k in ("escalated", "missed", "errors", "stopped")):
                        logger.info("告警升级: %s", stats)
                except Exception as e:  # noqa: BLE001
                    logger.error("告警升级轮次异常: %s", e, exc_info=True)

            sched.add_job(_job, trigger="interval",
                          seconds=int(getattr(settings, "ESCALATION_INTERVAL_SECONDS", INTERVAL_SECONDS)),
                          id=JOB_ID, replace_existing=True,
                          max_instances=1, coalesce=True)
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("告警升级注册失败（不影响主服务）: %s", e)
            return False

    @classmethod
    async def scan_once(cls, session_factory) -> Dict[str, int]:
        stats = {"required": 0, "escalated": 0, "missed": 0, "stopped": 0, "errors": 0}
        async with session_factory() as db:
            now = datetime.now()

            # 1) 先收敛停止态：ack / resolved 之后不再升级
            stats["stopped"] = await cls._apply_stops(db, now)

            # 2) 到期待发
            stmt = select(AlertEvent).where(
                AlertEvent.escalation_state == STATE_RUNNING,
                AlertEvent.status == "firing",
                AlertEvent.silenced.is_(False),
                AlertEvent.escalation_policy_id.isnot(None),
                AlertEvent.escalation_due_at.isnot(None),
                AlertEvent.escalation_due_at <= now,
            ).limit(200)
            events = list((await db.execute(stmt)).scalars().all())
            stats["required"] = len(events)

            for ev in events:
                try:
                    acted = await cls._step(db, ev, now)
                    stats["escalated"] += 1 if acted["sent_step"] is not None else 0
                    stats["missed"] += acted["missed"]
                except Exception as e:  # noqa: BLE001 - 单条失败不拖垮整轮
                    stats["errors"] += 1
                    logger.error("事件 #%s 升级失败: %s", ev.id, e, exc_info=True)

            await db.commit()
        return stats

    @classmethod
    async def _apply_stops(cls, db, now: datetime) -> int:
        """把已 ack / resolved 的 running 事件收敛成停止态"""
        n = 0
        res = await db.execute(
            update(AlertEvent)
            .where(AlertEvent.escalation_state == STATE_RUNNING,
                   AlertEvent.status == "ack")
            .values(escalation_state=STATE_STOP_ACK, escalation_due_at=None)
        )
        n += res.rowcount or 0
        res = await db.execute(
            update(AlertEvent)
            .where(AlertEvent.escalation_state == STATE_RUNNING,
                   AlertEvent.status == "resolved")
            .values(escalation_state=STATE_STOP_RESOLVED, escalation_due_at=None)
        )
        n += res.rowcount or 0
        res = await db.execute(
            update(AlertEvent)
            .where(AlertEvent.escalation_state == STATE_RUNNING,
                   AlertEvent.silenced.is_(True))
            .values(escalation_state=STATE_STOP_SILENCED, escalation_due_at=None)
        )
        n += res.rowcount or 0
        return n

    # ── 单事件推进 ────────────────────────────────────────────────

    @classmethod
    async def _step(cls, db, ev: AlertEvent, now: datetime,
                    manual: bool = False) -> Dict[str, Any]:
        policy = await db.get(EscalationPolicy, ev.escalation_policy_id) \
            if ev.escalation_policy_id else None
        steps = oc.parse_steps(policy.steps if policy else None)
        if not steps:
            # 策略被删或步骤被清空：不再重试，留一个明确状态
            ev.escalation_state = STATE_EXHAUSTED
            ev.escalation_due_at = None
            logger.info("事件 #%s 升级终止：策略 #%s 不存在或无步骤",
                        ev.id, ev.escalation_policy_id)
            return {"sent_step": None, "missed": 0}

        started = oc.as_naive(ev.escalation_started_at) \
            or oc.as_naive(ev.fired_at) or now
        executed = int(ev.escalation_step or 0)

        if manual:
            if executed >= len(steps):
                return {"sent_step": None, "missed": 0}
            send_idx, missed = executed, []
        else:
            send_idx, missed = plan_actions(steps, executed, started, now)

        # 停机跨级：中间那些只留痕，不补发
        for i in missed:
            await cls._log(db, ev, policy, i, steps[i], "missed", 0,
                           note="服务未运行期间到期，未补发（避免一次推多条重复内容）")

        if send_idx is None:
            return {"sent_step": None, "missed": len(missed)}

        sent = await cls._execute_step(db, ev, policy, steps, send_idx, now,
                                       manual=manual)

        ev.escalation_step = send_idx + 1
        nxt = step_due_at(steps, started, send_idx + 1)
        ev.escalation_due_at = nxt
        if nxt is None:
            ev.escalation_state = STATE_EXHAUSTED
        elif manual:
            # 手动升级后回到「按原计划继续等」，但不把已停的事件重新激活
            if ev.status == "ack":
                ev.escalation_state = STATE_STOP_ACK
            elif ev.status == "resolved":
                ev.escalation_state = STATE_STOP_RESOLVED
            elif ev.silenced:
                ev.escalation_state = STATE_STOP_SILENCED
            else:
                ev.escalation_state = STATE_RUNNING
        else:
            ev.escalation_state = STATE_RUNNING

        return {"sent_step": send_idx, "missed": len(missed), "outcome": sent.get("outcome")}

    @classmethod
    async def _execute_step(cls, db, ev: AlertEvent, policy: Optional[EscalationPolicy],
                            steps: Sequence[Dict[str, Any]], index: int,
                            now: datetime, manual: bool = False) -> Dict[str, Any]:
        step = steps[index]
        target = await cls._resolve_target(db, ev, step, now)

        label = target["label"]
        if not target["users"] and not target["channels"]:
            await cls._log(db, ev, policy, index, step, "unresolved_target", 0,
                           note=target["reason"] or "目标解析为空",
                           label=label or step.get("target_type"))
            logger.warning("事件 #%s 第 %s 级升级目标解析为空（%s）",
                           ev.id, index + 1, target["reason"])
            return {"outcome": "unresolved_target"}

        # 与上一级同人同渠道：不重复打扰。手动升级例外（人主动点的，说明确实要叫）。
        # 比较的是「上一次真的解析到目标的级别」而不是「上一次成功的级别」：
        # 上一级投递失败时，这级再叫同一批人也不会成功，那属于渠道问题该去修渠道，
        # 不是升级该干的事。
        prev_label = await cls._last_target_label(db, ev.id)
        if not manual and prev_label and label and prev_label == label:
            await cls._log(db, ev, policy, index, step, "duplicate_target", 0,
                           note="与上一级目标相同，跳过以避免重复打扰",
                           label=label)
            return {"outcome": "duplicate_target"}

        if not target["channels"]:
            await cls._log(db, ev, policy, index, step, "no_channel", 0,
                           note="目标已解析，但没有可用的通知渠道",
                           label=label)
            return {"outcome": "no_channel"}

        note_parts = [f"升级第 {index + 1}/{len(steps)} 级"]
        if target["users"]:
            note_parts.append(f"当前值班/责任人：{label}")
        if step.get("note"):
            note_parts.append(step["note"])
        if manual:
            note_parts.append("（手动升级）")
        if ev.escalation_started_at and (now - oc.as_naive(ev.escalation_started_at)) > timedelta(minutes=1):
            waited = int((now - oc.as_naive(ev.escalation_started_at)).total_seconds() // 60)
            note_parts.append(f"触发后已 {waited} 分钟未确认")

        ok = 0
        try:
            ok = await notify_event(target["channels"], ev,
                                    extra_note="；".join(note_parts),
                                    title_prefix=f"⬆️ [升级 {index + 1}/{len(steps)}] ")
        except Exception as e:  # noqa: BLE001 - 通知失败不影响状态推进
            logger.warning("事件 #%s 第 %s 级通知异常: %s", ev.id, index + 1, e)

        outcome = "sent" if ok else "send_failed"
        await cls._log(db, ev, policy, index, step, outcome, ok,
                       note="；".join(note_parts), label=label,
                       user_ids=target["users"])
        logger.info("事件 #%s 升级到第 %s 级：%s（渠道成功 %s）",
                    ev.id, index + 1, label or step.get("target_type"), ok)
        return {"outcome": outcome}

    @classmethod
    async def _resolve_target(cls, db, ev: AlertEvent, step: Dict[str, Any],
                              now: datetime) -> Dict[str, Any]:
        ttype = (step.get("target_type") or "oncall").lower()
        users: List[int] = []
        channels: List[int] = list(step.get("channel_ids") or [])
        reason = ""

        if ttype == "oncall":
            sched, ovs, reason = await cls._find_oncall(db, ev, step, now)
            if sched is not None:
                member = oc.current_member(sched, ovs, now)
                if member is None:
                    reason = reason or "排班当前算不出值班人"
                else:
                    users = [member["user_id"]]
            elif not reason:
                reason = "没有适用的值班排班"

        if ttype == "users":
            users = [int(u) for u in (step.get("user_ids") or [])]

        # 渠道兜底：步骤没写渠道就沿用规则配置的渠道
        if not channels and ev.rule_id:
            rule = await db.get(AlertRule, ev.rule_id)
            if rule is not None:
                channels = [int(c) for c in oc.parse_int_list(rule.channel_ids)]

        user_names: List[str] = []
        if users:
            rows = list((await db.execute(
                select(User).where(User.id.in_(users))
            )).scalars().all())
            by_id = {u.id: u for u in rows}
            alive: List[int] = []
            for uid in users:
                u = by_id.get(uid)
                if u is None:
                    reason = reason or f"用户 #{uid} 不存在"
                    continue
                if not u.is_active:
                    reason = f"用户「{u.username}」已停用"
                    continue
                alive.append(uid)
                user_names.append(u.full_name or u.username)
            users = alive

        ch_names: List[str] = []
        active_channels = []
        if channels:
            active_channels = list((await db.execute(
                select(AlertChannel).where(AlertChannel.id.in_(channels),
                                           AlertChannel.enabled.is_(True))
            )).scalars().all())
            ch_names = [c.name for c in active_channels]
            if channels and not active_channels:
                reason = reason or "配置的通知渠道均已停用或不存在"

        label_parts = []
        if user_names:
            label_parts.append("、".join(user_names))
        if ch_names:
            label_parts.append("渠道：" + "、".join(ch_names))
        return {
            "users": users,
            "channels": active_channels,
            "label": " / ".join(label_parts),
            "reason": reason,
        }

    @classmethod
    async def _find_oncall(cls, db, ev: AlertEvent, step: Dict[str, Any],
                           now: datetime):
        if step.get("schedule_id"):
            sched = await db.get(OncallSchedule, int(step["schedule_id"]))
            if sched is None or not sched.enabled:
                return None, [], "步骤指定的排班不存在或已停用"
            ovs = list((await db.execute(
                select(OncallOverride).where(OncallOverride.schedule_id == sched.id)
            )).scalars().all())
            return sched, ovs, ""

        schedules = list((await db.execute(
            select(OncallSchedule).where(OncallSchedule.enabled.is_(True))
        )).scalars().all())
        sched = oc.find_schedule(schedules, ev.instance_id, now)
        if sched is None:
            return None, [], "该实例没有适用的值班排班（未配置、未开始或成员为空）"
        ovs = list((await db.execute(
            select(OncallOverride).where(OncallOverride.schedule_id == sched.id)
        )).scalars().all())
        return sched, ovs, ""

    # ── 留痕 ──────────────────────────────────────────────────────

    @classmethod
    async def _log(cls, db, ev: AlertEvent, policy: Optional[EscalationPolicy],
                   index: int, step: Dict[str, Any], outcome: str, notified: int,
                   note: Optional[str] = None, label: Optional[str] = None,
                   user_ids: Optional[Sequence[int]] = None) -> None:
        db.add(AlertEscalationLog(
            event_id=ev.id,
            policy_id=policy.id if policy else None,
            step_index=index,
            target_type=step.get("target_type") or "oncall",
            target_label=(label or "")[:255] or None,
            outcome=outcome,
            notified_channels=int(notified or 0),
            note=(note or "")[:255] or None,
        ))

    @classmethod
    async def _last_target_label(cls, db, event_id: int) -> Optional[str]:
        row = (await db.execute(
            select(AlertEscalationLog)
            .where(AlertEscalationLog.event_id == event_id,
                   AlertEscalationLog.outcome.in_(("sent", "send_failed", "no_channel")))
            .order_by(AlertEscalationLog.id.desc())
            .limit(1)
        )).scalars().first()
        return row.target_label if row else None
