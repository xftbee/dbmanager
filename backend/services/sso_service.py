"""SSO：LDAP 与 OIDC 两种接入。

## 为什么两种都自己写而不是引库

LDAP 有 `ldap3`，OIDC 有 `authlib` —— 但两者都只解决「协议怎么走」，
真正要写的是「谁是我平台里的哪个用户、给他什么角色」。这层映射每个企业都不一样，
引库反而要绕着它的抽象走。

## 三条安全口径（都是容易写错的地方）

1. **OIDC 的 `id_token` 必须先验签再取字段。**
   直接把 token 当 base64 JSON 解出来读 `sub`，等于相信客户端递过来的白条。
   攻击者伪造一个 `{"sub": "admin"}` 就能登进来。这里强制要求非对称算法，
   显式拒绝 `none` 与所有 `HS*`（对称算法用 client_secret 验签，而 secret
   在多处共享，验签就失去意义）。

2. **SSO 登录不自动接管同名本地账号。**
   按 `external_id` 找用户；找不到就按配置决定是否新建。绝不「用户名相同就绑定」——
   否则能改 LDAP 目录的运维能直接变成平台 admin。需要合并历史账号时由管理员显式绑定。

3. **state 与 nonce 一次性且带 TTL。**
   不回放 state 就会有人拿自己的授权码诱导别人访问 callback 完成登录（CSRF）；
   不校验 nonce 则重放的 id_token 永远有效。单机内存够用，多副本需换 Redis（已知缺口）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlparse

import httpx
import jwt
from sqlalchemy import delete, select, update

from core.config import settings
from core.encryption import decrypt_password, encrypt_password
from core.logger import logger
from models.access import SsoAuthState, SsoLoginCode, SsoProvider
from models.user import User


# state / nonce 暂存：{key: (payload, expire_at)}
_PENDING: Dict[str, Tuple[Dict[str, Any], float]] = {}
_PENDING_TTL = 600  # 10 分钟，够走完一次授权码流程


def _gc_pending() -> None:
    now = time.time()
    for k in [k for k, (_, exp) in _PENDING.items() if exp < now]:
        _PENDING.pop(k, None)


def put_pending(state: str, payload: Dict[str, Any]) -> None:
    _gc_pending()
    _PENDING[state] = (payload, time.time() + _PENDING_TTL)


def pop_pending(state: str) -> Optional[Dict[str, Any]]:
    """取出即删除 —— 一次性，重放拿不到。"""
    _gc_pending()
    item = _PENDING.pop(state, None)
    if not item:
        return None
    payload, exp = item
    if exp < time.time():
        return None
    return payload


# ── 持久化版本（跨 worker / 重启；修复 issue #8） ────────────────────────
STATE_COOKIE = "dbm_oidc_state"
_STATE_TTL = 600
_LOGIN_CODE_TTL = 60


def _sha(value: str) -> str:
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def put_state(db, state: str, payload: Dict[str, Any], *,
                    binding: str, provider_id: int, ttl: int = _STATE_TTL) -> None:
    """保存 OIDC pending state，并绑定发起登录的浏览器 Cookie 值。

    `binding` 只存哈希；回调时必须由同一浏览器携带同值 Cookie 才能消费，
    否则攻击者可以拿自己发起的 state+code 诱导受害者回调（登录 CSRF）。
    """
    now = _utcnow_naive()
    db.add(SsoAuthState(
        state_hash=_sha(state),
        provider_id=int(provider_id),
        payload=json.dumps(payload, ensure_ascii=False),
        binding_hash=_sha(binding),
        expires_at=now + timedelta(seconds=int(ttl)),
        created_at=now,
    ))
    await db.execute(delete(SsoAuthState).where(SsoAuthState.expires_at < now))
    await db.flush()


async def pop_state(db, state: str, *, binding: Optional[str]) -> Optional[Dict[str, Any]]:
    """原子消费 state：过期 / 已使用 / Cookie 绑定不符都返回 None。"""
    if not state or not binding:
        return None
    digest = _sha(state)
    row = await db.get(SsoAuthState, digest)
    now = _utcnow_naive()
    if row is None:
        return None
    exp = row.expires_at
    if exp is not None and exp.tzinfo is not None:
        exp = exp.replace(tzinfo=None)
    if exp is None or exp < now:
        return None
    if not hmac.compare_digest(str(row.binding_hash), _sha(binding)):
        return None
    res = await db.execute(delete(SsoAuthState).where(SsoAuthState.state_hash == digest))
    await db.flush()
    if getattr(res, "rowcount", 0) != 1:
        return None
    try:
        return json.loads(row.payload)
    except Exception:
        return None


async def issue_login_code(db, user_id: int, ttl: int = _LOGIN_CODE_TTL) -> str:
    """生成 redirect 模式的一次性短期登录码（替代把 token 放进 URL query）。"""
    code = secrets.token_urlsafe(32)
    now = _utcnow_naive()
    db.add(SsoLoginCode(
        code_hash=_sha(code),
        user_id=int(user_id),
        expires_at=now + timedelta(seconds=int(ttl)),
        created_at=now,
    ))
    await db.execute(delete(SsoLoginCode).where(
        SsoLoginCode.expires_at < now - timedelta(minutes=10)))
    await db.flush()
    return code


async def consume_login_code(db, code: str) -> Optional[int]:
    """一次性消费登录码，返回 user_id；无效/过期/已使用返回 None。"""
    if not code:
        return None
    digest = _sha(code)
    now = _utcnow_naive()
    row = await db.get(SsoLoginCode, digest)
    if row is None:
        return None
    exp = row.expires_at
    if exp is not None and exp.tzinfo is not None:
        exp = exp.replace(tzinfo=None)
    if exp is None or exp < now or row.consumed_at is not None:
        return None
    # 条件更新保证并发兑换只有一个成功
    res = await db.execute(
        update(SsoLoginCode)
        .where(SsoLoginCode.code_hash == digest,
               SsoLoginCode.consumed_at.is_(None),
               SsoLoginCode.expires_at >= now)
        .values(consumed_at=now)
    )
    await db.flush()
    if getattr(res, "rowcount", 0) != 1:
        return None
    return int(row.user_id)


def validate_redirect_target(target: str) -> str:
    """校验 post_login_redirect：只允许站内相对路径或 SSO_ALLOWED_REDIRECT_ORIGINS 白名单。"""
    raw = str(target or "").strip()
    if not raw:
        raise ValueError("post_login_redirect 为空")
    if any(ch in raw for ch in ("\r", "\n", "\x00")):
        raise ValueError("post_login_redirect 含非法字符")
    if raw.startswith("/") and not raw.startswith("//"):
        return raw
    allowed = set(getattr(settings, "SSO_ALLOWED_REDIRECT_ORIGINS", []) or [])
    parsed = urlparse(raw)
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
    if parsed.scheme in ("http", "https") and origin in allowed:
        return raw
    raise ValueError(
        "post_login_redirect 仅允许站内相对路径，或配置在 "
        "SSO_ALLOWED_REDIRECT_ORIGINS 白名单中的来源"
    )


# ── 配置读写 ─────────────────────────────────────────────────────────────
def load_config(provider: SsoProvider) -> Dict[str, Any]:
    """解密 provider 配置。解密失败返回空 dict，让调用方按「未配置」处理。"""
    try:
        return json.loads(decrypt_password(provider.config))
    except Exception as e:
        logger.warning(f"SSO provider #{provider.id} 配置解密失败：{e}")
        return {}


def dump_config(cfg: Dict[str, Any]) -> str:
    return encrypt_password(json.dumps(cfg, ensure_ascii=False))


def mask_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """回显给前端时把密钥类字段打码。

    只打码不回传明文：配置页是 GET 也能拉到的地方，明文 secret 落在浏览器
    缓存或前端日志里，等于把企业目录的凭据复制了一份到不可控的位置。
    """
    secret_keys = ("bind_password", "client_secret", "secret")
    out = {}
    for k, v in cfg.items():
        if k in secret_keys and v:
            out[k] = "******"
        else:
            out[k] = v
    return out


def role_from_groups(provider: SsoProvider, groups: List[str]) -> Optional[str]:
    """按组映射角色，命中多个取权限最高的。

    取最高而不是最后一个：组的返回顺序由目录服务决定，不稳定。
    按「最后一个命中」会让同一个人两次登录拿到不同角色。
    """
    if not provider.group_role_map:
        return None
    try:
        mapping = json.loads(provider.group_role_map)
    except (ValueError, TypeError):
        return None
    if not isinstance(mapping, dict):
        return None
    order = {"readonly": 0, "user": 1, "admin": 2}
    best: Optional[str] = None
    for g in groups or []:
        role = mapping.get(g)
        if role in order and (best is None or order[role] > order[best]):
            best = role
    return best


# ── LDAP ────────────────────────────────────────────────────────────────
def ldap_authenticate(cfg: Dict[str, Any], username: str,
                      password: str) -> Dict[str, Any]:
    """bind 校验 + 取用户属性与组。

    空密码必须直接拒绝：LDAP 的 simple bind 用空密码会变成 **匿名绑定**，
    服务端返回成功。很多实现就栽在这里 —— 以为验证通过了，实际谁都能进。
    """
    import ldap3
    from ldap3.core.exceptions import LDAPException

    if not password:
        raise ValueError("密码不能为空（LDAP 空密码会被当作匿名绑定）")
    if not username:
        raise ValueError("用户名不能为空")

    server_uri = cfg.get("server_uri")
    if not server_uri:
        raise ValueError("未配置 server_uri")

    base_dn = cfg.get("base_dn", "")
    attr_uid = cfg.get("attr_uid", "uid")
    user_filter = cfg.get("user_filter") or f"({attr_uid}={username})"
    # 支持 {username} 占位，方便写 (sAMAccountName={username})
    if "{username}" in user_filter:
        user_filter = user_filter.replace("{username}", ldap3.utils.conv.escape_filter_chars(username))

    server = ldap3.Server(
        server_uri,
        use_ssl=bool(cfg.get("use_ssl", False)),
        get_info=ldap3.NONE,
        connect_timeout=int(cfg.get("timeout", 8)),
    )
    tls = None
    if cfg.get("start_tls"):
        import ssl as _ssl
        tls = ldap3.Tls(validate=_ssl.CERT_REQUIRED if cfg.get("tls_verify", True) else _ssl.CERT_NONE)

    try:
        # 1) 用服务账号搜出用户 DN
        bind_dn = cfg.get("bind_dn")
        bind_pwd = cfg.get("bind_password", "")
        if bind_dn:
            svc = ldap3.Connection(server, user=bind_dn, password=bind_pwd,
                                   auto_bind=True, raise_exceptions=True,
                                   authentication=ldap3.SIMPLE, tls=tls)
        else:
            svc = ldap3.Connection(server, auto_bind=True, raise_exceptions=True, tls=tls)

        attrs = [attr_uid,
                 cfg.get("attr_mail", "mail"),
                 cfg.get("attr_display", "cn"),
                 cfg.get("attr_group", "memberOf")]
        svc.search(search_base=base_dn, search_filter=user_filter,
                   search_scope=ldap3.SUBTREE, attributes=attrs, size_limit=2)
        entries = list(svc.response or [])
        svc.unbind()

        if not entries:
            raise ValueError("目录中未找到该用户")
        if len(entries) > 1:
            # 匹配到多个说明过滤器写宽了（比如用 cn 而不是 uid）。
            # 这时挑第一个等于随机分配身份，必须报错让人去改配置。
            raise ValueError(f"过滤器匹配到 {len(entries)} 条记录，请收窄 user_filter")

        dn = entries[0]["dn"]
        attrs_map = entries[0].get("attributes") or {}

        # 2) 用用户自己的密码再 bind 一次 —— 这才是"验证密码"
        user_conn = ldap3.Connection(server, user=dn, password=password,
                                     auto_bind=True, raise_exceptions=True,
                                     authentication=ldap3.SIMPLE, tls=tls)
        user_conn.unbind()
    except LDAPException as e:
        raise ValueError(f"LDAP 认证失败：{e}")

    def _one(key: str) -> Optional[str]:
        v = attrs_map.get(key)
        if isinstance(v, (list, tuple)):
            return str(v[0]) if v else None
        return str(v) if v else None

    def _many(key: str) -> List[str]:
        v = attrs_map.get(key)
        if v is None:
            return []
        if isinstance(v, (list, tuple)):
            return [str(x) for x in v]
        return [str(v)]

    groups = _many(cfg.get("attr_group", "memberOf"))
    # memberOf 是完整 DN，配置里通常写 CN=xxx 的短名，这里同时给出两种形态
    groups += [g.split(",")[0].split("=")[-1] for g in groups if "=" in g]

    return {
        "external_id": dn,
        "username": _one(attr_uid) or username,
        "email": _one(cfg.get("attr_mail", "mail")),
        "full_name": _one(cfg.get("attr_display", "cn")),
        "groups": sorted(set(groups)),
    }


# ── OIDC ────────────────────────────────────────────────────────────────
def _b64url_decode(seg: str) -> bytes:
    pad = "=" * (-len(seg) % 4)
    return base64.urlsafe_b64decode(seg + pad)


def decode_id_token_unverified(token: str) -> Dict[str, Any]:
    """只用于读取 header/kid 与拿 iss 去发现 jwks，**不能**用于取用户身份。"""
    try:
        header = json.loads(_b64url_decode(token.split(".")[0]))
    except Exception:
        raise ValueError("id_token 格式非法")
    return header


def verify_id_token(id_token: str, cfg: Dict[str, Any],
                    nonce: Optional[str] = None) -> Dict[str, Any]:
    """验签 + 校验 aud/iss/exp/nonce。返回 claims。

    显式拒绝 `none` 与 `HS*`：前者是"不签名"（任何人都能伪造），
    后者用 client_secret 做 HMAC —— 而 client_secret 同时发给所有客户端，
    等于用共享口令当签名密钥，验签形同虚设。
    """
    header = decode_id_token_unverified(id_token)
    alg = str(header.get("alg") or "")
    if alg.lower() == "none" or alg.upper().startswith("HS"):
        raise ValueError(f"拒绝不安全的 id_token 签名算法：{alg}")
    if not alg.upper().startswith(("RS", "ES", "PS")):
        raise ValueError(f"不支持的签名算法：{alg}")

    jwks = cfg.get("jwks")
    if not jwks:
        jwks_uri = cfg.get("jwks_uri")
        if not jwks_uri:
            raise ValueError("未配置 jwks_uri，无法验签")
        resp = httpx.get(jwks_uri, timeout=10, follow_redirects=True)
        resp.raise_for_status()
        jwks = resp.json()
        cfg["jwks"] = jwks  # 同一进程内复用，避免每次登录打一次 provider

    # PyJWT 的 PyJWKClient 要 URL；这里已经拿到 jwks 字典，直接按 kid 选 key
    kid = header.get("kid")
    keys = jwks.get("keys") or []
    candidates = [k for k in keys if not kid or k.get("kid") == kid] or keys
    if not candidates:
        raise ValueError("JWKS 中没有可用公钥")

    last_err: Optional[Exception] = None
    claims = None
    for jwk in candidates:
        try:
            public_key = jwt.PyJWK(jwk).key
            claims = jwt.decode(
                id_token,
                key=public_key,
                algorithms=[alg],
                audience=cfg.get("client_id"),
                issuer=cfg.get("issuer"),
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
            break
        except Exception as e:
            last_err = e
            continue
    if claims is None:
        raise ValueError(f"id_token 校验失败：{last_err}")

    if nonce is not None and claims.get("nonce") != nonce:
        raise ValueError("nonce 不匹配，疑似重放")

    return claims


def oidc_authorize_url(cfg: Dict[str, Any], state: str, nonce: str) -> str:
    ep = cfg.get("authorization_endpoint")
    if not ep:
        raise ValueError("未配置 authorization_endpoint")
    params = {
        "response_type": "code",
        "client_id": cfg.get("client_id"),
        "redirect_uri": cfg.get("redirect_uri"),
        "scope": cfg.get("scopes") or "openid profile email",
        "state": state,
        "nonce": nonce,
    }
    sep = "&" if "?" in ep else "?"
    return f"{ep}{sep}{urlencode(params)}"


def oidc_exchange(cfg: Dict[str, Any], code: str) -> Dict[str, Any]:
    """授权码换 token。用 client_secret_basic 优先，退化到 POST body。"""
    ep = cfg.get("token_endpoint")
    if not ep:
        raise ValueError("未配置 token_endpoint")
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": cfg.get("redirect_uri"),
        "client_id": cfg.get("client_id"),
    }
    auth = None
    secret = cfg.get("client_secret")
    if secret and cfg.get("token_auth_method", "basic") == "basic":
        auth = (cfg.get("client_id"), secret)
    elif secret:
        data["client_secret"] = secret

    resp = httpx.post(ep, data=data, auth=auth, timeout=15, follow_redirects=True)
    if resp.status_code >= 400:
        raise ValueError(f"换取 token 失败：HTTP {resp.status_code} {resp.text[:200]}")
    return resp.json()


def oidc_identity(cfg: Dict[str, Any], claims: Dict[str, Any]) -> Dict[str, Any]:
    ukey = cfg.get("username_claim", "preferred_username")
    ekey = cfg.get("email_claim", "email")
    nkey = cfg.get("name_claim", "name")
    gkey = cfg.get("groups_claim", "groups")

    groups = claims.get(gkey) or []
    if isinstance(groups, str):
        groups = [groups]

    return {
        "external_id": str(claims.get("sub")),
        "username": str(claims.get(ukey) or claims.get("sub")),
        "email": claims.get(ekey),
        "full_name": claims.get(nkey),
        "groups": [str(g) for g in groups],
    }


# ── 用户映射 ────────────────────────────────────────────────────────────
async def map_user(db, provider: SsoProvider, identity: Dict[str, Any]) -> User:
    """把外部身份映射成本地用户。

    只按 (sso_provider_id, external_id) 精确查；不做「同名自动接管」。
    见模块头第 2 条。
    """
    if not identity.get("external_id"):
        raise ValueError("外部身份缺少唯一标识（sub/DN）")

    user = (await db.execute(
        select(User).where(
            User.sso_provider_id == provider.id,
            User.external_id == identity["external_id"],
        )
    )).scalar_one_or_none()

    if user is not None:
        if not user.is_active:
            raise ValueError("该账户在平台内已被禁用")
        # 每次登录同步一次角色与显示名：目录里调了组，平台内应该跟着变
        role = role_from_groups(provider, identity.get("groups") or [])
        if role:
            user.role = role
        if identity.get("full_name"):
            user.full_name = identity["full_name"]
        if identity.get("email"):
            user.email = identity["email"]
        return user

    if not provider.auto_create_user:
        raise ValueError(
            "平台内没有绑定该目录账号的用户。"
            "请管理员在「用户管理」里为新用户开通，或为该账号绑定 SSO。"
        )

    base_name = (identity.get("username") or "sso").strip()[:40]
    username = base_name
    n = 1
    while (await db.execute(
            select(User.id).where(User.username == username))).scalar_one_or_none() is not None:
        n += 1
        username = f"{base_name}_{n}"
        if n > 50:
            raise ValueError("无法生成唯一用户名，请检查目录配置")

    email = identity.get("email") or f"{username}@{provider.name.lower()}.sso"
    # email 唯一约束也要防撞：目录里两个账号邮箱相同是常见脏数据
    if (await db.execute(select(User.id).where(User.email == email))).scalar_one_or_none() is not None:
        email = f"{username}.{provider.id}@{provider.name.lower()}.sso"

    user = User(
        username=username,
        email=email,
        hashed_password=None,          # SSO 用户没有本地密码
        full_name=identity.get("full_name") or username,
        role=role_from_groups(provider, identity.get("groups") or [])
             or provider.default_role or "user",
        is_active=True,
        auth_source=provider.type,
        external_id=identity["external_id"],
        sso_provider_id=provider.id,
    )
    db.add(user)
    await db.flush()
    return user
