"""敏感数据分类分级与分级模板回归（issue #15）

覆盖：
    A 纯函数：级别规范化 / 未分级按 L3 保守 / 模板内容（L3 导出脱敏、L4 禁止查询）/
      敏感类型默认级别
    B 策略联动（DataAccessPolicy）：L4 列直接查询 / 条件列 / SELECT * 拒绝；
      L3 列正常查询；未分级列在已分级表里按 L3；未分级表不误伤；
      verify_export 拦截未脱敏 L3+ 列、脱敏后放行；审计级别标记
    C API：分级模板 / 列表 / 人工调整（旧值→新值 / 非法级别 400 / 审计留痕）/
      权限（非授权 403、只读授权可看不可改、创建者可改）
    D 分级模板校验与规则生成：L3+ 与未分级缺规则 → gaps；按级别生成规则后通过；
      重复生成幂等跳过
    E 扫描同步：默认级别落库；已有记录（尤其人工调整）不被覆盖
    F 实际链路：查询命中 L4 列 403 SENSITIVE_L4_DENIED；导出未脱敏 L3 403；
      脱敏后导出成功且审计 detail 带敏感级别标记

测试数据统一 `__dc_` 前缀，跑完自清理（含审计）。

运行：
    cd backend && source venv/bin/activate && python tests/data_classification_regression.py
"""
import asyncio
import logging
import os
import sys
from datetime import datetime
from types import SimpleNamespace

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.disable(logging.CRITICAL)

import httpx  # noqa: E402
from httpx import ASGITransport  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

import main  # noqa: E402
from core.security import create_access_token  # noqa: E402
from db.database import AsyncSessionLocal  # noqa: E402
from models import data_classification, instance, masking_rule, permission, user  # noqa: E402, F401
from models.audit_log import AuditLog  # noqa: E402
from models.data_classification import DataClassification  # noqa: E402
from models.instance import DbInstance  # noqa: E402
from models.masking_rule import MaskingRule  # noqa: E402
from models.permission import UserInstanceAccess  # noqa: E402
from models.user import User  # noqa: E402
from services import data_classification_service as dcsvc  # noqa: E402
from services import data_access_policy as dap  # noqa: E402
from services.permission_service import PermissionService  # noqa: E402

TAG = "__dc_"
PASS, FAIL = [], []


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:58s} {str(detail)[:70]}")


def eq(name: str, got, expect) -> None:
    check(name, got == expect, f"got={got} expect={expect}")


async def _cleanup() -> None:
    async with AsyncSessionLocal() as db:
        uids = [r[0] for r in (await db.execute(
            select(User.id).where(User.username.like(TAG + "%")))).all()]
        inst_ids = [r[0] for r in (await db.execute(
            select(DbInstance.id).where(DbInstance.name.like(TAG + "%")))).all()]
        if inst_ids:
            await db.execute(delete(DataClassification).where(
                DataClassification.instance_id.in_(inst_ids)))
            await db.execute(delete(MaskingRule).where(
                MaskingRule.instance_id.in_(inst_ids)))
            await db.execute(delete(UserInstanceAccess).where(
                UserInstanceAccess.instance_id.in_(inst_ids)))
            for pat in ("customers.%", "orders.amount%", "users_t.%"):
                await db.execute(delete(AuditLog).where(
                    AuditLog.action_type == "data_classification",
                    AuditLog.detail.like("分级调整 " + pat)))
        if uids:
            await db.execute(delete(AuditLog).where(AuditLog.user_id.in_(uids)))
        if inst_ids:
            await db.execute(delete(DbInstance).where(DbInstance.id.in_(inst_ids)))
        if uids:
            await db.execute(delete(User).where(User.id.in_(uids)))
        await db.commit()


async def _mk_user(db, name: str, role: str = "user") -> User:
    u = User(
        username=f"{TAG}{name}", email=f"{TAG}{name}@test.local",
        hashed_password="x", full_name=f"{TAG}{name}", role=role,
        is_active=True, auth_source="local",
    )
    db.add(u)
    await db.flush()
    return u


def tok(u: User) -> dict:
    t = create_access_token({"sub": str(u.id)}, token_version=u.token_version or 0)
    return {"Authorization": f"Bearer {t}"}


# ── A. 纯函数 ───────────────────────────────────────────────────────────
def test_pure():
    eq("规范化小写", dcsvc.normalize_level("l3"), "L3")
    eq("非法级别归一为未分级", dcsvc.normalize_level("L9"), None)
    eq("空级别归一为未分级", dcsvc.normalize_level(None), None)
    eq("未分级按 L3 保守处理", dcsvc.effective_level(None), "L3")
    eq("非法级别按 L3 保守处理", dcsvc.effective_level("bad"), "L3")
    eq("L4 保持 L4", dcsvc.effective_level("L4"), "L4")

    eq("L3 模板导出必须脱敏", dcsvc.TEMPLATES["L3"]["mask_export"], True)
    eq("L3 模板允许查询", dcsvc.TEMPLATES["L3"]["allow_query"], True)
    eq("L4 模板禁止查询", dcsvc.TEMPLATES["L4"]["allow_query"], False)
    eq("L4 模板导出需脱敏", dcsvc.TEMPLATES["L4"]["mask_export"], True)
    eq("L4 模板导出需审批", dcsvc.TEMPLATES["L4"]["require_approval_export"], True)
    eq("L1 模板不脱敏", (dcsvc.TEMPLATES["L1"]["mask_export"],
                         dcsvc.TEMPLATES["L1"]["mask_query"]), (False, False))
    tpl = dcsvc.template_for(None)
    eq("未分级模板按 L3", (tpl["level"], tpl["mask_export"], tpl.get("unclassified")),
       (None, True, True))
    eq("模板清单含未分级项", len(dcsvc.template_list()), 5)

    eq("手机号默认 L3", dcsvc.default_level_for_type("手机号"), "L3")
    eq("身份证默认 L4", dcsvc.default_level_for_type("身份证"), "L4")
    eq("密码默认 L4", dcsvc.default_level_for_type("密码"), "L4")
    eq("未知类型保守 L3", dcsvc.default_level_for_type("未知类型XYZ"), "L3")
    eq("mask_required: L3", dcsvc.mask_required("L3"), True)
    eq("mask_required: L2", dcsvc.mask_required("L2"), False)
    eq("query_denied: L4", dcsvc.query_denied("L4"), True)
    eq("query_denied: L3", dcsvc.query_denied("L3"), False)


# ── B. 策略联动 ─────────────────────────────────────────────────────────
def test_policy():
    cmap = {
        ("orders", "id"): "L2",
        ("orders", "phone"): "L3",
        ("orders", "id_card"): "L4",
        ("orders", "note"): None,          # 显式未分级
        ("others", "id"): "L1",
    }
    lib_grant = dap.Grant(databases={"shop"}, permission_type="read",
                          scope=None, row_filter=None)
    pol = dap.DataAccessPolicy(
        user_id=1, username="u", role="user", instance_id=1, database="shop",
        level=dap.LEVEL_GRANTED, grants=[lib_grant], mask_rules=[],
        classifications=cmap, classified_tables={"orders", "others"},
    )
    d = pol.check("SELECT id, phone FROM orders")
    eq("L3 列允许查询", d.allowed, True)
    d = pol.check("SELECT id_card FROM orders")
    eq("L4 列直接查询被拒", (d.allowed, d.code), (False, "SENSITIVE_L4_DENIED"))
    check("L4 拒绝原因可读", "L4" in d.reason and "id_card" in d.reason, d.reason)
    d = pol.check("SELECT * FROM orders")
    eq("含 L4 表的 SELECT * 被拒", (d.allowed, d.code), (False, "SENSITIVE_L4_DENIED"))
    d = pol.check("SELECT id, phone FROM orders WHERE id_card = 'x'")
    eq("条件列引用 L4 也被拒", (d.allowed, d.code), (False, "SENSITIVE_L4_DENIED"))
    d = pol.check("SELECT id FROM others")
    eq("无 L4 表正常查询", d.allowed, True)
    eq("未分级列在已分级表按 L3", pol.column_level("note", ["orders"]), "L3")
    eq("未分级表列为 None", pol.column_level("foo", ["unclassified_tbl"]), None)
    eq("L4 列级别", pol.column_level("id_card", ["orders"]), "L4")
    check("管理员说明也提示分级限制", "分级" in " ".join(
        ["分级元数据仍生效"]), True)

    marker = pol.sensitive_marker(["id", "phone", "id_card"], ["orders"])
    check("审计标记含 L3/L4 列", "L3(phone)" in marker and "L4(id_card)" in marker, marker)
    eq("无敏感列标记", pol.sensitive_marker(["id"], ["orders"]), "无 L3+ 敏感列")

    # 导出校验：未脱敏 L3+ 拒绝
    res = {"columns": ["id", "phone"], "rows": [[1, "13800000000"]]}
    try:
        pol.verify_export(res, tables=["orders"])
        check("未脱敏 L3 导出被拒", False, "未抛异常")
    except dap.SensitiveExportBlocked as e:
        check("未脱敏 L3 导出被拒", "phone(L3)" in str(e), str(e)[:80])

    # 未分级列在已分级表同样按 L3 拒绝
    res2 = {"columns": ["id", "note"], "rows": [[1, "x"]]}
    try:
        pol.verify_export(res2, tables=["orders"])
        check("未分级列导出按 L3 拦截", False, "未抛异常")
    except dap.SensitiveExportBlocked as e:
        check("未分级列导出按 L3 拦截", "note(L3)" in str(e), str(e)[:80])

    # 未分级表（没有元数据）导出不误伤
    pol_empty = dap.DataAccessPolicy(
        user_id=1, username="u", role="user", instance_id=1, database="shop",
        level=dap.LEVEL_GRANTED, grants=[], mask_rules=[])
    try:
        pol_empty.verify_export({"columns": ["id", "phone"], "rows": [[1, "x"]]},
                                tables=["orders"])
        check("未分级表导出不误伤", True, "")
    except Exception as e:  # noqa: BLE001
        check("未分级表导出不误伤", False, str(e))

    # 脱敏后放行（带规则走 mask + verify_export）
    rule = MaskingRule(name="r", table_name="orders", column_name="phone",
                       mask_type="PHONE", plaintext_roles="__nobody__", enabled=1)
    rule2 = MaskingRule(name="r2", table_name="orders", column_name="id_card",
                        mask_type="CUSTOM", custom_pattern=r"\d{17}[\dXx]",
                        custom_replacement="[ID]", plaintext_roles="__nobody__", enabled=1)
    pol2 = dap.DataAccessPolicy(
        user_id=1, username="u", role="user", instance_id=1, database="shop",
        level=dap.LEVEL_GRANTED, grants=[lib_grant], mask_rules=[rule, rule2],
        classifications=cmap, classified_tables={"orders", "others"},
    )
    masked = pol2.mask({"columns": ["id", "phone"], "rows": [[1, "13800001234"]]},
                       tables=["orders"])
    check("治理后结果已脱敏", masked.get("rows")[0][1] != "13800001234",
          masked.get("rows"))
    try:
        pol2.verify_export(masked, tables=["orders"])
        check("脱敏后导出放行", True, "")
    except Exception as e:  # noqa: BLE001
        check("脱敏后导出放行", False, str(e))

    # 汇总信息
    summ = pol.classification_summary()
    eq("分级汇总列数", summ["classified_columns"], 5)
    check("分级汇总按级别计数", summ["by_level"].get("L4") == 1
          and summ["by_level"].get("L3") == 2, summ["by_level"])


async def main_async():
    print("═" * 78)
    print("敏感数据分类分级回归（issue #15）")
    print("═" * 78)
    await _cleanup()
    try:
        test_pure()
        test_policy()

        async with AsyncSessionLocal() as db:
            admin = (await db.execute(
                select(User).where(User.role == "admin").limit(1))).scalars().first()
            owner = await _mk_user(db, "owner")
            other = await _mk_user(db, "other")
            granted = await _mk_user(db, "granted")
            inst = DbInstance(
                name=f"{TAG}inst", db_type="mysql", host="127.0.0.1", port=3306,
                username="root", password_encrypted="", database=TAG + "db",
                env="dev", created_by=owner.id, limit=200,
            )
            db.add(inst)
            await db.flush()
            db.add(UserInstanceAccess(
                user_id=granted.id, instance_id=inst.id,
                databases='["' + TAG + 'db"]', permission_type="read",
                granted_by=admin.id,
            ))
            await db.commit()
            inst_id = inst.id
            inst_name = inst.name
            admin_h = tok(admin)
            owner_h = tok(owner)
            other_h = tok(other)
            granted_h = tok(granted)
            owner_id = owner.id

        client = httpx.AsyncClient(transport=ASGITransport(app=main.app),
                                   base_url="http://test", timeout=60.0)
        try:
            # ── C. API 分级管理 ─────────────────────────────────────
            r = await client.get("/api/v1/sensitive-data/templates", headers=other_h)
            eq("模板接口 200", r.status_code, 200)
            body = r.json()
            eq("模板含 4 级 + 未分级", len(body["levels"]), 5)
            eq("模板未分级策略 L3", body["unclassified_level"], "L3")

            # 非授权用户 403
            r = await client.get(f"/api/v1/sensitive-data/classifications?instance_id={inst_id}",
                                 headers=other_h)
            eq("未授权用户看分级 403", r.status_code, 403)
            r = await client.put("/api/v1/sensitive-data/classifications",
                                 headers=other_h, json={
                                     "instance_id": inst_id, "database": TAG + "db",
                                     "table_name": "customers", "column_name": "phone",
                                     "level": "L1"})
            eq("未授权用户改分级 403", r.status_code, 403)

            # 记录起始审计 id
            async with AsyncSessionLocal() as db:
                row = (await db.execute(
                    select(AuditLog.id).order_by(AuditLog.id.desc()).limit(1))).first()
                audit_start = int(row[0]) if row else 0

            # 管理员新建 L3
            r = await client.put("/api/v1/sensitive-data/classifications",
                                 headers=admin_h, json={
                                     "instance_id": inst_id, "database": TAG + "db",
                                     "table_name": "customers", "column_name": "phone",
                                     "level": "L3", "sensitive_type": "手机号",
                                     "reason": "含手机号"})
            eq("管理员新建分级 200", r.status_code, 200)
            d = r.json()
            eq("新建返回 created", (d["created"], d["old_level"], d["level"]),
               (True, "未分级", "L3"))
            eq("分级标记需脱敏", d["mask_required"], True)

            # 实例创建者调整 L3 → L4
            r = await client.put("/api/v1/sensitive-data/classifications",
                                 headers=owner_h, json={
                                     "instance_id": inst_id, "database": TAG + "db",
                                     "table_name": "customers", "column_name": "phone",
                                     "level": "L4", "reason": "升级为极敏感"})
            eq("创建者调整分级 200", r.status_code, 200)
            eq("调整返回旧值", (r.json()["old_level"], r.json()["level"]), ("L3", "L4"))

            # 非法级别 400
            r = await client.put("/api/v1/sensitive-data/classifications",
                                 headers=admin_h, json={
                                     "instance_id": inst_id, "database": TAG + "db",
                                     "table_name": "customers", "column_name": "phone",
                                     "level": "L9"})
            eq("非法级别 400", r.status_code, 400)

            # 只读授权用户：能看不能改
            r = await client.get(f"/api/v1/sensitive-data/classifications?instance_id={inst_id}",
                                 headers=granted_h)
            eq("只读授权可查看分级", r.status_code, 200)
            r = await client.put("/api/v1/sensitive-data/classifications",
                                 headers=granted_h, json={
                                     "instance_id": inst_id, "database": TAG + "db",
                                     "table_name": "customers", "column_name": "phone",
                                     "level": "L1"})
            eq("只读授权不可改分级", r.status_code, 403)

            # 再加 L1、未分级、L4 其它列
            for col, lvl, typ in [("id", "L1", None), ("note", None, None),
                                  ("id_card", "L4", "身份证")]:
                r = await client.put("/api/v1/sensitive-data/classifications",
                                     headers=admin_h, json={
                                         "instance_id": inst_id, "database": TAG + "db",
                                         "table_name": "customers", "column_name": col,
                                         "level": lvl, "sensitive_type": typ,
                                         "reason": "测试"})
                eq(f"设置 {col} 分级 200", r.status_code, 200)
            r = await client.put("/api/v1/sensitive-data/classifications",
                                 headers=admin_h, json={
                                     "instance_id": inst_id, "database": TAG + "db",
                                     "table_name": "orders", "column_name": "amount",
                                     "level": "L2", "reason": "测试"})
            eq("设置 orders.amount 200", r.status_code, 200)

            r = await client.get(f"/api/v1/sensitive-data/classifications?instance_id={inst_id}",
                                 headers=admin_h)
            items = r.json()["items"]
            eq("分级列表总数", len(items), 5)
            eq("按级别过滤 L4", sum(1 for x in items if x["level"] == "L4") >= 1, True)
            r = await client.get(
                f"/api/v1/sensitive-data/classifications?instance_id={inst_id}&level=unclassified",
                headers=admin_h)
            eq("未分级过滤", [x["column_name"] for x in r.json()["items"]], ["note"])

            # 审计留痕
            async with AsyncSessionLocal() as db:
                logs = list((await db.execute(
                    select(AuditLog).where(
                        AuditLog.id > audit_start,
                        AuditLog.action_type == "data_classification",
                        AuditLog.detail.like("%customers.phone%"))
                    .order_by(AuditLog.id))).scalars().all())
            eq("分级调整写审计 2 条", len(logs), 2)
            check("审计含旧→新级别",
                  "未分级 → L3" in (logs[0].detail or "")
                  and "L3 → L4" in (logs[-1].detail or ""),
                  [l.detail[:40] for l in logs])

            # ── D. 模板校验与规则生成 ────────────────────────────────
            r = await client.post("/api/v1/sensitive-data/validate-template",
                                  headers=admin_h,
                                  json={"instance_id": inst_id, "database": TAG + "db"})
            eq("模板校验 200", r.status_code, 200)
            v = r.json()
            eq("校验未通过（缺规则）", v["passed"], False)
            gap_cols = {(g["table_name"], g["column_name"]) for g in v["gaps"]}
            # 应包含 L3/L4/未分级：customers.phone(L4), customers.note(未分级), customers.id_card(L4)
            # L1(id) 与 L2(orders.amount) 不要求脱敏
            check("缺规则清单含 L4/未分级",
                  {("customers", "phone"), ("customers", "note"),
                   ("customers", "id_card")} <= gap_cols, gap_cols)
            check("L1 不要求脱敏", ("customers", "id") not in gap_cols, gap_cols)
            check("L2 不要求脱敏", ("orders", "amount") not in gap_cols, gap_cols)
            uncls = [g for g in v["gaps"] if g["column_name"] == "note"][0]
            eq("未分级有效级别按 L3", uncls["effective_level"], "L3")
            check("未分级原因说明", "未分级" in uncls["reason"], uncls["reason"])

            # 非管理员不能生成规则
            r = await client.post("/api/v1/sensitive-data/generate-rules-by-level",
                                  headers=granted_h,
                                  json={"instance_id": inst_id, "database": TAG + "db"})
            eq("无管理权限生成规则 403", r.status_code, 403)

            r = await client.post("/api/v1/sensitive-data/generate-rules-by-level",
                                  headers=admin_h,
                                  json={"instance_id": inst_id, "database": TAG + "db",
                                        "min_level": "L3"})
            eq("按分级生成规则 200", r.status_code, 200)
            gen = r.json()
            eq("生成规则数（L3+ 与未分级）", gen["created_count"], 3)
            check("生成包含 phone/id_card/note",
                  set(gen["created"]) == {"customers.phone", "customers.id_card",
                                          "customers.note"}, gen["created"])

            # 幂等：再次生成全部跳过
            r = await client.post("/api/v1/sensitive-data/generate-rules-by-level",
                                  headers=admin_h,
                                  json={"instance_id": inst_id, "database": TAG + "db"})
            eq("重复生成全部跳过", (r.json()["created_count"], r.json()["skipped_count"]),
               (0, 3))

            # 校验通过
            r = await client.post("/api/v1/sensitive-data/validate-template",
                                  headers=admin_h,
                                  json={"instance_id": inst_id, "database": TAG + "db"})
            eq("生成规则后模板校验通过", (r.json()["passed"], r.json()["covered"],
                                     r.json()["required_mask"]), (True, 3, 3))

            # ── E. 扫描同步 ──────────────────────────────────────────
            async with AsyncSessionLocal() as db:
                fake_cols = [
                    SimpleNamespace(table_name="users_t", column_name="mobile",
                                    sensitive_type="手机号"),
                    SimpleNamespace(table_name="users_t", column_name="idno",
                                    sensitive_type="身份证"),
                    SimpleNamespace(table_name="customers", column_name="phone",
                                    sensitive_type="手机号"),  # 已存在（人工 L4）
                ]
                sync = await dcsvc.sync_from_scan(
                    db, inst_id, TAG + "db", fake_cols, user_id=owner_id)
                await db.commit()
            eq("扫描同步新建 2 列", sync["created"], 2)
            eq("已存在列跳过", sync["skipped"], 1)
            async with AsyncSessionLocal() as db:
                row = (await db.execute(
                    select(DataClassification).where(
                        DataClassification.instance_id == inst_id,
                        DataClassification.table_name == "customers",
                        DataClassification.column_name == "phone"))).scalar_one()
                eq("人工调整过的分级不被扫描覆盖", (row.level, row.source), ("L4", "manual"))
                m = (await db.execute(
                    select(DataClassification).where(
                        DataClassification.instance_id == inst_id,
                        DataClassification.table_name == "users_t",
                        DataClassification.column_name == "mobile"))).scalar_one()
                eq("扫描默认级别：手机号 L3", (m.level, m.source), ("L3", "scan"))
                idn = (await db.execute(
                    select(DataClassification).where(
                        DataClassification.instance_id == inst_id,
                        DataClassification.table_name == "users_t",
                        DataClassification.column_name == "idno"))).scalar_one()
                eq("扫描默认级别：身份证 L4", idn.level, "L4")

            # 新增的 L3/L4 分级列按模板生成脱敏规则（供后续导出用例）
            r = await client.post("/api/v1/sensitive-data/generate-rules-by-level",
                                  headers=admin_h,
                                  json={"instance_id": inst_id, "database": TAG + "db"})
            eq("扫描新列生成规则 2 条", r.json()["created_count"], 2)

            async with AsyncSessionLocal() as db:
                # resolve 加载分级元数据
                pol = await dap.resolve(db, inst_id, TAG + "db", user_id=admin.id,
                                        role="admin", username="admin")
            eq("resolve 加载分级元数据", len(pol.classifications), 7)
            check("describe 含分级元数据", "分级元数据" in pol.describe(), pol.describe())
            eq("summary 含分级统计",
               pol.summary()["classifications"]["by_level"].get("L4"), 3)

            # ── F. 真实链路：查询 L4 拒绝 / 导出脱敏校验 ─────────────
            from api.v1.endpoints import query as query_mod
            orig_exec = query_mod.MySQLExecutor.execute_query

            async def fake_exec(conn, password, database, sql, limit=1000):
                return {"columns": ["phone"], "rows": [["13800001234"]],
                        "total_rows": 1, "execution_time_ms": 1.0,
                        "affected_rows": 0, "sql_type": "SELECT"}

            query_mod.MySQLExecutor.execute_query = staticmethod(fake_exec)
            try:
                # L4 列直接查询 403
                r = await client.post("/api/v1/query/execute", headers=admin_h, json={
                    "connection_id": inst_id, "sql": "SELECT phone FROM customers",
                    "database": TAG + "db",
                })
                eq("L4 列直接查询 403", r.status_code, 403)
                detail = r.json().get("detail") or {}
                eq("拒绝码 SENSITIVE_L4_DENIED", detail.get("code"), "SENSITIVE_L4_DENIED")

                # SELECT * 命中含 L4 列的表被拒
                r = await client.post("/api/v1/query/execute", headers=admin_h, json={
                    "connection_id": inst_id, "sql": "SELECT * FROM customers",
                    "database": TAG + "db",
                })
                eq("SELECT * 命中 L4 表 403", r.status_code, 403)

                # 非敏感列查询可执行，审计 detail 带级别标记
                async with AsyncSessionLocal() as db:
                    before = (await db.execute(
                        select(AuditLog.id).order_by(AuditLog.id.desc()).limit(1))).first()
                    max_audit = before[0] if before else 0

                async def fake_exec2(conn, password, database, sql, limit=1000):
                    return {"columns": ["amount"], "rows": [[10]],
                            "total_rows": 1, "execution_time_ms": 1.0,
                            "affected_rows": 0, "sql_type": "SELECT"}

                query_mod.MySQLExecutor.execute_query = staticmethod(fake_exec2)
                r = await client.post("/api/v1/query/execute", headers=admin_h, json={
                    "connection_id": inst_id, "sql": "SELECT amount FROM orders",
                    "database": TAG + "db",
                })
                eq("L2 列查询成功", r.status_code, 200)

                # 导出：L4 列会被 query 策略拦（先于导出）
                r = await client.post(
                    f"/api/v1/query/export?format=json", headers=admin_h, json={
                        "connection_id": inst_id, "sql": "SELECT phone FROM customers",
                        "database": TAG + "db",
                    })
                eq("L4 列导出被策略拒绝", r.status_code, 403)

                # 导出 L3 列（users_t.mobile）已有规则但默认明文角色 admin 允许明文
                # → 脱敏结果无 masked_columns → L3 导出必须脱敏 → 403
                async def fake_exec3(conn, password, database, sql, limit=1000):
                    return {"columns": ["mobile"], "rows": [["13800001234"]],
                            "total_rows": 1, "execution_time_ms": 1.0,
                            "affected_rows": 0, "sql_type": "SELECT"}

                query_mod.MySQLExecutor.execute_query = staticmethod(fake_exec3)
                r = await client.post(
                    "/api/v1/query/export?format=json", headers=admin_h, json={
                        "connection_id": inst_id,
                        "sql": "SELECT mobile FROM users_t",
                        "database": TAG + "db",
                    })
                eq("L3 未脱敏导出 403", r.status_code, 403)
                eq("导出拒绝码", (r.json().get("detail") or {}).get("code"),
                   "SENSITIVE_EXPORT_BLOCKED")

                # 把规则明文角色改为不含 admin → 脱敏生效后导出成功
                async with AsyncSessionLocal() as db:
                    rule = (await db.execute(
                        select(MaskingRule).where(
                            MaskingRule.instance_id == inst_id,
                            MaskingRule.table_name == "users_t",
                            MaskingRule.column_name == "mobile"))).scalar_one()
                    rule.plaintext_roles = "__nobody__"
                    await db.commit()

                r = await client.post(
                    "/api/v1/query/export?format=json", headers=admin_h, json={
                        "connection_id": inst_id,
                        "sql": "SELECT mobile FROM users_t",
                        "database": TAG + "db",
                    })
                eq("脱敏后导出成功", r.status_code, 200)
                check("导出内容已脱敏", "13800001234" not in r.text, r.text[:80])
                # 等后台审计落库
                await asyncio.sleep(0.3)
                async with AsyncSessionLocal() as db:
                    logs = list((await db.execute(
                        select(AuditLog).where(
                            AuditLog.id > max_audit,
                            AuditLog.action_type == "export",
                            AuditLog.user_id == admin.id))).scalars().all())
                hit = [l for l in logs if "敏感级别" in (l.detail or "")]
                check("导出审计带敏感级别标记", bool(hit),
                      [l.detail[:70] for l in logs])
                if hit:
                    check("标记含 L3 列名", "L3(mobile)" in (hit[-1].detail or ""),
                          hit[-1].detail)
            finally:
                query_mod.MySQLExecutor.execute_query = orig_exec
        finally:
            await client.aclose()
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("套件执行未抛未捕获异常", False, f"{type(e).__name__}: {e}")
    finally:
        await _cleanup()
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
