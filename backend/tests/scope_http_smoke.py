#!/usr/bin/env python3
"""表/列/行权限的真实 HTTP 链路冒烟（不是单元测试，是端到端对账）。

单元测试证明判定逻辑正确，但证明不了「拦截真的接在查询路径上」——
本轮主线就是「有配置、没效果」。所以这里造真实用户，走真实登录、
真实 /query/execute 与 /query/export，逐条验预期。

三个阶段：
    阶段一  列级授权：授 users(id, username)，验越权列/star/CTE 被拒，
            以及 WHERE / ORDER BY / GROUP BY 里的越权列同样被拒（侧信道）
    阶段二  行级过滤：授 users(*) + `id = 1`，验结果条数真的被压到 1 行
    阶段三  统一策略：列权限 + 脱敏 + 生效策略端点，验「同一个对象说了算」
             （含导出与查询同口径、脱敏对 admin 的明文豁免、越权看他人策略被拒）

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
from models.instance import DbInstance  # noqa: F401  注册 db_instances，否则外键解析失败
from models.permission import InstancePermission, UserInstanceAccess
from models.user import User

BASE = "http://127.0.0.1:8000/api/v1"
INSTANCE_ID = 1          # localmysql / dbmanager
DBNAME = "dbmanager"
PASSWORD = "Smoke@123456"
ADMIN_PASSWORD = "Admin@123456"

SCOPE_USER = "scope_smoke"
ROWF_USER = "rowf_smoke"
#: 平台用户表现有 5 行，其中 admin 是 id=1 → 过滤到 1 行可当断言用
TENANT_FILTER = {"users": "id = 1"}

failures: list = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'OK  ' if ok else 'FAIL'} {name}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(f"{name} :: {detail}")


async def _purge(username: str) -> None:
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(User).where(User.username == username))).scalars().all()
        for u in rows:
            # 登录与查询都会写审计，audit_logs.user_id 有外键，先清掉才能删用户
            await db.execute(text("DELETE FROM audit_logs WHERE user_id = :u"), {"u": u.id})
            await db.execute(delete(UserInstanceAccess).where(UserInstanceAccess.user_id == u.id))
            await db.execute(delete(InstancePermission).where(InstancePermission.user_id == u.id))
            await db.delete(u)
        await db.commit()


async def prepare(username: str, table_scope, row_filter) -> int:
    """建用户 + 一条授权。可重复执行（先清同名用户）。"""
    await _purge(username)
    async with AsyncSessionLocal() as db:
        admin_id = (await db.execute(
            select(User.id).where(User.role == "admin").limit(1))).scalar()
        user = User(username=username, email=f"{username}@local.test",
                    hashed_password=get_password_hash(PASSWORD), role="user", is_active=True)
        db.add(user)
        await db.flush()
        db.add(UserInstanceAccess(
            user_id=user.id,
            instance_id=INSTANCE_ID,
            databases=json.dumps([DBNAME]),
            permission_type="read",
            table_scope=json.dumps(table_scope) if table_scope is not None else None,
            row_filter=json.dumps(row_filter) if row_filter is not None else None,
            granted_by=admin_id or user.id,
        ))
        await db.commit()
        return int(user.id)


async def login(c: httpx.AsyncClient, username: str, password: str = PASSWORD) -> dict:
    r = await c.post(f"{BASE}/auth/login", data={"username": username, "password": password})
    if r.status_code != 200:
        r = await c.post(f"{BASE}/auth/login",
                         json={"username": username, "password": password})
    if r.status_code != 200:
        raise AssertionError(f"{username} 登录失败 {r.status_code} {r.text[:200]}")
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _query(c, h, sql):
    return await c.post(f"{BASE}/query/execute", headers=h,
                        json={"connection_id": INSTANCE_ID, "database": DBNAME, "sql": sql})


# ── 阶段一：表 / 列级 ─────────────────────────────────────────

SCOPE_CASES = [
    ("SELECT * FROM users LIMIT 1", 403, "列级授权下 SELECT * 必须拒绝"),
    ("SELECT id, username FROM users LIMIT 1", 200, "授权列可查"),
    ("SELECT id, hashed_password FROM users LIMIT 1", 403, "越权列必须拒绝"),
    # 条件/排序里的列不进入结果集，但能反推取值，所以同样要授权
    ("SELECT id, username FROM users WHERE phone LIKE '138%'", 403, "WHERE 用越权列必须拒绝"),
    ("SELECT username FROM users ORDER BY phone", 403, "ORDER BY 用越权列必须拒绝"),
    ("SELECT username FROM users GROUP BY phone", 403, "GROUP BY 用越权列必须拒绝"),
    ("SELECT id, username FROM users WHERE id = 1", 200, "条件用授权列放行"),
    ("SELECT username AS u FROM users ORDER BY u LIMIT 1", 200, "ORDER BY 别名不算越权"),
    ("SELECT * FROM db_instances LIMIT 1", 403, "未授权表必须拒绝"),
    ("SELECT count(*) FROM users", 403, "count(*) 也算 star"),
    ("WITH t AS (SELECT id FROM users) SELECT * FROM t", 403, "CTE 无法静态判定，拒绝"),
    ("SELECT 1", 200, "不碰表的语句放行"),
    ("SELECT u.id FROM users u JOIN db_instances d ON 1=1", 403, "多表/联查拒绝"),
    ("UPDATE users SET username = username", 403, "read 权限不能写"),
]


async def phase_scope(c: httpx.AsyncClient) -> None:
    print("\n── 阶段一：表 / 列级授权（users(id, username)）──")
    await prepare(SCOPE_USER, {"users": ["id", "username"]}, None)
    try:
        h = await login(c, SCOPE_USER)
        for sql, expect, why in SCOPE_CASES:
            resp = await _query(c, h, sql)
            check(f"[{expect}] {why}", resp.status_code == expect,
                  f"{sql} → {resp.status_code} {resp.text[:120]}")

        resp = await _query(c, h, "SELECT id, hashed_password FROM users LIMIT 1")
        detail = resp.json().get("detail")
        check("拒绝原因结构化（code=SCOPE_DENIED）",
              isinstance(detail, dict) and detail.get("code") == "SCOPE_DENIED",
              resp.text[:150])

        # 条件越权的提示必须点名「在 WHERE 里」，否则用户改 SELECT 列表也没用
        resp = await _query(c, h, "SELECT id FROM users WHERE phone LIKE '138%'")
        msg = str((resp.json().get("detail") or {}).get("message")
                  if isinstance(resp.json().get("detail"), dict) else resp.text)
        check("条件越权的原因点名 WHERE", "WHERE" in msg and "phone" in msg, msg[:160])

        # 导出通道同样要拦，否则查询被拦、导出能拿
        resp = await c.post(f"{BASE}/query/export", headers=h,
                            json={"connection_id": INSTANCE_ID, "database": DBNAME,
                                  "sql": "SELECT * FROM users"})
        check("[403] 导出与查询同口径", resp.status_code == 403,
              f"{resp.status_code} {resp.text[:120]}")
    finally:
        await _purge(SCOPE_USER)


# ── 阶段二：行级过滤 ─────────────────────────────────────────

async def phase_row_filter(c: httpx.AsyncClient) -> None:
    print(f"\n── 阶段二：行级过滤（users(*) + {TENANT_FILTER['users']}）──")
    # 两张表都给，且只给 users 加行过滤 —— 这样「多表 JOIN」会走到行过滤
    # 的拒绝分支；只给一张表的话会先被范围判定拦下，测不到要测的东西。
    await prepare(ROWF_USER, {"users": "*", "db_instances": "*"}, TENANT_FILTER)
    try:
        h = await login(c, ROWF_USER)

        async def rows_of(sql):
            resp = await _query(c, h, sql)
            if resp.status_code != 200:
                return resp.status_code, None, resp
            return 200, resp.json().get("rows") or [], resp

        # 无 WHERE：注入
        code, rows, _ = await rows_of("SELECT id FROM users")
        check("无 WHERE 也被压到 1 行", code == 200 and len(rows) == 1, f"{code} {rows}")
        # 执行器把结果统一转成字符串，这里按字符串比
        check("拿到的正是被授权的那一行", bool(rows) and str(rows[0][0]) == "1", str(rows))

        # 带 WHERE：与用户条件 AND
        code, rows, _ = await rows_of("SELECT id FROM users WHERE 1=1")
        check("WHERE 1=1 仍只有 1 行", code == 200 and len(rows) == 1, f"{code} {rows}")

        # 用户自己加更窄的条件 → 0 行（说明不是只靠「用户没写条件」挡住的）
        code, rows, _ = await rows_of("SELECT id FROM users WHERE id = 2")
        check("查别人那行返回 0 行", code == 200 and len(rows) == 0, f"{code} {rows}")

        # 这条是关键：不把原条件整体加括号的话，`1=1 OR 1=1` 会把过滤吞掉
        code, rows, _ = await rows_of("SELECT id FROM users WHERE 1=1 OR 1=1")
        check("OR 优先级绕不过去（1=1 OR 1=1）", code == 200 and len(rows) == 1,
              f"{code} {rows}")

        # 显式 star 在「全列」授权下允许，但行过滤照旧生效
        code, rows, _ = await rows_of("SELECT * FROM users")
        check("SELECT * 全列授权放行且行过滤仍生效", code == 200 and len(rows) == 1,
              f"{code} {rows}")

        # 聚合也只覆盖授权行：count 应为 1 而不是 5
        code, rows, _ = await rows_of("SELECT count(*) FROM users")
        check("COUNT(*) 只统计授权行", code == 200 and bool(rows) and int(rows[0][0]) == 1,
              f"{code} {rows}")

        # 结果里要明说「这不是全部」，否则会被当成全量去做汇总
        _, _, resp = await rows_of("SELECT id FROM users")
        meta = resp.json().get("row_filters") or []
        check("响应带 row_filters 说明", bool(meta) and meta[0].get("table") == "users", str(meta))

        # 拒绝面：结构上无法安全注入的一律拒绝
        for sql, why in [
            ("SELECT id FROM users JOIN db_instances d ON 1=1", "多表 JOIN"),
            ("SELECT * FROM (SELECT * FROM users) x", "派生表"),
            ("SELECT (SELECT count(*) FROM users) FROM users", "标量子查询"),
            ("INSERT INTO users (id) VALUES (9999)", "INSERT 无法约束行"),
        ]:
            resp = await _query(c, h, sql)
            detail = resp.json().get("detail")
            code_ = detail.get("code") if isinstance(detail, dict) else None
            check(f"拒绝：{why}",
                  resp.status_code == 403 and code_ == "ROW_FILTER_BLOCKED",
                  f"{resp.status_code} {code_} {resp.text[:120]}")

        # 导出必须同样只有 1 行 —— 否则「查询被挡、导出全拿」
        resp = await c.post(f"{BASE}/query/export", headers=h,
                            json={"connection_id": INSTANCE_ID, "database": DBNAME,
                                  "sql": "SELECT id FROM users"})
        lines = [ln for ln in resp.text.splitlines() if ln.strip()] if resp.status_code == 200 else []
        check("导出同样只含授权行（表头 + 1 行）", resp.status_code == 200 and len(lines) == 2,
              f"{resp.status_code} lines={len(lines)} {resp.text[:120]}")
    finally:
        await _purge(ROWF_USER)



# ── 阶段三：统一数据访问策略（列权限 + 脱敏 + 策略端点）─────────

MASK_USER = "mask_smoke"
MASK_COLUMN = "email"
MASK_TYPE = "EMAIL"


async def _upsert_mask_rule() -> None:
    """给 users.email 建一条脱敏规则（幂等）。"""
    from models.masking_rule import MaskingRule
    async with AsyncSessionLocal() as db:
        await db.execute(text(
            "DELETE FROM masking_rules WHERE instance_id = :i AND table_name = 'users' "
            "AND column_name = :c"), {"i": INSTANCE_ID, "c": MASK_COLUMN})
        db.add(MaskingRule(
            name="smoke: users.email", instance_id=INSTANCE_ID,
            database_name=DBNAME, table_name="users", column_name=MASK_COLUMN,
            mask_type=MASK_TYPE, plaintext_roles="admin", enabled=1,
        ))
        await db.commit()


async def _drop_mask_rule() -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(text(
            "DELETE FROM masking_rules WHERE instance_id = :i AND table_name = 'users' "
            "AND column_name = :c"), {"i": INSTANCE_ID, "c": MASK_COLUMN})
        await db.commit()


async def phase_policy(c: httpx.AsyncClient) -> None:
    print("\n── 阶段三：统一策略（users(id, email) + 脱敏 email）──")
    await _upsert_mask_rule()
    uid = await prepare(MASK_USER, {"users": ["id", MASK_COLUMN]}, None)
    try:
        h = await login(c, MASK_USER)

        # 1) 授权列被脱敏
        resp = await _query(c, h, "SELECT id, email FROM users LIMIT 1")
        check("[200] 授权列可查", resp.status_code == 200, resp.text[:120])
        row = (resp.json().get("rows") or [[]])[0] if resp.status_code == 200 else []
        email = str(row[1]) if len(row) > 1 else ""
        check("email 已脱敏（形如 a***@x）", "***@" in email, email)
        check("响应报出被脱敏列",
              (resp.json().get("masked_columns") or []) == [MASK_COLUMN],
              str(resp.json().get("masked_columns")))

        # 2) 未授权列仍然被拒 —— 脱敏不能用来掩盖越权
        resp = await _query(c, h, "SELECT id, username FROM users LIMIT 1")
        detail = resp.json().get("detail")
        check("[403] 未授权列被拒（不靠脱敏掩盖）",
              resp.status_code == 403 and isinstance(detail, dict)
              and detail.get("code") == "SCOPE_DENIED",
              f"{resp.status_code} {resp.text[:120]}")

        # 3) 导出与查询同口径：CSV 里不能出现明文邮箱
        resp = await c.post(f"{BASE}/query/export", headers=h,
                            json={"connection_id": INSTANCE_ID, "database": DBNAME,
                                  "sql": "SELECT id, email FROM users"})
        body = resp.text if resp.status_code == 200 else ""
        check("导出同样被脱敏", resp.status_code == 200 and "***@" in body, body[:160])
        check("导出里没有明文 @ 地址（除脱敏形式）",
              all("***@" in ln or "@" not in ln for ln in body.splitlines() if ln.strip()),
              body[:160])

        # 4) 生效策略端点：一个对象说清「能看到什么」
        resp = await c.get(f"{BASE}/permissions/effective", headers=h,
                           params={"instance_id": INSTANCE_ID, "database": DBNAME})
        pol = resp.json() if resp.status_code == 200 else {}
        check("[200] 生效策略可查", resp.status_code == 200, resp.text[:160])
        check("级别为已授权", pol.get("level") == "granted", str(pol.get("level")))
        check("范围文本含 users 与 email",
              "users" in str(pol.get("scope_text")) and MASK_COLUMN in str(pol.get("scope_text")),
              str(pol.get("scope_text")))
        check("策略里列出被脱敏列",
              any(m.get("column") == MASK_COLUMN for m in pol.get("masked_columns") or []),
              str(pol.get("masked_columns")))
        check("只读不可写", pol.get("can_read") is True and pol.get("can_write") is False,
              f"{pol.get('can_read')}/{pol.get('can_write')}")

        # 5) 普通用户不能看别人的策略
        resp = await c.get(f"{BASE}/permissions/effective", headers=h,
                           params={"instance_id": INSTANCE_ID, "user_id": uid + 100000})
        check("[403] 不能查看他人策略", resp.status_code == 403, str(resp.status_code))

        # 6) 管理员看明文：同一条规则对 admin 不生效
        ha = await login(c, "admin", ADMIN_PASSWORD)
        resp = await _query(c, ha, "SELECT id, email FROM users LIMIT 1")
        row = (resp.json().get("rows") or [[]])[0] if resp.status_code == 200 else []
        admin_email = str(row[1]) if len(row) > 1 else ""
        check("管理员看明文（角色白名单）", resp.status_code == 200 and "***@" not in admin_email,
              f"{resp.status_code} {admin_email}")

        # 7) 管理员的生效策略认得出自己是管理员
        resp = await c.get(f"{BASE}/permissions/effective", headers=ha,
                           params={"instance_id": INSTANCE_ID, "database": DBNAME})
        pol = resp.json() if resp.status_code == 200 else {}
        check("管理员策略 level=admin", pol.get("level") == "admin", str(pol.get("level")))
        check("管理员不受表列限制", pol.get("scope") is None, str(pol.get("scope")))
    finally:
        await _purge(MASK_USER)
        await _drop_mask_rule()



async def run() -> int:
    """prepare / HTTP / cleanup 必须在同一个事件循环里：
    AsyncSessionLocal 的连接池绑定 loop，跨 asyncio.run 复用会报「attached to a different loop」。"""
    async with httpx.AsyncClient(timeout=30) as c:
        await phase_scope(c)
        await phase_row_filter(c)
        await phase_policy(c)

    print("\n" + "-" * 78)
    if failures:
        print(f"✗ {len(failures)} 项不符合预期")
        for f in failures:
            print("   ", f)
        return 1
    print("✓ 全部符合预期")
    return 0


if __name__ == "__main__":
    try:
        code = asyncio.run(run())
    finally:
        # 不 dispose 的话解释器退出时 aiomysql 会在已关闭的 loop 上析构连接，
        # 刷一屏 "Event loop is closed" 噪声，把真实结论埋掉。
        asyncio.run(engine.dispose())
    sys.exit(code)
