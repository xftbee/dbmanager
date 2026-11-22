"""
处置后验证回归（Step 28）

覆盖：
    A 纯函数：判定规则 —— 有效 / 未达标 / 恶化 / 噪声 / 无法归因 / 无数据
    B 纯函数：百分比类指标按「百分点」判定（99%→70% 判恶化，而不是相对 29% 蒙混过关）
    C 指标解析：动作类型 → 目标指标；custom_sql 必须显式指定 metric
    D HTTP：列表 / 统计 / 404 / 参数校验
    E 排期：已执行动作可排期、重复排期幂等、未执行动作拒绝
    F 采样判定：mock 采样值走通 effective / worsened / 双窗口无数据 skipped
    G VM 故障：重试上限 3 次后判 failed，绝不无限重试
    H 案例回写：无结论时拒绝；有结论时把有效/无效写进案例置信度
    I 权限：无实例权限的用户列表为空

测试数据统一用 `t28:` 前缀，跑完自清理（动作 → 验证 → 案例）。

运行：
    cd backend && source venv/bin/activate && python tests/verification_regression.py
"""
import asyncio
import os
import sys
from datetime import datetime, timedelta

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
    topology, triage, user, verification as verify_model, workflow,
)
from models.ai import AIRemediationAction  # noqa: E402
from models.case import IncidentCase  # noqa: E402
from models.user import User  # noqa: E402
from models.verification import ActionVerification  # noqa: E402
from services.verification_service import (  # noqa: E402
    VerificationService, judge, resolve_metric,
)
from services.vm_client import VMClientError  # noqa: E402

TAG = "t28:"
PASS, FAIL = [], []


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:56s} {str(detail)[:60]}")


def eq(name: str, got, expect) -> None:
    check(name, got == expect, f"got={got} expect={expect}")


class FakeAction:
    """resolve_metric 只读 action_type / params"""
    def __init__(self, action_type="kill_session", params=None):
        self.action_type = action_type
        self.params = params


async def make_action(db, *, status="succeeded", action_type="analyze_table",
                      params=None, offset_minutes=20, instance_id=1):
    action = AIRemediationAction(
        instance_id=instance_id,
        title=f"{TAG} 慢查询治理-{action_type}",
        action_type=action_type,
        risk_level="low",
        command="ANALYZE TABLE orders",
        params=params or "{}",
        rationale="回归测试用",
        status=status,
        executed_at=datetime.now() - timedelta(minutes=offset_minutes),
        created_by=1,
        created_at=datetime.now() - timedelta(minutes=offset_minutes),
    )
    db.add(action)
    await db.flush()
    return action


async def main_test() -> int:
    print("\n[0] 准备")
    async with AsyncSessionLocal() as db:
        old_actions = [int(r) for r in (await db.execute(
            select(AIRemediationAction.id).where(AIRemediationAction.title.like(f"{TAG}%"))
        )).scalars().all()]
        if old_actions:
            await db.execute(delete(ActionVerification)
                             .where(ActionVerification.action_id.in_(old_actions)))
            await db.execute(delete(AIRemediationAction)
                             .where(AIRemediationAction.id.in_(old_actions)))
        await db.execute(delete(IncidentCase).where(IncidentCase.title.like(f"{TAG}%")))
        await db.commit()
        print(f"  · 清理历史测试动作 {len(old_actions)} 条及关联验证/案例")

    # ── A 判定规则 ────────────────────────────────────────────────
    print("\n[A] 判定：有效 / 未达标 / 恶化 / 噪声 / 无法归因")
    r = judge(93, 3, "lower_better", 20, "count")
    eq("回落到阈值内判有效", r["verdict"], "effective")
    check("有效的解释里带前后值", "93.0" in r["note"] and "3.0" in r["note"], r["note"])

    r = judge(93, 40, "lower_better", 20, "count")
    eq("明显下降但仍高于阈值 → 未达标", r["verdict"], "ineffective")
    check("未达标不误报有效", r["rollback_suggested"] is False, r["note"])

    r = judge(93, 180, "lower_better", None, "count")
    eq("处置后更高 → 恶化", r["verdict"], "worsened")
    eq("恶化必须给回滚建议", r["rollback_suggested"], True)

    r = judge(93, 88, "lower_better", None, "count")
    eq("小幅变化 → 无结论", r["verdict"], "inconclusive")

    r = judge(5, 4, "lower_better", 20, "count")
    eq("执行前已在阈值内 → 无法归因", r["verdict"], "inconclusive")
    check("无法归因要写明原因", "无法归因" in r["note"], r["note"])

    r = judge(None, None, "lower_better", None, "count")
    eq("双窗口无数据 → 无结论", r["verdict"], "inconclusive")
    r = judge(93, None, "lower_better", None, "count")
    eq("只有回采无数据 → 无结论", r["verdict"], "inconclusive")

    # 1 → 3 相对 200%，但绝对值只有 2 —— 对计数类指标仍是噪声
    r = judge(1, 3, "lower_better", None, "count")
    eq("绝对变化过小不算恶化（防 1→3 判成 +200%）", r["verdict"], "inconclusive")

    # ── B 百分点口径 ──────────────────────────────────────────────
    print("\n[B] 百分比类指标按百分点判定")
    r = judge(99, 70, "higher_better", None, "%")
    eq("命中率 99%→70%（-29%）判恶化", r["verdict"], "worsened")
    check("解释用「个百分点」而不是「%」", "个百分点" in r["note"], r["note"])

    r = judge(99, 97, "higher_better", None, "%")
    eq("命中率 99%→97% 视为噪声", r["verdict"], "inconclusive")

    r = judge(80, 99, "higher_better", 95, "%")
    eq("命中率回到阈值以上判有效", r["verdict"], "effective")

    r = judge(30000, 18000, "lower_better", None, "MB")
    eq("磁盘占用下降 40% 判有效", r["verdict"], "effective")

    # ── C 指标解析 ────────────────────────────────────────────────
    print("\n[C] 动作 → 目标指标")
    metric = resolve_metric(FakeAction("kill_session"))
    eq("kill_session 看活跃线程", metric[0] if metric else None, "threads_running")
    metric = resolve_metric(FakeAction("create_index"))
    eq("create_index 看慢查询", metric[0] if metric else None, "slow_queries_rate")
    eq("未显式指定阈值时为 None", metric[2] if metric else "x", None)

    metric = resolve_metric(FakeAction("custom_sql"))
    eq("custom_sql 无默认指标（必须显式指定）", metric, None)
    metric = resolve_metric(FakeAction("custom_sql", '{"metric": "lock_waits", "threshold": 20}'))
    eq("custom_sql 显式指定 metric 后可用", metric[0] if metric else None, "lock_waits")
    eq("阈值从参数解析为浮点", metric[2] if metric else None, 20.0)
    metric = resolve_metric(FakeAction("custom_sql", '{"metric": "not_a_metric"}'))
    eq("未知指标名不瞎猜", metric, None)
    metric = resolve_metric(FakeAction("kill_session", '{"threshold": "abc"}'))
    eq("阈值非法时降级为 None 而不是崩", metric[2] if metric else "x", None)

    # ── HTTP 客户端 ──────────────────────────────────────────────
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app), base_url="http://test", timeout=120.0
    ) as c:
        tok = (await c.post("/api/v1/auth/login", json={
            "username": "admin", "password": "Admin@123456"})).json()["access_token"]
        h = {"Authorization": f"Bearer {tok}"}

        print("\n[D] HTTP 列表 / 统计 / 边界")
        r = await c.get("/api/v1/aiops/verifications", headers=h,
                        params={"page_size": 5})
        eq("列表可访问", r.status_code, 200)
        check("返回结构完整", {"items", "total", "page"} <= set(r.json().keys()),
              list(r.json().keys()))

        r = await c.get("/api/v1/aiops/verifications/stats", headers=h)
        eq("统计可访问", r.status_code, 200)
        check("统计含有效率与回滚计数",
              {"verdicts", "effective_rate", "rollback_suggested"} <= set(r.json().keys()),
              list(r.json().keys()))

        eq("不存在的验证 → 404",
           (await c.get("/api/v1/aiops/verifications/999999", headers=h)).status_code, 404)
        eq("page_size 越界 → 422",
           (await c.get("/api/v1/aiops/verifications", headers=h,
                        params={"page_size": 500})).status_code, 422)

        print("\n[E] 排期")
        async with AsyncSessionLocal() as db:
            action = await make_action(db)
            action_id = action.id
            pending_action = await make_action(db, status="suggested", offset_minutes=0)
            pending_id = pending_action.id
            await db.commit()

        r = await c.post("/api/v1/aiops/verifications/schedule",
                         headers=h, json={"action_id": action_id})
        eq("已执行动作可排期", r.status_code, 200)
        vid = r.json()["verification"]["id"]
        eq("首次排期 created=True", r.json()["created"], True)
        eq("排期落 pending", r.json()["verification"]["status"], "pending")
        eq("排期自动识别指标",
           r.json()["verification"]["metric"], "slow_queries_rate")

        r = await c.post("/api/v1/aiops/verifications/schedule",
                         headers=h, json={"action_id": action_id})
        eq("重复排期幂等", r.json()["created"], False)

        r = await c.post("/api/v1/aiops/verifications/schedule",
                         headers=h, json={"action_id": pending_id})
        eq("未执行成功的动作拒绝排期", r.status_code, 400)

        r = await c.post("/api/v1/aiops/verifications/schedule",
                         headers=h, json={"action_id": 999999})
        eq("不存在的动作 → 404", r.status_code, 404)

        # ── F 采样判定（mock 掉真实采样） ──────────────────────────
        print("\n[F] 采样判定：effective / skipped")
        original = VerificationService._window_mean.__func__
        seq = [93.0, 3.0]

        async def fake_mean(cls, metric, instance_id, start, end):
            return seq.pop(0) if seq else None

        try:
            VerificationService._window_mean = classmethod(fake_mean)
            r = await c.post(f"/api/v1/aiops/verifications/{vid}/recheck", headers=h)
            d = r.json()
            eq("重查成功", r.status_code, 200)
            eq("状态 done", d["status"], "done")
            eq("池值 93→3 判有效", d["verdict"], "effective")
            eq("基线值写入", d["baseline_value"], 93.0)
            eq("回采值写入", d["after_value"], 3.0)
            check("delta 为负", (d["delta_pct"] or 0) < -90, d["delta_pct"])

            # 双窗口都无数据 → skipped（明确说「这个实例没有该指标」，而不是失败）
            seq.clear()
            async with AsyncSessionLocal() as db:
                a2 = await make_action(db, action_type="kill_session")
                a2_id = a2.id
                await db.commit()
            v2 = (await c.post("/api/v1/aiops/verifications/schedule",
                               headers=h, json={"action_id": a2_id})).json()["verification"]["id"]
            r = await c.post(f"/api/v1/aiops/verifications/{v2}/recheck", headers=h)
            eq("无数据判 skipped（不是 failed）", r.json()["status"], "skipped")
            check("skipped 要写明原因", "没有此指标数据" in (r.json().get("note") or ""),
                  r.json().get("note"))
        finally:
            VerificationService._window_mean = classmethod(original)

        # ── G VM 故障重试 ────────────────────────────────────────
        print("\n[G] VM 故障：重试 3 次后 failed")
        original = VerificationService._window_mean.__func__

        async def boom_mean(cls, metric, instance_id, start, end):
            raise VMClientError("VM 连接超时")

        try:
            VerificationService._window_mean = classmethod(boom_mean)
            async with AsyncSessionLocal() as db:
                a3 = await make_action(db, action_type="collect_stats")
                a3_id = a3.id
                await db.commit()
            v3 = (await c.post("/api/v1/aiops/verifications/schedule",
                               headers=h, json={"action_id": a3_id})).json()["verification"]["id"]
            await c.post(f"/api/v1/aiops/verifications/{v3}/recheck", headers=h)

            async with AsyncSessionLocal() as db:
                row = await db.get(ActionVerification, v3)
                first_pending = row.status == "pending"
                for _ in range(2):
                    await VerificationService.run_one(db, row)
                await db.commit()
                await db.refresh(row)
                eq("第 1 次失败后仍 pending（可重试）", first_pending, True)
                eq("第 3 次失败后判 failed", row.status, "failed")
                eq("重试次数不超过上限", row.attempts, 3)
                check("失败原因留痕", "VM" in (row.error or ""), row.error)

            r = await c.get(f"/api/v1/aiops/verifications/{v3}", headers=h)
            eq("失败记录可查（不静默）", r.json()["status"], "failed")
        finally:
            VerificationService._window_mean = classmethod(original)

        # ── H 案例回写 ────────────────────────────────────────────
        print("\n[H] 案例回写")
        sig = {"metrics": ["slow_queries_rate", "host_mem"],
               "alerts": ["warning:slow_queries_rate"],
               "roles": [], "text": "t28 处置验证用案例"}
        r = await c.post("/api/v1/aiops/cases", headers=h, json={
            "instance_id": 1, "title": f"{TAG} 慢查询治理案例",
            "root_cause": "未走索引", "resolution": "补索引", "signature": sig,
        })
        case_id = r.json()["case"]["id"]

        # 当前 v3 是 failed，无结论 → 必须拒绝回写
        r = await c.post(f"/api/v1/aiops/verifications/{v3}/feedback-case",
                         headers=h, json={"case_id": case_id})
        eq("无结论时拒绝回写案例", r.status_code, 400)

        # vid 已有 effective 结论 → 回写应把 effective_count +1
        before = (await c.get(f"/api/v1/aiops/cases/{case_id}", headers=h)).json()
        r = await c.post(f"/api/v1/aiops/verifications/{vid}/feedback-case",
                         headers=h, json={"case_id": case_id})
        eq("有结论时可回写", r.status_code, 200)
        eq("案例有效计数 +1", r.json()["case"]["effective_count"],
           before["effective_count"] + 1)
        eq("验证记录记住回写目标", r.json()["verification"]["case_id"], case_id)

        eq("回写不存在的案例 → 404",
           (await c.post(f"/api/v1/aiops/verifications/{vid}/feedback-case",
                         headers=h, json={"case_id": 999999})).status_code, 404)

        # ── I 权限 ──────────────────────────────────────────────
        print("\n[I] 权限裁剪")
        async with AsyncSessionLocal() as db:
            uname = "t28_viewer"
            existing_user = (await db.execute(
                select(User).where(User.username == uname))).scalars().first()
            if existing_user is None:
                from core.security import get_password_hash
                db.add(User(username=uname, hashed_password=get_password_hash("Test@123456"),
                            email=f"{uname}@test.local", role="readonly", is_active=True))
                await db.commit()

        tok2 = (await c.post("/api/v1/auth/login", json={
            "username": "t28_viewer", "password": "Test@123456"})).json()["access_token"]
        h2 = {"Authorization": f"Bearer {tok2}"}
        d = (await c.get("/api/v1/aiops/verifications", headers=h2)).json()
        eq("无实例权限的用户看不到验证记录", d["total"], 0)
        s = (await c.get("/api/v1/aiops/verifications/stats", headers=h2)).json()
        eq("统计同步清零", s["today"]["total"], 0)
        eq("无权查看他人实例详情 → 403",
           (await c.get(f"/api/v1/aiops/verifications/{vid}", headers=h2)).status_code, 403)

    # ── 清理 ────────────────────────────────────────────────────
    print("\n[J] 清理")
    async with AsyncSessionLocal() as db:
        actions = [int(r) for r in (await db.execute(
            select(AIRemediationAction.id).where(AIRemediationAction.title.like(f"{TAG}%"))
        )).scalars().all()]
        n_verify = 0
        if actions:
            n_verify = (await db.execute(delete(ActionVerification).where(
                ActionVerification.action_id.in_(actions)))).rowcount or 0
            await db.execute(delete(AIRemediationAction)
                             .where(AIRemediationAction.id.in_(actions)))
        n_case = (await db.execute(delete(IncidentCase).where(
            IncidentCase.title.like(f"{TAG}%")))).rowcount or 0
        await db.commit()
        print(f"  · 删除动作 {len(actions)} 条、验证 {n_verify} 条、案例 {n_case} 条")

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
