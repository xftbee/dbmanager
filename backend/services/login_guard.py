"""登录失败限流（落库版）。

原先计数在进程内 dict：
- 多 worker / 重启后清零，限流形同虚设；
- 键里带任意用户名，攻击者可无限撑大字典。

现在落 `login_attempts` 表（key = `IP|用户名`），每次失败用一条
`INSERT ... ON DUPLICATE KEY UPDATE` 原子累加（避免先查后写并发丢计数），
过期记录在读写时惰性清理，表大小有界。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, text

from core.config import settings
from models.access import LoginAttempt


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _window() -> int:
    return int(getattr(settings, "LOGIN_WINDOW_SECONDS", 300) or 300)


def _lockout() -> int:
    return int(getattr(settings, "LOGIN_LOCKOUT_SECONDS", 900) or 900)


def _max_attempts() -> int:
    return int(getattr(settings, "LOGIN_MAX_ATTEMPTS", 5) or 5)


async def check_login_rate_limit(db, key: str) -> Optional[str]:
    """返回 None 表示放行，否则为剩余锁定秒数提示。"""
    row = await db.get(LoginAttempt, key)
    if row is None:
        return None
    now = _now()
    first = row.first_at
    if first is not None and first.tzinfo is not None:
        first = first.replace(tzinfo=None)
    if first is None:
        return None
    elapsed = (now - first).total_seconds()
    total = _window() + _lockout()
    if elapsed > total:
        await db.execute(delete(LoginAttempt).where(LoginAttempt.attempt_key == key))
        return None
    if int(row.count or 0) >= _max_attempts() and elapsed < total:
        remaining = int(total - elapsed)
        return f"登录失败次数过多，请 {remaining} 秒后重试"
    return None


async def record_login_failure(db, key: str) -> None:
    now = _now()
    expire_before = now - timedelta(seconds=_window() + _lockout())
    # MySQL 原子 upsert：窗口外的旧记录重置为 1，窗口内累加
    await db.execute(
        text(
            "INSERT INTO login_attempts (attempt_key, count, first_at, updated_at) "
            "VALUES (:k, 1, :now, :now) "
            "ON DUPLICATE KEY UPDATE "
            "  count = IF(first_at < :expire, 1, count + 1), "
            "  first_at = IF(first_at < :expire, :now, first_at), "
            "  updated_at = :now"
        ),
        {"k": key, "now": now, "expire": expire_before},
    )
    # 偶发清理过期行，避免表随撞库用户名无限增长
    await db.execute(delete(LoginAttempt).where(
        LoginAttempt.first_at < now - timedelta(seconds=(_window() + _lockout()) * 2)))


async def clear_login_failures(db, key: str) -> None:
    await db.execute(delete(LoginAttempt).where(LoginAttempt.attempt_key == key))
