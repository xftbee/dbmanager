"""变更时间轴 × 告警叠加回归

守的是「关联数」这一类**错了也不会报错**的判断 —— 页面上少一条、多一条，
看起来都只是一个数字，没人会去核对。所以把口径钉成用例：

A. 关联窗口（`services/change_service.attach_related_alerts`）
   - 只往后看：变更**之前**的告警不算关联。那条告警往往正是「变更被叫来救火」
     的证据，把它算成诱因，等于把因果讲反了。
   - 窗口端点算命中，端点后 1 秒不算
   - 平台级变更（instance_id 为空）不关联 —— 归不到实例，硬猜一个就是编故事
   - 跨实例不关联：同一时刻别的主机在告警，与本次变更无关
   - 多条命中：计数是全部，摘要只留最近两条
   - 输入乱序时摘要仍取最近的（别依赖调用方已经排好序）

B. 时间口径（`_parse_dt`）
   `alert_events.fired_at` 声明 `DateTime(timezone=True)`，MySQL 读回朴素值，
   换库或改驱动后可能读回 aware —— 两种都要能比，不能抛 TypeError。

C. 服务层开关（真库）
   `include_alerts=False` 时不查告警，且 `related_alert_count` 必须回到 0
   （否则「关掉叠加」只是不画，数字还在，看起来像坏了一半）。
   非管理员只能看到有权限实例的告警。

运行：
  cd backend && source venv/bin/activate && python tests/changes_timeline_regression.py
"""
import asyncio
import logging
import os
import sys
from datetime import datetime, timedelta, timezone

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.disable(logging.INFO)

from services.change_service import (  # noqa: E402
    ALERT_WINDOW_MINUTES, _parse_dt, attach_related_alerts,
)

PASS, FAIL = [], []

T0 = datetime(2026, 12, 9, 10, 0, 0)


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name:64s} {str(detail)[:60]}")


def chg(cid: int, inst, minutes_after_t0: float, title: str = "") -> dict:
    return {
        "id": cid,
        "instance_id": inst,
        "occurred_at": (T0 + timedelta(minutes=minutes_after_t0)).isoformat(),
        "related_alert_count": 0,
        "related_alerts": [],
        "title": title or f"变更 {cid}",
    }


def alt(aid: int, inst, minutes_after_t0: float, metric: str = "cpu") -> dict:
    return {
        "id": aid,
        "instance_id": inst,
        "metric": metric,
        "fired_at": (T0 + timedelta(minutes=minutes_after_t0)).isoformat(),
    }


# ── A. 关联窗口 ──────────────────────────────────────────────────

def test_window_direction():
    # 变更在 t0；告警在 t0+5（之后）与 t0-5（之前）
    items = [chg(1, 1, 0)]
    alerts = [alt(1, 1, 5, "after"), alt(2, 1, -5, "before")]
    attach_related_alerts(items, alerts, 30)
    check("A1 变更之后的告警算关联", items[0]["related_alert_count"] == 1,
          f"count={items[0]['related_alert_count']}")
    check("A2 变更之前的告警不算关联（否则因果讲反）",
          [a["metric"] for a in items[0]["related_alerts"]] == ["after"],
          str([a["metric"] for a in items[0]["related_alerts"]]))


def test_window_bounds():
    items = [chg(1, 1, 0)]
    # 分别放在 +30:00（端点）、+30:01（越界 1 秒）、+0（同一瞬间）
    alerts = [
        alt(1, 1, 30, "edge_ok"),
        alt(2, 1, 30 + 1 / 60, "edge_over"),
        alt(3, 1, 0, "same_instant"),
    ]
    attach_related_alerts(items, alerts, 30)
    metas = sorted(a["metric"] for a in items[0]["related_alerts"])
    check("A3 窗口端点（+30 分钟整）算命中",
          any(a["metric"] == "edge_ok" for a in items[0]["related_alerts"]), str(metas))
    check("A4 端点后 1 秒不命中",
          not any(a["metric"] == "edge_over" for a in items[0]["related_alerts"]), str(metas))
    check("A5 同一瞬间的告警算命中",
          any(a["metric"] == "same_instant" for a in items[0]["related_alerts"]))
    check("A6 计数排除越界项（3 条里中 2 条）",
          items[0]["related_alert_count"] == 2,
          f"count={items[0]['related_alert_count']}")


def test_scope():
    # 平台级变更 + 跨实例
    items = [chg(1, None, 0), chg(2, 1, 0), chg(3, 2, 0)]
    alerts = [alt(1, 1, 5, "inst1"), alt(2, 2, 5, "inst2")]
    attach_related_alerts(items, alerts, 30)
    check("A7 平台级变更不关联任何实例",
          items[0]["related_alert_count"] == 0, f"count={items[0]['related_alert_count']}")
    check("A8 同实例关联", [a["metric"] for a in items[1]["related_alerts"]] == ["inst1"])
    check("A9 跨实例不串（实例 2 只看到自己的）",
          [a["metric"] for a in items[2]["related_alerts"]] == ["inst2"])


def test_summary_limit():
    items = [chg(1, 1, 0)]
    # 10 条命中，故意乱序给进去
    alerts = [alt(i, 1, 1 + i, f"m{i}") for i in range(10)]
    alerts = alerts[4:] + alerts[:4]  # 打乱
    attach_related_alerts(items, alerts, 30)
    check("A10 计数为全部命中数", items[0]["related_alert_count"] == 10,
          f"count={items[0]['related_alert_count']}")
    check("A11 摘要只留 2 条", len(items[0]["related_alerts"]) == 2,
          f"len={len(items[0]['related_alerts'])}")
    # 最近的应是 m9 / m8
    check("A12 乱序输入下摘要仍取最近两条",
          [a["metric"] for a in items[0]["related_alerts"]] == ["m9", "m8"],
          str([a["metric"] for a in items[0]["related_alerts"]]))


def test_guard():
    items = [chg(1, 1, 0)]
    check("A13 window<=0 不做关联（防误传）",
          attach_related_alerts(items, [alt(1, 1, 1)], 0) == 0 and items[0]["related_alert_count"] == 0)
    check("A14 空告警列表安全",
          attach_related_alerts([chg(2, 1, 0)], [], 30) == 0)
    check("A15 空变更列表安全", attach_related_alerts([], [alt(1, 1, 1)], 30) == 0)
    check("A16 默认窗口是 30 分钟", ALERT_WINDOW_MINUTES == 30, str(ALERT_WINDOW_MINUTES))


# ── B. 时间口径 ──────────────────────────────────────────────────

def test_dt_parse():
    naive = "2026-12-09T10:00:00"
    check("B1 朴素时间原样解析", _parse_dt(naive) == datetime(2026, 12, 9, 10, 0, 0))

    aware = datetime(2026, 12, 9, 10, 0, 0, tzinfo=timezone(timedelta(hours=8))).isoformat()
    got = _parse_dt(aware)
    check("B2 带时区入参归一为本地朴素时间", got.tzinfo is None and got.hour == 10,
          f"{got.isoformat()}")

    # 真正要比的是「混着来不抛 TypeError」
    items = [chg(1, 1, 0)]
    mixed = [alt(1, 1, 5)]
    mixed[0]["fired_at"] = datetime(
        2026, 12, 9, 10, 5, 0, tzinfo=timezone(timedelta(hours=8))
    ).isoformat()
    try:
        attach_related_alerts(items, mixed, 30)
        ok, detail = items[0]["related_alert_count"] == 1, f"count={items[0]['related_alert_count']}"
    except TypeError as e:  # noqa: BLE001
        ok, detail = False, f"TypeError: {e}"
    check("B3 naive 变更 × aware 告警不抛异常且能命中", ok, detail)


# ── C. 服务层开关（真库） ─────────────────────────────────────────

async def test_service_toggle():
    from db.database import AsyncSessionLocal
    from services.change_service import ChangeService

    async with AsyncSessionLocal() as db:
        off = await ChangeService.list_changes(db, hours=720, page=1, page_size=10)
        check("C1 默认不返回告警", off["alerts"] == [], f"len={len(off['alerts'])}")
        check("C2 默认关联数全为 0（关掉不能只关显示）",
              all(i["related_alert_count"] == 0 for i in off["items"]))

        on = await ChangeService.list_changes(
            db, hours=720, page=1, page_size=10, include_alerts=True,
        )
        check("C3 打开后返回告警", isinstance(on["alerts"], list), f"len={len(on['alerts'])}")
        check("C4 回带窗口口径", on["alert_window_minutes"] == 30,
              str(on["alert_window_minutes"]))

        scoped = await ChangeService.list_changes(
            db, hours=720, page=1, page_size=10,
            include_alerts=True, accessible_instance_ids=[15],
        )
        ids = {a["instance_id"] for a in scoped["alerts"]}
        check("C5 非管理员只看有权限实例的告警", ids <= {15}, str(sorted(ids)))

        empty = await ChangeService.list_changes(
            db, hours=720, page=1, page_size=10,
            include_alerts=True, accessible_instance_ids=[],
        )
        check("C6 无任何实例权限时不泄露告警", empty["alerts"] == [],
              f"len={len(empty['alerts'])}")


async def main_async():
    print("=" * 78)
    print("变更时间轴 × 告警叠加回归")
    print("=" * 78)

    test_window_direction()
    test_window_bounds()
    test_scope()
    test_summary_limit()
    test_guard()
    test_dt_parse()

    try:
        await test_service_toggle()
    except Exception as e:  # noqa: BLE001
        check("服务层开关（元数据库不可用）", False, f"{type(e).__name__}: {e}")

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
