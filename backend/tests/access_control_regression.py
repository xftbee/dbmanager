"""访问控制回归（Step 31）：环境分级 / 多级审批 / API Token / SSO / 表列权限

分五层：

    A. 纯函数     环境归一化、审批级数矩阵、计划构造、读写判定
    B. 审批引擎   模板匹配、施工单、会签/或签推进、驳回终止、快照隔离
    C. Token      哈希存储、校验、吊销、过期、scope 约束
    D. SSO        LDAP 空密码拒绝与 bind 流程、OIDC id_token 验签与各类拒绝
    E. 表/列权限  SQL 引用提取、范围判定、归一化、授权合并与审批收紧

D 层的 LDAP 用 monkeypatch 替换 `ldap3.Connection` —— 测的是「我们的判定逻辑」
（空密码必须拒、匹配到多条要报错），不是 ldap3 自身的协议实现。
OIDC 用本地生成的 RSA 密钥签 id_token，覆盖 alg=none / HS256 / aud 不符 /
nonce 不符这些**拒绝路径** —— 只测「正确 token 能过」等于没测验签。

运行：
    cd backend && source venv/bin/activate
    python tests/access_control_regression.py
"""
import asyncio
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import delete, select  # noqa: E402

from db.database import AsyncSessionLocal  # noqa: E402
# 必须把所有 ORM 模块导入一遍：SQLAlchemy 解析外键时要求 users 等表已注册
from models import (  # noqa: E402,F401
    user, connection, instance, permission, audit_log, query_favorite,
    slow_query, knowledge, workflow, masking_rule, alert, ai, change,
    topology, slo, case, triage, verification, sql_rule, switchover, access,
)
from core import access_policy as policy  # noqa: E402
from models.access import (ApiToken, ApprovalTemplate,  # noqa: E402
                           SsoProvider, WorkflowApproval)
from models.instance import DbInstance  # noqa: E402
from models.user import User  # noqa: E402
from models.workflow import SqlWorkflow  # noqa: E402
from services import approval_service, sso_service, token_service  # noqa: E402

PASS, FAIL, SKIP = "✅", "❌", "⏭"
results = []

TAG = "__acl_test__"


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok))
    print(f"{PASS if ok else FAIL} {name}{(' — ' + detail) if detail else ''}")


def eq(name: str, got, want) -> None:
    check(name, got == want, f"got={got!r} want={want!r}")


# ══ A. 纯函数 ══════════════════════════════════════════════════════════
def test_env_normalize() -> None:
    eq("A1 环境 dev 原样", policy.normalize_env("dev"), "dev")
    eq("A2 环境大小写与空白", policy.normalize_env("  PROD "), "prod")
    eq("A3 空环境按 prod（拿不准就从严）", policy.normalize_env(None), "prod")
    eq("A4 未知环境按 prod", policy.normalize_env("prd"), "prod")
    eq("A5 空字符串按 prod", policy.normalize_env(""), "prod")

    eq("A6 未知风险按 CRITICAL", policy.normalize_risk("whatever"), "CRITICAL")
    eq("A7 风险大小写", policy.normalize_risk("high"), "HIGH")
    eq("A8 空风险按 CRITICAL", policy.normalize_risk(None), "CRITICAL")


def test_required_levels() -> None:
    """16 组合全测。这张矩阵是整套审批的口径，错一格就是线上少签一级。"""
    want = {
        ("dev", "LOW"): 1, ("dev", "MEDIUM"): 2, ("dev", "HIGH"): 3, ("dev", "CRITICAL"): 3,
        ("test", "LOW"): 1, ("test", "MEDIUM"): 2, ("test", "HIGH"): 3, ("test", "CRITICAL"): 3,
        ("staging", "LOW"): 2, ("staging", "MEDIUM"): 2, ("staging", "HIGH"): 3, ("staging", "CRITICAL"): 3,
        ("prod", "LOW"): 2, ("prod", "MEDIUM"): 2, ("prod", "HIGH"): 3, ("prod", "CRITICAL"): 3,
    }
    bad = []
    for (e, r), n in want.items():
        got = policy.required_levels(r, e)
        if got != n:
            bad.append(f"{e}/{r} got={got} want={n}")
    check("A9 审批级数矩阵 16 组合", not bad, "; ".join(bad))

    # 取 max 而不是相加：dev 上 CRITICAL 3 级，prod 上 LOW 2 级
    check("A10 取最大值而非相加",
          policy.required_levels("CRITICAL", "dev") == 3
          and policy.required_levels("LOW", "prod") == 2)


def test_require_workflow() -> None:
    check("A11 dev 不强制走工单", policy.require_workflow("dev") is False)
    check("A12 test 不强制走工单", policy.require_workflow("test") is False)
    check("A13 staging 强制走工单", policy.require_workflow("staging") is True)
    check("A14 prod 强制走工单", policy.require_workflow("prod") is True)
    check("A15 未知环境按 prod 强制", policy.require_workflow("weird") is True)


def test_is_write() -> None:
    for t in ("SELECT", "SHOW", "EXPLAIN", "with", "desc"):
        check(f"A16 只读判定 {t}", policy.is_write_sql(t) is False)
    for t in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE"):
        check(f"A17 写判定 {t}", policy.is_write_sql(t) is True)
    check("A18 未知语句按写处理", policy.is_write_sql(None) is True)
    check("A19 空语句类型按写处理", policy.is_write_sql("") is True)


def test_build_plan() -> None:
    # 无模板 → 全为系统补齐，角色 admin，或签
    plan = policy.build_plan(3, None)
    eq("A20 无模板级数", len(plan), 3)
    check("A21 无模板标记 synthesized",
          all(p["synthesized"] for p in plan))
    check("A22 无模板默认 admin 或签",
          all(p["mode"] == "any" and p["roles"] == ["admin"] for p in plan))

    # 模板给的级数更多 → 截断到需要的级数
    tpl = {"levels": [
        {"level": 1, "mode": "any", "roles": ["admin"], "user_ids": []},
        {"level": 2, "mode": "all", "roles": ["admin"], "user_ids": []},
        {"level": 3, "mode": "all", "roles": ["admin"], "user_ids": []},
        {"level": 4, "mode": "all", "roles": ["admin"], "user_ids": []},
    ]}
    plan = policy.build_plan(2, tpl)
    eq("A23 模板级数多于需要时截断", len(plan), 2)
    eq("A24 截断保留前两级模式", [p["mode"] for p in plan], ["any", "all"])
    check("A25 模板命中不标 synthesized",
          all(not p["synthesized"] for p in plan))

    # 模板缺级 → 补的级标 synthesized，已有的不标
    tpl2 = {"levels": [{"level": 1, "mode": "all", "roles": ["admin"], "user_ids": []}]}
    plan = policy.build_plan(3, tpl2)
    eq("A26 模板缺级时补齐", len(plan), 3)
    eq("A27 补齐标记", [p["synthesized"] for p in plan], [False, True, True])

    # 模板里一级既无角色也无人员 → 视为无效，兜底
    tpl3 = {"levels": [{"level": 1, "mode": "all", "roles": [], "user_ids": []}]}
    plan = policy.build_plan(1, tpl3)
    check("A28 空名单兜底为 admin", plan[0]["synthesized"] and plan[0]["roles"] == ["admin"])

    # 非法 mode 归一为 any
    tpl4 = {"levels": [{"level": 1, "mode": "weird", "roles": ["admin"], "user_ids": []}]}
    eq("A29 非法 mode 归一为 any", policy.build_plan(1, tpl4)[0]["mode"], "any")


# ══ B. 审批引擎 ════════════════════════════════════════════════════════
async def _mk_user(db, name: str, role: str = "user") -> User:
    u = User(username=f"{TAG}{name}", email=f"{TAG}{name}@t.local",
             hashed_password=None, full_name=f"{name}名", role=role,
             is_active=True, auth_source="local")
    db.add(u)
    await db.flush()
    return u


async def _mk_instance(db, owner_id: int, env: str = "prod") -> DbInstance:
    inst = DbInstance(name=f"{TAG}inst_{env}", db_type="mysql", host="127.0.0.1",
                      port=3999, env=env, created_by=owner_id)
    db.add(inst)
    await db.flush()
    return inst


async def _mk_wf(db, applicant_id: int, instance_id: int) -> SqlWorkflow:
    wf = SqlWorkflow(title=f"{TAG}wf", sql_content="DELETE FROM t",
                     sql_type="DELETE", risk_level="HIGH",
                     instance_id=instance_id, database_name="db",
                     status="PENDING", applicant_id=applicant_id)
    db.add(wf)
    await db.flush()
    return wf


async def _cleanup(db) -> None:
    await db.execute(delete(WorkflowApproval).where(
        WorkflowApproval.workflow_id.in_(
            select(SqlWorkflow.id).where(SqlWorkflow.title.like(f"{TAG}%")))))
    await db.execute(delete(SqlWorkflow).where(SqlWorkflow.title.like(f"{TAG}%")))
    await db.execute(delete(ApprovalTemplate).where(
        ApprovalTemplate.name.like(f"{TAG}%")))
    await db.execute(delete(ApiToken).where(
        ApiToken.name.like(f"{TAG}%")))
    await db.execute(delete(SsoProvider).where(SsoProvider.name.like(f"{TAG}%")))
    await db.execute(delete(DbInstance).where(DbInstance.name.like(f"{TAG}%")))
    await db.execute(delete(User).where(User.username.like(f"{TAG}%")))
    await db.commit()


async def test_approval_engine() -> None:
    async with AsyncSessionLocal() as db:
        await _cleanup(db)
        admin = await _mk_user(db, "admin", "admin")
        alice = await _mk_user(db, "alice", "admin")
        bob = await _mk_user(db, "bob", "admin")
        inst = await _mk_instance(db, admin.id, "prod")
        await db.commit()

        # ── 模板匹配优先级 ──
        t_generic = ApprovalTemplate(name=f"{TAG}tpl_null", env=None, risk_level=None,
                                     levels=json.dumps([]), priority=0, enabled=True)
        t_prod = ApprovalTemplate(name=f"{TAG}tpl_prod", env="prod", risk_level=None,
                                  levels=json.dumps([{"level": 1, "mode": "any",
                                                      "roles": ["admin"], "user_ids": []}]),
                                  priority=1, enabled=True)
        t_prod_low = ApprovalTemplate(name=f"{TAG}tpl_prod_low", env="prod", risk_level="LOW",
                                      levels=json.dumps([]), priority=5, enabled=True)
        t_disabled = ApprovalTemplate(name=f"{TAG}tpl_off", env="prod", risk_level="HIGH",
                                      levels=json.dumps([]), priority=99, enabled=False)
        db.add_all([t_generic, t_prod, t_prod_low, t_disabled])
        await db.commit()

        m = await approval_service.match_template(db, "prod", "LOW")
        eq("B1 最具体模板优先（prod+LOW > prod > 兜底）", m["id"], t_prod_low.id)
        m = await approval_service.match_template(db, "prod", "HIGH")
        eq("B2 停用模板不参与匹配", m["id"], t_prod.id)
        m = await approval_service.match_template(db, "dev", "HIGH")
        eq("B3 环境不匹配时退回兜底", m["id"], t_generic.id)

        # ── 建计划：级数与待办 ──
        wf = await _mk_wf(db, admin.id, inst.id)
        await db.commit()
        summary = await approval_service.build_approval_plan(db, wf, env="prod", risk="HIGH")
        await db.commit()

        eq("B4 prod+HIGH 需 3 级", summary["levels"], 3)
        eq("B5 模板快照写入 template_id", wf.template_id, t_prod.id)
        eq("B6 环境快照", wf.env, "prod")

        rows = (await db.execute(select(WorkflowApproval).where(
            WorkflowApproval.workflow_id == wf.id))).scalars().all()
        # 每级名单 = 在职 admin（含 alice/bob/当前登录 admin 里的测试用户）
        by_level = {}
        for r in rows:
            by_level.setdefault(r.level, []).append(r)
        eq("B7 计划生成 3 级待办", sorted(by_level), [1, 2, 3])

        # ── 申请人跳过：申请人自己不在任何一级 ──
        check("B8 申请人不在审批名单内",
              all(r.approver_id != admin.id for r in rows),
              "申请人 admin 被排除")

        # ── 会签：改成 all 模式，两人都要签 ──
        await db.execute(delete(WorkflowApproval).where(
            WorkflowApproval.workflow_id == wf.id))
        wf.total_levels = 0
        await db.commit()
        tpl_all = ApprovalTemplate(
            name=f"{TAG}tpl_all", env="prod", risk_level="HIGH",
            levels=json.dumps([{"level": 1, "mode": "all", "roles": [],
                                "user_ids": [alice.id, bob.id]}]),
            priority=100, enabled=True)
        db.add(tpl_all)
        await db.commit()
        summary = await approval_service.build_approval_plan(db, wf, env="prod", risk="HIGH")
        await db.commit()
        eq("B9 3 级（模板缺级自动补齐）", summary["levels"], 3)

        lv1 = (await db.execute(select(WorkflowApproval).where(
            WorkflowApproval.workflow_id == wf.id,
            WorkflowApproval.level == 1))).scalars().all()
        eq("B10 会签级待办人数", len(lv1), 2)
        check("B11 会签级 mode=all", all(r.mode == "all" for r in lv1))

        r1 = await approval_service.decide(db, wf, alice, "approve", "同意")
        await db.commit()
        eq("B12 会签只签一人仍停在 1 级", r1["status"], "PENDING")
        eq("B13 会签未完成不改级次", wf.current_level, 1)

        # 重复签必须被拒，且提示要说清「你在第 N 级已经签过」。
        # 这一步放在会签未完成时测：此时工单仍停在第 1 级，
        # 若放到推进之后测，alice 作为第 2 级的 admin 待办人会被判成
        # 「顺带签了第 2 级」而不是「重复签」—— 测出来的东西就不是重复了。
        err = None
        try:
            await approval_service.decide(db, wf, alice, "approve", "再签")
        except ValueError as e:
            err = str(e)
        check("B16 重复审批被拒且提示已签过",
              err is not None and "处理过" in err, err or "")

        r2 = await approval_service.decide(db, wf, bob, "approve", "同意")
        await db.commit()
        eq("B14 会签两人签完推进到 2 级", wf.current_level, 2)
        check("B15 推进后状态仍 PENDING", wf.status == "PENDING")

        # 不在名单的人不能签
        err = None
        try:
            await approval_service.decide(db, wf, admin, "approve")
        except ValueError as e:
            err = str(e)
        check("B17 名单外人员不能审批",
              err is not None and ("名单内" in err or "处理过" in err), err or "")

        # ── 驳回终止 ──
        r3 = await approval_service.decide(db, wf, alice, "reject", "SQL 有问题")
        await db.commit()
        eq("B18 驳回后工单 REJECTED", wf.status, "REJECTED")
        eq("B19 驳回结果分级", r3["status"], "REJECTED")
        left = (await db.execute(select(WorkflowApproval).where(
            WorkflowApproval.workflow_id == wf.id,
            WorkflowApproval.level == 2,
            WorkflowApproval.status == "pending"))).scalars().all()
        check("B20 驳回后同期待办被清空", len(left) == 0, f"剩余 {len(left)}")

        # ── 或签：一人签即推进，其他人 skipped ──
        wf2 = await _mk_wf(db, admin.id, inst.id)
        await db.commit()
        tpl_any = ApprovalTemplate(
            name=f"{TAG}tpl_any", env="prod", risk_level="HIGH",
            levels=json.dumps([{"level": 1, "mode": "any", "roles": [],
                                "user_ids": [alice.id, bob.id]}]),
            priority=200, enabled=True)
        db.add(tpl_any)
        await db.commit()
        await approval_service.build_approval_plan(db, wf2, env="prod", risk="HIGH")
        await db.commit()

        await approval_service.decide(db, wf2, alice, "approve")
        await db.commit()
        eq("B21 或签一人即推进", wf2.current_level, 2)
        lv1b = (await db.execute(select(WorkflowApproval).where(
            WorkflowApproval.workflow_id == wf2.id,
            WorkflowApproval.level == 1))).scalars().all()
        sts = sorted(r.status for r in lv1b)
        eq("B22 或签他人待办置 skipped 留痕", sts, ["approved", "skipped"])

        # ── 快照隔离：改模板不影响在途工单 ──
        before = json.loads(wf2.approval_plan)
        tpl_any.levels = json.dumps([{"level": 1, "mode": "all", "roles": [],
                                      "user_ids": [alice.id]}])
        await db.commit()
        chain = await approval_service.chain_of(db, wf2.id)
        check("B23 改模板不影响在途工单快照",
              len(chain) == len(before) and conn_ok(chain, before),
              f"chain={len(chain)} plan={len(before)}")

        # ── 走完全程 → APPROVED ──
        # 先把 2、3 级签完
        for _ in range(8):
            if wf2.status != "PENDING":
                break
            lv = wf2.current_level
            rows = (await db.execute(select(WorkflowApproval).where(
                WorkflowApproval.workflow_id == wf2.id,
                WorkflowApproval.level == lv,
                WorkflowApproval.status == "pending"))).scalars().all()
            if not rows:
                break
            u = (await db.execute(select(User).where(
                User.id == rows[0].approver_id))).scalar_one()
            await approval_service.decide(db, wf2, u, "approve")
            await db.commit()
        eq("B24 全部级签完置 APPROVED", wf2.status, "APPROVED")

        # ── 申请人全跳过 → self_locked，不自动通过 ──
        solo = await _mk_user(db, "solo", "admin")
        await db.commit()
        inst2 = await _mk_instance(db, solo.id, "dev")
        await db.commit()
        wf3 = await _mk_wf(db, solo.id, inst2.id)
        await db.commit()
        # 用「三级名单都只有申请人」的模板构造该场景。
        # 不能去禁用真实 admin 账号 —— 那需要改动库里既有数据，
        # 测试中途失败还会留下被禁用的管理员。
        tpl_solo = ApprovalTemplate(
            name=f"{TAG}tpl_solo", env="prod", risk_level="HIGH",
            levels=json.dumps([{"level": i, "mode": "any", "roles": [],
                                "user_ids": [solo.id]} for i in (1, 2, 3)]),
            priority=999, enabled=True)
        db.add(tpl_solo)
        await db.commit()

        summary = await approval_service.build_approval_plan(
            db, wf3, env="prod", risk="HIGH")
        await db.commit()
        check("B25 申请人独占名单时标记 self_locked",
              summary["self_locked"] is True, str(summary.get("self_locked")))
        check("B26 self_locked 不自动通过", wf3.status == "PENDING", wf3.status)

        # ── 老工单（total_levels=0）不启用多级 ──
        wf4 = await _mk_wf(db, admin.id, inst.id)
        await db.commit()
        err = None
        try:
            await approval_service.decide(db, wf4, alice, "approve")
        except ValueError as e:
            err = str(e)
        check("B27 无多级计划的工单拒绝走多级引擎",
              err is not None and "未启用多级审批" in err, err or "")

        await _cleanup(db)


def conn_ok(chain, plan) -> bool:
    """快照与链的级数一致即视为未被模板改动影响。"""
    return len({c["level"] for c in chain}) == len(plan)


# ══ C. API Token ═══════════════════════════════════════════════════════
async def test_tokens() -> None:
    async with AsyncSessionLocal() as db:
        u = await _mk_user(db, "tokuser", "user")
        await db.commit()

        plain, row = await token_service.create_token(
            db, u.id, f"{TAG}ci", scopes=["read"], expires_days=30)
        await db.commit()

        check("C1 明文带 dbm_ 前缀", plain.startswith("dbm_"))
        eq("C2 前缀记录前 12 位", row.prefix, plain[:12])
        check("C3 库里不存明文", row.token_hash != plain and len(row.token_hash) == 64)
        eq("C4 哈希为 sha256", row.token_hash, token_service._hash(plain))

        got = await token_service.authenticate(db, plain)
        check("C5 有效 token 能认证", got is not None and got.id == u.id)
        ctx = token_service.get_context(db)
        check("C6 scope 挂在 session 上（不污染 user 对象）",
              ctx is not None and ctx["scopes"].get("read") is True
              and not hasattr(got, "_token_scopes"))
        check("C7 只读 token 不允许写", token_service.allows_write(db) is False)

        check("C8 伪造 token 认证失败",
              await token_service.authenticate(db, "dbm_" + "0" * 48) is None)
        check("C9 非前缀 token 认证失败",
              await token_service.authenticate(db, "abc.def.ghi") is None)

        # 吊销
        ok = await token_service.revoke_token(db, u.id, row.id)
        await db.commit()
        check("C10 吊销成功", ok is True)
        check("C11 吊销后不能认证",
              await token_service.authenticate(db, plain) is None)

        # 他人不能吊销
        u2 = await _mk_user(db, "tokother", "user")
        await db.commit()
        plain2, row2 = await token_service.create_token(db, u2.id, f"{TAG}ci2")
        await db.commit()
        check("C12 不能吊销他人 token",
              await token_service.revoke_token(db, u.id, row2.id) is False)

        # 过期
        plain3, row3 = await token_service.create_token(db, u.id, f"{TAG}exp")
        row3.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db.commit()
        check("C13 过期后不能认证",
              await token_service.authenticate(db, plain3) is None)

        # 写范围
        plain4, _ = await token_service.create_token(
            db, u.id, f"{TAG}rw", scopes={"write": True})
        await db.commit()
        await token_service.authenticate(db, plain4)
        check("C14 write 范围允许写", token_service.allows_write(db) is True)

        # 实例范围
        plain5, _ = await token_service.create_token(
            db, u.id, f"{TAG}scoped", scopes={"read": True, "instance_ids": [7, 8]})
        await db.commit()
        await token_service.authenticate(db, plain5)
        check("C15 指定实例内可访问", token_service.allowed_instance(db, 7) is True)
        check("C16 实例外拒绝", token_service.allowed_instance(db, 9) is False)
        check("C17 未指定实例时拒绝", token_service.allowed_instance(db, None) is False)

        # JWT 请求没有 token 上下文，不受 scope 限制
        db.info.pop("token_ctx", None)
        check("C18 非 token 请求不受 scope 限制",
              token_service.get_context(db) is None
              and token_service.allows_write(db) is True
              and token_service.allowed_instance(db, 999) is True)

        # 只读账号不能签发写 token 的规则在端点层；这里校验 scope 归一
        eq("C19 scope 列表归一",
           token_service._normalize_scopes(["read", "bogus"]), {"read": True})
        eq("C20 空 scope 默认只读",
           token_service._normalize_scopes(None), {"read": True})

        await _cleanup(db)


# ══ D. SSO ═════════════════════════════════════════════════════════════
def test_ldap() -> None:
    """LDAP 用 monkeypatch 替换 ldap3.Connection，测我们自己的判定逻辑。"""
    import ldap3

    saved = ldap3.Connection

    state = {"bind_ok": True, "entries": 1}

    class FakeConn:
        def __init__(self, server, user=None, password=None, auto_bind=False,
                     raise_exceptions=False, authentication=None, tls=None):
            self.user = user
            self.password = password
            self.response = []
            self._is_search = False

        def search(self, **kw):
            n = state["entries"]
            if n == 0:
                self.response = []
            elif n == 1:
                self.response = [{
                    "dn": "cn=alice,ou=people,dc=t,dc=local",
                    "attributes": {
                        "uid": "alice", "mail": "alice@t.local", "cn": "Alice",
                        "memberOf": ["CN=dbm-admins,OU=groups,DC=t,DC=local",
                                     "CN=other,OU=groups,DC=t,DC=local"],
                    },
                }]
            else:
                self.response = [{"dn": "a", "attributes": {}},
                                 {"dn": "b", "attributes": {}}]
            return True

        def unbind(self):
            return True

    def fake_conn(server, user=None, password=None, **kw):
        # 用户 bind 阶段（user 是 DN 而不是服务账号）模拟密码校验
        if user and str(user).startswith("cn="):
            if not state["bind_ok"]:
                from ldap3.core.exceptions import LDAPBindError
                raise LDAPBindError("invalid credentials")
        return FakeConn(server, user=user, password=password, **kw)

    ldap3.Connection = fake_conn
    try:
        cfg = {"server_uri": "ldap://t.local", "base_dn": "dc=t,dc=local",
               "bind_dn": "cn=svc,dc=t,dc=local", "bind_password": "x",
               "attr_uid": "uid", "attr_mail": "mail", "attr_display": "cn",
               "attr_group": "memberOf", "use_ssl": False}

        # 空密码必须直接拒（否则 simple bind 变匿名绑定，服务端返回成功）
        err = None
        try:
            sso_service.ldap_authenticate(cfg, "alice", "")
        except ValueError as e:
            err = str(e)
        check("D1 LDAP 空密码被拒", err is not None and "空密码" in err, err or "")

        err = None
        try:
            sso_service.ldap_authenticate(cfg, "", "pwd")
        except ValueError as e:
            err = str(e)
        check("D2 LDAP 空用户名被拒", err is not None and "用户名" in err, err or "")

        state["entries"] = 0
        err = None
        try:
            sso_service.ldap_authenticate(cfg, "nobody", "pwd")
        except ValueError as e:
            err = str(e)
        check("D3 用户不存在报错", err is not None and "未找到" in err, err or "")

        state["entries"] = 2
        err = None
        try:
            sso_service.ldap_authenticate(cfg, "dup", "pwd")
        except ValueError as e:
            err = str(e)
        check("D4 匹配多条时报错而非随便选一条",
              err is not None and "收窄" in err, err or "")

        state["entries"] = 1
        state["bind_ok"] = False
        err = None
        try:
            sso_service.ldap_authenticate(cfg, "alice", "wrong")
        except ValueError as e:
            err = str(e)
        check("D5 密码错误报错", err is not None and "LDAP 认证失败" in err, err or "")

        state["bind_ok"] = True
        ident = sso_service.ldap_authenticate(cfg, "alice", "right")
        eq("D6 bind 成功返回 external_id 为 DN", ident["external_id"],
           "cn=alice,ou=people,dc=t,dc=local")
        eq("D7 取到 uid", ident["username"], "alice")
        eq("D8 取到邮箱", ident["email"], "alice@t.local")
        check("D9 组同时给出 DN 与短名",
              any("dbm-admins" in g for g in ident["groups"]), str(ident["groups"]))

        # 过滤器模板
        cfg2 = dict(cfg, user_filter="(sAMAccountName={username})")
        ident2 = sso_service.ldap_authenticate(cfg2, "alice", "right")
        eq("D10 user_filter 占位替换可用", ident2["username"], "alice")
    finally:
        ldap3.Connection = saved


def test_oidc_verify() -> None:
    import jwt as pyjwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def _jwk(pub, kid="k1"):
        return pyjwt.algorithms.RSAAlgorithm.to_jwk(pub, as_dict=True) | {"kid": kid, "alg": "RS256"}

    cfg = {
        "issuer": "https://idp.t.local",
        "client_id": "dbm-client",
        "jwks": {"keys": [_jwk(priv.public_key())]},
    }

    base = {
        "iss": "https://idp.t.local", "aud": "dbm-client",
        "sub": "u-123", "exp": int(time.time()) + 300,
        "iat": int(time.time()), "nonce": "n-1",
        "preferred_username": "alice", "email": "alice@t.local",
        "name": "Alice", "groups": ["dbm-admins"],
    }

    good = pyjwt.encode(base, priv, algorithm="RS256", headers={"kid": "k1"})
    claims = sso_service.verify_id_token(good, cfg, nonce="n-1")
    eq("D11 正常 id_token 验签通过", claims["sub"], "u-123")

    # alg=none 必须拒（否则谁都能伪造身份）
    none_token = pyjwt.encode(base, key="", algorithm="none")
    err = None
    try:
        sso_service.verify_id_token(none_token, cfg)
    except ValueError as e:
        err = str(e)
    check("D12 拒绝 alg=none", err is not None and "none" in err.lower(), err or "")

    # HS256 必须拒（对称算法用共享 secret 验签，验签失去意义）
    hs = pyjwt.encode(base, "shared-secret-shared-secret-32b", algorithm="HS256")
    err = None
    try:
        sso_service.verify_id_token(hs, cfg)
    except ValueError as e:
        err = str(e)
    check("D13 拒绝 HS256", err is not None and "HS" in err, err or "")

    # 换个私钥签 → 验签失败
    forged = pyjwt.encode(base, other, algorithm="RS256", headers={"kid": "k1"})
    err = None
    try:
        sso_service.verify_id_token(forged, cfg)
    except ValueError as e:
        err = str(e)
    check("D14 私钥不符验签失败", err is not None and "校验失败" in err, err or "")

    # aud 不符
    wrong_aud = pyjwt.encode(dict(base, aud="someone-else"), priv,
                             algorithm="RS256", headers={"kid": "k1"})
    err = None
    try:
        sso_service.verify_id_token(wrong_aud, cfg)
    except ValueError as e:
        err = str(e)
    check("D15 aud 不符被拒", err is not None, err or "")

    # iss 不符
    wrong_iss = pyjwt.encode(dict(base, iss="https://evil.local"), priv,
                             algorithm="RS256", headers={"kid": "k1"})
    err = None
    try:
        sso_service.verify_id_token(wrong_iss, cfg)
    except ValueError as e:
        err = str(e)
    check("D16 iss 不符被拒", err is not None, err or "")

    # 过期
    expired = pyjwt.encode(dict(base, exp=int(time.time()) - 10), priv,
                           algorithm="RS256", headers={"kid": "k1"})
    err = None
    try:
        sso_service.verify_id_token(expired, cfg)
    except ValueError as e:
        err = str(e)
    check("D17 过期 token 被拒", err is not None, err or "")

    # nonce 不符（重放）
    err = None
    try:
        sso_service.verify_id_token(good, cfg, nonce="n-2")
    except ValueError as e:
        err = str(e)
    check("D18 nonce 不符被拒（防重放）", err is not None and "nonce" in err.lower(), err or "")

    # 身份提取
    ident = sso_service.oidc_identity(cfg, claims)
    eq("D19 身份取 sub 作为 external_id", ident["external_id"], "u-123")
    eq("D20 身份取 preferred_username", ident["username"], "alice")
    eq("D21 身份取 groups", ident["groups"], ["dbm-admins"])

    # 无 jwks 且无 jwks_uri → 明确报错
    err = None
    try:
        sso_service.verify_id_token(good, {"issuer": "x", "client_id": "y"})
    except ValueError as e:
        err = str(e)
    check("D22 缺 jwks 配置时报错", err is not None and "jwks" in err.lower(), err or "")


def test_group_role() -> None:
    p = SsoProvider(name=f"{TAG}grp", type="oidc", config="x",
                    group_role_map=json.dumps({
                        "dbm-admins": "admin",
                        "dbm-dev": "user",
                        "dbm-ro": "readonly",
                    }))
    eq("D23 命中 admin", sso_service.role_from_groups(p, ["dbm-admins"]), "admin")
    eq("D24 命中 readonly", sso_service.role_from_groups(p, ["dbm-ro"]), "readonly")
    # 命中多个取权限最高 —— 不取最后一个，因为组的返回顺序不稳定
    eq("D25 多组取最高权限",
       sso_service.role_from_groups(p, ["dbm-ro", "dbm-admins"]), "admin")
    eq("D26 全不命中返回 None", sso_service.role_from_groups(p, ["x"]), None)
    eq("D27 空组返回 None", sso_service.role_from_groups(p, []), None)

    p2 = SsoProvider(name=f"{TAG}grp2", type="oidc", config="x", group_role_map=None)
    eq("D28 未配置映射返回 None", sso_service.role_from_groups(p2, ["dbm-admins"]), None)

    p3 = SsoProvider(name=f"{TAG}grp3", type="oidc", config="x",
                     group_role_map="{not json")
    eq("D29 映射非法 JSON 不炸", sso_service.role_from_groups(p3, ["a"]), None)


async def test_sso_map_user() -> None:
    async with AsyncSessionLocal() as db:
        p = SsoProvider(name=f"{TAG}sso_p", type="ldap", config="x",
                        enabled=True, auto_create_user=False, default_role="user")
        db.add(p)
        await db.commit()

        ident = {"external_id": "cn=x,dc=t", "username": "newbie",
                 "email": "newbie@t.local", "full_name": "New", "groups": []}

        err = None
        try:
            await sso_service.map_user(db, p, ident)
        except ValueError as e:
            err = str(e)
        check("D30 未开启自动建号时明确拒绝",
              err is not None and "没有绑定" in err, err or "")

        # 同名本地账号不能被自动接管（防止改目录就能变 admin）
        local = await _mk_user(db, "newbie", "admin")
        await db.commit()
        err = None
        try:
            await sso_service.map_user(db, p, ident)
        except ValueError as e:
            err = str(e)
        check("D31 不自动接管同名本地账号", err is not None, err or "")

        p.auto_create_user = True
        await db.commit()
        u = await sso_service.map_user(db, p, ident)
        await db.commit()
        created = [u.id]
        # 目录里的用户名与本地已有账号不同名（本地带 __acl_test__ 前缀），
        # 所以这次应该直接用目录名，不该加后缀
        eq("D32 自动建号沿用目录里的用户名", u.username, "newbie")
        eq("D33 新建用户 auth_source 记录来源", u.auth_source, "ldap")
        eq("D34 新建用户无本地密码", u.hashed_password, None)
        check("D35 新建用户不会被当成已存在的 admin", u.role == "user", u.role)

        # 同名但不同 external_id（目录里两个人同名）→ 必须加后缀，
        # 否则撞 username 唯一约束，表现为「第二个人永远登不进来」
        dup = dict(ident, external_id="cn=dup,dc=t")
        u_dup = await sso_service.map_user(db, p, dup)
        await db.commit()
        created.append(u_dup.id)
        eq("D32b 用户名冲突时加后缀", u_dup.username, "newbie_2")
        check("D32c 邮箱冲突时不撞唯一约束", u_dup.email != u.email, u_dup.email)

        # 再次映射应命中同一用户（按 external_id），不重复建号
        p.group_role_map = json.dumps({"dbm-admins": "admin"})
        await db.commit()
        ident2 = dict(ident, groups=["dbm-admins"])
        u2 = await sso_service.map_user(db, p, ident2)
        await db.commit()
        eq("D36 同 external_id 复用账号", u2.id, u.id)
        eq("D37 登录时按组刷新角色", u2.role, "admin")

        # 这批用户的用户名不带 TAG 前缀，_cleanup 按前缀删不掉，单独清
        await db.execute(delete(User).where(User.id.in_(created)))
        await db.commit()
        await _cleanup(db)


async def test_env_gate() -> None:
    """环境门禁的判定口径（不连真库）。"""
    from core import access_policy as p

    cases = [
        ("prod", "DELETE", True),
        ("prod", "SELECT", False),
        ("staging", "UPDATE", True),
        ("dev", "DELETE", False),
        ("test", "DROP", False),
        (None, "INSERT", True),          # 未知环境按 prod
    ]
    bad = []
    for env, stype, blocked in cases:
        got = p.require_workflow(env) and p.is_write_sql(stype)
        if got != blocked:
            bad.append(f"{env}/{stype} got={got} want={blocked}")
    check("D38 环境门禁判定 6 组合", not bad, "; ".join(bad))


# ══ 主入口 ═════════════════════════════════════════════════════════════
# ══ E. 表级 / 列级权限 ═════════════════════════════════════════════════

def test_scope_extract() -> None:
    """SQL 引用提取：认不出来的必须明说认不出来，不能假装没问题。"""
    from services import sql_scope as q

    print("\n── E1. 引用提取 ──")

    r = q.extract("SELECT id, name FROM orders WHERE id=1")
    eq("普通查询抽出表", r.tables, {"orders"})
    eq("普通查询抽出列", r.columns, {"id", "name"})
    check("普通查询不算 star", not r.has_star)
    check("普通查询可解析", not r.unparsed, r.reason)

    r = q.extract("SELECT * FROM orders")
    check("星号被标记", r.has_star)

    r = q.extract("SELECT count(*) FROM orders")
    check("count(*) 记 star", r.has_star)
    eq("count 不被当列名", r.columns, set())

    r = q.extract("SELECT count(id) FROM orders")
    eq("count(id) 抽出 id", r.columns, {"id"})
    check("count(id) 不记 star", not r.has_star)

    r = q.extract("SELECT upper(name) AS n FROM users")
    eq("函数内列被抽出、别名不算列", r.columns, {"name"})

    r = q.extract("SELECT o.id, o.amount FROM orders o JOIN users u ON u.id=o.uid")
    eq("JOIN 两表都被抽出", r.tables, {"orders", "users"})

    r = q.extract("SELECT id, name FROM orders, users")
    eq("逗号连表被抽出", r.tables, {"orders", "users"})

    r = q.extract("INSERT INTO orders (id, amount) VALUES (1,2)")
    eq("INSERT 抽出表", r.tables, {"orders"})
    eq("INSERT 抽出列", r.columns, {"id", "amount"})

    r = q.extract("INSERT INTO orders VALUES (1,2)")
    check("INSERT 无列清单记 star（影响所有列）", r.has_star)

    r = q.extract("UPDATE orders SET amount=1 WHERE id=2")
    eq("UPDATE 抽出 SET 列", r.columns, {"amount"})

    r = q.extract("DELETE FROM orders WHERE id=1")
    eq("DELETE 抽出表", r.tables, {"orders"})

    # 注释与字面量：最容易造出"幽灵表"的地方
    r = q.extract("SELECT id FROM orders WHERE note = 'from secret'")
    eq("字符串里的 from 不算表", r.tables, {"orders"})
    r = q.extract("-- from ghost\nSELECT id FROM orders")
    eq("行注释里的 from 不算表", r.tables, {"orders"})
    r = q.extract("/* from ghost */ SELECT id FROM orders")
    eq("块注释里的 from 不算表", r.tables, {"orders"})

    # 认不出来的：必须 unparsed，调用方据此拒绝
    r = q.extract("WITH t AS (SELECT 1) SELECT * FROM t")
    check("CTE 标为不可解析", r.unparsed, r.reason)
    r = q.extract("SELECT 1 UNION SELECT 2")
    check("UNION 标为不可解析", r.unparsed, r.reason)

    r = q.extract("SELECT db.orders.id FROM db.orders")
    check("三段式列名标为不可解析（宁严不松）", r.unparsed, r.reason)


def test_scope_decision() -> None:
    from services import sql_scope as q

    print("\n── E2. 范围判定 ──")

    scope = {"orders": ["id", "amount"], "users": "*"}

    def allows(sql: str, sc=scope) -> bool:
        return q.check_scope(sc, q.extract(sql)).allowed

    check("库级授权（None）全放行", q.check_scope(None, q.extract("SELECT * FROM any")).allowed)
    check("空授权拒绝一切表", not q.check_scope({}, q.extract("SELECT id FROM orders")).allowed)
    check("授权列内放行", allows("SELECT id FROM orders"))
    check("授权列内多列放行", allows("SELECT id, amount FROM orders"))
    check("越权列拒绝", not allows("SELECT id, secret FROM orders"))
    check("`SELECT *` 在列级授权下拒绝", not allows("SELECT * FROM orders"))
    check("全列表授权时 star 放行",
          allows("SELECT * FROM users"),
          q.check_scope(scope, q.extract("SELECT * FROM users")).reason)
    check("未授权表拒绝", not allows("SELECT id FROM payments"))
    check("多表联查遇列级限制时拒绝", not allows("SELECT o.id FROM orders o JOIN users u ON u.id=o.uid"))
    check("UPDATE 越权列拒绝", not allows("UPDATE orders SET secret=1"))
    check("DDL 在表级授权下拒绝", not allows("DROP TABLE orders"))
    check("CTE 在表级授权下拒绝", not allows("WITH t AS (SELECT 1) SELECT * FROM t"))
    check("不碰表的语句放行", allows("SELECT 1"))

    # 提示语要指明差哪一列，否则用户只能靠猜
    d = q.check_scope(scope, q.extract("SELECT id, secret FROM orders"))
    check("拒绝原因点名越权列", "secret" in d.reason, d.reason)
    d = q.check_scope(scope, q.extract("SELECT * FROM orders"))
    check("星号拒绝原因说明为什么", "SELECT *" in d.reason or "*" in d.reason, d.reason)


def test_scope_normalize() -> None:
    from services import sql_scope as q

    print("\n── E3. 范围归一化 ──")

    eq("数组写法 → 全列", q.normalize_scope(["Orders", "users"]),
       {"orders": "*", "users": "*"})
    eq("对象写法 → 逐表列清单", q.normalize_scope({"t": ["A", "b"]}), {"t": ["a", "b"]})
    eq("列给 * → 全列", q.normalize_scope({"t": "*"}), {"t": "*"})
    eq("None → None（库级）", q.normalize_scope(None), None)

    for bad, label in [
        ({"t": 123}, "列清单类型非法"),
        ({"t": []}, "列清单为空"),
        ({"": ["a"]}, "表名为空"),
        ("orders", "scope 是个字符串"),
    ]:
        try:
            q.normalize_scope(bad)
            check(f"{label} 应报错", False, repr(bad))
        except ValueError:
            check(f"{label} 报错而不是静默放行", True)


async def test_scope_db() -> None:
    """DB 层：授权合并、坏数据兜底、审批复制范围。"""
    from services import permission_service as ps
    from models.permission import UserInstanceAccess, InstancePermission

    print("\n── E4. 授权落库与合并 ──")

    async with AsyncSessionLocal() as db:
        u = User(username=f"{TAG}scope", email=f"{TAG}scope@example.com",
                 hashed_password="x", role="user")
        db.add(u)
        await db.commit()
        await db.refresh(u)
        # instance_id 有外键，必须用真实实例；数据隔离靠新建用户，
        # 清理时按 user_id 删，不会碰到别人的授权
        inst_id = (await db.execute(select(DbInstance.id).limit(1))).scalar_one()

        eq("无授权 → 空范围（拒绝一切表）",
           await ps.PermissionService.get_effective_scope(db, u.id, inst_id, "db1"), {})

        db.add(UserInstanceAccess(
            user_id=u.id, instance_id=inst_id, databases=json.dumps(["db1"]),
            permission_type="read", table_scope=json.dumps({"orders": ["id"]}),
            granted_by=u.id))
        await db.commit()
        eq("单条表级授权",
           await ps.PermissionService.get_effective_scope(db, u.id, inst_id, "db1"),
           {"orders": ["id"]})

        # 另一条授权 → 取并集（权限是累加的）
        db.add(UserInstanceAccess(
            user_id=u.id, instance_id=inst_id, databases=json.dumps(["db1"]),
            permission_type="read", table_scope=json.dumps({"orders": ["amount"], "users": "*"}),
            granted_by=u.id))
        await db.commit()
        merged = await ps.PermissionService.get_effective_scope(db, u.id, inst_id, "db1")
        eq("多条授权取并集（列合并）", merged["orders"], ["amount", "id"])
        eq("多条授权取并集（新增表）", merged["users"], "*")

        # 补一条库级授权 → 整体退化为"不限"
        db.add(UserInstanceAccess(
            user_id=u.id, instance_id=inst_id, databases=json.dumps(["db1"]),
            permission_type="read", table_scope=None, granted_by=u.id))
        await db.commit()
        eq("存在库级授权即视为不限",
           await ps.PermissionService.get_effective_scope(db, u.id, inst_id, "db1"), None)

        # 坏数据不能变成"全放行"
        eq("scope 存坏 → 空范围（收紧而非放开）",
           ps.PermissionService.parse_scope("{not json"), {})

        # 审批时把范围收紧
        perm = InstancePermission(
            user_id=u.id, instance_id=inst_id, databases=json.dumps(["db2"]),
            permission_type="read", reason="t", status="pending",
            table_scope=json.dumps({"orders": "*"}))
        db.add(perm)
        await db.commit()
        await db.refresh(perm)

        from schemas.permission import PermissionUpdate
        await ps.PermissionService.approve_permission(
            db, perm.id, u.id,
            PermissionUpdate(status="approved", table_scope={"orders": ["id"]}))
        await db.commit()

        access = (await db.execute(
            select(UserInstanceAccess).where(
                UserInstanceAccess.from_permission_id == perm.id)
        )).scalar_one()
        eq("审批人可把范围收紧", json.loads(access.table_scope), {"orders": ["id"]})

        # 端到端：走 service 判定
        d = await ps.PermissionService.check_sql_scope(db, u.id, inst_id, "db2", "SELECT id FROM orders")
        check("service 层：授权列可跑", d.allowed, d.reason)
        d = await ps.PermissionService.check_sql_scope(db, u.id, inst_id, "db2", "SELECT secret FROM orders")
        check("service 层：越权列被拒", not d.allowed, d.reason)

        # 清理
        await db.execute(delete(UserInstanceAccess).where(UserInstanceAccess.user_id == u.id))
        await db.execute(delete(InstancePermission).where(InstancePermission.user_id == u.id))
        await db.execute(delete(User).where(User.id == u.id))
        await db.commit()
        check("临时数据已清理", True)



# ── E5. 隐式读列（WHERE / ORDER BY / GROUP BY / HAVING / SET）─────


def test_scope_implicit() -> None:
    """E5. 条件与排序里的列也参与列判定。

    判据是「能不能反推取值」，不是「结果集里有没有」：
    `WHERE phone LIKE '138%'` 一行不返回也够逐位试号码，
    `ORDER BY salary` 能把敏感列按大小排出来。
    """
    from services import sql_scope as q

    print("\n── E5. 隐式读列 ──")

    # 提取：投影列与条件列分开记，报错时才能说清是哪一处越权
    r = q.extract("SELECT id FROM users WHERE phone LIKE '138%'")
    eq("WHERE 列进 filter_columns", r.filter_columns, {"phone": "WHERE"})
    eq("WHERE 列不混进投影列", r.columns, {"id"})

    eq("ORDER BY 列带出处", q.extract("SELECT id FROM users ORDER BY salary DESC").filter_columns,
       {"salary": "ORDER BY"})
    eq("GROUP BY 列带出处", q.extract("SELECT id FROM users GROUP BY status").filter_columns,
       {"status": "GROUP BY"})
    eq("SET 右值是读列", q.extract("UPDATE users SET mail = phone").filter_columns,
       {"phone": "SET"})
    eq("DELETE 的 WHERE 也是读列",
       q.extract("DELETE FROM users WHERE phone = '1'").filter_columns,
       {"phone": "WHERE"})
    eq("别名引用不算读列",
       q.extract("SELECT upper(name) n FROM users ORDER BY n").filter_columns, {})
    eq("裸别名不当成列",
       q.extract("SELECT upper(name) n FROM users").columns, {"name"})

    # 反面：关键词、时间单位、字面量都不能被当成列，否则正常查询会被误拒
    eq("IS NOT NULL 不产生列",
       q.extract("SELECT id FROM users WHERE flag IS NOT NULL").filter_columns,
       {"flag": "WHERE"})
    eq("INTERVAL 7 DAY 的 DAY 不是列",
       q.extract("SELECT id FROM users WHERE t > NOW() - INTERVAL 7 DAY").filter_columns,
       {"t": "WHERE"})
    eq("WHERE 里字面量中的 phone 不算列",
       q.extract("SELECT id FROM users WHERE note = 'where phone = 1'").filter_columns,
       {"note": "WHERE"})
    eq("函数参数里的列仍要判",
       q.extract("SELECT id FROM users WHERE json_extract(payload, '$.k') = 'v'")
       .filter_columns, {"payload": "WHERE"})

    # 判定：条件/排序列越权 → 拒绝
    scope = {"users": ["id", "email"]}

    def allows(sql: str, sc=scope) -> bool:
        return q.check_scope(sc, q.extract(sql)).allowed

    check("条件用授权列放行", allows("SELECT id FROM users WHERE id = 1"))
    check("WHERE 用未授权列拒绝", not allows("SELECT id FROM users WHERE phone LIKE '138%'"))
    check("ORDER BY 用未授权列拒绝", not allows("SELECT id FROM users ORDER BY phone"))
    check("GROUP BY 用未授权列拒绝", not allows("SELECT id FROM users GROUP BY phone"))
    check("SET 右值用未授权列拒绝", not allows("UPDATE users SET email = phone"))
    check("DELETE 的条件列也要授权", not allows("DELETE FROM users WHERE phone = '1'"))

    # 别名：ORDER BY / HAVING 可以引用别名（那几列已在投影里判过），WHERE 不行
    check("ORDER BY 别名放行", allows("SELECT email AS m FROM users ORDER BY m"))
    check("WHERE 里的别名按真实列算",
          not allows("SELECT email AS m FROM users WHERE m LIKE 'a%'"))

    # 库级 / 全列授权不受影响
    check("库级授权不看条件列", q.check_scope(None, q.extract(
        "SELECT id FROM users WHERE phone = '1'")).allowed)
    check("全列表授权不看条件列", allows("SELECT id FROM users WHERE phone = '1'",
                                   {"users": "*"}))

    # 拒绝原因要分清「投影越权」和「条件越权」，否则用户改 SELECT 列表也没用
    d = q.check_scope(scope, q.extract("SELECT id FROM users WHERE phone LIKE '1%'"))
    check("原因点名列与子句", "phone" in d.reason and "WHERE" in d.reason, d.reason)
    d = q.check_scope(scope, q.extract("SELECT secret FROM users WHERE phone = '1'"))
    check("投影与条件越权同时点名",
          "secret" in d.reason and "phone" in d.reason, d.reason)


# ── F. 行级过滤 ────────────────────────────────────────────────


def test_row_filter_rewrite() -> None:
    """F1. 谓词注入：位置、优先级、拒绝面。"""
    from services import sql_scope as ss

    print("\n── F1. 行过滤谓词注入 ──")
    F = {"orders": "tenant_id = 7"}

    eq("无 WHERE 时追加 WHERE",
       ss.apply_row_filters("SELECT id FROM orders", ss.extract("SELECT id FROM orders"), F).sql,
       "SELECT id FROM orders WHERE (tenant_id = 7)")
    eq("有 WHERE 时原条件整体加括号",
       ss.apply_row_filters("SELECT id FROM orders WHERE status = 'paid'",
                            ss.extract("SELECT id FROM orders WHERE status = 'paid'"), F).sql,
       "SELECT id FROM orders WHERE (status = 'paid') AND (tenant_id = 7)")
    # 这条最容易写错：不括号就是 a=1 OR (b=2 AND 过滤)，a=1 的行全漏
    eq("原条件含 OR 必须整体加括号",
       ss.apply_row_filters("SELECT id FROM orders WHERE a = 1 OR b = 2",
                            ss.extract("SELECT id FROM orders WHERE a = 1 OR b = 2"), F).sql,
       "SELECT id FROM orders WHERE (a = 1 OR b = 2) AND (tenant_id = 7)")
    eq("注入在 ORDER BY / LIMIT 之前",
       ss.apply_row_filters("SELECT id FROM orders WHERE id > 0 ORDER BY id LIMIT 10",
                            ss.extract("SELECT id FROM orders WHERE id > 0 ORDER BY id LIMIT 10"),
                            F).sql,
       "SELECT id FROM orders WHERE (id > 0) AND (tenant_id = 7) ORDER BY id LIMIT 10")
    eq("无 WHERE 但有 GROUP BY 也要插在前面",
       ss.apply_row_filters("SELECT id FROM orders GROUP BY id",
                            ss.extract("SELECT id FROM orders GROUP BY id"), F).sql,
       "SELECT id FROM orders WHERE (tenant_id = 7) GROUP BY id")
    eq("UPDATE 带 WHERE",
       ss.apply_row_filters("UPDATE orders SET amt = 1 WHERE id = 3",
                            ss.extract("UPDATE orders SET amt = 1 WHERE id = 3"), F).sql,
       "UPDATE orders SET amt = 1 WHERE (id = 3) AND (tenant_id = 7)")
    eq("UPDATE 无 WHERE（全表更新）",
       ss.apply_row_filters("UPDATE orders SET amt = 1",
                            ss.extract("UPDATE orders SET amt = 1"), F).sql,
       "UPDATE orders SET amt = 1 WHERE (tenant_id = 7)")
    eq("DELETE 带 LIMIT",
       ss.apply_row_filters("DELETE FROM orders WHERE id = 3 LIMIT 1",
                            ss.extract("DELETE FROM orders WHERE id = 3 LIMIT 1"), F).sql,
       "DELETE FROM orders WHERE (id = 3) AND (tenant_id = 7) LIMIT 1")

    # 语句里给表起了别名，而配置写了表名限定 → 跟着别名改写，
    # 否则拼进去就是 Unknown column 'orders.tenant_id'
    eq("过滤器表名限定跟随别名",
       ss.apply_row_filters("SELECT id FROM orders o WHERE o.id = 1",
                            ss.extract("SELECT id FROM orders o WHERE o.id = 1"),
                            {"orders": "orders.tenant_id = 7"}).sql,
       "SELECT id FROM orders o WHERE (o.id = 1) AND (o.tenant_id = 7)")

    # 拒绝面：都必须是"看不到数据"，不是"看到了不该看的"
    for sql, name in [
        ("SELECT * FROM (SELECT * FROM orders) x", "派生表"),
        ("SELECT id FROM orders o JOIN users u ON o.uid = u.id", "多表 JOIN"),
        ("SELECT (SELECT count(*) FROM orders) FROM orders", "标量子查询同名表"),
        ("SELECT id FROM orders WHERE id IN (SELECT id FROM orders)", "IN 子查询同名表"),
        ("INSERT INTO orders (id) VALUES (1)", "INSERT"),
        ("TRUNCATE TABLE orders", "DDL"),
        ("SELECT id FROM orders; SELECT 1", "多语句"),
        ("SELECT id FROM orders WHERE", "WHERE 空条件"),
    ]:
        r = ss.apply_row_filters(sql, ss.extract(sql), F)
        check(f"拒绝：{name}", bool(r.blocked), r.blocked or "没拒")

    # 不涉及被过滤表 / 不碰表的语句原样放行
    eq("查询未授权表时不注入",
       ss.apply_row_filters("SELECT * FROM users", ss.extract("SELECT * FROM users"), F).sql,
       "SELECT * FROM users")
    eq("SELECT 1 不注入",
       ss.apply_row_filters("SELECT 1", ss.extract("SELECT 1"), F).sql, "SELECT 1")

    # 通配符：所有被授权表都加
    eq("`*` 通配到具体表",
       ss.apply_row_filters("SELECT id FROM users", ss.extract("SELECT id FROM users"),
                            {"*": "tenant_id = 7"}).sql,
       "SELECT id FROM users WHERE (tenant_id = 7)")

    # 掩码必须保持长度，否则位置切片会切出半截语句
    raw = "SELECT * FROM orders WHERE note = 'from orders'"
    eq("掩码保持长度（位置切片前提）", len(ss.mask(raw)), len(raw))


def test_row_filter_validate() -> None:
    """F2. 过滤条件本身的校验：配置手滑不能把语句拆坏。"""
    from services import sql_scope as ss

    print("\n── F2. 过滤条件校验 / 归一化 ──")
    eq("合法条件直接通过", ss.validate_filter_expr("  tenant_id = 7 "), "tenant_id = 7")
    eq("函数与方法调用可用", ss.validate_filter_expr("tenant_id IN (1, 2)"),
       "tenant_id IN (1, 2)")
    for expr, name in [
        ("", "空串"),
        ("   ", "全空白"),
        ("a = 1; DROP TABLE x", "分号"),
        ("a = 1 -- x", "行注释"),
        ("a = 1 /* x */", "块注释"),
        ("a = 1 # x", "井号注释"),
        ("(a = 1", "左括号不配平"),
        ("a = 1)", "右括号多余"),
        ("a = 'x", "引号未闭合"),
        (123, "非字符串"),
    ]:
        try:
            ss.validate_filter_expr(expr)
            check(f"拒绝非法条件：{name}", False, "居然通过了")
        except ss.RowFilterError:
            check(f"拒绝非法条件：{name}", True)

    eq("None → None（不限行）", ss.normalize_row_filter(None), None)
    eq("`*` 保留通配", ss.normalize_row_filter({"*": "a = 1"}), {"*": "a = 1"})
    eq("表名归一化为小写", ss.normalize_row_filter({"Orders": "a = 1"}), {"orders": "a = 1"})
    try:
        ss.normalize_row_filter({"orders": ""})
        check("空条件报错（不能当不过滤）", False, "居然通过了")
    except ss.RowFilterError:
        check("空条件报错（不能当不过滤）", True)
    try:
        ss.normalize_row_filter(["a = 1"])
        check("非对象报错", False, "居然通过了")
    except ss.RowFilterError:
        check("非对象报错", True)


async def test_row_filter_db() -> None:
    """F3. 落库、合并（并集）、坏数据、service 端到端。"""
    from services import permission_service as ps
    from services import sql_scope as ss
    from models.permission import UserInstanceAccess

    print("\n── F3. 行过滤落库与合并 ──")
    async with AsyncSessionLocal() as db:
        u = User(username=f"{TAG}rowf", email=f"{TAG}rowf@example.com",
                 hashed_password="x", role="user")
        db.add(u)
        await db.commit()
        await db.refresh(u)
        inst_id = (await db.execute(select(DbInstance.id).limit(1))).scalar_one()

        db.add(UserInstanceAccess(
            user_id=u.id, instance_id=inst_id, databases=json.dumps(["db1"]),
            permission_type="read", table_scope=json.dumps({"orders": "*"}),
            row_filter=json.dumps({"orders": "tenant_id = 7"}), granted_by=u.id))
        await db.commit()
        eq("单条授权 → 该表过滤",
           await ps.PermissionService.get_effective_row_filters(
               db, u.id, inst_id, "db1", {"orders"}), {"orders": "tenant_id = 7"})
        eq("未授权的表不返回过滤",
           await ps.PermissionService.get_effective_row_filters(
               db, u.id, inst_id, "db1", {"users"}), {})

        # 再给一条「同表但不过滤」的授权 → 并集语义下该表恢复不限
        db.add(UserInstanceAccess(
            user_id=u.id, instance_id=inst_id, databases=json.dumps(["db1"]),
            permission_type="read", table_scope=json.dumps({"orders": "*"}),
            row_filter=None, granted_by=u.id))
        await db.commit()
        eq("存在同表不限行的授权 → 该表不再过滤",
           await ps.PermissionService.get_effective_row_filters(
               db, u.id, inst_id, "db1", {"orders"}), {})

        # 两条都有过滤 → OR 合并（并集），不是 AND
        async with AsyncSessionLocal() as db2:
            u2 = User(username=f"{TAG}rowf2", email=f"{TAG}rowf2@example.com",
                      hashed_password="x", role="user")
            db2.add(u2)
            await db2.commit()
            await db2.refresh(u2)
            for expr in ("tenant_id = 7", "tenant_id = 9"):
                db2.add(UserInstanceAccess(
                    user_id=u2.id, instance_id=inst_id, databases=json.dumps(["db1"]),
                    permission_type="read", table_scope=json.dumps({"orders": "*"}),
                    row_filter=json.dumps({"orders": expr}), granted_by=u2.id))
            await db2.commit()
            merged = await ps.PermissionService.get_effective_row_filters(
                db2, u2.id, inst_id, "db1", {"orders"})
            eq("两条过滤条件取 OR（并集）",
               merged.get("orders"), "(tenant_id = 7) OR (tenant_id = 9)")

            # 库级范围 + 通配过滤：租户隔离的常见写法，不能被 scope=None 短路
            db2.add(UserInstanceAccess(
                user_id=u2.id, instance_id=inst_id, databases=json.dumps(["db9"]),
                permission_type="read", table_scope=None,
                row_filter=json.dumps({"*": "tenant_id = 3"}), granted_by=u2.id))
            await db2.commit()
            eq("库级范围 + 通配过滤仍生效",
               (await ps.PermissionService.get_effective_row_filters(
                   db2, u2.id, inst_id, "db9", {"anything"})).get("anything"),
               "tenant_id = 3")
            d = await ps.PermissionService.check_and_rewrite(
                db2, u2.id, inst_id, "db9", "SELECT id FROM anything")
            check("check_and_rewrite 返回改写后的 SQL",
                  d.allowed and "tenant_id = 3" in d.sql, d.sql or d.reason)

            # 坏 JSON 必须抛错（收紧），不能当成「不过滤」
            try:
                ps.PermissionService.parse_row_filter("{not json")
                check("坏 JSON 抛错而不是放行", False, "居然返回了")
            except ss.RowFilterError:
                check("坏 JSON 抛错而不是放行", True)

            # service 端到端：SELECT 改写 / INSERT 拒绝
            db2.add(UserInstanceAccess(
                user_id=u2.id, instance_id=inst_id, databases=json.dumps(["db2"]),
                permission_type="read", table_scope=json.dumps({"orders": "*"}),
                row_filter=json.dumps({"orders": "tenant_id = 7"}), granted_by=u2.id))
            await db2.commit()
            ok_sel = await ps.PermissionService.check_and_rewrite(
                db2, u2.id, inst_id, "db2", "SELECT id FROM orders WHERE id = 1")
            eq("端到端：SELECT 注入谓词", ok_sel.sql,
               "SELECT id FROM orders WHERE (id = 1) AND (tenant_id = 7)")
            bad = await ps.PermissionService.check_and_rewrite(
                db2, u2.id, inst_id, "db2", "INSERT INTO orders (id) VALUES (1)")
            check("端到端：INSERT 被拒且带专属拒绝码",
                  not bad.allowed and bad.code == "ROW_FILTER_BLOCKED",
                  f"{bad.allowed} {bad.code} {bad.reason}")

            await db2.execute(delete(UserInstanceAccess).where(
                UserInstanceAccess.user_id.in_([u.id, u2.id])))
            await db2.execute(delete(User).where(User.id.in_([u.id, u2.id])))
            await db2.commit()
    print("✅ 行过滤临时数据已清理")



# ── G. 统一数据访问策略 ─────────────────────────────────────────


def _mk_policy(grants=None, rules=None, level="granted", role="user", db="db1"):
    from services import data_access_policy as dap
    return dap.DataAccessPolicy(
        user_id=1, username="tester", role=role, instance_id=1,
        database=db, level=level, grants=grants or [], mask_rules=rules or [],
    )


def _mk_grant(scope=None, row_filter=None, ptype="read", dbs=("db1",)):
    from services import data_access_policy as dap
    return dap.Grant(databases=set(dbs), permission_type=ptype,
                     scope=scope, row_filter=row_filter)


def _mk_rule(table, column, mask_type="PHONE", roles="admin"):
    from models.masking_rule import MaskingRule
    return MaskingRule(name=f"{table}.{column}", table_name=table,
                       column_name=column, mask_type=mask_type,
                       plaintext_roles=roles, enabled=1)


def test_policy_object() -> None:
    """G1. 一个对象答完：能不能读/写、能碰哪些表列行、该怎么判。"""
    from services import data_access_policy as dap

    print("\n── G1. 策略对象 ──")
    p = _mk_policy([_mk_grant(scope=None)])
    eq("库级授权 → scope 为 None", p.scope, None)
    check("库级授权可读", p.can_read)
    check("read 授权不可写", not p.can_write)
    eq("库级授权不限行", p.row_filters_for(["orders"]), {})

    p_read = _mk_policy([_mk_grant(scope={"orders": ["id"]})])
    eq("表级范围原样保留", p_read.scope, {"orders": ["id"]})
    check("允许取授权列", p_read.check("SELECT id FROM orders").allowed)
    bad = p_read.check("SELECT amount FROM orders")
    check("越权列被拒", not bad.allowed and bad.code == "SCOPE_DENIED", bad.reason)
    # 列级授权下 `SELECT *` 必须拒：无法证明不涉及受限列
    check("列级授权下 SELECT * 被拒", not p_read.check("SELECT * FROM orders").allowed)

    # `admin` 类型在界面上叫「管理」，旧实现只认 `write`，
    # 于是选了「管理」的用户反而写不了 —— 这条防止回归。
    check("write 授权可写", _mk_policy([_mk_grant(ptype="write")]).can_write)
    check("admin 类型授权可写", _mk_policy([_mk_grant(ptype="admin")]).can_write)

    merged = _mk_policy([
        _mk_grant(scope={"orders": ["id"]}),
        _mk_grant(scope={"users": "*"}),
        _mk_grant(scope={"orders": ["amount"]}),
    ])
    eq("多表授权并集", merged.scope, {"orders": ["amount", "id"], "users": "*"})
    eq("有一条库级 → 整体不限表",
       _mk_policy([_mk_grant(scope={"orders": ["id"]}), _mk_grant(scope=None)]).scope,
       None)

    none = _mk_policy([], level="none")
    check("无授权不可读", not none.can_read)
    try:
        none.require_read()
        check("无授权 require_read 抛 AccessDenied", False, "居然通过了")
    except dap.AccessDenied as e:
        check("无授权 require_read 抛 AccessDenied", e.code == "NO_ACCESS", e.code)

    adm = _mk_policy([], level="admin", role="admin")
    eq("管理员 scope 为 None", adm.scope, None)
    check("管理员可写", adm.can_write)
    eq("管理员不改写语句", adm.check("SELECT * FROM anything").sql,
       "SELECT * FROM anything")

    # 列权限 + 行过滤叠加：先证明能读这两列，再把行卡住
    both = _mk_policy([_mk_grant(
        scope={"orders": ["id", "tenant_id"]},
        row_filter={"orders": "tenant_id = 7"},
    )])
    d = both.check("SELECT id FROM orders")
    check("列权限与行过滤同时生效",
          d.allowed and d.sql == "SELECT id FROM orders WHERE (tenant_id = 7)",
          d.sql or d.reason)

    # 有一条授权不限行 → 这张表就不该被过滤（并集，不是交集）
    open_row = _mk_policy([
        _mk_grant(scope={"orders": "*"}, row_filter={"orders": "tenant_id = 7"}),
        _mk_grant(scope={"orders": "*"}, row_filter=None),
    ])
    eq("同表存在不限行授权 → 不过滤",
       open_row.row_filters_for(["orders"]), {})

    desc = both.describe()
    check("describe 含范围与行过滤",
          "orders" in desc and "tenant_id = 7" in desc, desc)
    summ = both.summary()
    check("summary 字段齐全",
          {"level", "level_label", "can_read", "can_write", "scope_text",
           "row_filters", "masked_columns", "describe"} <= set(summ),
          str(sorted(summ)))


def test_policy_masking() -> None:
    """G2. 脱敏与列权限联动，以及失败必须闭合。"""
    from services import data_access_policy as dap
    from services.masking_service import MaskingService

    print("\n── G2. 脱敏联动与失败闭合 ──")
    rule = _mk_rule("users", "phone", "PHONE")

    # 表感知：users.phone 的规则不该牵连 orders 里的同名列
    eq("同名列不同表不命中",
       MaskingService.masking_plan([rule], ["phone"], user_role="user",
                                   tables={"orders"}), {})
    check("命中被约束的表",
          len(MaskingService.masking_plan([rule], ["phone"], user_role="user",
                                          tables={"users"})) == 1)
    check("未知表时保守命中（宁多脱敏）",
          len(MaskingService.masking_plan([rule], ["phone"], user_role="user",
                                          tables=None)) == 1)
    eq("角色白名单可看明文",
       MaskingService.masking_plan([rule], ["phone"], user_role="admin",
                                   tables={"users"}), {})

    # 列级授权 + 脱敏：先证明这一列能读，再决定打码。
    # 顺序反了的话「脱敏」会掩盖越权：查询成功、用户以为只是看不到明文。
    p = _mk_policy([_mk_grant(scope={"users": ["id", "phone"]})], rules=[rule])
    denied = p.check("SELECT hashed_password FROM users")
    check("未授权列被拒（不是靠脱敏掩盖）", not denied.allowed, denied.reason)

    res = {"columns": ["id", "phone"], "rows": [[1, "13812345678"]]}
    out = p.mask(res, tables={"users"})
    eq("授权列被脱敏", out["rows"][0][1], "138****5678")
    eq("masked_columns 报出被脱敏列", out["masked_columns"], ["phone"])

    # 失败闭合：行比列短时无法保证覆盖，必须整次失败而不是返回明文
    ragged = {"columns": ["id", "phone"], "rows": [[1]]}
    try:
        p.mask(ragged, tables={"users"})
        check("脱敏覆盖不全必须抛错", False, "居然返回了明文")
    except dap.MaskingUnavailable as e:
        check("脱敏覆盖不全必须抛错", True, str(e)[:60])

    # 管理员在 plaintext_roles 里 → 原样返回，不报错也不算失败
    adm = _mk_policy([], rules=[rule], level="admin", role="admin")
    raw = {"columns": ["phone"], "rows": [["13812345678"]]}
    eq("管理员看明文", adm.mask(raw, tables={"users"})["rows"][0][0], "13812345678")
    eq("管理员不计入脱敏列", adm.masked_column_summary(), [])

    eq("无权访问时也不谎报脱敏列",
       _mk_policy([], rules=[rule], level="none").describe(), "无授权")


async def test_policy_db() -> None:
    """G3. resolve 落库：按库过滤、存坏数据的方向、管理员短路。"""
    from services import data_access_policy as dap
    from models.permission import UserInstanceAccess

    print("\n── G3. 策略解析落库 ──")
    async with AsyncSessionLocal() as db:
        u = User(username=f"{TAG}pol", email=f"{TAG}pol@example.com",
                 hashed_password="x", role="user")
        db.add(u)
        await db.commit()
        await db.refresh(u)
        inst_id = (await db.execute(select(DbInstance.id).limit(1))).scalar_one()

        db.add(UserInstanceAccess(
            user_id=u.id, instance_id=inst_id, databases=json.dumps(["db1"]),
            permission_type="read", table_scope=json.dumps({"orders": ["id"]}),
            row_filter=json.dumps({"orders": "tenant_id = 7"}), granted_by=u.id))
        db.add(UserInstanceAccess(
            user_id=u.id, instance_id=inst_id, databases=json.dumps(["db2"]),
            permission_type="read", table_scope=None, row_filter=None, granted_by=u.id))
        await db.commit()

        p1 = await dap.resolve(db, inst_id, "db1", user_id=u.id, role="user")
        eq("db1 表级范围", p1.scope, {"orders": ["id"]})
        eq("db1 行过滤", p1.row_filters_for(["orders"]), {"orders": "tenant_id = 7"})

        p2 = await dap.resolve(db, inst_id, "db2", user_id=u.id, role="user")
        eq("db2 库级授权 → 不限表列", p2.scope, None)
        check("db2 可读且不可写", p2.can_read and not p2.can_write)

        p3 = await dap.resolve(db, inst_id, "db3", user_id=u.id, role="user")
        eq("未授权库 → level none", p3.level, "none")
        check("未授权库不可读", not p3.can_read)

        p4 = await dap.resolve(db, inst_id, "db1", user_id=u.id, role="admin",
                               username="admin")
        eq("管理员不查授权表", p4.level, "admin")

        # 存坏了：scope 收到 {}（表更少），行过滤则抛错（不能当成不过滤）
        db.add(UserInstanceAccess(
            user_id=u.id, instance_id=inst_id, databases=json.dumps(["db4"]),
            permission_type="read", table_scope="{bad json", row_filter=None,
            granted_by=u.id))
        db.add(UserInstanceAccess(
            user_id=u.id, instance_id=inst_id, databases=json.dumps(["db5"]),
            permission_type="read", table_scope=None, row_filter="{bad json",
            granted_by=u.id))
        await db.commit()

        p_bad = await dap.resolve(db, inst_id, "db4", user_id=u.id, role="user")
        eq("坏 scope 收紧成空表", p_bad.scope, {})
        check("坏 scope 下查任何表都被拒",
              not p_bad.check("SELECT id FROM orders").allowed)

        try:
            await dap.resolve(db, inst_id, "db5", user_id=u.id, role="user")
            check("坏行过滤必须报错（不能当不过滤）", False, "居然通过了")
        except dap.sql_scope.RowFilterError:
            check("坏行过滤必须报错（不能当不过滤）", True)

        await db.execute(delete(UserInstanceAccess).where(
            UserInstanceAccess.user_id == u.id))
        await db.execute(delete(User).where(User.id == u.id))
        await db.commit()
    print("✅ 策略临时数据已清理")


async def main() -> int:
    print("── A. 纯函数 ──")
    test_env_normalize()
    test_required_levels()
    test_require_workflow()
    test_is_write()
    test_build_plan()

    print("\n── B. 审批引擎 ──")
    try:
        await test_approval_engine()
    except Exception as e:  # noqa: BLE001
        check("审批引擎", False, f"{type(e).__name__}: {e}"[:300])

    print("\n── C. API Token ──")
    try:
        await test_tokens()
    except Exception as e:  # noqa: BLE001
        check("API Token", False, f"{type(e).__name__}: {e}"[:300])

    print("\n── D. SSO ──")
    test_ldap()
    test_oidc_verify()
    test_group_role()
    try:
        await test_sso_map_user()
    except Exception as e:  # noqa: BLE001
        check("SSO 用户映射", False, f"{type(e).__name__}: {e}"[:300])
    try:
        await test_env_gate()
    except Exception as e:  # noqa: BLE001
        check("环境门禁", False, f"{type(e).__name__}: {e}"[:300])

    print("\n── E. 表级 / 列级权限 ──")
    try:
        test_scope_extract()
        test_scope_decision()
        test_scope_normalize()
        test_scope_implicit()
    except Exception as e:  # noqa: BLE001
        check("范围纯函数", False, f"{type(e).__name__}: {e}"[:300])
    try:
        await test_scope_db()
    except Exception as e:  # noqa: BLE001
        check("范围落库", False, f"{type(e).__name__}: {e}"[:300])

    print("\n── F. 行级过滤 ──")
    try:
        test_row_filter_rewrite()
        test_row_filter_validate()
    except Exception as e:  # noqa: BLE001
        check("行过滤纯函数", False, f"{type(e).__name__}: {e}"[:300])
    try:
        await test_row_filter_db()
    except Exception as e:  # noqa: BLE001
        check("行过滤落库", False, f"{type(e).__name__}: {e}"[:300])

    print("\n── G. 统一数据访问策略 ──")
    try:
        test_policy_object()
    except Exception as e:  # noqa: BLE001
        check("策略对象", False, f"{type(e).__name__}: {e}"[:300])
    try:
        test_policy_masking()
    except Exception as e:  # noqa: BLE001
        check("脱敏联动", False, f"{type(e).__name__}: {e}"[:300])
    try:
        await test_policy_db()
    except Exception as e:  # noqa: BLE001
        check("策略解析落库", False, f"{type(e).__name__}: {e}"[:300])

    ok = sum(1 for _, r in results if r)
    try:
        from db.database import engine
        await engine.dispose()
    except Exception:  # noqa: BLE001
        pass
    print(f"\n通过 {ok}/{len(results)}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
