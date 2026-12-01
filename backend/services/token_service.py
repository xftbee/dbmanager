"""API Token：给 CI / 脚本 / 监控系统用的长期凭据。

## 与 JWT 的分工

JWT 代表人坐在界面前点了登录 —— 有效期短、能刷新、退出即失效。
Token 代表一个**进程**，它不会「退出」，只会被吊销。所以两套机制的失效语义
完全不同，不能共用一套逻辑：

- JWT 靠签名 + 过期 + 黑名单
- Token 靠哈希比对 + 显式吊销 + 最后使用时间

## 三条口径

1. **只存 sha256 哈希 + 前 12 位明文前缀。**
   数据库泄露时拿不到可用的 token（不同于密码还需要 salt —— token 本身是
   32 字节随机数，没有字典攻击面，加盐只是让「同一 token 两次哈希不同」，
   这里不需要）。前缀用于界面上辨认「这是哪个 token」，与 GitHub PAT 同思路。

2. **`last_used_at` 每 60 秒最多回写一次。**
   每个请求都 UPDATE 会让只读压测把元数据库写满，而且这些写彼此竞争同一行。
   代价是最后使用时间有最多一分钟误差 —— 排查「这个 token 还在用吗」够用。

3. **过期与吊销是两件事。**
   `expires_at` 是事前约定，`revoked_at` 是事后处置。查询时两者都要判，
   不能靠删除行来表达吊销 —— 删了就没法回答「谁在什么时候吊销了它」。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select

from core.logger import logger
from models.access import ApiToken
from models.user import User


TOKEN_PREFIX = "dbm_"
_RANDOM_BYTES = 24           # 48 hex 字符
_LAST_USED_THROTTLE = 60     # 秒

#: 允许的 scope 名。`read` 只能读，`write` 可写，`admin` 等同管理员能力。
VALID_SCOPES = ("read", "write", "admin")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def looks_like_token(value: str) -> bool:
    return bool(value) and value.startswith(TOKEN_PREFIX)


def _normalize_scopes(scopes: Optional[Any]) -> Dict[str, Any]:
    """scope 支持两种写法：
        ["read", "write"]                    —— 能力列表
        {"read": True, "instance_ids": [1]}  —— 带约束
    统一成 dict 便于下游判断。
    """
    if not scopes:
        return {"read": True}
    if isinstance(scopes, str):
        try:
            scopes = json.loads(scopes)
        except (ValueError, TypeError):
            scopes = [scopes]
    if isinstance(scopes, list):
        out: Dict[str, Any] = {}
        for s in scopes:
            s = str(s)
            if s in VALID_SCOPES:
                out[s] = True
        return out or {"read": True}
    if isinstance(scopes, dict):
        out = {}
        for s in VALID_SCOPES:
            if scopes.get(s):
                out[s] = True
        if scopes.get("instance_ids"):
            try:
                out["instance_ids"] = [int(x) for x in scopes["instance_ids"]]
            except (TypeError, ValueError):
                pass
        return out or {"read": True}
    return {"read": True}


async def create_token(db, user_id: int, name: str,
                       scopes: Optional[Any] = None,
                       expires_days: Optional[int] = None) -> Tuple[str, ApiToken]:
    """生成 token。**明文只在这里返回一次**，之后无法再取回。"""
    plain = TOKEN_PREFIX + secrets.token_hex(_RANDOM_BYTES)
    norm = _normalize_scopes(scopes)
    row = ApiToken(
        user_id=int(user_id),
        name=name,
        token_hash=_hash(plain),
        prefix=plain[:12],
        scopes=json.dumps(norm, ensure_ascii=False),
        expires_at=(datetime.now(timezone.utc) + timedelta(days=int(expires_days))
                    if expires_days else None),
    )
    db.add(row)
    await db.flush()
    return plain, row


async def authenticate(db, plain: str) -> Optional[User]:
    """校验 token 并返回对应用户；失败返回 None（调用方统一报 401，不区分原因）。

    不区分「token 不存在 / 已过期 / 已吊销」的原因：对外泄露这层的差异，
    等于给爆破者一个判断「这个前缀是否存在」的探针。
    """
    if not looks_like_token(plain):
        return None
    row = (await db.execute(
        select(ApiToken).where(ApiToken.token_hash == _hash(plain))
    )).scalar_one_or_none()
    if row is None:
        return None

    now = datetime.now(timezone.utc)

    def _aware(dt):
        # MySQL 取回来的是 naive，直接和 aware 比会抛 TypeError
        if dt is None:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    if row.revoked_at is not None:
        return None
    exp = _aware(row.expires_at)
    if exp is not None and exp < now:
        return None

    user = (await db.execute(
        select(User).where(User.id == row.user_id)
    )).scalar_one_or_none()
    if user is None or not user.is_active:
        return None

    last = _aware(row.last_used_at)
    if last is None or (now - last).total_seconds() > _LAST_USED_THROTTLE:
        row.last_used_at = now
        try:
            await db.flush()
        except Exception as e:  # pragma: no cover - 回写失败不影响鉴权
            logger.warning(f"token #{row.id} last_used_at 回写失败：{e}")

    # token 上下文挂在 session 上，**不挂 user 对象**。
    # 挂 ORM 对象上会被 SQLAlchemy 的 identity map 复用：同一个 session 里
    # 先用 token 认证一次，那个 User 实例就永久带上了 `_token_scopes`，
    # 后续把它当普通 JWT 用户用时仍会被判成只读 —— 表现为「同一请求里
    # 前面一个 token 鉴权把后面的管理员判成只读」，几乎无法归因。
    # 而 session 是请求级的（get_db 每请求一个），挂这里天然不跨请求。
    db.info["token_ctx"] = {
        "token_id": int(row.id),
        "user_id": int(user.id),
        "scopes": _normalize_scopes(row.scopes),
    }
    return user


async def list_tokens(db, user_id: int) -> List[Dict[str, Any]]:
    rows = (await db.execute(
        select(ApiToken).where(ApiToken.user_id == int(user_id))
        .order_by(ApiToken.id.desc())
    )).scalars().all()
    out = []
    for r in rows:
        out.append({
            "id": r.id,
            "name": r.name,
            "prefix": r.prefix,
            "scopes": _normalize_scopes(r.scopes),
            "expires_at": r.expires_at,
            "last_used_at": r.last_used_at,
            "revoked_at": r.revoked_at,
            "active": r.revoked_at is None,
            "created_at": r.created_at,
        })
    return out


async def revoke_token(db, user_id: int, token_id: int,
                       is_admin: bool = False) -> bool:
    row = (await db.execute(
        select(ApiToken).where(ApiToken.id == int(token_id))
    )).scalar_one_or_none()
    if row is None:
        return False
    if not is_admin and int(row.user_id) != int(user_id):
        return False
    if row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
        await db.flush()
    return True


def get_context(db) -> Optional[Dict[str, Any]]:
    """取本次请求的 token 上下文；JWT 请求返回 None。"""
    return (db.info or {}).get("token_ctx") if db is not None else None


def allows_write(db) -> bool:
    """当前请求能否写。

    非 token 请求（JWT）恒为 True —— 写权限由 `_guard_write_permission`
    那套角色/实例授权决定，不在这里重复判断。
    """
    ctx = get_context(db)
    if ctx is None:
        return True
    scopes = ctx.get("scopes") or {}
    return bool(scopes.get("write") or scopes.get("admin"))


def allowed_instance(db, instance_id: Optional[int]) -> bool:
    """token 限定的实例范围。未配置 `instance_ids` 表示不限。"""
    ctx = get_context(db)
    if ctx is None:
        return True
    scopes = ctx.get("scopes") or {}
    ids = scopes.get("instance_ids")
    if not ids:
        return True
    if instance_id is None:
        return False
    return int(instance_id) in [int(i) for i in ids]
