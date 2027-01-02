"""本地账号 TOTP 二次验证（issue #17）。

职责：
- RFC 6238 TOTP（HMAC-SHA1 / 6 位 / 30 秒）的生成与校验，纯函数可单独测；
- 绑定生命周期：setup（发密钥/二维码）→ bind（验证并下发一次性备份码）→
  verify（登录第二因素，含重放防护与备份码一次性消费）→ disable / 管理员 reset；
- 密钥加密落库、备份码 PBKDF2 哈希存储（明文只在生成响应里出现一次）；
- 审计：2fa_setup / 2fa_bind / 2fa_unbind / 2fa_reset / 2fa_verify / 2fa_backup_codes。

策略口径：
- 只有 `auth_source == "local"` 的账号启用本地 2FA，SSO 账号一律拒绝；
- 管理员角色默认要求 2FA（`is_required_for_role`），普通用户可选；严格拦截由
  `settings.TOTP_ENFORCE_ADMIN_BINDING` 控制（默认仅标记提示，避免存量升级锁死）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import re
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from sqlalchemy import select

from core.config import settings
from core.encryption import decrypt_password, encrypt_password
from models.user_totp import UserTOTP
from services.audit_service import AuditService

_BACKUP_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 去掉 0/O/1/I 等易混字符
_BACKUP_LEN = 8
_TOTP_RE = re.compile(r"^\d{6}$")


class TotpError(ValueError):
    """2FA 业务错误：带稳定的机器可读 code 与建议 HTTP 状态码。"""

    def __init__(self, message: str, code: str = "TOTP_ERROR", status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


def _utcnow() -> datetime:
    # 与库内 DATETIME（naive UTC）保持一致
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _period() -> int:
    return int(getattr(settings, "TOTP_PERIOD", 30) or 30)


def _digits() -> int:
    return int(getattr(settings, "TOTP_DIGITS", 6) or 6)


def _window() -> int:
    w = getattr(settings, "TOTP_WINDOW", 1)
    return 1 if w is None else max(0, int(w))


# ── 纯函数：TOTP / 备份码 ────────────────────────────────────────────────
def generate_secret() -> str:
    """160-bit 随机密钥的 Base32 表示（无填充，RFC 4226 推荐长度）。"""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _b32decode(secret: str) -> bytes:
    raw = re.sub(r"\s+", "", str(secret or "")).upper().rstrip("=")
    if not raw:
        raise ValueError("空 TOTP 密钥")
    pad = "=" * (-len(raw) % 8)
    return base64.b32decode(raw + pad, casefold=True)


def hotp(secret: str, counter: int, digits: Optional[int] = None) -> str:
    """RFC 4226 HOTP（HMAC-SHA1 动态截断）。"""
    digits = _digits() if digits is None else int(digits)
    mac = hmac.new(_b32decode(secret), struct.pack(">Q", int(counter)), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    binary = struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(binary % (10 ** digits)).zfill(digits)


def totp_code(
    secret: str,
    timestamp: Optional[float] = None,
    *,
    period: Optional[int] = None,
    digits: Optional[int] = None,
    step_offset: int = 0,
) -> str:
    """生成某个时刻的 TOTP 验证码。`step_offset` 便于测试/回归构造相邻窗口。"""
    period = _period() if period is None else int(period)
    ts = time.time() if timestamp is None else float(timestamp)
    counter = int(ts // period) + int(step_offset)
    return hotp(secret, counter, digits=digits)


def verify_totp(
    secret: str,
    code: str,
    timestamp: Optional[float] = None,
    *,
    period: Optional[int] = None,
    digits: Optional[int] = None,
    window: Optional[int] = None,
) -> Optional[int]:
    """校验验证码，成功返回匹配的时间步（counter），失败返回 None。

    window=1 表示容忍前后各一个 30 秒窗口（时钟漂移）。返回步号而非布尔，
    是为了让调用方记录 `last_used_step` 做同窗口重放拦截。
    """
    raw = re.sub(r"\s+", "", str(code or ""))
    if not raw.isdigit():
        return None
    period = _period() if period is None else int(period)
    digits = _digits() if digits is None else int(digits)
    win = _window() if window is None else max(0, int(window))
    now = time.time() if timestamp is None else float(timestamp)
    current = int(now // period)
    try:
        for delta in range(-win, win + 1):
            step = current + delta
            if step < 0:
                continue
            expected = hotp(secret, step, digits=digits)
            if hmac.compare_digest(expected, raw):
                return step
    except Exception:
        return None
    return None


def build_otpauth_uri(username: str, secret: str, issuer: Optional[str] = None) -> str:
    issuer = issuer or getattr(settings, "TOTP_ISSUER", "DBManager") or "DBManager"
    from urllib.parse import quote

    label = quote(f"{issuer}:{username}", safe=":")
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}"
        f"&algorithm=SHA1&digits={_digits()}&period={_period()}"
    )


def build_qr_svg(uri: str) -> str:
    """生成二维码 SVG 字符串；缺 qrcode 依赖时返回空串（调用方仍可用密钥手工录入）。"""
    try:
        import qrcode
        import qrcode.image.svg

        qr = qrcode.QRCode(border=2, box_size=6)
        qr.add_data(uri)
        qr.make(fit=True)
        img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
        buf = io.BytesIO()
        img.save(buf)
        return buf.getvalue().decode("utf-8")
    except Exception:
        return ""


def generate_backup_codes(count: Optional[int] = None):
    count = int(count or getattr(settings, "TOTP_BACKUP_CODE_COUNT", 10) or 10)
    codes = []
    # 去重用：极小概率重复会浪费一次「一次性」，生成时直接规避
    seen = set()
    while len(codes) < count:
        raw = "".join(secrets.choice(_BACKUP_ALPHABET) for _ in range(_BACKUP_LEN))
        if raw in seen:
            continue
        seen.add(raw)
        codes.append(f"{raw[:4]}-{raw[4:]}")
    return codes


def normalize_backup_code(code: str) -> str:
    return re.sub(r"[\s-]+", "", str(code or "").strip().upper())


def hash_backup_code(code: str, salt: Optional[str] = None) -> str:
    norm = normalize_backup_code(code)
    salt = salt or secrets.token_hex(8)
    dk = hashlib.pbkdf2_hmac("sha256", norm.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return f"{salt}${dk.hex()}"


def verify_backup_hash(code: str, stored: str) -> bool:
    try:
        salt, digest = str(stored).split("$", 1)
    except ValueError:
        return False
    calc = hashlib.pbkdf2_hmac(
        "sha256", normalize_backup_code(code).encode("utf-8"), salt.encode("utf-8"), 100_000
    ).hex()
    return hmac.compare_digest(calc, digest)


# ── 策略与记录读取 ──────────────────────────────────────────────────────
def is_local_account(user) -> bool:
    return (getattr(user, "auth_source", None) or "local") == "local"


def is_required_for_role(user) -> bool:
    """管理员角色默认要求本地 2FA；SSO 账号与普通用户不强制。"""
    return is_local_account(user) and getattr(user, "role", None) == "admin"


async def get_record(db, user_id: int, for_update: bool = False) -> Optional[UserTOTP]:
    stmt = select(UserTOTP).where(UserTOTP.user_id == user_id)
    if for_update:
        stmt = stmt.with_for_update()
    res = await db.execute(stmt)
    return res.scalar_one_or_none()


def _load_codes(rec: Optional[UserTOTP]) -> list:
    if not rec or not rec.backup_codes:
        return []
    try:
        data = json.loads(rec.backup_codes)
        return list(data) if isinstance(data, list) else []
    except Exception:
        # 备份码 JSON 损坏按「没有可用备份码」处理，不能让登录因此 500
        return []


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


async def get_status(db, user) -> dict:
    rec = await get_record(db, user.id)
    codes = _load_codes(rec)
    return {
        "user_id": user.id,
        "username": user.username,
        "auth_source": getattr(user, "auth_source", None) or "local",
        "local_account": is_local_account(user),
        "enabled": bool(rec and rec.enabled),
        "required": is_required_for_role(user),
        "setup_pending": bool(rec and not rec.enabled),
        "backup_codes_remaining": len(codes) if rec and rec.enabled else 0,
        "backup_codes_used": int(rec.backup_codes_used or 0) if rec else 0,
        "enabled_at": _iso(rec.enabled_at) if rec else None,
        "last_verified_at": _iso(rec.last_verified_at) if rec else None,
    }


# ── 审计 ────────────────────────────────────────────────────────────────
async def _audit(db, user, action_type: str, status: str, detail: str, client_ip: Optional[str] = None):
    try:
        await AuditService.log_action(
            db=db,
            user_id=getattr(user, "id", None),
            username=getattr(user, "username", None) or "unknown",
            action_type=action_type,
            status=status,
            client_ip=client_ip,
            detail=detail,
        )
    except Exception:
        # 审计失败不能阻断 2FA 流程，但记录异常以便排查
        import logging

        logging.getLogger(__name__).error("2FA 审计写入失败: %s", detail, exc_info=True)


# ── 绑定 / 校验 / 解绑 / 重置 ────────────────────────────────────────────
async def start_setup(db, user, client_ip: Optional[str] = None) -> dict:
    if not is_local_account(user):
        raise TotpError(
            "SSO 账号由身份提供方管理认证，不启用本地 2FA", "TOTP_SSO_NOT_SUPPORTED"
        )
    rec = await get_record(db, user.id, for_update=True)
    if rec and rec.enabled:
        raise TotpError(
            "已开启 2FA，如需重新绑定请先解绑或由管理员重置 2FA",
            "TOTP_ALREADY_ENABLED",
            409,
        )
    secret = generate_secret()
    now = _utcnow()
    if rec is None:
        rec = UserTOTP(user_id=user.id, enabled=False)
        db.add(rec)
    rec.secret_encrypted = encrypt_password(secret)
    rec.enabled = False
    rec.backup_codes = None
    rec.backup_codes_used = 0
    rec.last_used_step = None
    rec.enabled_at = None
    rec.created_at = now
    await db.flush()
    uri = build_otpauth_uri(user.username, secret)
    await _audit(db, user, "2fa_setup", "success", "生成 2FA 绑定密钥（等待验证码确认）", client_ip)
    return {
        "secret": secret,
        "otpauth_uri": uri,
        "qr_svg": build_qr_svg(uri),
        "issuer": getattr(settings, "TOTP_ISSUER", "DBManager"),
        "account": user.username,
        "algorithm": "SHA1",
        "digits": _digits(),
        "period": _period(),
        "message": "请用验证器 App 扫描二维码或手工录入密钥，然后提交 6 位验证码完成绑定",
    }


async def bind(db, user, code: str, client_ip: Optional[str] = None) -> dict:
    if not is_local_account(user):
        raise TotpError(
            "SSO 账号由身份提供方管理认证，不启用本地 2FA", "TOTP_SSO_NOT_SUPPORTED"
        )
    rec = await get_record(db, user.id, for_update=True)
    if rec is None:
        raise TotpError("请先调用 /auth/2fa/setup 获取绑定密钥", "TOTP_SETUP_REQUIRED", 400)
    if rec.enabled:
        raise TotpError("2FA 已开启，无需重复绑定", "TOTP_ALREADY_ENABLED", 409)

    secret = decrypt_password(rec.secret_encrypted)
    step = verify_totp(secret, code)
    if step is None:
        await _audit(db, user, "2fa_bind", "fail", "绑定失败：验证码不正确或已过期", client_ip)
        raise TotpError("验证码不正确或已过期，请核对手机时间后重试", "TOTP_CODE_INVALID", 400)

    plain_codes = generate_backup_codes()
    now = _utcnow()
    rec.backup_codes = json.dumps([hash_backup_code(c) for c in plain_codes])
    rec.backup_codes_used = 0
    rec.enabled = True
    rec.enabled_at = now
    # 绑定本身不占用 TOTP 步号：绑定与随后首次登录常在同一 30 秒窗口内，
    # 若在此记 last_used_step 会让用户「刚绑完就用刚输入的验证码登录」被判重放。
    # 重放防护只针对登录第二因素的消费。
    rec.last_verified_at = now
    await db.flush()
    await _audit(
        db,
        user,
        "2fa_bind",
        "success",
        f"绑定 2FA 成功（TOTP，一次性备份码 {len(plain_codes)} 个）",
        client_ip,
    )
    return {
        "enabled": True,
        "backup_codes": plain_codes,
        "backup_codes_remaining": len(plain_codes),
        "message": "2FA 已开启；请妥善保存备份码，每个备份码只能使用一次",
    }


async def verify_second_factor(
    db, user, code: str, *, record: Optional[UserTOTP] = None
) -> Tuple[bool, Optional[str], str]:
    """校验第二因素（TOTP 或备份码）。

    返回 (是否通过, 方式 totp/backup, 失败原因)。
    成功时会更新 `last_used_step`（防重放）或消费备份码哈希；调用方负责提交事务。
    这里用 `SELECT ... FOR UPDATE` 锁行，串行化同用户并发校验，防止同一码/同一
    备份码被两个并发请求同时消费。
    """
    rec = record or await get_record(db, user.id, for_update=True)
    if rec is None or not rec.enabled:
        return False, None, "该账号未开启 2FA"
    raw = str(code or "").strip()
    if not raw:
        return False, None, "请输入 6 位验证码或一次性备份码"

    # 1) 6 位数字按 TOTP 校验
    if _TOTP_RE.match(raw):
        try:
            secret = decrypt_password(rec.secret_encrypted)
        except Exception:
            return False, None, "2FA 密钥无法解密，请联系管理员重置"
        step = verify_totp(secret, raw)
        if step is None:
            return False, None, "验证码不正确或已过期"
        last = rec.last_used_step
        if last is not None and step <= int(last):
            return False, None, "验证码已被使用，请等待下一个验证码"
        rec.last_used_step = step
        rec.last_verified_at = _utcnow()
        await db.flush()
        return True, "totp", ""

    # 2) 其余按一次性备份码校验（忽略连字符/空格/大小写）
    norm = normalize_backup_code(raw)
    if len(norm) != _BACKUP_LEN:
        return False, None, "验证码格式不正确（6 位数字，或 8 位一次性备份码）"
    codes = _load_codes(rec)
    for idx, stored in enumerate(codes):
        if verify_backup_hash(norm, stored):
            codes.pop(idx)
            rec.backup_codes = json.dumps(codes)
            rec.backup_codes_used = int(rec.backup_codes_used or 0) + 1
            rec.last_verified_at = _utcnow()
            await db.flush()
            return True, "backup", ""
    return False, None, "备份码不正确或已使用"


async def record_verify_failure(db, user, reason: str, client_ip: Optional[str] = None):
    await _audit(db, user, "2fa_verify", "fail", f"2FA 校验失败：{reason}", client_ip)


async def record_login_verify(db, user, method: str, client_ip: Optional[str] = None):
    label = "TOTP 验证码" if method == "totp" else "一次性备份码"
    await _audit(db, user, "2fa_verify", "success", f"2FA 校验通过（方式：{label}）", client_ip)


async def disable(db, user, code: str, client_ip: Optional[str] = None) -> dict:
    if not is_local_account(user):
        raise TotpError(
            "SSO 账号由身份提供方管理认证，不启用本地 2FA", "TOTP_SSO_NOT_SUPPORTED"
        )
    rec = await get_record(db, user.id, for_update=True)
    if rec is None or not rec.enabled:
        raise TotpError("当前未开启 2FA", "TOTP_NOT_ENABLED", 400)
    ok, method, reason = await verify_second_factor(db, user, code, record=rec)
    if not ok:
        await _audit(db, user, "2fa_unbind", "fail", f"解绑失败：二次验证未通过（{reason}）", client_ip)
        raise TotpError(reason, "TOTP_CODE_INVALID", 400)
    await db.delete(rec)
    await db.flush()
    label = "TOTP 验证码" if method == "totp" else "一次性备份码"
    await _audit(db, user, "2fa_unbind", "success", f"关闭 2FA（验证方式：{label}）", client_ip)
    return {"enabled": False, "message": "已关闭 2FA"}


async def regenerate_backup_codes(db, user, code: str, client_ip: Optional[str] = None) -> dict:
    if not is_local_account(user):
        raise TotpError(
            "SSO 账号由身份提供方管理认证，不启用本地 2FA", "TOTP_SSO_NOT_SUPPORTED"
        )
    rec = await get_record(db, user.id, for_update=True)
    if rec is None or not rec.enabled:
        raise TotpError("当前未开启 2FA", "TOTP_NOT_ENABLED", 400)
    ok, _method, reason = await verify_second_factor(db, user, code, record=rec)
    if not ok:
        await _audit(db, user, "2fa_backup_codes", "fail", f"重置备份码失败：二次验证未通过（{reason}）", client_ip)
        raise TotpError(reason, "TOTP_CODE_INVALID", 400)
    plain_codes = generate_backup_codes()
    rec.backup_codes = json.dumps([hash_backup_code(c) for c in plain_codes])
    rec.backup_codes_used = 0
    await db.flush()
    await _audit(db, user, "2fa_backup_codes", "success", f"重新生成一次性备份码 {len(plain_codes)} 个", client_ip)
    return {
        "backup_codes": plain_codes,
        "backup_codes_remaining": len(plain_codes),
        "message": "已生成新的备份码，旧备份码全部失效",
    }


async def admin_reset(db, operator, target, client_ip: Optional[str] = None) -> dict:
    rec = await get_record(db, target.id, for_update=True)
    if rec is None:
        return {"reset": False, "was_enabled": False, "message": "该用户未绑定 2FA"}
    was_enabled = bool(rec.enabled)
    await db.delete(rec)
    # 重置 2FA 意味着可能已丢失或被劫持：同时让该用户现有会话全部失效，强制重新登录
    target.token_version = int(getattr(target, "token_version", 0) or 0) + 1
    await db.flush()
    await _audit(
        db,
        operator,
        "2fa_reset",
        "success",
        f"管理员重置用户 {target.username}(#{target.id}) 的 2FA；原状态="
        f"{'已开启' if was_enabled else '未完成绑定'}；已递增其会话版本号",
        client_ip,
    )
    return {
        "reset": True,
        "was_enabled": was_enabled,
        "message": "已重置该用户的 2FA，且其现有登录会话已全部失效",
    }


# ── 严格模式绑定票据 ────────────────────────────────────────────────────
def issue_setup_token(user) -> str:
    """管理员严格模式下未绑定 2FA 时签发，仅可用于 setup / bind / status。"""
    import jwt

    ttl = int(getattr(settings, "TOTP_SETUP_TOKEN_TTL", 600) or 600)
    payload = {
        "sub": str(user.id),
        "type": "totp_setup",
        "ver": int(getattr(user, "token_version", 0) or 0),
        "exp": datetime.utcnow() + timedelta(seconds=ttl),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
