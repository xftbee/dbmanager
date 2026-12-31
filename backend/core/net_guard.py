"""数据库主机地址校验与连接错误归类。

`/instances/test-new`、`/connections/test` 这类接口会让服务端主动连接用户填写的
`host:port`。如果不加约束，任何登录用户都能把平台当内网端口扫描器。

策略（按角色分层，避免一刀切断掉企业内网库）：

- 云元数据地址（169.254.169.254 / metadata.google.internal 等）**所有角色**拒绝；
- `admin`：允许回环与私网（本地开发库、内网实例都是正常用途），仅拒绝链路本地段；
- 非 `admin`（`user`）：解析后的所有 IP 必须是公网地址，回环 / RFC1918 / 链路本地 /
  CGNAT / 保留段一律拒绝 —— 内网库由管理员登记；
- `DB_ALLOWED_HOSTS` 配置的白名单（主机名、IP 或 CIDR）可对非管理员放开指定的内网地址。

注意 DNS Rebinding：这里只做连接前的解析校验，解析与真正建连之间仍存在时间窗。
彻底防御需要在执行器层固定解析结果，当前作为已知残余风险记录在文档里。
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from typing import Iterable, List, Optional

from core.config import settings

logger = logging.getLogger(__name__)


class HostNotAllowed(ValueError):
    """主机地址被安全策略拒绝。"""


_METADATA_HOSTS = {
    "metadata.google.internal",
    "metadata",
    "metadata.goog",
    "instance-data",
    "169.254.169.254",
    "fd00:ec2::254",
}


def _strip_host(host: str) -> str:
    raw = str(host or "").strip()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    return raw.strip().rstrip(".").lower()


def _parse_ip(value: str):
    try:
        ip = ipaddress.ip_address(str(value).split("%")[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        return ip.ipv4_mapped
    return ip


def _allowlist_entries(entries: Optional[Iterable[str]] = None):
    """把 DB_ALLOWED_HOSTS 拆成 (主机名集合, 网络列表)。"""
    names = set()
    nets = []
    for item in (entries if entries is not None else (settings.DB_ALLOWED_HOSTS or [])):
        raw = str(item or "").strip()
        if not raw:
            continue
        if "/" in raw:
            try:
                nets.append(ipaddress.ip_network(raw, strict=False))
            except ValueError:
                continue
        else:
            ip = _parse_ip(raw)
            if ip is not None:
                nets.append(ipaddress.ip_network(ip))
            else:
                names.add(_strip_host(raw))
    return names, nets


def _is_public(ip) -> bool:
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


async def validate_db_host(host: str, role: str = "user") -> None:
    """校验主机地址；不合规抛 HostNotAllowed（调用方转 400 / success=False）。"""
    name = _strip_host(host)
    if not name:
        raise HostNotAllowed("主机地址不能为空")
    if any(ch in name for ch in ("/", "@", " ", "\t", "\n", "\r", "?")):
        raise HostNotAllowed("主机地址格式不合法")

    allow_names, allow_nets = _allowlist_entries()

    # 元数据地址永远拒绝（包括管理员）
    if name in _METADATA_HOSTS:
        raise HostNotAllowed("禁止访问云厂商元数据地址")
    literal = _parse_ip(name)
    if literal is not None and literal in {
        _parse_ip("169.254.169.254"), _parse_ip("fd00:ec2::254"),
    }:
        raise HostNotAllowed("禁止访问云厂商元数据地址")

    if name in allow_names:
        return
    if literal is not None and any(literal in net for net in allow_nets):
        return

    # 解析所有 A/AAAA 记录（字面量 IP 直接作为唯一结果）
    if literal is not None:
        ips = [literal]
    else:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(
                name, None, type=socket.SOCK_STREAM)
        except Exception as e:  # noqa: BLE001
            logger.info("主机名解析失败 host=%s: %s", name, e)
            raise HostNotAllowed("主机名无法解析，请检查地址是否正确")
        ips = [_parse_ip(info[4][0]) for info in infos if info[4]]
        ips = [ip for ip in ips if ip is not None]

    if not ips:
        raise HostNotAllowed("主机名无法解析，请检查地址是否正确")

    for ip in ips:
        if any(ip in net for net in allow_nets):
            continue
        if role == "admin":
            # 管理员可访问内网/本机（平台日常用途），但不允许链路本地段
            if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
                raise HostNotAllowed("该地址属于受限网段，禁止访问")
            continue
        # 非管理员：只允许公网地址
        if not _is_public(ip):
            raise HostNotAllowed(
                "普通用户仅可测试公网地址；内网/本机地址请由管理员登记实例"
                "（或配置 DB_ALLOWED_HOSTS 白名单）"
            )


def describe_connection_error(err, db_type: str = "") -> str:
    """把底层驱动异常归类成可展示的提示，不回显原始异常文本。

    原始文本常带内部 IP、端口、驱动栈信息，返回给前端等于给扫描器报信；
    真正排查用的异常已由调用方 logger 记录。
    """
    if isinstance(err, HostNotAllowed):
        return str(err)
    text = str(err or "")
    low = text.lower()
    if "timed out" in low or "timeout" in low or "超时" in text:
        return "连接超时（请检查主机、端口与网络连通性）"
    if any(k in low for k in ("name or service not known", "nodename nor servname",
                              "getaddrinfo failed", "temporary failure in name resolution",
                              "no address associated")):
        return "主机名无法解析，请检查地址是否正确"
    if any(k in low for k in ("access denied", "authentication", "auth failed",
                              "password authentication", "login failed",
                              "invalid password", "unauthorized", "wrongpass",
                              "noauth")):
        return "认证失败（请检查用户名、密码或认证方式）"
    if "unknown database" in low or ("database" in low and "does not exist" in low):
        return "目标数据库不存在"
    if any(k in low for k in ("connection refused", "can't connect", "cannot connect",
                              "connection reset", "unreachable", "econnrefused",
                              "errno 111", "errno 61", "no route to host")):
        return "连接被拒绝或网络不可达（请检查主机与端口）"
    if any(k in low for k in ("ssl", "certificate", "tls")):
        return "TLS/SSL 握手失败（请检查证书与加密配置）"
    return "连接失败（请检查主机、端口、账号密码与网络连通性）"
