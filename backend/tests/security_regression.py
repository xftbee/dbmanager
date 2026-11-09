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

    print("\n" + "=" * 72)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print("  -", f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main_test()))
