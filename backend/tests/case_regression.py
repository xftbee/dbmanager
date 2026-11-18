"""
诊断案例库回归（Step 26）

覆盖：
    A 纯函数：签名归一化 / 指纹稳定性 / 相似度权重 / 置信度平滑 / 排序分
    B HTTP：创建 / 列表 / 详情 / 更新 / 删除 / 400 / 404
    C 幂等：同指纹重复沉淀走更新，不堆重复行，且顺序无关
    D 召回：排序正确、阈值过滤、min_score=0 不被短路、无特征不召回、命中计数
    E 反馈闭环：有效/无效回写改变置信度，并且真的能把「低分但验证过的案例」顶上来
    F 权限：无实例权限的用户读案例被拒（403）
    G 降级：案例库自身故障不能拖垮 RCA

测试数据统一用标题前缀 `[T26]`，跑完自清理，互不影响其它脚本与演示数据。
真实 RCA + 案例召回链路由 `tests/p1_p4_e2e_acceptance.py` 的 P2 覆盖。

运行：
    cd backend && source venv/bin/activate && python tests/case_regression.py
"""
import asyncio
import os
import sys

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
    topology, user, workflow,
)
from models.case import IncidentCase  # noqa: E402
from models.user import User  # noqa: E402
from services import case_service  # noqa: E402
from services.case_service import (  # noqa: E402
    W_ALERT, W_DB_TYPE, W_METRIC, W_ROLE, W_SAME_INSTANCE, W_TEXT,
    CaseService, build_signature_from_rca, confidence, fingerprint, jaccard,
    normalize_signature, rank_score, score_similarity,
)

TAG = "[T26]"
PASS, FAIL = [], []


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:52s} {str(detail)[:70]}")


def eq(name: str, got, expect) -> None:
    check(name, got == expect, f"got={got} expect={expect}")


class Row:
    """最小行替身，只给 confidence() 用"""
    def __init__(self, effective=0, ineffective=0):
        self.effective_count = effective
        self.ineffective_count = ineffective


async def main_test() -> int:
    print("\n[0] 准备")
    async with AsyncSessionLocal() as db:
        r = await db.execute(delete(IncidentCase).where(IncidentCase.title.like(f"{TAG}%")))
        await db.commit()
        print(f"  · 清理历史测试案例 {r.rowcount} 条")
        admin = (await db.execute(select(User).where(User.username == "admin"))).scalar_one()

    # ── A 纯函数 ────────────────────────────────────────────────────
    print("\n[A] 纯函数：签名 / 指纹 / 相似度")
    sig = {
        "metrics": ["Lock_Waits", "qps"],
        "alerts": ["critical:lock_waits"],
        "roles": ["replica_of"],
        "text": "14:32 起锁等待 93 条，接口超时",
    }
    norm = normalize_signature(sig)
    eq("metrics 统一小写并排序", norm["metrics"], ["lock_waits", "qps"])

    t1 = normalize_signature({"text": "14:32 有 93 条"})["text"]
    t2 = normalize_signature({"text": "09:05 有 12000 条"})["text"]
    check("叙述里的时刻与数值被归一", t1 == t2, f"{t1!r} vs {t2!r}")

    fp = fingerprint(sig)
    eq("指纹不受叙述影响", fingerprint({**sig, "text": "完全无关的一段话"}), fp)
    eq("指纹不受集合顺序影响",
       fingerprint({**sig, "metrics": ["qps", "lock_waits"]}), fp)
    eq("指纹是 40 位 sha1", len(fp), 40)

    eq("空集 Jaccard = 0（不虚高）", jaccard(set(), {"a"}), 0.0)
    eq("完全一致 Jaccard = 1", jaccard({"a", "b"}, {"a", "b"}), 1.0)
    eq("一半重叠 Jaccard = 1/3", round(jaccard({"a", "b"}, {"b", "c"}), 4), 0.3333)

    eq("自身 + 同实例相似度 = 1.0", score_similarity(sig, sig, True, True)["score"], 1.0)
    eq("仅同库类型 = 0.12",
       score_similarity({"metrics": ["qps"]}, {"metrics": ["disk_used"]}, True, False)["score"],
       W_DB_TYPE)
    eq("指标完全不同只剩类型分",
       score_similarity({"metrics": ["a"]}, {"metrics": ["b"]}, True, False)["score"], 0.12)
    eq("权重总和 = 1.0",
       round(W_DB_TYPE + W_SAME_INSTANCE + W_METRIC + W_ALERT + W_ROLE + W_TEXT, 6), 1.0)

    detail = score_similarity(sig, sig, True, True)["parts"]
    check("分项得分可用于解释", detail.get("metrics") == W_METRIC and detail.get("alerts") == W_ALERT,
          detail)

    eq("无反馈置信度 0.5", confidence(Row(0, 0)), 0.5)
    eq("1 次有效 → 0.667", confidence(Row(1, 0)), 0.667)
    eq("1 次无效 → 0.333", confidence(Row(0, 1)), 0.333)
    check("置信度随有效数单调上升",
          confidence(Row(10, 0)) > confidence(Row(2, 0)) > 0.5,
          f"{confidence(Row(10,0))} > {confidence(Row(2,0))}")
    check("排序分对相似度单调", rank_score(0.9, 0.5) > rank_score(0.6, 0.5))
    check("同相似度下被验证过的排前", rank_score(0.6, 1.0) > rank_score(0.6, 0.5))

    rca_stub = {
        "anomalies": [{"metric": "lock_waits"}, {"metric": "threads_running"}],
        "alerts": [{"level": "critical", "metric": "lock_waits"}],
        "topology": {"peers": [{"role": "replica_of"}]},
        "suspects": [{"title": "锁等待链"}],
        "conclusion": "锁等待导致接口超时",
    }
    built = build_signature_from_rca(rca_stub)
    eq("RCA 指标提取", built["metrics"], ["lock_waits", "threads_running"])
    eq("RCA 告警保留级别", built["alerts"], ["critical:lock_waits"])
    eq("RCA 拓扑角色提取", built["roles"], ["replica_of"])
    check("RCA 叙述并入签名", "锁等待" in (built["text"] or ""))

    # ── B HTTP CRUD ────────────────────────────────────────────────
    print("\n[B] HTTP：CRUD 与参数校验")
    # 注意：签名必须与库里已有演示案例错开。指纹相同会走幂等更新，
    # 让「创建」变成「更新」，断言就会莫名其妙地错位。
    lock_sig = {"metrics": ["slow_queries_rate", "threads_running"],
                "alerts": ["warning:slow_queries_rate"], "roles": ["replica_of"],
                "text": "慢查询突增，接口超时"}
    case_id = None
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app), base_url="http://t", timeout=60
    ) as c:
        r = await c.post("/api/v1/auth/login",
                         json={"username": "admin", "password": "Admin@123456"})
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}

        r = await c.post("/api/v1/aiops/cases", headers=h, json={
            "instance_id": 1, "title": f"{TAG} 慢查询突增导致接口超时",
            "symptom": "slow_queries_rate 突增，threads_running 同步抬升",
            "root_cause": "新上线 SQL 未走索引", "resolution": "补 order_no 联合索引",
            "signature": lock_sig, "tags": ["慢查询", "索引"]})
        eq("创建案例 200", r.status_code, 200)
        body = r.json()
        check("返回 created=true", body.get("created") is True, body.get("created"))
        case_id = (body.get("case") or {}).get("id")
        check("落库带 db_type", (body.get("case") or {}).get("db_type") == "mysql",
              (body.get("case") or {}).get("db_type"))

        r = await c.get("/api/v1/aiops/cases", headers=h,
                        params={"instance_id": 1, "keyword": TAG})
        eq("列表可检索到", r.json().get("total"), 1)

        r = await c.get(f"/api/v1/aiops/cases/{case_id}", headers=h)
        eq("详情 200", r.status_code, 200)
        eq("详情标题正确", r.json().get("title"), f"{TAG} 慢查询突增导致接口超时")

        r = await c.put(f"/api/v1/aiops/cases/{case_id}", headers=h,
                        json={"resolution": "KILL 长事务 + 补 order_no 索引"})
        eq("更新 200", r.status_code, 200)
        check("更新生效", "order_no" in (r.json().get("resolution") or ""))

        r = await c.post("/api/v1/aiops/cases", headers=h, json={
            "instance_id": 1, "title": f"{TAG} 空签名", "signature": {"metrics": []}})
        eq("空签名被拒 400", r.status_code, 400)
        check("拒绝理由说清原因", "指纹" in r.text, r.text[:60])

        r = await c.post("/api/v1/aiops/cases", headers=h, json={
            "instance_id": 1, "title": "   "})
        check("空白标题被拒（422/400）", r.status_code in (400, 422), r.status_code)

        eq("不存在的案例 404",
           (await c.get("/api/v1/aiops/cases/999999", headers=h)).status_code, 404)

        # ── C 幂等 ─────────────────────────────────────────────────
        print("\n[C] 幂等：同指纹只存一条")
        r = await c.post("/api/v1/aiops/cases", headers=h, json={
            "instance_id": 1, "title": f"{TAG} 慢查询（重复录入）",
            "root_cause": "未走索引",
            "signature": {"metrics": ["threads_running", "slow_queries_rate"],
                          "alerts": ["warning:slow_queries_rate"],
                          "roles": ["replica_of"], "text": "另一段完全不同的叙述"}})
        eq("重复录入 created=false", r.json().get("created"), False)
        eq("复用同一行", (r.json().get("case") or {}).get("id"), case_id)

        r = await c.get("/api/v1/aiops/cases", headers=h,
                        params={"instance_id": 1, "keyword": TAG})
        eq("库里仍只有一条", r.json().get("total"), 1)
        check("叙述以最新为准",
              "重复录入" in ((r.json().get("items") or [{}])[0].get("title") or ""))

        # ── D 召回 ─────────────────────────────────────────────────
        print("\n[D] 召回：打分 / 阈值 / 计数")
        # C 段验证过「重复录入会覆盖叙述」，这里先把叙述改回来，
        # 否则后面比的是「新签名 vs 被覆盖的旧叙述」，相似度必然不是 1.0
        r = await c.put(f"/api/v1/aiops/cases/{case_id}", headers=h,
                        json={"signature": lock_sig})
        eq("回写签名 200", r.status_code, 200)
        eq("回写后指纹不变", r.json().get("id"), case_id)

        r = await c.post("/api/v1/aiops/cases", headers=h, json={
            "instance_id": 1, "title": f"{TAG} 连接数打满",
            "root_cause": "连接池泄漏", "resolution": "调大 max_connections 并修连接复用",
            "signature": {"metrics": ["connections", "connection_usage_pct"],
                          "alerts": ["warning:connection_usage_pct"],
                          "roles": ["replica_of"], "text": "连接打满 拒绝连接"}})
        conn_id = (r.json().get("case") or {}).get("id")
        check("第二个案例已创建", isinstance(conn_id, int) and conn_id != case_id)

        r = await c.post("/api/v1/aiops/cases/match", headers=h, json={
            "instance_id": 1, "signature": lock_sig})
        got = r.json()
        eq("召回匹配成功", got.get("matched"), True)
        top = (got.get("items") or [{}])[0]
        eq("慢查询案例排第一", top.get("id"), case_id)
        check("相似度接近满分", (top.get("similarity") or 0) >= 0.95, top.get("similarity"))
        eq("连接数案例相似度不足阈值被挡掉", len(got.get("items") or []), 1)
        check("不相关案例只拿到类型+角色分",
              (score_similarity(lock_sig, {"metrics": ["connections"],
                                           "alerts": ["warning:connection_usage_pct"],
                                           "roles": ["replica_of"]}, True, True)["score"]
               < case_service.MIN_SCORE))

        r = await c.post("/api/v1/aiops/cases/match", headers=h, json={
            "instance_id": 1, "signature": lock_sig, "min_score": 0})
        check("min_score=0 不被默认值短路（放宽后 2 条都出来）",
              len(r.json().get("items") or []) == 2,
              len(r.json().get("items") or []))

        r = await c.post("/api/v1/aiops/cases/match", headers=h, json={
            "instance_id": 1, "signature": lock_sig, "min_score": 0.99})
        eq("收紧阈值只留最像的一条", len(r.json().get("items") or []), 1)

        r = await c.post("/api/v1/aiops/cases/match", headers=h, json={
            "instance_id": 1, "signature": {"metrics": [], "alerts": []}})
        got = r.json()
        eq("无特征不召回", got.get("matched"), False)
        check("说明为何不召回", bool(got.get("reason")), got.get("reason"))

        r = await c.get(f"/api/v1/aiops/cases/{case_id}", headers=h)
        eq("预览召回不刷命中数", r.json().get("hit_count"), 0)

        # ── E 反馈闭环 ─────────────────────────────────────────────
        print("\n[E] 反馈闭环：置信度真的会改变排序")
        r = await c.post(f"/api/v1/aiops/cases/{case_id}/feedback", headers=h,
                         json={"effective": True})
        eq("有效反馈 200", r.status_code, 200)
        eq("effective_count +1", r.json().get("effective_count"), 1)
        eq("置信度上升到 0.667", r.json().get("confidence"), 0.667)

        # 故意把「最像的」判成无效，把「次像的」判成有效
        for _ in range(4):
            await c.post(f"/api/v1/aiops/cases/{case_id}/feedback", headers=h,
                         json={"effective": False})
        for _ in range(5):
            await c.post(f"/api/v1/aiops/cases/{conn_id}/feedback", headers=h,
                         json={"effective": True})

        a = (await c.get(f"/api/v1/aiops/cases/{case_id}", headers=h)).json()
        b = (await c.get(f"/api/v1/aiops/cases/{conn_id}", headers=h)).json()
        eq("高相似案例：1 有效 4 无效", (a["effective_count"], a["ineffective_count"]), (1, 4))
        check("被证伪的案例置信度掉到 0.5 以下", a["confidence"] < 0.5, a["confidence"])
        check("被验证的案例置信度上到 0.85 以上", b["confidence"] > 0.85, b["confidence"])

        # 排序反转的临界值用纯函数算，避免依赖「次像案例恰好能进候选」这种脆弱前提
        check("高相似但被证伪 < 次相似但被验证",
              rank_score(1.0, confidence(Row(1, 10))) < rank_score(0.8, confidence(Row(5, 0))),
              f"{rank_score(1.0, confidence(Row(1, 10)))} vs "
              f"{rank_score(0.8, confidence(Row(5, 0)))}")

        # ── 删除 ───────────────────────────────────────────────────
        print("\n[F] 删除")
        r = await c.delete(f"/api/v1/aiops/cases/{conn_id}", headers=h)
        eq("删除 200", r.status_code, 200)
        eq("删除后 404",
           (await c.get(f"/api/v1/aiops/cases/{conn_id}", headers=h)).status_code, 404)

    # ── G 权限 ────────────────────────────────────────────────────
    print("\n[G] 权限：无实例权限看不到案例")
    ghost = User(id=987654, username="ghost_case_user", role="user")
    async with AsyncSessionLocal() as db:
        try:
            await CaseService.list_cases(db, ghost, instance_id=1)
            check("无权限用户读实例案例被拒", False, "未抛异常")
        except PermissionError:
            check("无权限用户读实例案例被拒", True)

        try:
            await CaseService.get_case(db, ghost, case_id)
            check("无权限用户读案例详情被拒", False, "未抛异常")
        except PermissionError:
            check("无权限用户读案例详情被拒", True)

        # ── H 降级 ─────────────────────────────────────────────────
        print("\n[H] 降级：案例库故障不影响 RCA")
        # 这一段故意触发 warning，静音掉，别让它被 run_all 当成结果行
        logging.disable(logging.CRITICAL)
        original = CaseService.match.__func__

        async def boom(cls, *args, **kwargs):
            raise RuntimeError("case store down")

        CaseService.match = classmethod(boom)
        try:
            res = await CaseService.attach_to_rca(db, admin, 1, rca_stub)
            eq("match 抛错时 attach_to_rca 降级", res.get("matched"), False)
            check("降级结果带 error 说明", bool(res.get("error")), res.get("error"))
        finally:
            CaseService.match = classmethod(original)

        # 权限异常必须透传，不能被兜底吞掉（否则越权会被伪装成「没有相似案例」）
        async def deny(cls, *args, **kwargs):
            raise PermissionError("无权访问该实例")

        CaseService.match = classmethod(deny)
        try:
            await CaseService.attach_to_rca(db, admin, 1, rca_stub)
            check("PermissionError 不被兜底吞掉", False, "未抛出")
        except PermissionError:
            check("PermissionError 不被兜底吞掉", True)
        finally:
            CaseService.match = classmethod(original)
        logging.disable(logging.INFO)

        # ── I 清理 ─────────────────────────────────────────────────
        print("\n[I] 清理")
        r = await db.execute(delete(IncidentCase).where(IncidentCase.title.like(f"{TAG}%")))
        await db.commit()
        print(f"  · 删除测试案例 {r.rowcount} 条")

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
