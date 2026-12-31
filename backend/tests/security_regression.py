"""
安全修复回归测试（2026-11-03）

覆盖 P0/P1 全部修复点：
  P0-1 /query/export 只读限制
  P0-2 旧连接 IDOR / DESCRIBE 注入
  P0-3 read/write 权限生效
  P1   refresh 重放 / 知识库认证 / 巡检 IDOR / 实例越权 / probe SSRF / 告警跨实例
运行：
  cd backend && source venv/bin/activate && python tests/security_regression.py
"""
import asyncio
import os
import sys

os.environ["DEBUG"] = "false"          # 关掉 SQL echo，避免日志淹没有效输出
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.disable(logging.INFO)

import httpx
from httpx import ASGITransport

import main
from core.security import create_access_token

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name:52s} {detail[:90]}")


async def auth(c, username: str, password: str):
    r = await c.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text[:200]
    data = r.json()
    return {"Authorization": f"Bearer {data['access_token']}"}, data["refresh_token"]


async def main_test():
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app), base_url="http://t", timeout=60
    ) as c:
        admin_h, admin_refresh = await auth(c, "admin", "Admin@123456")
        user_h = {"Authorization": f"Bearer {create_access_token({'sub': '2'})}"}

        print("\n[1] 登录 / refresh 一次性使用")
        r = await c.post("/api/v1/auth/refresh", json={"refresh_token": admin_refresh})
        check("refresh 首次可用", r.status_code == 200, str(r.status_code))
        r2 = await c.post("/api/v1/auth/refresh", json={"refresh_token": admin_refresh})
        check("refresh 重放被拒", r2.status_code == 401, r2.text[:80])

        print("\n[2] SQL 注入（H-1 表信息 / H-2 归档）")
        r = await c.get("/api/v1/ops/1/ddl/table-info",
                        params={"database": "dbmanager", "table": "t` UNION SELECT password FROM mysql.user -- "},
                        headers=admin_h)
        check("table-info 注入拦截", r.status_code == 400, r.text[:70])
        r = await c.get("/api/v1/ops/1/ddl/table-info",
                        params={"database": "dbmanager", "table": "users"}, headers=admin_h)
        check("table-info 正常放行", r.status_code == 200, str(r.status_code))
        r = await c.post("/api/v1/ops/1/archive/preview",
                         json={"instance_id": 1, "source_database": "dbmanager", "source_table": "audit_logs",
                               "time_column": "created_at", "condition": "1=1 UNION SELECT password FROM mysql.user"},
                         headers=admin_h)
        check("归档条件注入拦截", r.status_code == 422, r.text[:70])

        print("\n[3] 导出接口只读限制（P0-1）")
        for sql, label, expect in [
            ("DROP TABLE users", "DROP", 400),
            ("SELECT 1; DROP TABLE users", "堆叠语句", 400),
            ("/*x*/ DELETE FROM users", "注释伪装", 400),
            ("SELECT 1 AS ok", "正常 SELECT", 200),
        ]:
            r = await c.post("/api/v1/query/export?format=json",
                             json={"connection_id": 1, "database": "dbmanager", "sql": sql},
                             headers=admin_h)
            check(f"export {label}", r.status_code == expect, f"{r.status_code} {r.text[:60]}")

        print("\n[4] 旧连接 IDOR（P0-2）")
        r = await c.post("/api/v1/connections",
                         json={"name": "sec-test-conn", "db_type": "mysql", "host": "127.0.0.1",
                               "port": 3306, "database": "dbmanager", "username": "root", "password": ""},
                         headers=admin_h)
        conn_id = r.json().get("id") if r.status_code in (200, 201) else None
        if conn_id:
            r = await c.get(f"/api/v1/connections/{conn_id}", headers=user_h)
            check("他人连接读取被拒", r.status_code == 403, str(r.status_code))
            r = await c.delete(f"/api/v1/connections/{conn_id}", headers=user_h)
            check("他人连接删除被拒", r.status_code == 403, str(r.status_code))
            r = await c.get(f"/api/v1/connections/{conn_id}/databases/dbmanager/tables/users%60%20--%20/schema",
                            headers=admin_h)
            check("表结构标识符注入拦截", r.status_code == 400, str(r.status_code))
            await c.delete(f"/api/v1/connections/{conn_id}", headers=admin_h)
        else:
            check("连接创建（前置）", False, r.text[:100])

        print("\n[5] read/write 权限（P0-3，testuser 对实例 1 仅 read）")
        r = await c.post("/api/v1/query/execute",
                         json={"connection_id": 1, "database": "dbmanager", "sql": "SELECT 1"},
                         headers=user_h)
        check("只读用户 SELECT 放行", r.status_code == 200, str(r.status_code))
        r = await c.post("/api/v1/query/execute",
                         json={"connection_id": 1, "database": "dbmanager",
                               "sql": "INSERT INTO audit_logs (id) VALUES (1)"},
                         headers=user_h)
        check("只读用户 INSERT 被拒", r.status_code == 403, f"{r.status_code} {r.text[:70]}")
        r = await c.post("/api/v1/query/export?format=json",
                         json={"connection_id": 1, "database": "dbmanager", "sql": "SELECT 1"},
                         headers=user_h)
        check("只读用户导出放行", r.status_code == 200, str(r.status_code))

        print("\n[6] 越权读取（实例 / 备份 / 监控 / 表空间 / 巡检）")
        r = await c.get("/api/v1/instances/1/databases", headers=user_h)
        check("自有权限实例库列表", r.status_code == 200, str(r.status_code))
        r = await c.get("/api/v1/instances/2/databases", headers=user_h)
        check("无权限实例库列表被拒", r.status_code == 403, str(r.status_code))
        r = await c.get("/api/v1/backup/files", params={"instance_id": 2}, headers=user_h)
        check("他人实例备份文件被拒", r.status_code == 403, str(r.status_code))
        r = await c.get("/api/v1/backup/files", params={"instance_id": 1}, headers=user_h)
        check("有权实例备份文件放行", r.status_code == 200, str(r.status_code))
        r = await c.get("/api/v1/monitor/diagnostics", params={"instance_id": 2}, headers=user_h)
        check("无权限实例诊断被拒", r.status_code == 403, str(r.status_code))
        r = await c.get("/api/v1/tablespace/analyze", params={"instance_id": 2}, headers=user_h)
        check("无权限实例表空间被拒", r.status_code == 403, str(r.status_code))
        r = await c.get("/api/v1/aiops/inspection/1", headers=user_h)
        check("全局巡检报告仅管理员", r.status_code == 403, str(r.status_code))
        r = await c.get("/api/v1/aiops/inspection/1/download", headers=user_h)
        check("巡检报告下载 IDOR 拦截", r.status_code == 403, str(r.status_code))

        print("\n[7] 知识库需登录 / probe 仅管理员")
        r = await c.get("/api/v1/knowledge/categories")
        check("知识库匿名访问被拒", r.status_code in (401, 403), str(r.status_code))
        r = await c.get("/api/v1/knowledge/categories", headers=user_h)
        check("知识库登录后可用", r.status_code == 200, str(r.status_code))
        r = await c.post("/api/v1/ai/probe",
                         json={"config": {"provider": "ollama", "base_url": "http://127.0.0.1:8000"}},
                         headers=user_h)
        check("普通用户 probe 被拒", r.status_code == 403, str(r.status_code))
        r = await c.post("/api/v1/ai/probe",
                         json={"config": {"provider": "ollama", "base_url": "http://127.0.0.1:8000", "model": "x"}},
                         headers=admin_h)
        body = r.json()
        ok = r.status_code == 200 and body.get("ok") is False and "端口" in (body.get("message") or "")
        check("probe 本机非 AI 端口被拦", ok, str(body)[:100])

        print("\n[8] 处置动作自审批（服务层）")
        from db.database import AsyncSessionLocal
        from models.ai import AIRemediationAction
        from models.user import User
        from services.remediation_service import RemediationService, RemediationError
        from sqlalchemy import select

        async with AsyncSessionLocal() as db:
            admin = (await db.execute(select(User).where(User.username == "admin"))).scalar_one()
            act = AIRemediationAction(
                instance_id=1, action_type="collect_stats", title="[回归测试] 自审批拦截",
                rationale="test", risk_level="low", status="suggested",
                created_by=admin.id,
            )
            db.add(act)
            await db.flush()
            act.status = "pending_approval"
            await db.flush()
            try:
                await RemediationService.approve(db, act.id, admin)
                check("自审批被拒", False, "未抛异常")
            except RemediationError as e:
                check("自审批被拒", "自己" in str(e), str(e))
            except Exception as e:  # noqa: BLE001
                check("自审批被拒", False, f"{type(e).__name__}: {e}")
            await db.rollback()

        print("\n[9] 告警查询必须限定实例")
        from services.aiops_tools import AITools, ToolContext, ToolError

        async with AsyncSessionLocal() as db:
            admin = (await db.execute(select(User).where(User.username == "admin"))).scalar_one()
            ctx = ToolContext(db, admin, None)
            res = await AITools.call(ctx, "list_recent_alerts", {"hours": 1})
            err = (res or {}).get("error") or ""
            check("无实例告警查询被拒", "instance_id" in str(err), str(res)[:80])

        print("\n[10] GitHub issue #10：API Token scope 全局强制")
        r = await c.post("/api/v1/users/me/tokens",
                         json={"name": "sec-read-token", "scopes": ["read"]}, headers=admin_h)
        check("签发 read token", r.status_code == 201, f"{r.status_code} {r.text[:80]}")
        tok_read, tok_read_id = (r.json()["token"], r.json()["id"]) if r.status_code == 201 else ("", None)
        hr = {"Authorization": f"Bearer {tok_read}"}
        r = await c.post("/api/v1/users", json={
            "username": "sec_token_should_not_exist", "email": "sec_tok@example.com",
            "password": "Admin@123456"}, headers=hr)
        check("read token 调写/管理接口被拒", r.status_code == 403 and "TOKEN_READONLY" in r.text,
              f"{r.status_code} {r.text[:80]}")
        r = await c.post("/api/v1/users/me/tokens", json={"name": "x"}, headers=hr)
        check("token 不能签发新 token", r.status_code == 403 and "TOKEN_CANNOT_MANAGE" in r.text,
              f"{r.status_code} {r.text[:80]}")
        r = await c.post("/api/v1/query/execute",
                         json={"connection_id": 1, "database": "dbmanager", "sql": "SELECT 1 AS ok"},
                         headers=hr)
        check("read token 仍可执行只读查询", r.status_code == 200, f"{r.status_code} {r.text[:80]}")

        r = await c.post("/api/v1/users/me/tokens",
                         json={"name": "sec-scoped-token", "scopes": {"read": True, "instance_ids": [1]}},
                         headers=admin_h)
        tok_scope, tok_scope_id = (r.json()["token"], r.json()["id"]) if r.status_code == 201 else ("", None)
        hs = {"Authorization": f"Bearer {tok_scope}"}
        r = await c.get("/api/v1/instances/1", headers=hs)
        check("限定实例 1 的 token 可读实例 1", r.status_code == 200, f"{r.status_code} {r.text[:60]}")
        r = await c.get("/api/v1/instances/2", headers=hs)
        check("限定实例 1 的 token 读实例 2 被拒",
              r.status_code == 403 and "TOKEN_INSTANCE_SCOPE" in r.text, f"{r.status_code} {r.text[:80]}")
        r = await c.post("/api/v1/query/export?format=json",
                         json={"connection_id": 1, "database": "dbmanager", "sql": "SELECT 1"},
                         headers=hs)
        check("限定实例 token 导出实例 1 放行", r.status_code == 200, f"{r.status_code} {r.text[:80]}")
        r = await c.post("/api/v1/query/export?format=json",
                         json={"connection_id": 2, "database": "dbmanager", "sql": "SELECT 1"},
                         headers=hs)
        check("限定实例 token 导出实例 2 被拒",
              r.status_code == 403 and "TOKEN_INSTANCE_SCOPE" in r.text, f"{r.status_code} {r.text[:80]}")
        for tid in (tok_read_id, tok_scope_id):
            if tid:
                await c.delete(f"/api/v1/users/me/tokens/{tid}", headers=admin_h)

        print("\n[11] GitHub issue #3/#4：实例元数据越权与枚举")
        r = await c.get("/api/v1/instances/with-databases", headers=user_h)
        ids = [x.get("id") for x in r.json()] if r.status_code == 200 else []
        check("with-databases 仅返回可见实例", r.status_code == 200 and 1 in ids and 2 not in ids,
              f"{r.status_code} ids={ids[:10]}")
        r = await c.post("/api/v1/instances/2/load-metadata", headers=user_h)
        check("无权限实例 load-metadata 被拒", r.status_code == 403, f"{r.status_code} {r.text[:60]}")
        r = await c.post("/api/v1/instances/1/load-metadata", headers=user_h)
        check("有权限实例 load-metadata 放行（或业务失败非越权）",
              r.status_code == 200, f"{r.status_code} {r.text[:60]}")

        print("\n[12] GitHub issue #5：连接测试 SSRF 与错误归类")
        r = await c.post("/api/v1/instances/test-new",
                         json={"name": "x", "db_type": "mysql", "host": "169.254.169.254",
                               "port": 80, "username": "x", "password": ""}, headers=admin_h)
        body = r.json() if r.status_code == 200 else {}
        check("管理员也不得测云元数据地址",
              body.get("success") is False and "元数据" in (body.get("message") or ""), str(body)[:80])
        r = await c.post("/api/v1/instances/test-new",
                         json={"name": "x", "db_type": "mysql", "host": "127.0.0.1",
                               "port": 3306, "username": "root", "password": ""}, headers=user_h)
        body = r.json() if r.status_code == 200 else {}
        check("普通用户不得测回环/内网地址",
              body.get("success") is False and ("公网" in (body.get("message") or "")
                                                or "内网" in (body.get("message") or "")),
              str(body)[:90])
        r = await c.post("/api/v1/instances", json={
            "name": "sec-ssrf", "db_type": "mysql", "host": "169.254.169.254", "port": 80},
            headers=admin_h)
        check("创建实例拦截元数据地址", r.status_code == 400, f"{r.status_code} {r.text[:60]}")
        r = await c.post("/api/v1/connections/test", json={
            "name": "x", "db_type": "mysql", "host": "169.254.169.254", "port": 80,
            "username": "x", "password": ""}, headers=admin_h)
        body = r.json() if r.status_code == 200 else {}
        check("connections/test 拦截元数据地址",
              body.get("success") is False and "元数据" in (body.get("message") or ""), str(body)[:80])
        r = await c.post("/api/v1/instances/test-new",
                         json={"name": "x", "db_type": "mysql", "host": "127.0.0.1",
                               "port": 3399, "username": "root", "password": ""}, headers=admin_h)
        body = r.json() if r.status_code == 200 else {}
        msg = body.get("message") or ""
        check("失败信息不回显底层异常原文",
              body.get("success") is False and "Can't connect" not in msg and "Errno" not in msg
              and "拒绝" in msg or "超时" in msg, msg[:90])

        print("\n[13] GitHub issue #6：ChatOps 只读校验与访问策略")
        from core.sql_safety import ensure_readonly_sql, SqlSafetyError
        bad_sqls = [
            ("SELECT * FROM t INTO OUTFILE '/tmp/x'", "写文件"),
            ("SELECT LOAD_FILE('/etc/passwd')", "LOAD_FILE"),
            ("SELECT * FROM t FOR UPDATE", "加锁读"),
            ("WITH x AS (SELECT 1) DELETE FROM t", "WITH 写操作"),
            ("SELECT SLEEP(5)", "SLEEP"),
        ]
        allowed_all = True
        for bad, label in bad_sqls:
            try:
                ensure_readonly_sql(bad)
                allowed_all = False
            except SqlSafetyError:
                pass
        check("ensure_readonly_sql 拦截五类绕过", allowed_all)
        try:
            ok = ensure_readonly_sql("SELECT 'delete' AS word, 1")
        except SqlSafetyError:
            ok = ""
        check("字符串字面量里的关键字不误伤", bool(ok))

        from services.chatops_service import ChatOpsService
        from db.database import AsyncSessionLocal
        from models.user import User as UserModel
        from sqlalchemy import select as sa_select
        async with AsyncSessionLocal() as db:
            admin_row = (await db.execute(sa_select(UserModel).where(UserModel.id == 1))).scalar_one()
            out = await ChatOpsService._cmd_sql(db, admin_row,
                                                "SELECT * FROM users INTO OUTFILE '/tmp/x'")
            check("ChatOps sql 拦截 INTO OUTFILE", "不允许写文件" in out, out[:70])
            out = await ChatOpsService._cmd_sql(db, admin_row,
                                                "WITH x AS (SELECT 1) DELETE FROM audit_logs")
            check("ChatOps sql 拦截可写 CTE", "写操作" in out, out[:70])
            out = await ChatOpsService._cmd_sql(db, admin_row, "SELECT 1 AS ok")
            check("ChatOps sql 正常只读查询可用", "ok" in out, out[:80])

        print("\n[14] GitHub issue #7：登出吊销 refresh / 限流落库")
        from services import login_guard, token_revocation
        async with AsyncSessionLocal() as db:
            key = "sec-regression-rate|user"
            await login_guard.clear_login_failures(db, key)
            for _ in range(5):
                await login_guard.record_login_failure(db, key)
                await db.commit()
            err = await login_guard.check_login_rate_limit(db, key)
            check("登录失败计数落库触发限流", bool(err) and "秒" in (err or ""), str(err))
            await login_guard.clear_login_failures(db, key)
            await db.commit()
            err2 = await login_guard.check_login_rate_limit(db, key)
            check("清除后限流解除", err2 is None, str(err2))

        # 登出吊销 refresh：用独立登录会话，避免影响前面用例的 admin_h
        r = await c.post("/api/v1/auth/login",
                         json={"username": "admin", "password": "Admin@123456"})
        sep = r.json()
        sep_h = {"Authorization": f"Bearer {sep['access_token']}"}
        r = await c.post("/api/v1/auth/logout", headers=sep_h)
        check("登出成功", r.status_code == 200, str(r.status_code))
        r = await c.post("/api/v1/auth/refresh", json={"refresh_token": sep["refresh_token"]})
        check("登出后 refresh token 失效", r.status_code == 401, f"{r.status_code} {r.text[:80]}")
        r = await c.get("/api/v1/users/me", headers=sep_h)
        check("登出后 access token 失效", r.status_code == 401, f"{r.status_code} {r.text[:80]}")

        print("\n[15] GitHub issue #8：OIDC state 绑定与一次性登录码")
        from services import sso_service
        from models.access import SsoAuthState, SsoLoginCode
        from sqlalchemy import delete as sa_delete
        async with AsyncSessionLocal() as db:
            state = "sec-state-" + os.urandom(6).hex()
            binding = "sec-bind-" + os.urandom(6).hex()
            await sso_service.put_state(db, state, {"provider_id": 999},
                                        binding=binding, provider_id=999)
            await db.commit()
            wrong = await sso_service.pop_state(db, state, binding="other")
            check("state Cookie 绑定不符被拒", wrong is None, str(wrong))
            got = await sso_service.pop_state(db, state, binding=binding)
            check("同浏览器绑定可消费 state", got == {"provider_id": 999}, str(got))
            replay = await sso_service.pop_state(db, state, binding=binding)
            check("state 一次性（重放拿不到）", replay is None, str(replay))

            code = await sso_service.issue_login_code(db, 1)
            await db.commit()
            uid = await sso_service.consume_login_code(db, code)
            await db.commit()
            check("一次性登录码可换取 user_id", uid == 1, str(uid))
            uid2 = await sso_service.consume_login_code(db, code)
            check("登录码重放被拒", uid2 is None, str(uid2))

            try:
                sso_service.validate_redirect_target("https://evil.example/steal")
                bad_redirect = False
            except ValueError:
                bad_redirect = True
            check("post_login_redirect 外部地址被拒", bad_redirect)
            try:
                ok_redirect = sso_service.validate_redirect_target("/workspace")
            except ValueError:
                ok_redirect = ""
            check("站内相对路径允许", ok_redirect == "/workspace", ok_redirect)

            await db.execute(sa_delete(SsoAuthState))
            await db.execute(sa_delete(SsoLoginCode))
            await db.commit()

        r = await c.get("/api/v1/sso/oidc/1/callback", params={"code": "x", "state": "y"})
        check("OIDC 回调无 state Cookie 被拒", r.status_code == 400 and "state" in r.text.lower(),
              f"{r.status_code} {r.text[:80]}")
        r = await c.post("/api/v1/sso/oidc/exchange", json={"login_code": "bogus"})
        check("无效一次性登录码被拒", r.status_code == 401, f"{r.status_code} {r.text[:80]}")

        print("\n[16] GitHub issue #2/#9：compose 密钥与仓库产物")
        from pathlib import Path
        repo = Path(__file__).resolve().parents[2]
        compose = (repo / "docker-compose.yml").read_text(encoding="utf-8")
        check("compose 无公开默认 SECRET_KEY",
              "change-this-in-production" not in compose and "${SECRET_KEY:?" in compose)
        check("compose 强制 ENCRYPTION_KEY 并修正 CORS 变量",
              "${ENCRYPTION_KEY:?" in compose and "BACKEND_CORS_ORIGINS" in compose
              and "CORS_ORIGINS=" not in compose)
        gi = (repo / ".gitignore").read_text(encoding="utf-8")
        check("gitignore 含运行时产物规则",
              "backend/db/*.db" in gi and "backend/logs/" in gi and "nohup.out" in gi)
        import subprocess
        env_bad = os.environ.copy()
        env_bad.update({"APP_ENV": "production",
                        "SECRET_KEY": "change-this-in-production-32chars-min",
                        "ENCRYPTION_KEY": ""})
        proc = subprocess.run(
            [sys.executable, "-c", "import sys; sys.path.insert(0, '.'); import core.config"],
            cwd=str(repo / "backend"), env=env_bad, capture_output=True, text=True, timeout=30)
        check("生产环境公开默认密钥拒绝启动",
              proc.returncode != 0 and "密钥配置不合规" in (proc.stderr + proc.stdout),
              f"rc={proc.returncode}")

    print("\n" + "=" * 72)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print("  -", f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main_test()))
