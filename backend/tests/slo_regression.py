"""
SLO 错误预算与燃烧率回归（Step 25）

覆盖：
    A 纯函数：PromQL 构造 / 燃烧率 / 多窗口判定
    B HTTP：目标 CRUD、参数校验、权限裁剪
    C 状态机：健康 / critical / 预算耗尽 / 无数据，以及「短窗口未确认不报」这条关键规则
    D 告警闭环：evaluate_once 建事件 → 去重 → 恢复关闭 → 无数据不误关

时序库用 fake 替换（`VMClient.query`），因此结论完全确定，不依赖当时有没有真实故障。
真实链路由 `tests/p1_p4_e2e_acceptance.py` 的 P1/P2 覆盖。

运行：
    cd backend && source venv/bin/activate && python tests/slo_regression.py
"""
import asyncio
import os
import re
import sys

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.disable(logging.INFO)

import httpx
from httpx import ASGITransport

import main  # noqa: E402
from db.database import AsyncSessionLocal  # noqa: E402
from models import (  # noqa: F401  确保 ORM 关系全部注册
    alert, audit_log, change, connection, instance, knowledge, masking_rule,
    permission, query_favorite, slow_query, slo as slo_model, topology, user,
    workflow, ai,
)
from models.alert import AlertEvent  # noqa: E402
from models.slo import SloDefinition  # noqa: E402
from services import slo_service  # noqa: E402
from services.slo_service import (  # noqa: E402
    BURN_TIERS, SloService, build_sli_promql, burn_rate, classify,
)
from services.vm_client import VMClient  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

PASS, FAIL = [], []


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:52s} {str(detail)[:80]}")


def eq(name: str, got, expect) -> None:
    check(name, got == expect, f"got={got} expect={expect}")


# ── 假的时序库 ──────────────────────────────────────────────────

class FakeVM:
    """按窗口返回预设 SLI；值为 None 表示该窗口无数据"""

    def __init__(self, values):
        self.values = values
        self.calls = []

    def install(self):
        fake = self
        original = VMClient.query

        async def _query(promql, at=None):
            m = re.search(r"\[(\w+)\]", promql)
            window = m.group(1) if m else "?"
            fake.calls.append(window)
            if window not in fake.values:
                return []
            value = fake.values[window]
            if value is None:
                return []
            return [{"metric": {"instance_id": "1"}, "value": [0, str(value)]}]

        VMClient.query = staticmethod(_query)
        return original


def restore_vm(original):
    VMClient.query = original


async def main_test() -> int:
    print("\n[0] 准备：清掉本脚本在实例 1 上遗留的 SLO 目标与事件")
    async with AsyncSessionLocal() as db:
        r = await db.execute(delete(AlertEvent).where(AlertEvent.dedup_key.like("slo:%")))
        print(f"  · 历史 SLO 事件 {r.rowcount} 条")
        r = await db.execute(delete(SloDefinition).where(SloDefinition.instance_id == 1))
        print(f"  · 历史 SLO 目标 {r.rowcount} 条")
        await db.commit()

    print("\n[A] 纯函数")
    eq("availability PromQL 带窗口", build_sli_promql("availability", 7, "30d"),
       'avg_over_time(dbm_up{instance_id="7"}[30d])')
    check("slow_query_ratio 用 increase 而非瞬时速率",
          "increase(dbm_slow_queries_total" in build_sli_promql("slow_query_ratio", 1, "1h"))
    try:
        build_sli_promql("nope", 1, "1h")
        check("未知 SLI 类型抛 KeyError", False, "未抛出")
    except KeyError:
        check("未知 SLI 类型抛 KeyError", True)

    eq("错误率=预算 → 燃烧率 1x", round(burn_rate(0.001, 99.9), 4), 1.0)
    eq("错误率=10×预算 → 燃烧率 10x", round(burn_rate(0.01, 99.9), 4), 10.0)
    eq("零错误 → 燃烧率 0", burn_rate(0.0, 99.0), 0.0)
    eq("target=100 无预算 → None", burn_rate(0.01, 100.0), None)

    check("双窗口都超阈值 → 命中", classify(15, 15, 14.4) is True)
    check("长窗口超、短窗口未超 → 不命中", classify(15, 3, 14.4) is False)
    check("缺任一侧数据 → 不判定", classify(None, 99, 14.4) is False and classify(99, None, 14.4) is False)
    eq("三档阈值按严重度降序", [t["threshold"] for t in BURN_TIERS], [14.4, 6.0, 1.0])

    print("\n[B] HTTP：目标 CRUD 与校验")
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app), base_url="http://t", timeout=60
    ) as c:
        r = await c.post("/api/v1/auth/login",
                         json={"username": "admin", "password": "Admin@123456"})
        tok = r.json()["access_token"]
        h = {"Authorization": f"Bearer {tok}"}

        r = await c.get("/api/v1/aiops/slo/sli-types", headers=h)
        eq("SLI 类型枚举 2 项", len((r.json() or {}).get("items") or []), 2)

        r = await c.put("/api/v1/aiops/slo", headers=h, json={
            "instance_id": 1, "sli_type": "availability", "target": 99.9, "window_days": 30})
        check("创建 SLO 200", r.status_code == 200, r.text[:80])
        body = r.json()
        slo_id = body.get("id")
        eq("默认名取 SLI 标题", body.get("name"), "可用性")

        r = await c.put("/api/v1/aiops/slo", headers=h, json={
            "instance_id": 1, "sli_type": "availability", "target": 99.95})
        eq("PUT 幂等覆盖同一行", r.json().get("id"), slo_id)
        eq("目标值已更新", r.json().get("target"), 99.95)

        for payload, label in [
            ({"instance_id": 1, "sli_type": "availability", "target": 100}, "target=100 拒绝"),
            ({"instance_id": 1, "sli_type": "availability", "target": 0}, "target=0 拒绝"),
            ({"instance_id": 1, "sli_type": "availability", "window_days": 0}, "window=0 拒绝"),
            ({"instance_id": 1, "sli_type": "bogus"}, "未知 SLI 拒绝"),
        ]:
            r = await c.put("/api/v1/aiops/slo", headers=h, json=payload)
            check(f"{label}（400/422）", r.status_code in (400, 422), f"HTTP {r.status_code}")

        r = await c.get("/api/v1/aiops/slo", headers=h, params={"with_status": "false"})
        items = (r.json() or {}).get("items") or []
        check("列表包含刚建的目标", any(i["id"] == slo_id for i in items), f"{len(items)} 条")

        r = await c.get(f"/api/v1/aiops/slo/{slo_id}/status", headers=h)
        st = r.json() if r.status_code == 200 else {}
        check("单条状态含 state / tiers 字段",
              r.status_code == 200 and "state" in st and "tiers" in st,
              f"state={st.get('state')}")

        # 普通用户：PUT 必须被拒
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(
                select(user.User.id, user.User.role).where(user.User.role == "user").limit(1)
            )).all()
        if rows:
            from core.security import create_access_token
            nh = {"Authorization": f"Bearer {create_access_token({'sub': str(rows[0][0])})}"}
            r = await c.put("/api/v1/aiops/slo", headers=nh,
                            json={"instance_id": 1, "sli_type": "availability", "target": 98})
            check("非 admin 改目标被拒（403）", r.status_code == 403, f"HTTP {r.status_code}")
            r = await c.get("/api/v1/aiops/slo", headers=nh)
            items2 = (r.json() or {}).get("items") or []
            async with AsyncSessionLocal() as db2:
                from services.permission_service import PermissionService
                accessible = set(await PermissionService.get_accessible_instance_ids(
                    db2, int(rows[0][0])))
            check("非 admin 只看到有权限的实例目标",
                  all(i["instance_id"] in accessible for i in items2),
                  f"返回 {len(items2)} 条，可访问实例 {sorted(accessible)}")
        else:
            print("  SKIP  缺少 role=user 账号，跳过权限裁剪检查")

    print("\n[C] 状态机（fake 时序库）")
    async with AsyncSessionLocal() as db:
        slo = await SloService.get_by_key(db, 1, "availability")
        if slo is None:
            print("FAIL  SLO 未准备就绪")
            return 1
        slo.target = 99.9
        slo.window_days = 30
        await db.commit()
        # commit 会 expire 属性，必须 refresh，否则后续访问 slo.target 触发 MissingGreenlet
        await db.refresh(slo)
        slo_id = int(slo.id)

        original = None

        # C1 全绿
        original = FakeVM({"30d": 1.0, "1h": 1.0, "5m": 1.0, "6h": 1.0, "30m": 1.0, "3d": 1.0}).install()
        st = await SloService.compute_status(slo, "localmysql")
        eq("全部可用 → healthy", st["state"], "healthy")
        eq("预算剩余 100%", st["budget_remaining_pct"], 100.0)
        check("无 tier 命中", all(not t["breached"] for t in st["tiers"]))

        # C2 长窗口烧、短窗口未烧 → 不报（防瞬时抖动）
        restore_vm(original)
        original = FakeVM({"30d": 0.9995, "1h": 0.98, "5m": 1.0, "6h": 1.0, "30m": 1.0, "3d": 1.0}).install()
        st = await SloService.compute_status(slo, "localmysql")
        eq("长窗口烧/短窗口静 → healthy", st["state"], "healthy")
        check("1h 燃烧率 20x 但不告警（短窗口未确认）", (st["burn"].get("1h") or 0) >= 14.4 and
              not any(t["breached"] for t in st["tiers"]),
              f"burn_1h={st['burn'].get('1h')}")

        # C3 双窗口都烧、预算未耗尽 → critical
        restore_vm(original)
        original = FakeVM({"30d": 0.9995, "1h": 0.98, "5m": 0.98, "6h": 0.98,
                           "30m": 0.98, "3d": 0.98}).install()
        st = await SloService.compute_status(slo, "localmysql")
        eq("双窗口都烧 → critical", st["state"], "critical")
        eq("2% 错误率 / 0.1% 预算 → 20x", st["burn_1h"], 20.0)
        eq("预算剩一半", st["budget_remaining_pct"], 50.0)
        check("预计耗尽时间已给出", (st.get("hours_to_exhaust") or 0) > 0,
              f"{st.get('hours_to_exhaust')} 小时")

        # C4 预算耗尽（错误率 0.2% 略超 0.1% 预算）→ exhausted 优先级高于燃烧率档位
        restore_vm(original)
        original = FakeVM({"30d": 0.998, "1h": 0.998, "5m": 0.998, "6h": 0.998,
                           "30m": 0.998, "3d": 0.998}).install()
        st = await SloService.compute_status(slo, "localmysql")
        eq("预算用完 → exhausted", st["state"], "exhausted")
        check("文案提示冻结变更", "冻结" in (st.get("message") or ""), st.get("message"))

        # C5 无数据
        restore_vm(original)
        original = FakeVM({"30d": None}).install()
        st = await SloService.compute_status(slo, "localmysql")
        eq("无样本 → no_data", st["state"], "no_data")
        check("无数据不伪造 SLI", st["sli"] is None)
        restore_vm(original)

    print("\n[D] 告警闭环（evaluate_once）")
    async with AsyncSessionLocal() as db:
        await db.execute(delete(AlertEvent).where(AlertEvent.dedup_key == f"slo:{slo_id}"))
        await db.commit()

    original = FakeVM({"30d": 0.95, "1h": 0.95, "5m": 0.95, "6h": 0.95, "30m": 0.95, "3d": 0.95}).install()
    try:
        stats = await SloService.evaluate_once(AsyncSessionLocal)
        check("首轮建 1 条告警", stats["alerted"] == 1, str(stats))
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(
                select(AlertEvent).where(AlertEvent.dedup_key == f"slo:{slo_id}")
            )).scalars().all()
            eq("事件 source=slo", [e.source for e in rows], ["slo"])
            eq("严重度取最高档", rows[0].level, "critical")
            check("事件携带燃烧率", (rows[0].metric_value or 0) >= 14.4, rows[0].metric_value)

        stats = await SloService.evaluate_once(AsyncSessionLocal)
        check("第二轮不重复建事件", stats["alerted"] == 0, str(stats))
        async with AsyncSessionLocal() as db:
            n = len((await db.execute(
                select(AlertEvent).where(AlertEvent.dedup_key == f"slo:{slo_id}")
            )).scalars().all())
            eq("仍只有 1 条事件", n, 1)

        # 采集中断：不应把「没数据」当成「已恢复」
        restore_vm(original)
        original = FakeVM({"30d": None}).install()
        stats = await SloService.evaluate_once(AsyncSessionLocal)
        async with AsyncSessionLocal() as db:
            active = (await db.execute(
                select(AlertEvent).where(AlertEvent.dedup_key == f"slo:{slo_id}",
                                         AlertEvent.status == "firing")
            )).scalars().all()
            eq("无数据不关闭事件", len(active), 1)
        check("no_data 计入统计", stats["no_data"] == 1, str(stats))

        # 恢复：燃烧率回落到 0 → 自动关事件
        restore_vm(original)
        original = FakeVM({"30d": 1.0, "1h": 1.0, "5m": 1.0, "6h": 1.0, "30m": 1.0, "3d": 1.0}).install()
        stats = await SloService.evaluate_once(AsyncSessionLocal)
        check("恢复后关闭事件", stats["resolved"] == 1, str(stats))
        async with AsyncSessionLocal() as db:
            left = (await db.execute(
                select(AlertEvent.id).where(AlertEvent.dedup_key == f"slo:{slo_id}",
                                            AlertEvent.status == "firing")
            )).scalars().all()
            eq("无 firing 事件残留", list(left), [])
    finally:
        restore_vm(original)

    print("\n[E] 清理")
    async with AsyncSessionLocal() as db:
        r = await db.execute(delete(AlertEvent).where(AlertEvent.dedup_key.like("slo:%")))
        print(f"  · 删除 SLO 告警事件 {r.rowcount} 条")
        r = await db.execute(delete(SloDefinition).where(SloDefinition.instance_id == 1))
        print(f"  · 删除 SLO 目标 {r.rowcount} 条")
        await db.commit()
    try:
        from db.database import engine
        await engine.dispose()
    except Exception:  # noqa: BLE001
        pass

    print("\n" + "=" * 60)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：")
        for n in FAIL:
            print("  -", n)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main_test()))
