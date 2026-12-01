from datetime import datetime, timedelta
from typing import Optional, Set
import hashlib
import secrets
import jwt
from jwt import InvalidTokenError as JWTError
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from core.config import settings
from db.database import get_db

security = HTTPBearer()

# ── P1 修复：JWT Token 黑名单（内存，用于登出失效） ──────────────────────────
# 生产环境应替换为 Redis 缓存
_token_blacklist: Set[str] = set()
# 黑名单自动清理（避免内存泄漏）
_BLACKLIST_MAX_SIZE = 10000

# ── Password hashing (PBKDF2-HMAC-SHA256, no external deps) ──────────────────

def get_password_hash(password: str) -> str:
    """Hash password with PBKDF2-HMAC-SHA256 + random salt."""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt.encode('utf-8'), 260000)
    return f"pbkdf2:sha256:260000${salt}${dk.hex()}"


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify PBKDF2 hash."""
    try:
        algo_part, rest = hashed_password.split('$', 1)
        salt, dk_hex = rest.split('$', 1)
        iterations = int(algo_part.split(':')[2])
        dk = hashlib.pbkdf2_hmac('sha256', plain_password.encode('utf-8'), salt.encode('utf-8'), iterations)
        return secrets.compare_digest(dk.hex(), dk_hex)
    except Exception:
        return False


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire, "type": "access"})
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def create_refresh_token(data: dict) -> str:
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    to_encode.update({"exp": expire, "type": "refresh"})
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        return payload
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的认证凭证",
            headers={"WWW-Authenticate": "Bearer"},
        )


def add_token_to_blacklist(token: str):
    """P1 修复：将 token 加入黑名单（登出时调用）"""
    global _token_blacklist
    if len(_token_blacklist) > _BLACKLIST_MAX_SIZE:
        # 简单清理：保留最近一半
        import random
        to_remove = list(_token_blacklist)[:_BLACKLIST_MAX_SIZE // 2]
        for t in to_remove:
            _token_blacklist.discard(t)
    _token_blacklist.add(token)


def is_token_blacklisted(token: str) -> bool:
    """检查 token 是否在黑名单中"""
    return token in _token_blacklist


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db)
):
    from services.user_service import UserService
    from services import token_service
    token = credentials.credentials

    # ── API Token 分支 ────────────────────────────────────────────────
    # 走这里的是 CI/脚本/监控系统，没有会话概念，也就谈不上黑名单与刷新。
    # 必须在 JWT 解析**之前**分流：token 不是 JWT，交给 decode_token 会抛
    # `Not enough segments`，报出来的错误误导排查方向。
    if token_service.looks_like_token(token):
        user = await token_service.authenticate(db, token)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="API Token 无效、已过期或已吊销",
            )
        return user

    # P1 修复：检查 token 黑名单
    if is_token_blacklisted(token):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token 已失效（已登出）")

    payload = decode_token(token)

    # P1 修复：拒绝 refresh token 被当作 access token 使用
    if payload.get("type") == "refresh":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请使用 Access Token，不要使用 Refresh Token")

    user_id: int = payload.get("sub")
    if user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的认证凭证")
    user = await UserService.get_user_by_id(db, int(user_id))
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户不存在")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="账户已被禁用")
    return user


async def get_current_admin(current_user=Depends(get_current_user)):
    if current_user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="需要管理员权限")
    return current_user


# ── P1 修复：密码复杂度验证 ──────────────────────────────────────────────
def validate_password_strength(password: str) -> str:
    """
    P1+P2 修复：验证密码复杂度
    返回 None 表示通过，否则返回错误描述
    """
    if len(password) < 8:
        return "密码长度至少 8 位"
    if not any(c.isupper() for c in password):
        return "密码必须包含至少 1 个大写字母"
    if not any(c.islower() for c in password):
        return "密码必须包含至少 1 个小写字母"
    if not any(c.isdigit() for c in password):
        return "密码必须包含至少 1 个数字"
    special = set("!@#$%^&*()_+-=[]{}|;:,.<>?")
    if not any(c in special for c in password):
        return "密码必须包含至少 1 个特殊字符（!@#$%^&* 等）"
    return None  # 通过


# ── P1 修复：登录限流 ──────────────────────────────────────────────────
_login_attempts: dict = {}  # {client_ip: {"count": int, "first": datetime}}
_LOGIN_MAX_ATTEMPTS = 5     # 最大尝试次数
_LOGIN_WINDOW = 300         # 窗口（秒）= 5分钟
_LOGIN_LOCKOUT = 900        # 锁定时间（秒）= 15分钟


def check_login_rate_limit(client_ip: str) -> Optional[str]:
    """检查登录频率限制，返回 None 表示通过，否则返回错误描述"""
    import time
    now = time.time()
    record = _login_attempts.get(client_ip)

    if record is None:
        return None

    elapsed = now - record["first"]

    # 超出窗口期，重置
    if elapsed > _LOGIN_WINDOW + _LOGIN_LOCKOUT:
        del _login_attempts[client_ip]
        return None

    # 在锁定期内
    if record["count"] >= _LOGIN_MAX_ATTEMPTS and elapsed < _LOGIN_WINDOW + _LOGIN_LOCKOUT:
        remaining = int(_LOGIN_WINDOW + _LOGIN_LOCKOUT - elapsed)
        return f"登录失败次数过多，请 {remaining} 秒后重试"

    return None


def record_login_failure(client_ip: str):
    """记录一次登录失败"""
    import time
    now = time.time()
    record = _login_attempts.get(client_ip)
    if record is None or now - record["first"] > _LOGIN_WINDOW + _LOGIN_LOCKOUT:
        _login_attempts[client_ip] = {"count": 1, "first": now}
    else:
        record["count"] += 1


def clear_login_failures(client_ip: str):
    """登录成功后清除计数"""
    _login_attempts.pop(client_ip, None)
