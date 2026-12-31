"""JWT 吊销 / refresh rotation 的持久化记录。

原先黑名单是进程内 `set`：重启即清空、多 worker 互不可见（在 A 进程登出的 token
到 B 进程仍然有效）。这里落一张 `token_revocations` 表，按 token 的 sha256
哈希记录吊销原因与过期时间；过期记录由后台/写入时惰性清理。

说明：**登出吊销全部会话**用 `users.token_version` 版本号实现（见 security.py /
auth.py），本表承载「单条 token 失效」场景 —— refresh rotation 旧令牌一次性消费
与显式吊销当前 access token。
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from models.access import RevokedToken


def hash_token(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def _utcnow_naive() -> datetime:
    # 库里 DATETIME 不带时区，统一用 naive UTC 避免比较 TypeError
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _expiry_from_token(token: str) -> datetime:
    """优先取 JWT 的 exp，解析失败时给 8 天兜底（覆盖 refresh 最长有效期）。"""
    try:
        from core.security import decode_token
        payload = decode_token(token)
        exp = payload.get("exp")
        if exp:
            return datetime.fromtimestamp(int(exp), tz=timezone.utc).replace(tzinfo=None)
    except Exception:
        pass
    return _utcnow_naive() + timedelta(days=8)


async def revoke(db, token: str, reason: str = "revoked") -> None:
    """把 token 记入吊销表（幂等）。"""
    if not token:
        return
    digest = hash_token(token)
    existing = await db.get(RevokedToken, digest)
    if existing is not None:
        return
    now = _utcnow_naive()
    row = RevokedToken(
        token_hash=digest,
        expires_at=_expiry_from_token(token),
        revoked_at=now,
        reason=reason[:30],
    )
    try:
        # 用保存点兜住并发重复写入：不能整会话 rollback，否则会回滚
        # 同一请求里其它的状态修改（例如登出时递增 token_version）
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        pass


async def is_revoked(db, token: str) -> bool:
    if not token:
        return False
    row = await db.get(RevokedToken, hash_token(token))
    if row is None:
        return False
    now = _utcnow_naive()
    exp = row.expires_at
    if exp is not None and exp.tzinfo is not None:
        exp = exp.replace(tzinfo=None)
    if exp is not None and exp < now:
        # 已过期：令牌自身 exp 也会拒绝，顺手删记录
        try:
            await db.execute(delete(RevokedToken).where(
                RevokedToken.token_hash == row.token_hash))
        except Exception:
            pass
        return False
    return True
