"""本地账号 TOTP 二次验证回归（issue #17）

覆盖：
    A 纯函数：RFC 6238 向量、窗口漂移、otpauth URI、备份码生成/哈希、二维码 SVG
    B 绑定流程：setup 返回密钥/二维码；密钥加密落库；错误码绑定被拒；
      bind 返回一次性备份码（明文不落库）；重复绑定拒绝
    C 登录第二因素：无码只返回 two_factor_required 不签发 token；错误码 401
      并计入 login_attempts；正确码通过；同窗口重放被拒；备份码一次性消费
      （重复使用被拒）；备份码重新生成后旧码全部失效
    D 解绑 / 管理员重置：错误码解绑被拒；正确码解绑；普通用户不能重置他人；
      管理员重置同时递增目标用户 token_version 使其旧会话失效；未知用户 404
    E 策略：管理员默认要求（登录响应 two_factor_setup_required）；
      严格模式未绑定被 403 + setup_token，凭票据完成绑定后可登录；
      绑定票据不能用于解绑；SSO 账号不启用本地 2FA
    F 限流：连续 5 次错误 TOTP 后触发 429（复用 login_attempts 口径）
    G 现有能力不回归：access/refresh 轮换与重放拒绝、登出 token_version 吊销；
      API Token 不能管理 2FA
    H 审计：2fa_setup / 2fa_bind / 2fa_unbind / 2fa_reset / 2fa_verify /
      2fa_backup_codes / login(pending|success) 明细齐全

测试用户统一 `__totp_` 前缀，跑完自清理（含测试产生的审计与 token）。

运行：
    cd backend && source venv/bin/activate && python tests/totp_regression.py
"""
import asyncio
import base64
import logging
import os
import re
import sys
import time

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
logging.disable(logging.CRITICAL)

import httpx  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

import main  # noqa: E402
from core.config import settings  # noqa: E402
from core.encryption import decrypt_password  # noqa: E402
from core.security import create_access_token, get_password_hash  # noqa: E402
from db.database import AsyncSessionLocal  # noqa: E402
from models import audit_log, access, user  # noqa: E402,F401
from models.access import ApiToken, LoginAttempt  # noqa: E402
from models.audit_log import AuditLog  # noqa: E402
from models.user import User  # noqa: E402
from models.user_totp import UserTOTP  # noqa: E402
from services import totp_service  # noqa: E402

TAG = "__totp_"
PASSWORD = "Passw0rd!aa"
PASS, FAIL = [], []


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:58s} {str(detail)[:70]}")


def eq(name: str, got, expect) -> None:
    check(name, got == expect, f"got={got!r} expect={expect!r}")


async def create_user(uid: str, role: str = "user", auth_source: str = "local",
                      password: str = PASSWORD) -> int:
    username = f"{TAG}{uid}"
    async with AsyncSessionLocal() as db:
        u = User(
            username=username,
            email=f"{username}@test.local",
            hashed_password=get_password_hash(password) if password else None,
            role=role,
            auth_source=auth_source,
            is_active=True,
            token_version=0,
        )
        db.add(u)
        await db.commit()
        await db.refresh(u)
        return u.id


async def get_audits(user_id: int):
    async with AsyncSessionLocal() as db:
        res = await db.execute(
            select(AuditLog).where(AuditLog.user_id == user_id).order_by(AuditLog.id)
        )
        return list(res.scalars().all())


async def get_totp_row(user_id: int):
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(UserTOTP).where(UserTOTP.user_id == user_id))
        return res.scalar_one_or_none()


async def attempt_rows(username: str):
    async with AsyncSessionLocal() as db:
        res = await db.execute(
            select(LoginAttempt).where(LoginAttempt.attempt_key.like(f"%|{username}"))
        )
        return list(res.scalars().all())


async def clear_attempts(username: str) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(delete(LoginAttempt).where(LoginAttempt.attempt_key.like(f"%|{username}")))
        await db.commit()


def wrong_code(secret: str) -> str:
    actual = totp_service.totp_code(secret)
    return "000000" if actual != "000000" else "111111"


def test_pure():
    print("\n[A] 纯函数：RFC 6238 / 窗口 / 备份码 / URI")
    secret = base64.b32encode(b"12345678901234567890").decode()
    # RFC 6238 附录 B（SHA1 向量，8 位）
    vectors = [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
    ]
    for ts, expected in vectors:
        eq(f"A1 RFC6238 t={ts}", totp_service.hotp(secret, ts // 30, digits=8), expected)
    eq("A2 6 位为 8 位尾 6 位", totp_service.totp_code(secret, 59, digits=8)[-6:],
       totp_service.totp_code(secret, 59, digits=6))
    eq("A3 6 位向量尾数", totp_service.totp_code(secret, 59, digits=6), "287082")

    ts = 1_700_000_000.0
    step = int(ts // 30)
    code = totp_service.totp_code(secret, ts)
    eq("A4 正确码返回匹配步号", totp_service.verify_totp(secret, code, ts), step)
    eq("A5 前一窗口仍可通过", totp_service.verify_totp(secret, code, ts + 30), step)
    eq("A6 后一窗口仍可通过", totp_service.verify_totp(secret, code, ts - 30), step)
    check("A7 超出窗口拒绝", totp_service.verify_totp(secret, code, ts + 90) is None)
    bad = "000000" if code != "000000" else "111111"
    check("A8 错误码拒绝", totp_service.verify_totp(secret, bad, ts) is None)
    check("A9 非数字拒绝", totp_service.verify_totp(secret, "abcdef", ts) is None)
    eq("A10 window=0 时相邻窗口拒绝", totp_service.verify_totp(secret, code, ts + 30, window=0), None)

    sec = totp_service.generate_secret()
    check("A11 密钥为 32 位 Base32", len(sec) == 32 and re.match(r"^[A-Z2-7]+$", sec) is not None, sec)
    check("A12 每次生成不同", totp_service.generate_secret() != totp_service.generate_secret())
    uri = totp_service.build_otpauth_uri("alice", sec, issuer="DBManager")
    check("A13 otpauth URI 格式",
          uri.startswith("otpauth://totp/DBManager:alice?") and f"secret={sec}" in uri
          and "digits=6" in uri and "period=30" in uri and "algorithm=SHA1" in uri, uri[:80])
    svg = totp_service.build_qr_svg(uri)
    check("A14 生成二维码 SVG", "<svg" in svg and len(svg) > 500, f"len={len(svg)}")

    codes = totp_service.generate_backup_codes(10)
    eq("A15 备份码数量", len(codes), 10)
    check("A16 备份码格式", all(re.match(r"^[A-Z2-9]{4}-[A-Z2-9]{4}$", c) for c in codes), codes[0])
    eq("A17 备份码不重复", len(set(codes)), 10)
    h = totp_service.hash_backup_code(codes[0])
    check("A18 备份码哈希不含明文", codes[0].replace("-", "") not in h, h[:24])
    check("A19 备份码校验忽略大小写与连字符",
          totp_service.verify_backup_hash(codes[0].replace("-", " ").lower(), h))
    check("A20 错误备份码校验失败", not totp_service.verify_backup_hash(codes[1], h))
    check("A21 同码不同 salt 哈希不同",
          totp_service.hash_backup_code(codes[0]) != totp_service.hash_backup_code(codes[0]))


async def main_test():
    u1 = await create_user("u1", role="user")
    u2 = await create_user("u2", role="user")
    u3 = await create_user("u3", role="user")
    u4 = await create_user("admin", role="admin")
    sso_id = await create_user("sso", role="admin", auth_source="ldap", password=None)
    u1_name, u2_name, u3_name, u4_name = f"{TAG}u1", f"{TAG}u2", f"{TAG}u3", f"{TAG}admin"
    created_ids = [u1, u2, u3, u4, sso_id]
    created_tokens = []

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://t", timeout=60
    ) as c:
        async def login(username, password=PASSWORD, totp_code=None, backup_code=None):
            body = {"username": username, "password": password}
            if totp_code is not None:
                body["totp_code"] = totp_code
            if backup_code is not None:
                body["backup_code"] = backup_code
            return await c.post("/api/v1/auth/login", json=body)

        def hdr(token):
            return {"Authorization": f"Bearer {token}"}

        # ── B. 绑定 ────────────────────────────────────────────────────
        print("\n[B] 绑定流程：setup / 加密落库 / bind / 备份码")
        r = await login(u1_name)
        eq("B1 普通用户未开 2FA 正常登录 200", r.status_code, 200)
        d = r.json()
        check("B2 未开 2FA 直接签发 token", bool(d.get("access_token")) and d["two_factor_required"] is False)
        check("B3 普通用户不要求绑定 2FA", d["two_factor_setup_required"] is False)
        u1_token = d["access_token"]

        r = await c.get("/api/v1/auth/2fa/status", headers=hdr(u1_token))
        eq("B4 状态查询 200", r.status_code, 200)
        st = r.json()
        check("B5 初始未开启且不强制", st["enabled"] is False and st["required"] is False
              and st["local_account"] is True, st)

        r = await c.post("/api/v1/auth/2fa/setup", headers=hdr(u1_token), json={})
        eq("B6 setup 200", r.status_code, 200)
        su = r.json()
        secret = su["secret"]
        check("B7 setup 返回密钥/URI/二维码",
              len(secret) == 32 and su["otpauth_uri"].startswith("otpauth://totp/")
              and "<svg" in su["qr_svg"], su["otpauth_uri"][:50])
        row = await get_totp_row(u1)
        check("B8 密钥加密落库", row is not None and row.secret_encrypted != secret
              and secret not in (row.secret_encrypted or ""), (row.secret_encrypted or "")[:20])
        eq("B9 落库密钥可解密回原值", decrypt_password(row.secret_encrypted), secret)
        check("B10 setup 阶段 enabled=False", row.enabled is False)

        r = await c.post("/api/v1/auth/2fa/bind", headers=hdr(u1_token),
                         json={"code": wrong_code(secret)})
        eq("B11 错误验证码绑定 400", r.status_code, 400)
        eq("B12 错误绑定错误码", (r.json().get("detail") or {}).get("code"), "TOTP_CODE_INVALID")
        row = await get_totp_row(u1)
        check("B13 绑定失败仍是未开启", row.enabled is False)

        r = await c.post("/api/v1/auth/2fa/bind", headers=hdr(u1_token),
                         json={"code": totp_service.totp_code(secret)})
        eq("B14 正确验证码绑定 200", r.status_code, 200)
        bd = r.json()
        backup_codes = bd.get("backup_codes") or []
        check("B15 返回 10 个一次性备份码", len(backup_codes) == 10
              and all(re.match(r"^[A-Z2-9]{4}-[A-Z2-9]{4}$", x) for x in backup_codes), len(backup_codes))
        row = await get_totp_row(u1)
        check("B16 绑定后 enabled=True", row.enabled is True)
        stored = row.backup_codes or ""
        check("B17 备份码只存哈希不含明文",
              backup_codes[0] not in stored and backup_codes[0].replace("-", "") not in stored
              and stored.count("$") == 10, stored[:40])

        r = await c.post("/api/v1/auth/2fa/setup", headers=hdr(u1_token), json={})
        eq("B18 已开启再 setup 409", r.status_code, 409)
        r = await c.post("/api/v1/auth/2fa/bind", headers=hdr(u1_token),
                         json={"code": totp_service.totp_code(secret)})
        eq("B19 已开启再 bind 409", r.status_code, 409)

        r = await c.get("/api/v1/auth/2fa/status", headers=hdr(u1_token))
        st = r.json()
        check("B20 状态显示已开启/剩余 10",
              st["enabled"] is True and st["backup_codes_remaining"] == 10
              and st["backup_codes_used"] == 0, st)

        # ── C. 登录第二因素 ────────────────────────────────────────────
        print("\n[C] 登录第二因素：challenge / 错误码 / 重放 / 备份码一次性")
        r = await login(u1_name)
        eq("C1 需第二因素时仍返回 200", r.status_code, 200)
        d = r.json()
        check("C2 无验证码不签发 token",
              d.get("access_token") is None and d.get("refresh_token") is None
              and d.get("user") is None, d)
        check("C3 two_factor_required=True 且列出方式",
              d["two_factor_required"] is True
              and set(d["two_factor_methods"]) == {"totp", "backup_code"}, d)

        r = await login(u1_name, totp_code=wrong_code(secret))
        eq("C4 错误 TOTP 401", r.status_code, 401)
        eq("C5 错误 TOTP 错误码", (r.json().get("detail") or {}).get("code"), "TOTP_INVALID")
        rows = await attempt_rows(u1_name)
        check("C6 失败计入 login_attempts", len(rows) == 1 and int(rows[0].count) == 1,
              [(x.count) for x in rows])

        code_now = totp_service.totp_code(secret)
        r = await login(u1_name, totp_code=code_now)
        eq("C7 正确 TOTP 登录 200", r.status_code, 200)
        d = r.json()
        check("C8 正确 TOTP 签发 token", bool(d.get("access_token")) and bool(d.get("refresh_token")))
        check("C9 成功登录清除失败计数", len(await attempt_rows(u1_name)) == 0)
        u1_token = d["access_token"]

        r = await login(u1_name, totp_code=code_now)
        eq("C10 同码立即重放 401", r.status_code, 401)
        msg = (r.json().get("detail") or {}).get("message", "")
        check("C11 重放拒绝原因明确", "已被使用" in msg, msg)

        r = await login(u1_name, backup_code=backup_codes[0])
        eq("C12 备份码登录 200", r.status_code, 200)
        d = r.json()
        check("C13 备份码登录签发 token", bool(d.get("access_token")))
        r = await c.get("/api/v1/auth/2fa/status", headers=hdr(d["access_token"]))
        st = r.json()
        check("C14 备份码消费后剩余 9/已用 1",
              st["backup_codes_remaining"] == 9 and st["backup_codes_used"] == 1, st)

        r = await login(u1_name, backup_code=backup_codes[0])
        eq("C15 同一备份码复用 401", r.status_code, 401)
        eq("C16 备份码复用错误码", (r.json().get("detail") or {}).get("code"), "TOTP_INVALID")

        # 备份码忽略大小写/连字符
        messy = backup_codes[1].replace("-", " ").lower()
        r = await login(u1_name, backup_code=messy)
        eq("C17 备份码忽略大小写与连字符 200", r.status_code, 200)
        u1_token = r.json()["access_token"]

        # 重新生成备份码：旧码全部失效
        r = await c.post("/api/v1/auth/2fa/backup-codes/regenerate", headers=hdr(u1_token),
                         json={"code": backup_codes[2]})
        eq("C18 重新生成备份码 200", r.status_code, 200)
        new_codes = r.json().get("backup_codes") or []
        check("C19 新备份码 10 个且与旧码不同", len(new_codes) == 10
              and not set(new_codes) & set(backup_codes), len(new_codes))
        r = await login(u1_name, backup_code=backup_codes[3])
        eq("C20 旧备份码失效 401", r.status_code, 401)
        r = await c.get("/api/v1/auth/2fa/status", headers=hdr(u1_token))
        st = r.json()
        check("C21 重置后剩余 10 已用 0",
              st["backup_codes_remaining"] == 10 and st["backup_codes_used"] == 0, st)

        # ── D. 解绑 / 管理员重置 ───────────────────────────────────────
        print("\n[D] 解绑 / 管理员重置")
        r = await c.post("/api/v1/auth/2fa/disable", headers=hdr(u1_token),
                         json={"code": wrong_code(secret)})
        eq("D1 错误码解绑 400", r.status_code, 400)
        r = await c.post("/api/v1/auth/2fa/disable", headers=hdr(u1_token),
                         json={"code": new_codes[0]})
        eq("D2 正确备份码解绑 200", r.status_code, 200)
        check("D3 解绑后 enabled=False", r.json().get("enabled") is False)
        check("D4 解绑后记录已删除", (await get_totp_row(u1)) is None)
        r = await login(u1_name)
        eq("D5 解绑后无需第二因素即可登录", r.status_code, 200)
        check("D6 解绑后直接签发 token", bool(r.json().get("access_token")))
        r = await c.post("/api/v1/auth/2fa/disable", headers=hdr(u1_token),
                         json={"code": new_codes[1]})
        eq("D7 未开启时解绑 400", r.status_code, 400)
        eq("D8 未开启解绑错误码", (r.json().get("detail") or {}).get("code"), "TOTP_NOT_ENABLED")

        # 普通用户 u1 不能重置他人
        r = await login(u1_name)
        u1_token = r.json()["access_token"]

        # u2 绑定 2FA 并保存旧会话
        r = await login(u2_name)
        u2_token = r.json()["access_token"]
        r = await c.post("/api/v1/auth/2fa/setup", headers=hdr(u2_token), json={})
        u2_secret = r.json()["secret"]
        r = await c.post("/api/v1/auth/2fa/bind", headers=hdr(u2_token),
                         json={"code": totp_service.totp_code(u2_secret)})
        eq("D9 u2 绑定成功", r.status_code, 200)

        r = await c.post(f"/api/v1/auth/2fa/reset/{u2}", headers=hdr(u1_token))
        eq("D10 普通用户重置他人 403", r.status_code, 403)

        # 真实 admin 登录（默认模式应放行且标记需绑定）
        r = await login("admin", os.environ.get("ADMIN_PASSWORD", "Admin@123456"))
        if r.status_code != 200:
            r = await login("admin", "Admin@123456")
        eq("D11 管理员默认模式仍可登录", r.status_code, 200)
        ad = r.json()
        check("D12 管理员登录标记需绑定 2FA",
              bool(ad.get("access_token")) and ad["two_factor_setup_required"] is True, ad.get("two_factor_setup_required"))
        admin_token = ad["access_token"]

        r = await c.post("/api/v1/auth/2fa/reset/99999999", headers=hdr(admin_token))
        eq("D13 重置不存在用户 404", r.status_code, 404)
        r = await c.post(f"/api/v1/auth/2fa/reset/{u2}", headers=hdr(admin_token))
        eq("D14 管理员重置 u2 200", r.status_code, 200)
        rd = r.json()
        check("D15 重置返回 reset/was_enabled", rd.get("reset") is True and rd.get("was_enabled") is True, rd)
        check("D16 重置后记录已删除", (await get_totp_row(u2)) is None)
        r = await c.get("/api/v1/users/me", headers=hdr(u2_token))
        check("D17 被重置用户旧会话失效（token_version+1）", r.status_code == 401, r.status_code)
        r = await login(u2_name)
        check("D18 被重置后可无第二因素登录",
              r.status_code == 200 and bool(r.json().get("access_token")))
        r = await c.post(f"/api/v1/auth/2fa/reset/{u1}", headers=hdr(admin_token))
        eq("D19 重置未绑定用户 200 幂等", r.status_code, 200)
        check("D20 未绑定用户 reset=False", r.json().get("reset") is False)

        # ── E. 策略：管理员强制 / 严格模式 / SSO ───────────────────────
        print("\n[E] 策略：管理员强制 / 严格模式票据 / SSO 不启用")
        r = await login(u4_name)
        eq("E1 管理员账号默认模式登录 200", r.status_code, 200)
        check("E2 管理员未绑定提示 setup_required", r.json().get("two_factor_setup_required") is True)
        r = await c.get("/api/v1/auth/2fa/status", headers=hdr(r.json()["access_token"]))
        check("E3 管理员 status.required=True", r.json().get("required") is True and r.json().get("enabled") is False)

        old_flag = settings.TOTP_ENFORCE_ADMIN_BINDING
        settings.TOTP_ENFORCE_ADMIN_BINDING = True
        try:
            r = await login(u4_name)
            eq("E4 严格模式未绑定管理员 403", r.status_code, 403)
            det = r.json().get("detail") or {}
            eq("E5 严格模式错误码", det.get("code"), "TOTP_SETUP_REQUIRED")
            setup_token = det.get("setup_token") or ""
            check("E6 返回绑定票据", len(setup_token) > 20, setup_token[:20])
            # 无 Bearer 仅用票据即可获取密钥
            sh = {"X-2FA-Setup-Token": setup_token}
            r = await c.post("/api/v1/auth/2fa/setup", headers=sh, json={})
            eq("E7 凭票据 setup 200", r.status_code, 200)
            u4_secret = r.json()["secret"]
            r = await c.get("/api/v1/auth/2fa/status", headers=sh)
            eq("E8 凭票据查询状态 200", r.status_code, 200)
            # 票据不能用于解绑
            r = await c.post("/api/v1/auth/2fa/disable", headers=sh,
                             json={"code": totp_service.totp_code(u4_secret)})
            eq("E9 绑定票据不能解绑 403", r.status_code, 403)
            r = await c.post("/api/v1/auth/2fa/bind", headers=sh,
                             json={"code": totp_service.totp_code(u4_secret)})
            eq("E10 凭票据完成绑定 200", r.status_code, 200)
            r = await c.post("/api/v1/auth/2fa/setup", headers=sh, json={})
            eq("E11 绑定后票据不能再 setup 409", r.status_code, 409)
            # 严格模式下未绑定管理员仍无法登录；绑定后需第二因素
            r = await login(u4_name)
            eq("E12 绑定后严格模式登录进入第二因素", r.status_code, 200)
            check("E13 要求第二因素而非直接放行",
                  r.json().get("two_factor_required") is True and r.json().get("access_token") is None)
            r = await login(u4_name, totp_code=totp_service.totp_code(u4_secret))
            eq("E14 管理员带 TOTP 登录 200", r.status_code, 200)
            check("E15 管理员登录后不再要求 setup", r.json().get("two_factor_setup_required") is False)
            # 严格模式下普通用户不受影响
            r = await login(u1_name)
            check("E16 严格模式不影响普通用户登录",
                  r.status_code == 200 and bool(r.json().get("access_token")))
        finally:
            settings.TOTP_ENFORCE_ADMIN_BINDING = old_flag

        # 恢复正常后管理员 u4 已开启 2FA，无码登录应进入 challenge
        r = await login(u4_name)
        check("E17 管理员已绑定后无码登录进入第二因素",
              r.status_code == 200 and r.json().get("two_factor_required") is True)

        # SSO 账号
        sso_token = create_access_token({"sub": str(sso_id)}, token_version=0)
        r = await c.get("/api/v1/auth/2fa/status", headers=hdr(sso_token))
        st = r.json()
        check("E18 SSO 账号状态 local_account=False/required=False",
              st.get("local_account") is False and st.get("required") is False, st)
        r = await c.post("/api/v1/auth/2fa/setup", headers=hdr(sso_token), json={})
        eq("E19 SSO 账号 setup 400", r.status_code, 400)
        eq("E20 SSO 账号不可启用本地 2FA",
           (r.json().get("detail") or {}).get("code"), "TOTP_SSO_NOT_SUPPORTED")
        r = await login(f"{TAG}sso", password="whatever")
        eq("E21 SSO 账号无本地密码不能走密码登录", r.status_code, 401)
        async with AsyncSessionLocal() as db:
            u = await db.get(User, sso_id)
            check("E22 服务层判定 SSO 不强制本地 2FA",
                  totp_service.is_local_account(u) is False and totp_service.is_required_for_role(u) is False)

        # ── F. 限流 ────────────────────────────────────────────────────
        print("\n[F] 限流：连续错误 TOTP 触发 login_attempts 锁定")
        await clear_attempts(u3_name)
        r = await login(u3_name)
        u3_token = r.json()["access_token"]
        r = await c.post("/api/v1/auth/2fa/setup", headers=hdr(u3_token), json={})
        u3_secret = r.json()["secret"]
        r = await c.post("/api/v1/auth/2fa/bind", headers=hdr(u3_token),
                         json={"code": totp_service.totp_code(u3_secret)})
        eq("F1 u3 绑定成功", r.status_code, 200)
        wrong = wrong_code(u3_secret)
        statuses = []
        for _ in range(int(settings.LOGIN_MAX_ATTEMPTS)):
            rr = await login(u3_name, totp_code=wrong)
            statuses.append(rr.status_code)
        check("F2 连续错误 TOTP 均 401", statuses == [401] * int(settings.LOGIN_MAX_ATTEMPTS), statuses)
        rows = await attempt_rows(u3_name)
        check("F3 login_attempts 计数达到上限",
              len(rows) == 1 and int(rows[0].count) >= int(settings.LOGIN_MAX_ATTEMPTS),
              [(x.count) for x in rows])
        r = await login(u3_name, totp_code=totp_service.totp_code(u3_secret))
        eq("F4 锁定后即使带正确码也 429", r.status_code, 429)
        check("F5 限流提示含剩余秒数", "秒" in str(r.json().get("detail")), r.text[:80])
        await clear_attempts(u3_name)

        # ── G. 现有 Token / 登出吊销 / API Token 隔离 ───────────────────
        print("\n[G] 现有 Token / 登出吊销逻辑不回归 + API Token 隔离")
        r = await login(u1_name)
        d = r.json()
        t_access, t_refresh = d["access_token"], d["refresh_token"]
        r = await c.get("/api/v1/users/me", headers=hdr(t_access))
        eq("G1 access token 正常访问 /users/me", r.status_code, 200)
        r = await c.post("/api/v1/auth/refresh", json={"refresh_token": t_refresh})
        eq("G2 refresh 轮换 200", r.status_code, 200)
        nd = r.json()
        check("G3 轮换返回可用 token",
              bool(nd.get("access_token")) and bool(nd.get("refresh_token")))
        r = await c.post("/api/v1/auth/refresh", json={"refresh_token": t_refresh})
        eq("G4 旧 refresh 重放 401", r.status_code, 401)
        r = await c.post("/api/v1/auth/logout", headers=hdr(nd["access_token"]))
        eq("G5 登出 200", r.status_code, 200)
        r = await c.get("/api/v1/users/me", headers=hdr(nd["access_token"]))
        eq("G6 登出后 access 失效（token_version）", r.status_code, 401)
        r = await c.post("/api/v1/auth/refresh", json={"refresh_token": nd["refresh_token"]})
        eq("G7 登出后 refresh 失效", r.status_code, 401)

        # API Token 不能管理 2FA
        r = await login(u1_name)
        u1_token = r.json()["access_token"]
        r = await c.post("/api/v1/users/me/tokens", headers=hdr(u1_token),
                         json={"name": f"{TAG}token"})
        eq("G8 签发 API Token 201", r.status_code, 201)
        api_token = r.json().get("token") or ""
        created_tokens.append(r.json().get("id"))
        r = await c.get("/api/v1/auth/2fa/status", headers=hdr(api_token))
        eq("G9 API Token 访问 2FA 状态 403", r.status_code, 403)
        eq("G10 API Token 管理 2FA 错误码",
           (r.json().get("detail") or {}).get("code") if isinstance(r.json().get("detail"), dict) else str(r.json().get("detail")),
           "TOKEN_CANNOT_MANAGE_2FA")
        r = await c.post("/api/v1/auth/2fa/setup", headers=hdr(api_token), json={})
        eq("G11 API Token 调 setup 403", r.status_code, 403)

        # ── H. 审计 ────────────────────────────────────────────────────
        print("\n[H] 审计留痕")
        rows1 = await get_audits(u1)
        def has(rows, action, status=None, keyword=""):
            return any(a.action_type == action
                       and (status is None or a.status == status)
                       and (keyword in (a.detail or "")) for a in rows)
        check("H1 2fa_setup 审计", has(rows1, "2fa_setup", "success"))
        check("H2 2fa_bind 成功审计", has(rows1, "2fa_bind", "success"))
        check("H3 2fa_bind 失败审计", has(rows1, "2fa_bind", "fail"))
        check("H4 2fa_verify 失败审计", has(rows1, "2fa_verify", "fail"))
        check("H5 2fa_verify 成功审计", has(rows1, "2fa_verify", "success"))
        check("H6 2fa_backup_codes 审计", has(rows1, "2fa_backup_codes", "success"))
        check("H7 2fa_unbind 失败审计", has(rows1, "2fa_unbind", "fail"))
        check("H8 2fa_unbind 成功审计", has(rows1, "2fa_unbind", "success"))
        check("H9 登录等待第二因素审计", has(rows1, "login", "pending", "等待 2FA"))
        check("H10 登录 2FA 通过审计", has(rows1, "login", "success", "2FA 校验通过"))

        # 真实 admin 的 id 未必是 1，按用户名查
        async with AsyncSessionLocal() as db:
            res = await db.execute(select(User).where(User.username == "admin"))
            real_admin = res.scalar_one_or_none()
        if real_admin:
            rows_admin = await get_audits(real_admin.id)
            check("H11 管理员重置审计含目标用户与操作者",
                  has(rows_admin, "2fa_reset", "success", f"{TAG}u2"), 
                  [a.detail for a in rows_admin if a.action_type == "2fa_reset"][:1])
        rows4 = await get_audits(u4)
        check("H12 严格模式绑定审计记录在管理员自己名下", has(rows4, "2fa_bind", "success"))
        # 严格模式拒绝登录审计
        rows4_all = await get_audits(u4)
        check("H13 严格模式拒绝登录有审计", any(a.action_type == "login" and "严格模式拒绝登录" in (a.detail or "") for a in rows4_all))

    # ── 清理 ──────────────────────────────────────────────────────────
    async with AsyncSessionLocal() as db:
        await db.execute(delete(UserTOTP).where(UserTOTP.user_id.in_(created_ids)))
        await db.execute(delete(ApiToken).where(ApiToken.user_id.in_(created_ids)))
        await db.execute(delete(AuditLog).where(AuditLog.user_id.in_(created_ids)))
        # 清理真实 admin 名下由本测试产生的 2fa_reset/2fa 审计
        await db.execute(delete(AuditLog).where(AuditLog.detail.like(f"%{TAG}%")))
        await db.execute(delete(User).where(User.id.in_(created_ids)))
        await db.execute(delete(LoginAttempt).where(LoginAttempt.attempt_key.like(f"%{TAG}%")))
        await db.commit()


if __name__ == "__main__":
    test_pure()
    asyncio.run(main_test())
    print(f"\n通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print("  -", f)
        sys.exit(1)
