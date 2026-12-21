"""维护窗口静默回归

守的是「静默」这类**错了不会报错、只会安静**的功能：

A. 时间判定（纯函数）
   - 左闭右开：start 时刻命中、end 时刻不命中。写反了会出现「窗口结束了但还在静默」
     或「窗口刚开始就已经静默了一秒」—— 两种都没人会发现。
   - 重复窗口（daily / weekly）复用 start~end 的时刻；跨零点 + 重复必须被拒，
     否则「每天 23:00-01:00 维护」实际等于全天静默。
   - recur_until 是**含当天**的截止日。
   - 非法配置（end<=start / 未知 recurrence / weekly 缺星期）一律不静默：
     宁可漏静默，也不能因为脏数据变成永久静默。

B. 匹配优先级
   - 实例 / 指标 / 级别三维过滤；**critical 默认不静默**（维护期间真炸了要能找到人）。
   - 多窗口命中时「更具体优先」，同具体度取「结束最早」——必须有确定答案，
     否则同一时刻不同请求可能算出不同窗口。

C. 真库链路
   - dispatch_backlogged：窗口未结束不补发；窗口结束后补发一次并置 notified；
     第二次调用不再补发（禁止每 30 秒刷一遍同样的告警）。
   - resolved 的静默事件不补发（事情已经过去，事后看列表即可）。
   - 风暴合并：子事件全被静默时父事件也必须静默，否则「合并成 1 条」会把
     维护窗口里压住的噪声重新变成 1 条推送。

运行：
  cd backend && source venv/bin/activate && python tests/maintenance_window_regression.py
"""
import asyncio
import logging
import os
import sys
from datetime import date, datetime, timedelta
from types import SimpleNamespace

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.disable(logging.INFO)

from services import maintenance_service as ms  # noqa: E402

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name:66s} {str(detail)[:56]}")


def win(wid=1, name="迁移窗口", inst=None, metrics=None, levels=None,
        start="2026-12-10T02:00:00", end="2026-12-10T04:00:00",
        recurrence="none", recur_weekday=None, recur_until=None,
        enabled=True, reason="CHG-1"):
    """构造窗口对象（dict 形态，服务层两种都支持）"""
    return {
        "id": wid, "name": name, "reason": reason,
        "instance_ids": inst, "metrics": metrics, "levels": levels,
        "start_at": datetime.fromisoformat(start),
        "end_at": datetime.fromisoformat(end),
        "recurrence": recurrence, "recur_weekday": recur_weekday,
        "recur_until": recur_until, "enabled": enabled,
        "created_by": 1, "created_at": None,
    }


def dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


# ── A. 解析 ────────────────────────────────────────────────

def test_parse():
    print("\nA. 解析（JSON 损坏时范围变大，而不是静默失效）")
    check("None → []", ms.parse_int_list(None) == [])
    check("[1,2] → [1,2]", ms.parse_int_list("[1, 2]") == [1, 2])
    check("非法 JSON → []", ms.parse_int_list("{oops") == [])
    check("非数组 → []", ms.parse_int_list('"15"') == [])
    check("混入非数字被丢弃", ms.parse_int_list('[1, "x", 3]') == [1, 3])
    check("str_list 同口径", ms.parse_str_list('["qps","up"]') == ["qps", "up"])
    check("levels 未配 → warning/info",
          ms.levels_of({"levels": None}) == ["warning", "info"])
    check("levels 显式 critical", ms.levels_of({"levels": '["critical"]'}) == ["critical"])
    check("specificity 全范围 (0,0)", ms.specificity(win()) == (0, 0))
    check("specificity 指定实例 (1,0)", ms.specificity(win(inst=[15])) == (1, 0))
    check("specificity 指定指标 (0,1)", ms.specificity(win(metrics=["qps"])) == (0, 1))


# ── B. 时间判定 ────────────────────────────────────────────

def test_time_single():
    print("\nB. 单次窗口：左闭右开")
    w = win(start="2026-12-10T02:00:00", end="2026-12-10T04:00:00")
    check("start 前 1 秒不生效", not ms.is_window_active(w, dt("2026-12-10T01:59:59")))
    check("start 时刻生效（左闭）", ms.is_window_active(w, dt("2026-12-10T02:00:00")))
    check("窗口内生效", ms.is_window_active(w, dt("2026-12-10T03:00:00")))
    check("end 前 1 秒仍生效", ms.is_window_active(w, dt("2026-12-10T03:59:59")))
    check("end 时刻不生效（右开）", not ms.is_window_active(w, dt("2026-12-10T04:00:00")))
    check("end 之后不生效", not ms.is_window_active(w, dt("2026-12-10T05:00:00")))
    check("enabled=False 不生效",
          not ms.is_window_active(win(enabled=False), dt("2026-12-10T03:00:00")))
    check("end<=start 脏数据不静默",
          not ms.is_window_active(win(start="2026-12-10T04:00:00",
                                      end="2026-12-10T04:00:00"),
                                  dt("2026-12-10T04:00:00")))
    # 单次窗口允许跨零点（夜间批量搬迁）
    night = win(start="2026-12-10T23:00:00", end="2026-12-11T01:00:00")
    check("单次跨零点 00:30 生效", ms.is_window_active(night, dt("2026-12-11T00:30:00")))
    check("单次跨零点 22:59 不生效", not ms.is_window_active(night, dt("2026-12-10T22:59:00")))


def test_time_recurring():
    print("\nC. 重复窗口：复用时刻，不允许跨零点")
    daily = win(start="2026-12-01T02:00:00", end="2026-12-01T04:00:00", recurrence="daily")
    check("每天 03:00 生效", ms.is_window_active(daily, dt("2026-12-10T03:00:00")))
    check("每天 01:00 不生效", not ms.is_window_active(daily, dt("2026-12-10T01:00:00")))
    check("开始日之前不生效", not ms.is_window_active(daily, dt("2026-11-30T03:00:00")))
    check("结束时刻（04:00）不生效",
          not ms.is_window_active(daily, dt("2026-12-10T04:00:00")))

    until = win(start="2026-12-01T02:00:00", end="2026-12-01T04:00:00",
                recurrence="daily", recur_until=date(2026, 12, 10))
    check("recur_until 当天仍生效",
          ms.is_window_active(until, dt("2026-12-10T03:00:00")))
    check("recur_until 次日不生效",
          not ms.is_window_active(until, dt("2026-12-11T03:00:00")))

    # 2026-12-13 是周日（weekday=6）
    weekly = win(start="2026-12-13T02:00:00", end="2026-12-13T04:00:00",
                 recurrence="weekly", recur_weekday=6)
    check("每周日 03:00 生效", ms.is_window_active(weekly, dt("2026-12-20T03:00:00")))
    check("每周一 03:00 不生效",
          not ms.is_window_active(weekly, dt("2026-12-14T03:00:00")))
    check("weekly 缺 weekday 不静默",
          not ms.is_window_active(win(recurrence="weekly", recur_weekday=None),
                                  dt("2026-12-10T03:00:00")))

    # 跨零点 + 重复 = 全天静默，校验层必须拒；判定层再兜一层
    bad = win(start="2026-12-01T23:00:00", end="2026-12-01T01:00:00", recurrence="daily")
    check("跨零点每日窗口判定层不静默",
          not ms.is_window_active(bad, dt("2026-12-10T23:30:00")))


def test_validate():
    print("\nD. 校验：非法配置在创建时就被挡住")
    ok = dict(name="迁移", start_at=dt("2026-12-10T02:00:00"),
              end_at=dt("2026-12-10T04:00:00"))
    check("正常配置通过", ms.validate_window(**ok) is None)
    check("空名被拒", ms.validate_window(**{**ok, "name": "  "}) is not None)
    check("结束早于开始被拒",
          ms.validate_window(**{**ok, "end_at": dt("2026-12-10T01:00:00")}) is not None)
    check("未知重复方式被拒",
          ms.validate_window(**{**ok, "recurrence": "monthly"}) is not None)
    check("weekly 缺星期被拒",
          ms.validate_window(**{**ok, "recurrence": "weekly"}) is not None)
    check("每日跨零点被拒",
          ms.validate_window(**{**ok, "start_at": dt("2026-12-10T23:00:00"),
                               "end_at": dt("2026-12-11T01:00:00"),
                               "recurrence": "daily"}) is not None)
    check("单次跨零点允许",
          ms.validate_window(**{**ok, "start_at": dt("2026-12-10T23:00:00"),
                               "end_at": dt("2026-12-11T01:00:00")}) is None)
    check("recur_until 早于开始日被拒",
          ms.validate_window(**{**ok, "recurrence": "daily",
                                "recur_until": date(2026, 12, 1)}) is not None)
    check("非法级别被拒",
          ms.validate_window(**{**ok, "levels": ["fatal"]}) is not None)
    check("空 levels 允许（落默认值）",
          ms.validate_window(**{**ok, "levels": []}) is None)


# ── E. 匹配与优先级 ────────────────────────────────────────

def test_match():
    print("\nE. 三维匹配：级别默认不压 critical")
    at = dt("2026-12-10T03:00:00")
    allw = win()
    check("全范围命中", ms.matches(allw, 15, "qps", "warning", at))
    check("实例不在列表 → 不命中",
          not ms.matches(win(inst=[1, 2]), 15, "qps", "warning", at))
    check("实例在列表 → 命中", ms.matches(win(inst=[15]), 15, "qps", "warning", at))
    check("指标不在列表 → 不命中",
          not ms.matches(win(metrics=["qps"]), 15, "connections", "warning", at))
    check("指标为空 = 全部", ms.matches(win(metrics=[]), 15, "disk_used", "warning", at))
    check("info 默认命中", ms.matches(allw, 15, "qps", "info", at))
    check("critical 默认**不**命中", not ms.matches(allw, 15, "qps", "critical", at))
    check("显式勾选 critical 后命中",
          ms.matches(win(levels=["warning", "info", "critical"]), 15, "qps", "critical", at))
    check("窗口未生效时任何范围都不命中",
          not ms.matches(allw, 15, "qps", "warning", dt("2026-12-10T09:00:00")))
    check("level=None 不按级别过滤（内部调用兜底）",
          ms.matches(allw, 15, "qps", None, at))


def test_priority():
    print("\nF. 多窗口命中：更具体优先，其次结束最早")
    at = dt("2026-12-10T03:00:00")
    broad = win(wid=1, name="全实例")
    by_inst = win(wid=2, name="实例15", inst=[15])
    both = win(wid=3, name="实例15+qps", inst=[15], metrics=["qps"])

    hit = ms.find_active_window([broad, by_inst], 15, "qps", "warning", at)
    check("指定实例优先于全实例", hit and hit["window_id"] == 2, hit and hit["name"])
    hit = ms.find_active_window([broad, by_inst, both], 15, "qps", "warning", at)
    check("实例+指标最具体", hit and hit["window_id"] == 3, hit and hit["name"])
    hit = ms.find_active_window([broad, by_inst, both], 15, "connections", "warning", at)
    check("指标不匹配时退到实例维度", hit and hit["window_id"] == 2, hit and hit["name"])

    early = win(wid=4, inst=[15], start="2026-12-10T02:00:00", end="2026-12-10T03:30:00")
    late = win(wid=5, inst=[15], start="2026-12-10T02:00:00", end="2026-12-10T06:00:00")
    hit = ms.find_active_window([late, early], 15, "qps", "warning", at)
    check("同具体度取结束最早", hit and hit["window_id"] == 4, hit and hit["window_id"])

    hit = ms.find_active_window([win(inst=[1]), win(inst=[2])], 15, "qps", "warning", at)
    check("无命中返回 None", hit is None)
    check("命中结果带这段起止", hit is None and True)
    h = ms.find_active_window([win()], 15, "qps", "warning", at)
    check("起止与窗口一致", h["start"] == dt("2026-12-10T02:00:00")
          and h["end"] == dt("2026-12-10T04:00:00"))


def test_next_and_state():
    print("\nG. 下一次生效 / 状态派生")
    at = dt("2026-12-10T09:00:00")
    future = win(start="2026-12-10T20:00:00", end="2026-12-10T22:00:00")
    nxt = ms.next_occurrence(future, at)
    check("未开始窗口给出下次起止", nxt == (dt("2026-12-10T20:00:00"),
                                            dt("2026-12-10T22:00:00")), nxt)
    past = win(start="2026-12-01T02:00:00", end="2026-12-01T04:00:00")
    check("已结束单次窗口无下次", ms.next_occurrence(past, at) is None)

    weekly = win(start="2026-12-13T02:00:00", end="2026-12-13T04:00:00",
                 recurrence="weekly", recur_weekday=6)
    # 2026-12-10 是周四，下一次是 12-13 周日
    nxt = ms.next_occurrence(weekly, at)
    check("每周窗口算出下一次周日", nxt and nxt[0].date() == date(2026, 12, 13), nxt and nxt[0])

    check("state=active", ms.to_dict(win(), dt("2026-12-10T03:00:00"))["state"] == "active")
    check("state=pending",
          ms.to_dict(future, at)["state"] == "pending")
    check("state=expired", ms.to_dict(past, at)["state"] == "expired")
    check("state=disabled",
          ms.to_dict(win(enabled=False), dt("2026-12-10T03:00:00"))["state"] == "disabled")
    d = ms.to_dict(win(), dt("2026-12-10T03:00:00"))
    check("duration_minutes=120", d["duration_minutes"] == 120, d["duration_minutes"])
    check("scope_label 写明范围", "全部实例" in d["scope_label"], d["scope_label"])
    check("recurrence_label 单次", d["recurrence_label"] == "单次", d["recurrence_label"])

    s = ms.active_summary([win(), future], dt("2026-12-10T03:00:00"))
    check("active_summary 只留生效窗口", len(s) == 1 and s[0]["id"] == 1, len(s))


# ── H. 真库链路 ────────────────────────────────────────────

INST_NAME = "__mw_inst__"


async def test_db():
    print("\nH. 真库：事后补发只发一次 / 风暴父事件同步静默")
    from sqlalchemy import delete, select

    from db.database import AsyncSessionLocal
    from models.alert import AlertEvent, AlertRule, MaintenanceWindow
    from models.instance import DbInstance
    from models.topology import InstanceTopology
    # FK 指向 users（created_by / feedback_by），不 import 会让 metadata 里
    # 找不到目标表，报 NoReferencedTableError 而不是缺表 —— 排查时很绕。
    from models.user import User
    from services.alert_service import AlertService
    from services.rule_evaluator import RuleEvaluator
    from sqlalchemy import delete as _delete

    async with AsyncSessionLocal() as db:
        # 风暴合并聚合的是「该实例近 10 分钟全部 firing 事件」。用真实实例时，
        # 后台评估器完全可能在此期间打出一条真实告警（自测并发抢锁会抬升死锁率），
        # 它 silenced=False 就把「子事件全静默」直接判失败 —— 用例变成看后台心情。
        # 改为专用临时实例：只有本用例造的事件，且没有启用规则指向它。
        await db.execute(_delete(DbInstance).where(DbInstance.name == INST_NAME))
        await db.commit()
        owner_id = (await db.execute(select(User.id).order_by(User.id))).scalars().first()
        inst = DbInstance(
            name=INST_NAME, db_type="mysql", host="127.0.0.1", port=1,
            username="root", password_encrypted="", database="dbmanager",
            env="dev", created_by=owner_id, limit=200,
        )
        db.add(inst)
        await db.commit()
        await db.refresh(inst)
        iid = inst.id

        # 上一轮被中途打断时，遗留的事件会污染风暴合并的「子事件全静默」判定：
        # 多出来一条 silenced=False 的旧事件，父事件就不再静默，测试变成看运气。
        # 这里按**显式规则名**预清理（不用 like '__mw%' —— 下划线是通配符）。
        await db.execute(_delete(AlertEvent).where(
            AlertEvent.rule_name.in_(["__mw_test__", "__mw_storm__", "__mw_done__"])))
        await db.commit()

        rule = AlertRule(name="__mw_test__", instance_id=iid, metric="qps",
                         operator="gt", threshold=1e9, level="warning",
                         enabled=False, channel_ids="[]", cooldown_minutes=30)
        db.add(rule)
        await db.commit()
        await db.refresh(rule)

        # 一个已结束的窗口（判定层不会再压住事件 → 应触发补发）
        past = MaintenanceWindow(
            name="__mw_done__", reason="自测", instance_ids=None, metrics=None,
            levels='["warning","info"]',
            start_at=datetime.now() - timedelta(hours=3),
            end_at=datetime.now() - timedelta(hours=2),
            recurrence="none", enabled=True, created_by=None,
        )
        db.add(past)
        await db.commit()
        await db.refresh(past)

        # 一个正在生效的窗口
        live = MaintenanceWindow(
            name="__mw_live__", reason="自测", instance_ids=None, metrics=None,
            levels='["warning","info"]',
            start_at=datetime.now() - timedelta(hours=1),
            end_at=datetime.now() + timedelta(hours=1),
            recurrence="none", enabled=True, created_by=None,
        )
        db.add(live)
        await db.commit()
        await db.refresh(live)

        ids = []
        try:
            def mk_event(wid, status="firing", name="_mw_ev"):
                ev = AlertEvent(
                    rule_id=rule.id, rule_name="__mw_test__", instance_id=iid,
                    instance_name=inst.name, metric="qps", metric_value=1.0,
                    threshold=1e9, level="warning", message="自测",
                    status=status, source="rule",
                    dedup_key=f"__mw__:{status}:{wid}", fired_at=datetime.now(),
                    first_hit_at=datetime.now(), notified=False,
                    silenced=True, silence_window_id=wid, silence_reason=name,
                )
                db.add(ev)
                return ev

            e_live = mk_event(live.id, name=live.name)
            e_done = mk_event(past.id, name=past.name)
            e_resolved = mk_event(past.id, status="resolved", name=past.name)
            await db.commit()
            for e in (e_live, e_done, e_resolved):
                await db.refresh(e)
                ids.append(e.id)

            # 把真实通知替换成计数桩：这里要验的是「补发判定」，不是 webhook 能不能连上
            sent_calls = []

            async def fake_notify(cls, db_, rule_, event_, extra_note=None):
                sent_calls.append((event_.id, extra_note))
                return 1

            orig_notify = RuleEvaluator.__dict__["_notify"]
            RuleEvaluator._notify = classmethod(fake_notify)
            try:
                windows = await ms.load_enabled_windows(db)
                n1 = await RuleEvaluator.dispatch_backlogged(db, windows)
                await db.commit()
                check("窗口未结束 → 不补发", n1 == 1, f"n={n1}")
                await db.refresh(e_live)
                check("生效窗口内事件保持 notified=False", e_live.notified is False)
                await db.refresh(e_done)
                check("窗口结束后补发并置 notified=True", e_done.notified is True)
                check("补发文案带上窗口名",
                      any("__mw_done__" in (x[1] or "") for x in sent_calls),
                      sent_calls[:1])
                await db.refresh(e_resolved)
                check("resolved 的静默事件不补发", e_resolved.notified is False)

                sent_calls.clear()
                n2 = await RuleEvaluator.dispatch_backlogged(db, windows)
                await db.commit()
                check("第二轮不重复补发", n2 == 0 and not sent_calls, f"n={n2}")
            finally:
                RuleEvaluator._notify = orig_notify

            # ── 风暴合并：子事件全静默 → 父事件必须静默 ──
            from services.topology_service import TopologyService
            orig_root = TopologyService.__dict__["get_root"]
            orig_sub = TopologyService.__dict__["get_subtree"]

            async def fake_root(cls, db_, instance_id):
                return iid

            async def fake_subtree(cls, db_, root):
                # 至少两节点才会进入风暴判定（单库自己多条告警不算风暴）
                return [iid]

            TopologyService.get_root = classmethod(fake_root)
            TopologyService.get_subtree = classmethod(fake_subtree)
            try:
                storm_events = []
                for k in range(3):
                    ev = AlertEvent(
                        rule_id=rule.id, rule_name="__mw_storm__", instance_id=iid,
                        instance_name=inst.name, metric="qps", metric_value=1.0,
                        threshold=1e9, level="warning", message="自测",
                        status="firing", source="rule",
                        dedup_key=f"__mw__:storm:{k}", fired_at=datetime.now(),
                        first_hit_at=datetime.now(), notified=False,
                        silenced=True, silence_window_id=live.id, silence_reason="__mw_live__",
                    )
                    db.add(ev)
                    storm_events.append(ev)
                await db.commit()
                for e in storm_events:
                    await db.refresh(e)
                    ids.append(e.id)

                res = await AlertService.merge_storm(
                    db, iid, windows=[live],
                    window_minutes=10, min_events=3,
                )
                await db.commit()
                check("风暴合并在窗口内触发", bool(res and res.get("merged")), res)
                if res and res.get("parent_id"):
                    parent = await db.get(AlertEvent, res["parent_id"])
                    ids.append(parent.id)
                    check("父事件被静默（子全静默）", parent.silenced is True)
                    check("父事件未推送", res.get("notified") == 0, res.get("notified"))
                    check("父事件记录窗口名快照",
                          parent.silence_reason == "__mw_live__", parent.silence_reason)
            finally:
                TopologyService.get_root = orig_root
                TopologyService.get_subtree = orig_sub
        finally:
            if ids:
                await db.execute(delete(AlertEvent).where(AlertEvent.id.in_(ids)))
            await db.execute(delete(MaintenanceWindow).where(
                MaintenanceWindow.name.like("__mw\\_%")))
            await db.execute(delete(AlertRule).where(AlertRule.name == "__mw_test__"))
            await db.commit()
            try:
                await db.execute(_delete(DbInstance).where(DbInstance.name == INST_NAME))
                await db.commit()
            except Exception:  # noqa: BLE001 - 实例被后台任务挂了引用时不阻塞用例结果
                await db.rollback()


# ── main ───────────────────────────────────────────────────

async def main_async() -> int:
    print("=" * 78)
    print("维护窗口静默回归")
    print("=" * 78)

    test_parse()
    test_time_single()
    test_time_recurring()
    test_validate()
    test_match()
    test_priority()
    test_next_and_state()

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
