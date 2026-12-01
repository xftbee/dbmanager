#!/usr/bin/env python3
"""表/列级权限的真实 HTTP 链路冒烟（不是单元测试，是端到端对账）。

单元测试证明 `check_scope` 判定正确，但证明不了「拦截真的接在查询路径上」——
本轮主线就是「有配置、没效果」。所以这里造一个真实用户，走真实登录、
真实 /query/execute，逐条验预期。

用法：后端已在 8000 跑着，然后
    cd backend && source venv/bin/activate && python tests/scope_http_smoke.py
退出码 0 = 全部符合预期。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx
from sqlalchemy import delete, select, text

from core.security import get_password_hash
from db.database import AsyncSessionLocal, engine
from models.permission import InstancePermission, UserInstanceAccess
from models.instance import DbInstance  # noqa: F401  注册 db_instances，否则外键解析失败
from models.user import User

BASE = "http://127.0.0.1:8000/api/v1"
USERNAME = "scope_smoke"
PASSWORD = "Smoke@123456"
INSTANCE_ID = 1          # localmysql / dbmanager
DBNAME = "dbmanager"
SCOPE = {"users": ["id", "username"]}

#: (SQL, 期望状态码, 说明)
CASES = [
    ("SELECT * FROM users LIMIT 1", 403, "列级授权下 SELECT * 必须拒绝"),
    ("SELECT id, username FROM users LIMIT 1", 200, "授权列可查"),
    ("SELECT id, hashed_password FROM users LIMIT 1", 403, "越权列必须拒绝"),
    ("SELECT * FROM db_instances LIMIT 1", 403, "未授权表必须拒绝"),
    ("SELECT count(*) FROM users", 403, "count(*) 也算 star"),
    ("WITH t AS (SELECT id FROM users) SELECT * FROM t", 403, "CTE 无法静态判定，拒绝"),
    ("SELECT 1", 200, "不碰表的语句放行"),
    ("SELECT u.id FROM users u JOIN db_instances d ON 1=1", 403, "多表/联查拒绝"),
    ("UPDATE users SET username = username", 403, "read 权限不能写"),
]


async def prepare() -> int:
    """建用户 + 授权，返回 user_id。已存在则先清掉（可重复执行）。"""
    async with AsyncSessionLocal() as db:
        old = (await db.execute(select(User).where(User.username == USERNAME))).scalars().all()
        for u in old:
            await db.execute(text("DELETE FROM audit_logs WHERE user_id = :u"), {"u": u.id})
            await db.execute(delete(UserInstanceAccess).where(UserInstanceAccess.user_id == u.id))
            await db.execute(delete(InstancePermission).where(InstancePermission.user_id == u.id))
            await db.delete(u)
        await db.flush()

        admin_id = (await db.execute(
            select(User.id).where(User.role == "admin").limit(1))).scalar()

        user = User(username=USERNAME, email=f"{USERNAME}@local.test",
                    hashed_password=get_password_hash(PASSWORD), role="user", is_active=True)
        db.add(user)
        await db.flush()

        db.add(UserInstanceAccess(
            user_id=user.id,
            instance_id=INSTANCE_ID,
            databases=json.dumps([DBNAME]),
            permission_type="read",
            table_scope=json.dumps(SCOPE),
            granted_by=admin_id or user.id,
        ))
        await db.commit()
        return int(user.id)


async def cleanup(uid: int) -> None:
    async with AsyncSessionLocal() as db:
        # 登录与查询都会写审计，audit_logs.user_id 有外键，先清掉才能删用户
        await db.execute(text("DELETE FROM audit_logs WHERE user_id = :u"), {"u": uid})
        await db.execute(delete(UserInstanceAccess).where(UserInstanceAccess.user_id == uid))
        await db.execute(delete(User).where(User.id == uid))
        await db.commit()


async def run() -> int:
    """prepare / HTTP / cleanup 必须在同一个事件循环里：
    AsyncSessionLocal 的连接池绑定 loop，跨 asyncio.run 复用会报「attached to a different loop」。"""
    uid = await prepare()
    failures = []
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{BASE}/auth/login",
                             data={"username": USERNAME, "password": PASSWORD})
            if r.status_code != 200:
                r = await c.post(f"{BASE}/auth/login",
                                 json={"username": USERNAME, "password": PASSWORD})
            assert r.status_code == 200, f"登录失败 {r.status_code} {r.text[:200]}"
            token = r.json()["access_token"]
            h = {"Authorization": f"Bearer {token}"}

            print(f"{'SQL':<58} {'期望':>4} {'实际':>4}  结论")
            print("-" * 88)
            for sql, expect, why in CASES:
                resp = await c.post(f"{BASE}/query/execute", headers=h,
                                    json={"connection_id": INSTANCE_ID, "database": DBNAME,
                                          "sql": sql})
                ok = resp.status_code == expect
                print(f"{sql[:56]:<58} {expect:>4} {resp.status_code:>4}  "
                      f"{'OK' if ok else 'FAIL'} {why}")
                if not ok:
                    failures.append((sql, expect, resp.status_code, resp.text[:200]))

            # 拒绝时前端要能显示原因，不能只有 403
            resp = await c.post(f"{BASE}/query/execute", headers=h,
                                json={"connection_id": INSTANCE_ID, "database": DBNAME,
                                      "sql": "SELECT id, hashed_password FROM users LIMIT 1"})
            detail = resp.json().get("detail")
            has_reason = isinstance(detail, dict) and detail.get("code") == "SCOPE_DENIED"
            print(f"{'拒绝原因结构化（code=SCOPE_DENIED）':<58} {'是':>4} "
                  f"{'是' if has_reason else '否':>4}  "
                  f"{'OK' if has_reason else 'FAIL'}")
            if not has_reason:
                failures.append(("reason", "dict", resp.text[:200], ""))

            # 导出通道同样要拦，否则查询被拦、导出能拿
            resp = await c.post(f"{BASE}/query/export", headers=h,
                                json={"connection_id": INSTANCE_ID, "database": DBNAME,
                                      "sql": "SELECT * FROM users", "format": "csv"})
            exp_ok = resp.status_code == 403
            print(f"{'导出 SELECT * FROM users':<58} {403:>4} {resp.status_code:>4}  "
                  f"{'OK' if exp_ok else 'FAIL'} 导出与查询同口径")
            if not exp_ok:
                failures.append(("export", 403, resp.status_code, resp.text[:200]))
    finally:
        await cleanup(uid)

    print("-" * 88)
    if failures:
        print(f"✗ {len(failures)} 项不符合预期")
        for f in failures:
            print("   ", f)
        return 1
    print(f"✓ 全部 {len(CASES) + 2} 项符合预期")
    return 0


if __name__ == "__main__":
    try:
        code = asyncio.run(run())
    finally:
        # 不 dispose 的话解释器退出时 aiomysql 会在已关闭的 loop 上析构连接，
        # 刷一屏 "Event loop is closed" 噪声，把真实结论埋掉。
        asyncio.run(engine.dispose())
    sys.exit(code)
