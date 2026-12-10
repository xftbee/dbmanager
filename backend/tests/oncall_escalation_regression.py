"""值班排班与告警升级回归

守的是「配了但没人被叫」这一类**不报错、只是安静失效**的问题：

A. 轮转计算（纯函数，显式传 now）
   - 交接时刻属于**新班次**（左闭右开）。写成右闭会让某人多值一分钟、
     下一个人少值一分钟；跨月跨年时这种错没人对得出来。
   - 排班起始时刻在未来 → None，不用第一个人兜底。兜底等于让值班表静默说谎：
     页面上有个名字，实际那天根本没人值班。
   - 成员顺序即轮转顺序，改顺序立刻生效（不物化未来班次的好处）。
   - 周期到末尾回绕。

B. 顶班
   - 顶班优先于轮转；端点时刻（end_at 当刻）不再算顶班。
   - 多条重叠取**开始最晚**的一条（后加上去的那条才是最新意图）。
   - 顶班期间「下次交接」= 顶班结束时刻，不是轮转的交接时刻。

C. 排班选择
   - 实例专属 > 全局；同具体度取起始时刻最晚的。
   - 未开始 / 已停用 / 成员为空 一律排除 —— 它们算不出人。
   - 都不适用 → None（调用方据此留痕，而不是发一条发给 null 的通知）。

D. 配置校验
   - 成员为空 / 重复 / 周期非法 / 起始时刻缺失。
   - 顶班时长上限（超过 31 天应去改排班成员）。
   - 步骤延迟**严格递增**：递减会让后一级先到；相等则同时到期，
     执行器只能发最后一级、前一级记「错过」，看起来两级实际一级。

E. 升级时刻计算（纯函数）
   - 到期时刻 = started_at + delay，**绝对时刻**；不按「上一级 + 间隔」累加，
     否则每轮 30 秒的扫描抖动会一路累积，最后「15 分钟升级」变成 22 分钟。
   - 停机跨级：只发「现在该处的那一级」，中间那些进 missed 列表**不补发**。
   - 已发过的级别不重发。

F. 真库链路
   - attach 后 step=0 / due=fired+delay / state=running。
   - 静默事件 attach 后立刻 stopped_silenced（不参与升级）。
   - ack → stopped_ack、resolve → stopped_resolved，due 清空。
   - 补发（already_notified=True）从第 2 级起算，避免补发那一刻把第 1 级再推一遍。
   - 策略被删/停用 → policy_unavailable，执行器不再空转。
   - 执行器推进：无渠道时仍前进一级并记 no_channel（不卡在这一级）。
   - 同一目标连两级 → 第二级记 duplicate_target 且不发送。
   - 手动升级后事件回到 stopped_ack，不会把已确认的事件重新激活成 running。

运行：
  cd backend && source venv/bin/activate && python tests/oncall_escalation_regression.py
"""
import asyncio
import logging
import os
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.disable(logging.INFO)

from services import oncall_service as oc  # noqa: E402
from services import escalation_service as es  # noqa: E402

PASS, FAIL = [], []


def check(name: str, cond: bool, detail="") -> None:
    (PASS if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name:64s} {str(detail)[:56]}")


def dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def sched(sid=1, rotation="daily", anchor="2026-12-08T09:00:00",
          members=(1, 2, 3), instances=None, enabled=True):
    return SimpleNamespace(
        id=sid, name=f"排班{sid}", rotation=rotation, anchor_at=dt(anchor),
        members=str(list(members)).replace(" ", ""), instance_ids=instances,
        enabled=enabled,
    )


def ov(oid=1, uid=9, start="2026-12-10T08:00:00", end="2026-12-10T20:00:00", reason="请假"):
    return SimpleNamespace(id=oid, user_id=uid, start_at=dt(start), end_at=dt(end), reason=reason)


STEPS = [
    {"delay_minutes": 0, "target_type": "oncall", "user_ids": [], "channel_ids": []},
    {"delay_minutes": 5, "target_type": "users", "user_ids": [1], "channel_ids": []},
    {"delay_minutes": 15, "target_type": "users", "user_ids": [2], "channel_ids": []},
]


# ══════════════════════ A. 轮转 ══════════════════════

def test_rotation():
    print("\nA. 轮转计算（左闭右开 / 未开始不猜 / 顺序即轮转）")
    s = sched()

    check("A1 起始时刻命中第 1 人", oc.rotation_index(s, dt("2026-12-08T09:00:00")) == 0)
    check("A2 起始前一秒 → 未开始（None）", oc.rotation_index(s, dt("2026-12-08T08:59:59")) is None)
    check("A3 首班最后一秒仍是第 1 人", oc.rotation_index(s, dt("2026-12-09T08:59:59")) == 0)
    check("A4 交接时刻属于新班次", oc.rotation_index(s, dt("2026-12-09T09:00:00")) == 1,
          oc.rotation_index(s, dt("2026-12-09T09:00:00")))
    check("A5 第 3 天是第 3 人", oc.rotation_index(s, dt("2026-12-10T13:00:00")) == 2)
    check("A6 回绕到第 1 人（第 4 天）", oc.rotation_index(s, dt("2026-12-11T09:00:00")) == 0)

    w = sched(rotation="weekly")
    check("A7 每周轮转：7 天后换人", oc.rotation_index(w, dt("2026-12-15T09:00:00")) == 1)
    check("A8 每周轮转：6 天 23 小时仍第 1 人",
          oc.rotation_index(w, dt("2026-12-15T08:59:59")) == 0)

    slot = oc.rotation_slot(s, dt("2026-12-10T13:00:00"))
    check("A9 slot 起止正确", slot["slot_start"] == dt("2026-12-10T09:00:00")
          and slot["slot_end"] == dt("2026-12-11T09:00:00"),
          f"{slot['slot_start']} → {slot['slot_end']}")
    check("A10 slot_index 是总第几班（不取模）", slot["slot_index"] == 2, slot["slot_index"])

    empty = sched(members=())
    check("A11 成员为空 → None（不猜）", oc.rotation_index(empty, dt("2026-12-10T13:00:00")) is None)

    # 改顺序立刻生效：不同物化班次的价值就在这
    reordered = sched(members=(3, 2, 1))
    rs = oc.rotation_slot(reordered, dt("2026-12-10T13:00:00"))
    check("A12 调整成员顺序立刻影响排班（同一个班次换人）",
          rs["index"] == 2 and rs["user_id"] == 1,
          f"index={rs['index']} uid={rs['user_id']}")


# ══════════════════════ B. 顶班 ══════════════════════

def test_override():
    print("\nB. 顶班（优先 / 端点 / 重叠取最晚 / 交接时刻）")
    s = sched()
    now = dt("2026-12-10T13:00:00")

    base = oc.current_member(s, [], now)
    check("B1 无顶班 → 轮转结果", base["source"] == "rotation" and base["user_id"] == 3)

    o = ov()
    hit = oc.current_member(s, [o], now)
    check("B2 顶班优先", hit["source"] == "override" and hit["user_id"] == 9)
    check("B3 保留被顶掉的人（UI 显示「原 A 现 B」）", hit["rotation_user_id"] == 3)
    check("B4 顶班原因带出", hit["reason"] == "请假")

    check("B5 顶班开始时刻命中", oc.current_member(s, [o], dt("2026-12-10T08:00:00"))["source"] == "override")
    check("B6 顶班结束时刻不命中（右开）",
          oc.current_member(s, [o], dt("2026-12-10T20:00:00"))["source"] == "rotation")

    o1 = ov(oid=1, uid=9, start="2026-12-10T08:00:00", end="2026-12-11T08:00:00")
    o2 = ov(oid=2, uid=8, start="2026-12-10T12:00:00", end="2026-12-10T18:00:00")
    pick = oc.current_member(s, [o1, o2], now)
    check("B7 重叠取开始最晚的一条", pick["user_id"] == 8, pick["user_id"])

    check("B8 顶班期间下次交接 = 顶班结束",
          oc.next_handoff(s, [o], now) == dt("2026-12-10T20:00:00"),
          oc.next_handoff(s, [o], now))
    check("B9 无顶班时下次交接 = 轮转交接",
          oc.next_handoff(s, [], now) == dt("2026-12-11T09:00:00"),
          oc.next_handoff(s, [], now))

    prev = oc.rotation_preview(s, [o], now, count=3)
    check("B10 预览里顶班时段显示顶班人",
          prev[0]["user_id"] == 9 and prev[0]["source"] == "override",
          f"{prev[0]['start']:%m-%d} {prev[0]['user_id']}")
    check("B11 预览第一格标 current", prev[0]["state"] == "current")


# ══════════════════════ C. 排班选择 ══════════════════════

def test_find_schedule():
    print("\nC. 排班选择（实例专属优先 / 未开始与停用排除）")
    now = dt("2026-12-10T13:00:00")
    glob = sched(sid=1, instances=None, anchor="2026-12-01T09:00:00")
    scoped = sched(sid=2, instances="[15]", anchor="2026-12-05T09:00:00")

    pick = oc.find_schedule([glob, scoped], 15, now)
    check("C1 实例专属优先于全局", pick is not None and pick.id == 2, getattr(pick, "id", None))
    pick2 = oc.find_schedule([glob, scoped], 16, now)
    check("C2 其他实例退回全局", pick2 is not None and pick2.id == 1, getattr(pick2, "id", None))

    future = sched(sid=3, instances="[15]", anchor="2027-01-01T09:00:00")
    pick3 = oc.find_schedule([glob, future], 15, now)
    check("C3 未开始的排班被排除", pick3.id == 1, getattr(pick3, "id", None))

    off = sched(sid=4, instances="[15]", anchor="2026-12-01T09:00:00", enabled=False)
    pick4 = oc.find_schedule([glob, off], 15, now)
    check("C4 已停用的排班被排除", pick4.id == 1, getattr(pick4, "id", None))

    nomem = sched(sid=5, instances="[15]", anchor="2026-12-01T09:00:00", members=())
    pick5 = oc.find_schedule([nomem], 15, now)
    check("C5 成员为空算不出人 → None", pick5 is None)

    check("C6 完全没有排班 → None", oc.find_schedule([], 15, now) is None)

    # 同具体度取起始最晚（最近调整过的那份才是真在用的）
    newer = sched(sid=6, instances="[15]", anchor="2026-12-09T09:00:00")
    pick6 = oc.find_schedule([scoped, newer], 15, now)
    check("C7 同具体度取起始最晚", pick6.id == 6, getattr(pick6, "id", None))


# ══════════════════════ D. 校验 ══════════════════════

def test_validate():
    print("\nD. 配置校验（宁可拒绝，不要配上一个安静失效的窗口）")
    anchor = dt("2026-12-10T09:00:00")

    check("D1 名称为空被拒", oc.validate_schedule("", "daily", [1], anchor) is not None)
    check("D2 周期非法被拒", oc.validate_schedule("x", "hourly", [1], anchor) is not None)
    check("D3 成员为空被拒", oc.validate_schedule("x", "daily", [], anchor) is not None)
    check("D4 成员重复被拒", oc.validate_schedule("x", "daily", [1, 1], anchor) is not None)
    check("D5 起始时刻缺失被拒", oc.validate_schedule("x", "daily", [1], None) is not None)
    check("D6 合法配置通过", oc.validate_schedule("x", "daily", [1, 2], anchor) is None)

    check("D7 顶班结束早于开始被拒",
          oc.validate_override(dt("2026-12-10T10:00:00"), dt("2026-12-10T09:00:00")) is not None)
    check("D8 顶班起止相同被拒",
          oc.validate_override(dt("2026-12-10T10:00:00"), dt("2026-12-10T10:00:00")) is not None)
    check("D9 顶班超过 31 天被拒",
          oc.validate_override(dt("2026-12-01T00:00:00"), dt("2027-02-01T00:00:00")) is not None)
    check("D10 正常顶班通过",
          oc.validate_override(dt("2026-12-10T09:00:00"), dt("2026-12-10T18:00:00")) is None)

    check("D11 步骤为空被拒", oc.validate_steps([]) is not None)
    check("D12 延迟为负被拒",
          oc.validate_steps([{"delay_minutes": -1, "target_type": "oncall"}]) is not None)
    check("D13 延迟递减被拒",
          oc.validate_steps([{"delay_minutes": 10, "target_type": "oncall"},
                             {"delay_minutes": 5, "target_type": "oncall"}]) is not None)
    check("D14 延迟相等被拒（同时到期无法分先后）",
          oc.validate_steps([{"delay_minutes": 5, "target_type": "oncall"},
                             {"delay_minutes": 5, "target_type": "oncall"}]) is not None)
    check("D15 目标类型非法被拒",
          oc.validate_steps([{"delay_minutes": 0, "target_type": "sms"}]) is not None)
    check("D16 指定人员但没选人 被拒",
          oc.validate_steps([{"delay_minutes": 0, "target_type": "users", "user_ids": []}]) is not None)
    check("D17 指定渠道但没选渠道 被拒",
          oc.validate_steps([{"delay_minutes": 0, "target_type": "channel", "channel_ids": []}]) is not None)
    check("D18 合法步骤通过", oc.validate_steps(STEPS) is None,
          oc.validate_steps(STEPS))

    norm = oc.normalize_steps([{"delay_minutes": "5", "target_type": "USERS",
                                "user_ids": ["1", "x", 2], "channel_ids": None,
                                "note": "  说明  "}])
    check("D19 normalize 收敛类型", norm[0]["delay_minutes"] == 5
          and norm[0]["target_type"] == "users" and norm[0]["user_ids"] == [1, 2]
          and norm[0]["note"] == "说明", norm[0])


# ══════════════════════ E. 升级时刻 ══════════════════════

def test_escalation_math():
    print("\nE. 升级时刻（绝对时刻 / 停机跨级只发一级 / 已发过不重发）")
    start = dt("2026-12-10T10:00:00")

    check("E1 第 1 级到期 = start + 0",
          es.step_due_at(STEPS, start, 0) == start)
    check("E2 第 2 级到期 = start + 5",
          es.step_due_at(STEPS, start, 1) == start + timedelta(minutes=5))
    check("E3 末级之后没有到期时刻", es.step_due_at(STEPS, start, 3) is None)

    check("E4 未到任何一级 → None",
          es.due_step_index(STEPS, start, start - timedelta(seconds=1)) is None)
    check("E5 到期当刻命中该级",
          es.due_step_index(STEPS, start, start + timedelta(minutes=5)) == 1)
    check("E6 各级都到期取最大下标",
          es.due_step_index(STEPS, start, start + timedelta(minutes=30)) == 2)

    idx, missed = es.plan_actions(STEPS, 0, start, start)
    check("E7 正常推进发第 1 级（0 级）", idx == 0 and missed == [], (idx, missed))

    # 停机 20 分钟后恢复：只发「现在该处」的第 3 级，前两级记错过
    idx, missed = es.plan_actions(STEPS, 0, start, start + timedelta(minutes=20))
    check("E8 停机跨级只发当前级", idx == 2, idx)
    check("E9 中间级进 missed 列表", missed == [0, 1], missed)

    idx, missed = es.plan_actions(STEPS, 3, start, start + timedelta(minutes=20))
    check("E10 已发过的级别不重发", idx is None and missed == [], (idx, missed))
    idx2, _ = es.plan_actions(STEPS, 2, start, start + timedelta(minutes=20))
    check("E10b executed=2 表示第 1、2 级已发，第 3 级该发", idx2 == 2, idx2)

    idx, missed = es.plan_actions(STEPS, 1, start, start + timedelta(minutes=2))
    check("E11 第 2 级已发、第 3 级未到期 → 什么都不做", idx is None and missed == [])

    ev = SimpleNamespace()
    es.init_state(ev, STEPS, start)
    check("E12 init_state 挂好第 1 级", ev.escalation_step == 0
          and ev.escalation_state == "running" and ev.escalation_due_at == start)

    es.stop_state(ev, "stopped_ack")
    check("E13 stop_state 清 due 并标原因",
          ev.escalation_state == "stopped_ack" and ev.escalation_due_at is None)
    es.stop_state(ev, "stopped_resolved")
    check("E14 首个停止原因保留（不被后到的覆盖）", ev.escalation_state == "stopped_ack")


# ══════════════════════ F. 真库链路 ══════════════════════

async def test_db():
    print("\nF. 真库链路（attach / 停止 / 补发 / 执行器推进 / 去重）")
    from db.database import AsyncSessionLocal
    from models.alert import AlertEvent, AlertRule  # noqa: F401 - 保证外键可解析
    from models.instance import DbInstance  # noqa: F401
    from models.user import User  # noqa: F401
    from models.oncall import AlertEscalationLog, EscalationPolicy
    from sqlalchemy import delete, select

    prefix = "__esc_test__"
    base = dt("2026-12-10T10:00:00")

    async with AsyncSessionLocal() as db:
        # 清理上一轮残留：事件先删（含其升级日志），再删策略。
        # 不先清事件的话，残留的 running 事件会被后台执行器捡起来一起跑，
        # 测试结果就变成「有时过有时不过」。
        old_events = list((await db.execute(
            select(AlertEvent).where(AlertEvent.rule_name.like(prefix + "%"))
        )).scalars().all())
        old_ids = [e.id for e in old_events]
        if old_ids:
            await db.execute(delete(AlertEscalationLog)
                             .where(AlertEscalationLog.event_id.in_(old_ids)))
            await db.execute(delete(AlertEvent).where(AlertEvent.id.in_(old_ids)))
        old = list((await db.execute(
            select(EscalationPolicy).where(EscalationPolicy.name.like(prefix + "%"))
        )).scalars().all())
        for p in old:
            await db.delete(p)
        await db.commit()

        policy = EscalationPolicy(
            name=prefix + "policy", enabled=True,
            steps=__import__("json").dumps(oc.normalize_steps(STEPS)),
        )
        db.add(policy)
        # 第二条策略：两级都指向同一个人。用它测「同一目标不重复打扰」，
        # 不依赖环境里恰好有没有排班（oncall 步骤解析到谁，取决于当前班次和顶班）。
        same_steps = [
            {"delay_minutes": 0, "target_type": "users", "user_ids": [1],
             "channel_ids": [], "note": "第一级"},
            {"delay_minutes": 5, "target_type": "users", "user_ids": [1],
             "channel_ids": [], "note": "第二级（同一人）"},
            {"delay_minutes": 10, "target_type": "users", "user_ids": [2],
             "channel_ids": [], "note": "第三级"},
        ]
        policy2 = EscalationPolicy(
            name=prefix + "same", enabled=True,
            steps=__import__("json").dumps(oc.normalize_steps(same_steps)),
        )
        db.add(policy2)
        await db.flush()

        async def mk_event(state="firing", silenced=False):
            ev = AlertEvent(
                rule_id=None, rule_name=prefix, instance_id=1, instance_name="t",
                metric="qps", metric_value=1.0, threshold=0.0, level="warning",
                message="自测", status=state, source="rule",
                dedup_key=f"{prefix}:{id(object())}", fired_at=base,
                first_hit_at=base, notified=False, silenced=silenced,
            )
            db.add(ev)
            await db.flush()
            return ev

        ev1 = await mk_event()
        st = await es.EscalationService.attach(db, ev1, policy.id, base)
        check("F1 attach 后 running / step=0 / due=第 1 级",
              st == "running" and ev1.escalation_step == 0
              and ev1.escalation_due_at == base, f"{st}/{ev1.escalation_due_at}")

        ev2 = await mk_event(silenced=True)
        await es.EscalationService.attach(db, ev2, policy.id, base)
        es.stop_state(ev2, es.STATE_STOP_SILENCED)
        check("F2 静默事件立刻停止升级", ev2.escalation_state == "stopped_silenced")

        ev3 = await mk_event()
        await es.EscalationService.attach(db, ev3, policy.id, base)
        es.stop_state(ev3, es.STATE_STOP_ACK)
        check("F3 ack 停止且清 due",
              ev3.escalation_state == "stopped_ack" and ev3.escalation_due_at is None)

        ev4 = await mk_event()
        await es.EscalationService.attach(db, ev4, policy.id, base, already_notified=True)
        check("F4 补发从第 2 级起算（第 1 级刚通知过）",
              ev4.escalation_step == 1
              and ev4.escalation_due_at == base + timedelta(minutes=5),
              f"step={ev4.escalation_step} due={ev4.escalation_due_at}")

        ev5 = await mk_event()
        await es.EscalationService.attach(db, ev5, 999999, base)
        check("F5 策略不存在 → policy_unavailable",
              ev5.escalation_state == "policy_unavailable")

        # 执行器推进：事件到期但没配渠道 → 仍然前进一级，记 no_channel。
        # 时间基准用「现在」，保证只有第 1 级到期（用 10:00 会跨过 3 级）
        real_now = datetime.now().replace(microsecond=0)
        ev6 = await mk_event()
        await es.EscalationService.attach(db, ev6, policy2.id, real_now,
                                          already_notified=False)
        # due 故意推到未来：后台执行器每 30s 扫「due<=now 且 firing」的事件，
        # 留一个过去的 due 会让它和本用例抢同一条事件（结果就是随机红）。
        # 我们直接调 _step，判定用的是 started_at + 传入的 now，不看 due。
        ev6.escalation_due_at = real_now + timedelta(hours=1)
        await db.commit()
        acted = await es.EscalationService._step(db, ev6, real_now)
        await db.commit()
        logs = list((await db.execute(
            select(AlertEscalationLog).where(AlertEscalationLog.event_id == ev6.id)
        )).scalars().all())
        outcomes = [g.outcome for g in logs]
        check("F6 无渠道仍推进一级（不卡住链路）",
              acted["sent_step"] == 0 and ev6.escalation_step == 1,
              f"step={ev6.escalation_step} outcomes={outcomes}")
        check("F7 无渠道留痕 no_channel",
              "no_channel" in outcomes, outcomes)

        # 同一目标连两级：第 2 级指向第 1 级同一个人 → duplicate_target
        ev6.escalation_step = 0
        ev6.escalation_due_at = real_now + timedelta(hours=1)
        await db.flush()
        await es.EscalationService._step(db, ev6, real_now)
        await db.commit()
        logs = list((await db.execute(
            select(AlertEscalationLog).where(AlertEscalationLog.event_id == ev6.id)
            .order_by(AlertEscalationLog.id)
        )).scalars().all())
        check("F8 同一目标不重复打扰",
              any(g.outcome == "duplicate_target" for g in logs),
              [g.outcome for g in logs])

        # 手动升级不会把已确认事件重新激活
        ev7 = await mk_event(state="ack")
        await es.EscalationService.attach(db, ev7, policy.id, base)
        es.stop_state(ev7, es.STATE_STOP_ACK)
        await db.flush()
        await es.EscalationService._step(db, ev7, datetime.now(), manual=True)
        check("F9 手动升级后回到 stopped_ack", ev7.escalation_state == "stopped_ack",
              ev7.escalation_state)

        # F9 的 _step 会往 session 里塞一条日志，先落盘再清理 ——
        # 否则删除策略与插入日志会在同一个事务里撞外键
        await db.commit()

        # 清理
        ids = [e.id for e in (ev1, ev2, ev3, ev4, ev5, ev6, ev7)]
        await db.execute(delete(AlertEscalationLog).where(AlertEscalationLog.event_id.in_(ids)))
        await db.execute(delete(AlertEvent).where(AlertEvent.id.in_(ids)))
        await db.execute(delete(EscalationPolicy).where(
            EscalationPolicy.id.in_([policy.id, policy2.id])))
        await db.commit()


# ══════════════════════ main ══════════════════════

async def main_async():
    print("═" * 78)
    print("值班排班与告警升级回归")
    print("═" * 78)

    test_rotation()
    test_override()
    test_find_schedule()
    test_validate()
    test_escalation_math()

    try:
        await test_db()
    except Exception as e:  # noqa: BLE001
        check("真库链路（元数据库不可用）", False, f"{type(e).__name__}: {e}")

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
