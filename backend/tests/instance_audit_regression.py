"""实例账号与参数只读巡检回归（issue #16）

覆盖：
    A 纯函数：MySQL / PG 参数基线（根值/枚举/布尔/未知）；账号基线
      （匿名账号 / 空密码 / 无过期策略 / 权限过大 / root 远程 / 锁定）；
      PG 账号（超级用户 / 无过期 / CREATEROLE）
    B 采集服务（打桩执行器）：只发 SELECT/SHOW；MySQL / PG 均可产出账号+参数+findings；
      响应结构不含密码；不支持的库类型明确提示；单维度失败不拖垮另一维度
    C HTTP 与权限：未授权 403；授权后可见；列表只含授权实例；基线定义接口；
      告警上报（权限 / 去重 / 重复调用跳过）
    D 并入巡检报告：报告含账号与参数基线章节及异常明细

测试数据统一 `__ia_` 前缀，跑完自清理。

运行：
    cd backend && source venv/bin/activate && python tests/instance_audit_regression.py
"""
import asyncio
import json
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
from models.ai import AIInspectionReport  # noqa: E402
from models.alert import AlertEvent  # noqa: E402
from models.instance import DbInstance  # noqa: E402
from models.permission import UserInstanceAccess  # noqa: E402
from models.user import User  # noqa: E402
from services import instance_audit_service as ias  # noqa: E402
from services.db_executor import MySQLExecutor, PostgreSQLExecutor  # noqa: E402
from services.inspection_service import InspectionService  # noqa: E402
from services.instance_service import InstanceService  # noqa: E402

TAG = "__ia_"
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
            await db.execute(delete(AlertEvent).where(
                AlertEvent.instance_id.in_(inst_ids)))
            await db.execute(delete(UserInstanceAccess).where(
                UserInstanceAccess.instance_id.in_(inst_ids)))
            await db.execute(delete(AIInspectionReport).where(
                AIInspectionReport.instance_id.in_(inst_ids)))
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


class _PatchExec:
    """同时替换 MySQL/PG 执行器：按 SQL 返回预置结果并记录 SQL。"""

    def __init__(self, mysql_rows=None, pg_rows=None, fail=None):
        self.mysql_rows = mysql_rows or {}
        self.pg_rows = pg_rows or {}
        self.fail = fail or set()
        self.sqls = []
        self._m = None
        self._p = None

    async def __aenter__(self):
        self._m = MySQLExecutor.execute_query
        self._p = PostgreSQLExecutor.execute_query
        outer = self

        async def fake_mysql(conn, password, database, sql, limit=1000):
            outer.sqls.append(("mysql", sql))
            for key in outer.fail:
                if key in sql:
                    raise Exception("permission denied")
            for key, rows in outer.mysql_rows.items():
                if key in sql:
                    return rows
            return {"columns": [], "rows": [], "total_rows": 0}

        async def fake_pg(conn, password, database, sql, limit=1000):
            outer.sqls.append(("pg", sql))
            for key in outer.fail:
                if key in sql:
                    raise Exception("permission denied")
            for key, rows in outer.pg_rows.items():
                if key in sql:
                    return rows
            return {"columns": [], "rows": [], "total_rows": 0}

        MySQLExecutor.execute_query = staticmethod(fake_mysql)
        PostgreSQLExecutor.execute_query = staticmethod(fake_pg)
        return self

    async def __aexit__(self, *exc):
        MySQLExecutor.execute_query = self._m
        PostgreSQLExecutor.execute_query = self._p


# ── A. 纯函数 ───────────────────────────────────────────────────────────
def test_pure():
    items, findings = ias.evaluate_mysql_parameters({
        "max_connections": "50", "binlog_format": "STATEMENT",
        "slow_query_log": "OFF", "long_query_time": "5",
        "local_infile": "ON", "log_bin": "ON",
        "require_secure_transport": "OFF", "default_password_lifetime": "0",
    })
    codes = {f["code"] for f in findings}
    check("MySQL 参数基线命中 max_connections", "param_max_connections" in codes, codes)
    check("MySQL 参数基线命中 binlog_format", "param_binlog_format" in codes, codes)
    check("MySQL 参数基线命中 slow_query_log", "param_slow_query_log" in codes, codes)
    check("MySQL 参数基线命中 long_query_time", "param_long_query_time" in codes, codes)
    check("MySQL 参数基线命中 local_infile", "param_local_infile" in codes, codes)
    check("require_secure_transport 只是 info 提示",
          any(f["code"] == "param_require_secure_transport" and f["level"] == "info"
              for f in findings), findings)
    eq("log_bin=ON 合规", any(f["code"] == "param_log_bin" for f in findings), False)
    eq("基线项数量（含未知项）", len(items) >= 6, True)

    items2, findings2 = ias.evaluate_mysql_parameters({
        "max_connections": "500", "binlog_format": "ROW", "log_bin": "ON",
        "slow_query_log": "ON", "long_query_time": "0.5", "local_infile": "OFF",
        "require_secure_transport": "ON", "default_password_lifetime": "90",
    })
    eq("全部合规无 finding", findings2, [])
    check("未知参数项状态 unknown", any(
        i["status"] == "unknown" for i in ias.evaluate_mysql_parameters({})[0]), True)

    p_items, p_find = ias.evaluate_pg_parameters({
        "max_connections": "80", "log_min_duration_statement": "-1",
        "logging_collector": "off", "ssl": "off", "password_encryption": "md5",
    })
    pcodes = {f["code"] for f in p_find}
    check("PG 参数命中 max_connections", "param_max_connections" in pcodes, pcodes)
    check("PG 参数命中 log_min_duration_statement", "param_log_min_duration_statement" in pcodes, pcodes)
    check("PG 参数命中 logging_collector", "param_logging_collector" in pcodes, pcodes)
    check("PG 参数命中 password_encryption", "param_password_encryption" in pcodes, pcodes)
    check("PG ssl 仅 info", any(f["code"] == "param_ssl" and f["level"] == "info"
                                for f in p_find), p_find)
    _, ok_find = ias.evaluate_pg_parameters({
        "max_connections": "200", "log_min_duration_statement": "500",
        "logging_collector": "on", "ssl": "on", "password_encryption": "scram-sha-256",
    })
    eq("PG 合规值无 finding", ok_find, [])

    # 账号基线（MySQL）
    acc_rows = [
        ["", "localhost", "N", "N", None, "mysql_native_password", 1],   # 匿名 + 空密码
        ["root", "%", "N", "N", None, "caching_sha2_password", 0],       # root 远程 + 无过期
        ["app", "%", "N", "N", "90", "caching_sha2_password", 0],        # 有生命周期，但权限过大
        ["report", "10.0.%", "Y", "N", None, "caching_sha2_password", 0],  # 锁定
    ]
    priv_rows = [
        ["'app'@'%'", "ALL PRIVILEGES"],
        ["'app'@'%'", "SELECT"],
        ["'root'@'%'", "ALL PRIVILEGES"],
    ]
    items, findings = ias.evaluate_mysql_accounts(acc_rows, priv_rows, "0")
    acodes = {(f["code"], f["target"]) for f in findings}
    check("匿名账号基线", ("anonymous_account", "@localhost") in acodes, acodes)
    check("空密码基线 critical",
          any(f["code"] == "empty_password" and f["level"] == "critical"
              for f in findings), findings)
    check("root 远程登录基线", ("root_remote", "root@%") in acodes, acodes)
    check("非 root 权限过大基线", ("privilege_excessive", "app@%") in acodes, acodes)
    check("root 不报权限过大", ("privilege_excessive", "root@%") not in acodes, acodes)
    check("有 password_lifetime 不报无过期策略",
          not any(f["code"] == "no_password_policy" and f["target"] == "app@%"
                  for f in findings), findings)
    check("未设置生命周期报无过期策略",
          any(f["code"] == "no_password_policy" and f["target"] == "root@%"
              for f in findings), findings)
    eq("锁定账号识别", [i["locked"] for i in items if i["user"] == "report"], [True])
    app_item = next(i for i in items if i["user"] == "app")
    check("权限摘要", "ALL PRIVILEGES" in app_item["privilege_summary"],
          app_item["privilege_summary"])

    # 全局默认生命周期>0 时不再逐账号报无过期
    _, f2 = ias.evaluate_mysql_accounts(
        [["u", "%", "N", "N", None, "caching_sha2_password", 0]], [], "90")
    eq("全局过期策略生效时不报无过期", f2, [])

    # PG 账号
    pg_rows = [
        ["postgres", True, True, True, True, None, -1],
        ["admin2", True, True, True, True, "2027-01-01", -1],
        ["app", False, True, False, True, "2027-01-01", 50],
        ["reader", False, False, False, True, None, 0],
    ]
    pitems, pfind = ias.evaluate_pg_accounts(pg_rows)
    targets = {(f["code"], f["target"], f["level"]) for f in pfind}
    check("PG 非 postgres 超级用户告警",
          ("privilege_excessive", "admin2", "high") in targets, targets)
    check("PG postgres 本身不报超级用户",
          ("privilege_excessive", "postgres", "high") not in targets, targets)
    check("PG CREATEROLE 告警", ("privilege_excessive", "app", "medium") in targets, targets)
    check("PG 无过期策略告警", ("no_password_policy", "postgres", "medium") in targets
          and ("no_password_policy", "reader", "medium") in targets, targets)
    check("PG 有 rolvaliduntil 不报无过期",
          not any(f["target"] == "app" and f["code"] == "no_password_policy"
                  for f in pfind), pfind)
    check("PG 权限摘要", next(i for i in pitems if i["user"] == "admin2")
          ["privilege_summary"].startswith("SUPERUSER"), pitems)


# ── B. 采集服务 ─────────────────────────────────────────────────────────
async def test_service():
    inst_mysql = SimpleNamespace(id=1, name="m", db_type="mysql", database="db",
                                 password_encrypted="")
    inst_pg = SimpleNamespace(id=2, name="p", db_type="postgresql", database="postgres",
                              password_encrypted="")
    inst_rd = SimpleNamespace(id=3, name="r", db_type="redis", database=None,
                              password_encrypted="")

    mysql_data = {
        "mysql.user": {"columns": ["user", "host", "account_locked", "password_expired",
                                   "password_lifetime", "plugin", "empty_password"],
                       "rows": [["root", "%", "N", "N", None, "caching_sha2_password", 0],
                                ["app", "%", "N", "N", "90", "caching_sha2_password", 0]]},
        "USER_PRIVILEGES": {"columns": ["grantee", "privilege_type"],
                            "rows": [["'app'@'%'", "ALL PRIVILEGES"]]},
        "SHOW VARIABLES": {"columns": ["Variable_name", "Value"],
                           "rows": [["max_connections", "50"], ["binlog_format", "STATEMENT"],
                                    ["slow_query_log", "OFF"], ["long_query_time", "5"],
                                    ["local_infile", "ON"], ["log_bin", "ON"],
                                    ["default_password_lifetime", "0"],
                                    ["require_secure_transport", "ON"]]},
    }
    pg_data = {
        "pg_roles": {"columns": ["rolname", "rolsuper", "rolcreaterole", "rolcreatedb",
                                 "rolcanlogin", "rolvaliduntil", "rolconnlimit"],
                     "rows": [["postgres", True, True, True, True, None, -1],
                              ["svc", True, True, True, True, "2027-01-01", -1]]},
        "pg_settings": {"columns": ["name", "setting"],
                        "rows": [["max_connections", "80"], ["log_min_duration_statement", "-1"],
                                 ["logging_collector", "off"], ["ssl", "on"],
                                 ["password_encryption", "md5"]]},
    }
    async with _PatchExec(mysql_rows=mysql_data, pg_rows=pg_data) as ex:
        res_m = await ias.inspect_instance(inst_mysql, password="SECRET_PW_9")
    mysql_sqls = [s for kind, s in ex.sqls if kind == "mysql"]
    check("MySQL 只发 SELECT/SHOW",
          all(s.strip().upper().startswith(("SELECT", "SHOW")) for s in mysql_sqls),
          mysql_sqls[:2])
    eq("MySQL 巡检支持", res_m["supported"], True)
    check("MySQL 账号与参数均可用",
          res_m["accounts"]["available"] and res_m["parameters"]["available"],
          (res_m["accounts"].get("error"), res_m["parameters"].get("error")))
    eq("MySQL 账号数", len(res_m["accounts"]["items"]), 2)
    m_codes = {f["code"] for f in res_m["findings"]}
    check("MySQL 产出账号基线", "root_remote" in m_codes and "privilege_excessive" in m_codes, m_codes)
    check("MySQL 产出参数基线", "param_binlog_format" in m_codes, m_codes)
    check("响应不含密码", "SECRET_PW_9" not in json.dumps(res_m, ensure_ascii=False), True)
    check("响应不含 authentication_string 字段",
          "authentication_string" not in json.dumps(res_m), True)
    eq("findings 汇总计数一致", res_m["summary"]["total"], len(res_m["findings"]))

    async with _PatchExec(pg_rows=pg_data) as ex:
        res_p = await ias.inspect_instance(inst_pg, password="SECRET_PW_9")
    pg_sqls = [s for kind, s in ex.sqls if kind == "pg"]
    check("PG 只发 SELECT", all(s.strip().upper().startswith("SELECT") for s in pg_sqls),
          pg_sqls[:1])
    eq("PG 巡检支持", res_p["supported"], True)
    check("PG 产出账号基线", any(f["code"] == "privilege_excessive" for f in res_p["findings"]),
          res_p["findings"])
    check("PG 产出参数基线", any(f["code"] == "param_password_encryption"
                                for f in res_p["findings"]), res_p["findings"])
    check("PG 响应不含密码", "SECRET_PW_9" not in json.dumps(res_p, ensure_ascii=False), True)

    # 单维度失败不拖垮另一维度
    async with _PatchExec(mysql_rows=mysql_data, fail={"mysql.user"}) as ex:
        res_f = await ias.inspect_instance(inst_mysql, password="x")
    eq("账号查询失败时账号维度不可用", res_f["accounts"]["available"], False)
    eq("账号查询失败时参数维度仍可用", res_f["parameters"]["available"], True)
    check("失败原因可读", "permission denied" in (res_f["accounts"].get("error") or ""),
          res_f["accounts"].get("error"))

    res_rd = await ias.inspect_instance(inst_rd, password="x")
    eq("不支持的库类型明确提示", res_rd["supported"], False)
    check("不支持原因提到类型", "redis" in (res_rd.get("reason") or ""), res_rd.get("reason"))

    b = ias.baselines()
    check("基线定义含 MySQL/PG 参数", "max_connections" in b["mysql"]["parameters"]
          and "max_connections" in b["postgresql"]["parameters"], b.keys())
    check("基线定义标明只读", b["readonly"] is True, b["readonly"])


async def main_async():
    print("═" * 78)
    print("实例账号与参数只读巡检回归（issue #16）")
    print("═" * 78)
    await _cleanup()
    try:
        test_pure()
        await test_service()

        async with AsyncSessionLocal() as db:
            admin = (await db.execute(
                select(User).where(User.role == "admin").limit(1))).scalars().first()
            owner = await _mk_user(db, "owner")
            other = await _mk_user(db, "other")
            inst1 = DbInstance(
                name=f"{TAG}inst_owner", db_type="mysql", host="127.0.0.1", port=3306,
                username="root", password_encrypted="", database="dbmanager",
                env="dev", created_by=owner.id, limit=200)
            inst2 = DbInstance(
                name=f"{TAG}inst_admin", db_type="postgresql", host="127.0.0.1", port=5432,
                username="postgres", password_encrypted="", database="postgres",
                env="dev", created_by=admin.id, limit=200)
            db.add_all([inst1, inst2])
            await db.flush()
            i1, i2 = inst1.id, inst2.id
            await db.commit()
            admin_h, owner_h, other_h = tok(admin), tok(owner), tok(other)

        mysql_data = {
            "mysql.user": {"rows": [["root", "%", "N", "N", None, "caching_sha2_password", 0]]},
            "USER_PRIVILEGES": {"rows": [["'root'@'%'", "ALL PRIVILEGES"]]},
            "SHOW VARIABLES": {"rows": [["max_connections", "50"], ["binlog_format", "ROW"],
                                        ["slow_query_log", "ON"], ["long_query_time", "0.5"],
                                        ["local_infile", "OFF"], ["log_bin", "ON"],
                                        ["default_password_lifetime", "0"],
                                        ["require_secure_transport", "ON"]]},
        }
        pg_data = {
            "pg_roles": {"rows": [["postgres", True, True, True, True, None, -1]]},
            "pg_settings": {"rows": [["max_connections", "200"],
                                     ["log_min_duration_statement", "500"],
                                     ["logging_collector", "on"], ["ssl", "on"],
                                     ["password_encryption", "scram-sha-256"]]},
        }
        client = httpx.AsyncClient(transport=ASGITransport(app=main.app),
                                   base_url="http://test", timeout=30.0)
        try:
            # 基线定义
            r = await client.get("/api/v1/instance-audit/baselines", headers=other_h)
            eq("基线定义接口 200", r.status_code, 200)
            check("基线含支持类型", "mysql" in r.json()["supported_db_types"], r.json().keys())

            # 未授权访问 403
            r = await client.get(f"/api/v1/instance-audit/{i2}", headers=other_h)
            eq("未授权实例详情 403", r.status_code, 403)
            r = await client.get(f"/api/v1/instance-audit/{i2}/accounts", headers=other_h)
            eq("未授权实例账号 403", r.status_code, 403)
            r = await client.get("/api/v1/instance-audit", headers=other_h)
            eq("未授权用户列表 200", r.status_code, 200)
            eq("未授权用户列表为空", r.json()["summary"]["instances"], 0)

            # 授权后可访问，且列表只含授权实例
            async with AsyncSessionLocal() as db:
                db.add(UserInstanceAccess(
                    user_id=other.id, instance_id=i1,
                    databases='["dbmanager"]', permission_type="read",
                    granted_by=admin.id))
                await db.commit()

            async with _PatchExec(mysql_rows=mysql_data, pg_rows=pg_data):
                r = await client.get("/api/v1/instance-audit", headers=other_h)
                eq("授权用户列表 200", r.status_code, 200)
                items = r.json()["items"]
                eq("列表只含授权实例", [x["instance_id"] for x in items], [i1])
                check("列表含 findings", items[0]["summary"]["total"] > 0,
                      items[0]["summary"])
                r = await client.get(f"/api/v1/instance-audit/{i1}", headers=other_h)
                eq("授权实例详情 200", r.status_code, 200)
                body = r.json()
                eq("详情带账号与参数", (len(body["accounts"]["items"]),
                                     len(body["parameters"]["items"])), (1, 7))
                r = await client.get(f"/api/v1/instance-audit/{i1}/accounts", headers=other_h)
                eq("账号视图 200", r.status_code, 200)
                check("账号视图含 root 远程 finding",
                      any(f["code"] == "root_remote" for f in r.json()["findings"]),
                      r.json()["findings"])
                r = await client.get(f"/api/v1/instance-audit/{i1}/parameters", headers=other_h)
                eq("参数视图 200", r.status_code, 200)
                check("参数视图含 max_connections finding",
                      any(f["code"] == "param_max_connections" for f in r.json()["findings"]),
                      r.json()["findings"])
                r = await client.get(f"/api/v1/instance-audit/{i2}", headers=admin_h)
                eq("管理员访问 PG 实例详情 200", r.status_code, 200)
                eq("PG 实例类型", r.json()["db_type"], "postgresql")
                r = await client.get("/api/v1/instance-audit", headers=admin_h)
                got_ids = {x["instance_id"] for x in r.json()["items"]}
                check("管理员列表含所有实例", {i1, i2} <= got_ids, got_ids)

                # 告警上报
                r = await client.post(f"/api/v1/instance-audit/{i1}/alerts", headers=other_h)
                eq("授权只读用户不能上报告警 403", r.status_code, 403)
                r = await client.post(f"/api/v1/instance-audit/{i1}/alerts", headers=owner_h)
                eq("创建者上报告警 200", r.status_code, 200)
                rep = r.json()
                check("创建告警事件", rep["created_count"] > 0
                      and rep["created_count"] == len(rep["created"]),
                      (rep["created_count"], rep["skipped_count"]))
                r2 = await client.post(f"/api/v1/instance-audit/{i1}/alerts", headers=owner_h)
                eq("重复上报全部去重跳过",
                   (r2.json()["created_count"], r2.json()["skipped_count"]),
                   (0, rep["created_count"]))
                async with AsyncSessionLocal() as db:
                    evs = list((await db.execute(
                        select(AlertEvent).where(AlertEvent.instance_id == i1))).scalars().all())
                check("告警事件 source=baseline",
                      evs and all(e.source == "baseline" for e in evs),
                      [(e.source, e.metric) for e in evs[:2]])
                check("告警级别映射 critical",
                      any(e.level == "critical" for e in evs),
                      [e.level for e in evs])

            # ── 并入巡检报告 ────────────────────────────────────────
            fake_audit = {
                "instance_id": i1, "instance_name": f"{TAG}inst_owner",
                "db_type": "mysql", "supported": True,
                "accounts": {"available": True, "items": [{"user": "root"}], "error": None},
                "parameters": {"available": True, "items": [{"name": "max_connections"}],
                               "error": None},
                "findings": [{"code": "root_remote", "category": "account",
                              "target": "root@%", "level": "high",
                              "message": "root 允许远程登录"}],
                "summary": {"critical": 0, "high": 1, "medium": 0, "warn": 0,
                            "info": 0, "total": 1},
            }
            orig_run = ias.run_with_timeout

            async def fake_run(inst, timeout=8.0):
                return fake_audit if int(inst.id) == int(i1) else dict(
                    fake_audit, instance_id=inst.id, instance_name=inst.name,
                    findings=[], summary={"critical": 0, "high": 0, "medium": 0,
                                          "warn": 0, "info": 0, "total": 0})

            ias.run_with_timeout = fake_run
            try:
                async with AsyncSessionLocal() as db:
                    report = await InspectionService.generate(
                        db, user=admin, instance_id=i1, trigger="manual",
                        use_ai=False, push=False)
                    await db.commit()
            finally:
                ias.run_with_timeout = orig_run
            check("巡检报告 stats 含账号参数审计汇总",
                  report["stats"]["audit"]["findings"] == 1,
                  report["stats"].get("audit"))
            check("巡检报告正文含账号与参数基线章节",
                  "账号与参数基线" in report["content"]
                  and "root 允许远程登录" in report["content"],
                  report["content"][:80])
            check("巡检报告建议提到基线异常",
                  "基线" in report["content"].split("## 六、建议")[-1],
                  report["content"][-160:])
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
