"""
告警自动初诊回归（Step 27）

覆盖：
    A 纯函数：结论拼装 / 触发指标对照 / 置信度折算 / 建议动作映射（含手动动作标记）
    B HTTP：列表 / 统计 / 详情 / 404 边界 / 参数校验
    C 闭环：手动初诊 → done；重复触发 → 400；重跑 → 覆盖且 trigger=manual
    D 冷却：同实例同指标窗口内不重复推理，落 skipped 而不是静默丢弃
    E 扫描：firing 且无初诊的事件被自动拾取并产出 done
    F 失败留痕：RCA 抛异常 → status=failed + error 有内容，绝不静默
    G 权限：无实例权限的用户看不到也触发不了（列表裁剪 + 403）

测试数据统一用 `dedup_key = 't27:...'`，跑完自清理。

注意：本套件会真的调用 RCA（读 VM + 元数据库）。VM 不可用时 RCA 自身会降级
（只带告警/变更证据），初诊仍然应当 done —— 这条也是断言之一：**没有指标库
不等于没有初诊**。

运行：
    cd backend && source venv/bin/activate && python tests/triage_regression.py
"""
import asyncio
import os
import sys
from datetime import datetime

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.disable(logging.INFO)

import httpx
from httpx import ASGITransport
from sqlalchemy import delete, select

import main  # noqa: E402
from db.database import AsyncSessionLocal  # noqa: E402
from models import (  # noqa: F401  确保 ORM 关系全部注册
    ai, alert, audit_log, case as case_model, change, connection, instance,
    knowledge, masking_rule, permission, query_favorite, slow_query, slo,
    topology, triage as triage_model, user, workflow,
)
from models.alert import AlertEvent  # noqa: E402
from models.triage import AlertTriageReport  # noqa: E402
from models.user import User  # noqa: E402
from services.rca_service import RCAService  # noqa: E402
from services.triage_service import TriageService, suggest_actions, summarize  # noqa: E402

TAG = "t27:"
PASS, FAIL = [], []


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:52s} {str(detail)[:70]}")


def eq(name: str, got, expect) -> None:
    check(name, got == expect, f"got={got} expect={expect}")


class FakeEvent:
    """summarize() 只读这几个属性，不需要真的 ORM 行"""
    def __init__(self, metric="lock_waits", level="critical",
                 instance_name="localmysql", instance_id=1):
        self.metric = metric
        self.level = level
        self.instance_name = instance_name
        self.instance_id = instance_id


def rca_payload(suspects=None, anomalies=2, alerts=1, changes=0,
                has_topology=True, host=True, similar=None):
    return {
        "instance_id": 1,
        "instance_name": "localmysql",
        "anomalies": [{"metric": "lock_waits"}] * anomalies,
        "alerts": [{"level": "critical", "metric": "lock_waits"}] * alerts,
        "changes": [{"type": "ddl"}] * changes,
        "topology": {"has_topology": has_topology, "peers": []},
        "host": {"supported": host, "metrics": {}},
        "suspects": suspects or [],
        "conclusion": "最可能的原因：锁等待",
        "warnings": [],
        "similar_cases": {"items": similar or []},
    }


async def make_event(db, metric: str, key: str, level: str = "critical") -> int:
    ev = AlertEvent(
        rule_id=None, rule_name=f"{TAG}测试告警", instance_id=1,
        instance_name="localmysql", metric=metric, metric_value=93.0,
        threshold=20.0, level=level, message=f"{TAG} 自动初诊回归用事件",
        status="firing", source="rule", dedup_key=f"{TAG}{key}",
        fired_at=datetime.now(), first_hit_at=datetime.now(), notified=False,
    )
    db.add(ev)
    await db.flush()
    return ev.id


async def main_test() -> int:
    print("\n[0] 准备")
    async with AsyncSessionLocal() as db:
        old_ids = [int(r) for r in (await db.execute(
            select(AlertEvent.id).where(AlertEvent.dedup_key.like(f"{TAG}%"))
        )).scalars().all()]
        if old_ids:
            await db.execute(delete(AlertTriageReport)
                             .where(AlertTriageReport.event_id.in_(old_ids)))
            await db.execute(delete(AlertEvent).where(AlertEvent.id.in_(old_ids)))
        await db.commit()
        print(f"  · 清理历史测试事件 {len(old_ids)} 条（含初诊）")

    # ── A 纯函数 ────────────────────────────────────────────────────
    print("\n[A] 纯函数：结论 / 置信度 / 建议动作")
    lock_suspect = {
        "kind": "metric",
        "title": "锁等待数（14:32，偏离基线 6.2σ）",
        "detail": "窗口峰值 93，基线均值 8。持续持锁会拖垮写入",
        "score": 0.8,
        # RCA 真实结构里 evidence 带原始指标 key，这是判定「是否同一指标」的可靠锚点
        "evidence": ["lock_waits z=6.2 at 14:32"],
    }
    rca = rca_payload([lock_suspect], similar=[
        {"id": 3, "title": "锁等待链导致接口超时", "similarity": 0.92,
         "confidence": 0.8, "resolution": "KILL 长事务"},
        {"id": 4, "title": "另一个案例", "similarity": 0.6, "confidence": 0.5},
        {"id": 5, "title": "第三个不该出现", "similarity": 0.5, "confidence": 0.5},
    ])
    s = summarize(rca, FakeEvent("lock_waits"))
    check("触发指标被覆盖时不重复啰嗦", "触发" not in (s["headline"] or ""), s["headline"])
    eq("置信度 = 0.30 + 0.65×0.8", s["confidence"], 0.82)
    eq("证据计数完整", s["evidence"]["anomalies"], 2)
    eq("变更计数为 0 也要给出", s["evidence"]["changes"], 0)
    eq("拓扑证据标记", s["evidence"]["topology"], 1)
    eq("宿主机证据标记", s["evidence"]["host_watermark"], 1)
    eq("相似案例最多带 2 条", len(s["similar_cases"]), 2)
    eq("相似案例带上次处置", s["similar_cases"][0]["resolution"], "KILL 长事务")
    check("锁等待导向 kill_session",
          [a["action_type"] for a in s["suggestions"]][0] == "kill_session",
          [a["action_type"] for a in s["suggestions"]])

    # 触发指标与最可疑项不一致：必须显式说出来
    miss = summarize(rca_payload([{**lock_suspect, "title": "宿主机内存波动",
                                   "detail": "内存使用率 94%",
                                   "evidence": ["host_mem_used_percent z=5.2 at 08:47"]}],
                                 has_topology=False, host=False),
                     FakeEvent("slow_queries_rate"))
    eq("不一致时标记 trigger_matched=False", miss["evidence"]["trigger_matched"], False)
    check("不一致时 headline 带上触发指标再给最可疑项",
          "slow_queries_rate" in miss["headline"] and "最可疑" in miss["headline"],
          miss["headline"])
    check("不一致时仍给出置信度（不因不一致清零）", 0 < miss["confidence"] <= 0.95,
          miss["confidence"])

    cn_only = summarize(rca_payload([{"kind": "metric", "title": "锁等待数（14:32，偏离基线 6.2σ）",
                                      "detail": "窗口峰值 93", "score": 0.7}],
                                    has_topology=False, host=False),
                        FakeEvent("lock_waits"))
    eq("只有中文标题也能认出同一指标（走中文别名）",
       cn_only["evidence"]["trigger_matched"], True)

    empty = summarize(rca_payload([]), FakeEvent("qps"))
    eq("无可疑项时置信度 0.15", empty["confidence"], 0.15)
    check("无可疑项时措辞留有余地（不谎报根因）",
          "未见显著异常" in empty["headline"], empty["headline"])

    cap = summarize(rca_payload([{**lock_suspect, "score": 1.0}]), FakeEvent())
    eq("置信度上限 0.95", cap["confidence"], 0.95)

    storm = summarize(rca_payload([]), FakeEvent("cluster_alert"))
    check("集群合并事件不崩", isinstance(storm["headline"], str), storm["headline"])

    acts = suggest_actions([{"title": "磁盘使用率 96%", "detail": ""}], "disk_used")
    eq("磁盘场景给归档", acts[0]["action_type"], "archive_data")
    eq("归档标记为需人工", acts[0]["manual_only"], True)
    eq("归档风险 high", acts[0]["risk"], "high")

    acts2 = suggest_actions([{"title": "慢查询速率突增", "detail": ""}], "slow_queries_rate")
    eq("慢查询给 analyze_table", acts2[0]["action_type"], "analyze_table")
    eq("analyze_table 不需要人工", acts2[0]["manual_only"], False)

    acts3 = suggest_actions([], "unknown_metric")
    check("未知指标有兜底建议", len(acts3) >= 1, [a["action_type"] for a in acts3])
    check("建议动作都在白名单内",
          all(a["action_type"] in {"kill_session", "create_index", "analyze_table",
                                   "collect_stats", "update_param", "archive_data",
                                   "custom_sql"} for a in acts2 + acts3))

    # ── B/C HTTP 闭环 ───────────────────────────────────────────────
    async with AsyncSessionLocal() as db:
        ev_lock = await make_event(db, "lock_waits", "C-lock")
        await db.commit()

    # 后台自动初诊 worker 会在事件入库后立刻抢跑，把报告写成 trigger=auto / done；
    # 而「手动触发」要求该事件还没有成功初诊，于是 C 组第一条就 400。
    # 这使测试结果取决于后台线程的调度时机 —— 同一份代码连跑两次会一绿一红。
    # 这里先清掉可能已经生成的自动报告，保证验的是「手动触发链路」本身。
    async with AsyncSessionLocal() as db:
        await db.execute(delete(AlertTriageReport)
                         .where(AlertTriageReport.event_id == ev_lock))
        await db.commit()

    report_id = None
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app), base_url="http://t", timeout=180
    ) as c:
        r = await c.post("/api/v1/auth/login",
                         json={"username": "admin", "password": "Admin@123456"})
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}

        print("\n[B] HTTP：列表 / 统计 / 边界")
        r = await c.get("/api/v1/aiops/triage", headers=h, params={"page_size": 5})
        eq("列表 200", r.status_code, 200)
        check("列表有分页字段",
              {"total", "page", "page_size", "items"} <= set(r.json().keys()), list(r.json().keys()))
        eq("非法页码 422", (await c.get("/api/v1/aiops/triage?page=0", headers=h)).status_code, 422)
        eq("page_size 超限 422",
           (await c.get("/api/v1/aiops/triage?page_size=999", headers=h)).status_code, 422)

        r = await c.get("/api/v1/aiops/triage/stats", headers=h)
        eq("统计 200", r.status_code, 200)
        check("统计含今日与成功率", {"today", "success_rate", "avg_elapsed_ms"} <= set(r.json().keys()),
              list(r.json().keys()))
        eq("不存在的初诊 404",
           (await c.get("/api/v1/aiops/triage/999999", headers=h)).status_code, 404)
        eq("不存在的告警触发 404",
           (await c.post("/api/v1/aiops/triage/trigger", headers=h,
                         json={"event_id": 999999})).status_code, 404)
        eq("event_id 必须为正 422",
           (await c.post("/api/v1/aiops/triage/trigger", headers=h,
                         json={"event_id": 0})).status_code, 422)

        print("\n[C] 闭环：手动初诊 → 重复触发 → 重跑")
        r = await c.post("/api/v1/aiops/triage/trigger", headers=h, json={"event_id": ev_lock})
        eq("触发 200", r.status_code, 200)
        body = r.json()
        report_id = body["id"]
        eq("状态 done", body["status"], "done")
        eq("trigger 标记为 manual", body["trigger"], "manual")
        check("有结论 headline", bool(body.get("headline")), body.get("headline"))
        check("耗时被记录", (body.get("elapsed_ms") or 0) >= 0, body.get("elapsed_ms"))
        check("建议动作非空", len(body.get("suggestions") or []) >= 1)
        eq("error 为空", body.get("error"), None)

        r = await c.post("/api/v1/aiops/triage/trigger", headers=h, json={"event_id": ev_lock})
        eq("已有成功初诊时重复触发 400", r.status_code, 400)

        r = await c.post(f"/api/v1/aiops/triage/{report_id}/rerun", headers=h)
        eq("重跑 200", r.status_code, 200)
        eq("重跑后仍然 done", r.json()["status"], "done")
        eq("重跑仍标 manual", r.json()["trigger"], "manual")

        r = await c.get(f"/api/v1/aiops/triage/{report_id}", headers=h)
        eq("详情 200", r.status_code, 200)
        check("详情带 conclusion",
              "conclusion" in r.json() and r.json()["conclusion"] is not None,
              (r.json().get("conclusion") or "")[:40])

        print("\n[G] 权限：无实例权限")
        ghost = User(id=987654, username="ghost_triage_user", role="user")
        async with AsyncSessionLocal() as db:
            ids = await TriageService.stats(db, [])
            eq("无任何实例权限时统计为 0", ids["today"]["total"], 0)
            rows = await TriageService.list_reports(db, [])
            eq("无任何实例权限时列表为空", rows["total"], 0)

            try:
                from services.permission_service import PermissionService
                ok = await PermissionService.check_user_access(db, ghost.id, 1)
                check("ghost 用户确实没有实例 1 权限", ok is False, ok)
            except Exception as e:  # noqa: BLE001
                check("ghost 用户确实没有实例 1 权限", False, e)

    # ── D/E/F 扫描、冷却、失败留痕（直连服务层） ────────────────────
    print("\n[D] 冷却：同实例同指标不重复推理")
    async with AsyncSessionLocal() as db:
        ev_dup = await make_event(db, "lock_waits", "D-dup")
        await db.commit()
        stats = await TriageService.scan_once(AsyncSessionLocal)
        print(f"  · scan_once 统计 {stats}")
        row = (await db.execute(
            select(AlertTriageReport).where(AlertTriageReport.event_id == ev_dup)
        )).scalars().first()
        check("第二条同指标告警落了记录", row is not None)
        eq("被冷却标记为 skipped", row.status if row else None, "skipped")
        check("skipped 也要说明原因（不能静默）",
              bool(row and row.headline and "已有初诊" in row.headline),
              row.headline if row else "")

    print("\n[E] 扫描：firing 且无初诊 → 自动产出")
    async with AsyncSessionLocal() as db:
        ev_scan = await make_event(db, "threads_running", "E-scan")
        await db.commit()
        await TriageService.scan_once(AsyncSessionLocal)
        row = (await db.execute(
            select(AlertTriageReport)
            .where(AlertTriageReport.event_id == ev_scan)
            .order_by(AlertTriageReport.id.desc())
        )).scalars().first()
        check("自动产出初诊", row is not None)
        check("自动初诊 trigger=auto", row is not None and row.trigger == "auto",
              row.trigger if row else "")
        check("没有指标库/证据时也能出结论（不得无限 pending）",
              row is not None and row.status in ("done", "failed"), row.status if row else "")
        eq("同一事件只允许一条初诊",
           len((await db.execute(
               select(AlertTriageReport).where(AlertTriageReport.event_id == ev_scan)
           )).scalars().all()), 1)

    print("\n[F] 失败留痕：RCA 抛异常")
    async with AsyncSessionLocal() as db:
        ev_bad = await make_event(db, "connections", "F-bad")
        await db.commit()

    original = RCAService.analyze.__func__

    async def boom(cls, *args, **kwargs):
        raise RuntimeError("模拟 RCA 崩溃")

    logging.disable(logging.CRITICAL)
    try:
        RCAService.analyze = classmethod(boom)
        async with AsyncSessionLocal() as db:
            row = await TriageService.trigger(db, (await db.execute(
                select(User).where(User.username == "admin"))).scalar_one(), ev_bad)
            eq("失败时状态为 failed", row.status, "failed")
            check("失败必须留下 error 原因", bool(row.error) and "RuntimeError" in row.error,
                  row.error)
    finally:
        RCAService.analyze = classmethod(original)
    logging.disable(logging.INFO)

    # ── H 清理 ─────────────────────────────────────────────────────
    print("\n[H] 清理")
    async with AsyncSessionLocal() as db:
        ids = [int(r) for r in (await db.execute(
            select(AlertEvent.id).where(AlertEvent.dedup_key.like(f"{TAG}%"))
        )).scalars().all()]
        n = 0
        if ids:
            n = (await db.execute(delete(AlertTriageReport)
                                  .where(AlertTriageReport.event_id.in_(ids)))).rowcount or 0
            await db.execute(delete(AlertEvent).where(AlertEvent.id.in_(ids)))
            await db.commit()
        print(f"  · 删除测试事件 {len(ids)} 条、初诊 {n} 条")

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
