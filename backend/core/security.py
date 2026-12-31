from datetime import datetime, timedelta
from typing import Optional
import hashlib
import ipaddress
import secrets
import jwt
from jwt import InvalidTokenError as JWTError
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from core.config import settings
from db.database import get_db

security = HTTPBearer()


def _ip_in(host: str, entries) -> bool:
    try:
        ip = ipaddress.ip_address(str(host or "").split("%")[0])
    except ValueError:
        return False
    for entry in entries or []:
        raw = str(entry or "").strip()
        if not raw:
            continue
        try:
            if "/" in raw:
                if ip in ipaddress.ip_network(raw, strict=False):
                    return True
            elif ip == ipaddress.ip_address(raw):
                return True
        except ValueError:
            continue
    return False


def get_client_ip(request) -> Optional[str]:
    """取客户端 IP：仅在直连对端属于受信代理时才读取 X-Forwarded-For。

    不信任任意外部 XFF：否则攻击者每次换一个 XFF 就能绕过登录限流。
    """
    peer = request.client.host if getattr(request, "client", None) else None
    if peer and getattr(settings, "TRUST_PROXY_HEADERS", False) and _ip_in(peer, settings.TRUSTED_PROXIES):
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first
    return peer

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


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None,
                        token_version: int = 0) -> str:
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.setdefault("ver", int(token_version or 0))
    to_encode.update({"exp": expire, "type": "access"})
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def create_refresh_token(data: dict, token_version: int = 0) -> str:
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    to_encode.setdefault("ver", int(token_version or 0))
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

    # 持久化吊销表（跨 worker / 重启生效）：被吊销或已消费的 token 一律拒绝
    from services.token_revocation import is_revoked
    if await is_revoked(db, token):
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
    # 会话版本号：登出时 +1，旧 token（ver 落后）全部失效 —— 含 refresh token
    if int(payload.get("ver", 0) or 0) != int(getattr(user, "token_version", 0) or 0):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="会话已失效，请重新登录")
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


# 登录限流已迁至 services/login_guard.py（落 login_attempts 表，跨 worker/重启生效），
# 不再保留进程内计数与黑名单状态。
