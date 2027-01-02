"""实例账号与参数只读巡检（issue #16）。

只读原则
--------
- 全部查询都是 `SELECT`（`mysql.user` / `information_schema.USER_PRIVILEGES` /
  `SHOW VARIABLES` / `pg_roles` / `pg_settings`），不执行任何 ALTER / SET /
  CREATE USER / 改密。
- 返回结构与日志里**不含密码**：密码只用于执行器建连，连 `authentication_string`
  也不取（只取「是否为空」的布尔表达式），避免哈希进接口响应或审计。
- 某一类查询因权限不足失败时，该维度标 `available=False` 并带原因，不阻塞另一维度，
  也不把「没查到」写成「没问题」。
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

MYSQL_TYPES = {"mysql", "mariadb", "tidb", "oceanbase"}
PG_TYPES = {"postgresql", "postgres", "opengauss", "greenplum"}

# ── 只读查询 ────────────────────────────────────────────────────────────
MYSQL_SQL_ACCOUNTS = (
    "SELECT user, host, account_locked, password_expired, password_lifetime, plugin, "
    "(authentication_string = '') AS empty_password FROM mysql.user"
)
MYSQL_SQL_GLOBAL_PRIVS = (
    "SELECT grantee, privilege_type FROM information_schema.USER_PRIVILEGES"
)
MYSQL_SQL_PARAMS = (
    "SHOW VARIABLES WHERE Variable_name IN ("
    "'max_connections','binlog_format','slow_query_log','long_query_time',"
    "'local_infile','log_bin','default_password_lifetime','require_secure_transport')"
)
PG_SQL_ACCOUNTS = (
    "SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolcanlogin, "
    "rolvaliduntil, rolconnlimit FROM pg_roles WHERE rolcanlogin = true"
)
PG_SQL_PARAMS = (
    "SELECT name, setting FROM pg_settings WHERE name IN ("
    "'max_connections','log_min_duration_statement','logging_collector',"
    "'ssl','password_encryption','shared_buffers','work_mem')"
)

#: 权限过大判定里值得警惕的全局权限
MYSQL_DANGEROUS_PRIVS = {"ALL PRIVILEGES", "SUPER", "GRANT OPTION", "FILE", "PROCESS", "SHUTDOWN"}

#: 参数基线：name -> {recommended, check, message}
MYSQL_PARAM_BASELINES: Dict[str, Dict[str, Any]] = {
    "max_connections": {
        "recommended": ">= 100", "check": "min", "min": 100,
        "message": "max_connections 偏低，业务高峰易出现连接打满",
    },
    "binlog_format": {
        "recommended": "ROW", "check": "in", "values": ["ROW"],
        "message": "binlog_format 非 ROW，主从不一致与数据恢复风险高",
    },
    "log_bin": {
        "recommended": "ON", "check": "bool_true",
        "message": "未开启 binlog，无法做时间点恢复/回滚",
    },
    "slow_query_log": {
        "recommended": "ON", "check": "bool_true",
        "message": "未开启慢查询日志，慢 SQL 无法观测",
    },
    "long_query_time": {
        "recommended": "<= 1 秒", "check": "max", "max": 1.0,
        "message": "long_query_time 过大，慢查询阈值过松",
    },
    "local_infile": {
        "recommended": "OFF", "check": "bool_false",
        "message": "local_infile 开启存在客户端本地文件读取风险",
    },
    "require_secure_transport": {
        "recommended": "ON", "check": "bool_true", "level": "info",
        "message": "未强制 TLS 传输（require_secure_transport=OFF）",
    },
}

PG_PARAM_BASELINES: Dict[str, Dict[str, Any]] = {
    "max_connections": {
        "recommended": ">= 100", "check": "min", "min": 100,
        "message": "max_connections 偏低，业务高峰易出现连接打满",
    },
    "log_min_duration_statement": {
        "recommended": "1..1000 ms（不可为 -1）", "check": "pg_slowlog",
        "message": "log_min_duration_statement 未开启或阈值过松",
    },
    "logging_collector": {
        "recommended": "on", "check": "pg_on",
        "message": "logging_collector 未开启，慢查询日志可能未落盘",
    },
    "ssl": {
        "recommended": "on", "check": "pg_on", "level": "info",
        "message": "未开启 SSL（ssl=off）",
    },
    "password_encryption": {
        "recommended": "scram-sha-256", "check": "pg_pwenc",
        "message": "口令加密算法不是 scram-sha-256",
    },
}

_TRUE = {"on", "1", "true", "yes", "y"}
_FALSE = {"off", "0", "false", "no", "n"}


def _s(v: Any) -> str:
    return "" if v is None else str(v)


def _truthy(v: Any) -> Optional[bool]:
    s = _s(v).strip().lower()
    if s in _TRUE:
        return True
    if s in _FALSE:
        return False
    return None


def _num(v: Any) -> Optional[float]:
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


# ── 基线评估（纯函数，便于单测）──────────────────────────────────────────
def evaluate_mysql_parameters(values: Dict[str, str]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """返回 (items, findings)。"""
    items: List[Dict[str, Any]] = []
    findings: List[Dict[str, Any]] = []
    for name, spec in MYSQL_PARAM_BASELINES.items():
        current = values.get(name)
        if current is None:
            items.append({"name": name, "current": None, "recommended": spec["recommended"],
                          "status": "unknown", "message": "未采集到该参数"})
            continue
        ok = _check_param(current, spec)
        level = spec.get("level", "warn")
        status = "ok" if ok else ("warn" if level != "info" else "info")
        items.append({
            "name": name, "current": _s(current), "recommended": spec["recommended"],
            "status": status, "message": "符合基线" if ok else spec["message"],
        })
        if not ok:
            findings.append({
                "code": f"param_{name}", "category": "parameter", "target": name,
                "level": level, "message": f"{spec['message']}（当前 {current}，建议 {spec['recommended']}）",
            })
    return items, findings


def evaluate_pg_parameters(values: Dict[str, str]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    items: List[Dict[str, Any]] = []
    findings: List[Dict[str, Any]] = []
    for name, spec in PG_PARAM_BASELINES.items():
        current = values.get(name)
        if current is None:
            items.append({"name": name, "current": None, "recommended": spec["recommended"],
                          "status": "unknown", "message": "未采集到该参数"})
            continue
        ok = _check_pg_param(current, spec)
        level = spec.get("level", "warn")
        status = "ok" if ok else ("warn" if level != "info" else "info")
        items.append({
            "name": name, "current": _s(current), "recommended": spec["recommended"],
            "status": status, "message": "符合基线" if ok else spec["message"],
        })
        if not ok:
            findings.append({
                "code": f"param_{name}", "category": "parameter", "target": name,
                "level": level, "message": f"{spec['message']}（当前 {current}，建议 {spec['recommended']}）",
            })
    return items, findings


def _check_param(current: Any, spec: Dict[str, Any]) -> bool:
    chk = spec["check"]
    if chk == "min":
        n = _num(current)
        return n is not None and n >= spec["min"]
    if chk == "max":
        n = _num(current)
        return n is not None and n <= spec["max"]
    if chk == "in":
        return _s(current).strip().upper() in [v.upper() for v in spec["values"]]
    if chk == "bool_true":
        return _truthy(current) is True
    if chk == "bool_false":
        return _truthy(current) is False
    return True


def _check_pg_param(current: Any, spec: Dict[str, Any]) -> bool:
    chk = spec["check"]
    if chk == "min":
        n = _num(current)
        return n is not None and n >= spec["min"]
    if chk == "pg_slowlog":
        n = _num(current)
        return n is not None and 0 <= n <= 1000
    if chk == "pg_on":
        return _s(current).strip().lower() in ("on", "true", "1")
    if chk == "pg_pwenc":
        return _s(current).strip().lower() == "scram-sha-256"
    return True


def evaluate_mysql_accounts(account_rows: List[List[Any]],
                            priv_rows: Optional[List[List[Any]]] = None,
                            default_password_lifetime: Optional[str] = None
                            ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """输入 mysql.user 行（user,host,locked,expired,lifetime,plugin,empty_password）
    与 USER_PRIVILEGES 行（grantee,privilege_type）。"""
    privs: Dict[str, List[str]] = {}
    for row in priv_rows or []:
        if len(row) < 2:
            continue
        grantee = _s(row[0]).replace("'", "").replace("`", "").strip().lower()
        privs.setdefault(grantee, []).append(_s(row[1]).strip().upper())

    dpl_num = _num(default_password_lifetime)
    global_policy_off = (dpl_num is None or dpl_num <= 0)

    items: List[Dict[str, Any]] = []
    findings: List[Dict[str, Any]] = []
    for row in account_rows:
        vals = list(row) + [None] * 7
        user, host, locked, expired, lifetime, plugin, empty_pw = vals[:7]
        user_s, host_s = _s(user), _s(host)
        key = f"{user_s.lower()}@{host_s.lower()}"
        account_privs = sorted(set(privs.get(key, [])))
        issues: List[Dict[str, Any]] = []

        if user_s == "":
            issues.append({"code": "anonymous_account", "level": "high",
                           "message": "存在匿名账号（user 为空）"})
        if _truthy(empty_pw) is True:
            issues.append({"code": "empty_password", "level": "critical",
                           "message": "账号密码为空"})
        lifetime_ok = _num(lifetime) is not None and _num(lifetime) > 0
        if not lifetime_ok and global_policy_off:
            issues.append({"code": "no_password_policy", "level": "medium",
                           "message": "无密码过期策略（password_lifetime 与全局默认都未设置）"})
        if _s(expired).upper() in ("Y", "YES", "1", "TRUE"):
            issues.append({"code": "password_expired", "level": "medium",
                           "message": "密码已过期"})
        if account_privs:
            dangerous = [p for p in account_privs if p in MYSQL_DANGEROUS_PRIVS]
            if dangerous and user_s.lower() != "root":
                issues.append({
                    "code": "privilege_excessive", "level": "high",
                    "message": f"全局权限过大：{', '.join(dangerous)}",
                })
        if user_s.lower() == "root" and host_s.strip() in ("%", "0.0.0.0"):
            issues.append({"code": "root_remote", "level": "high",
                           "message": f"root 允许远程登录（host={host_s}）"})

        for it in issues:
            f = dict(it, category="account", target=f"{user_s}@{host_s}")
            findings.append(f)
        items.append({
            "user": user_s, "host": host_s,
            "locked": _s(locked).upper() in ("Y", "YES", "1", "TRUE"),
            "password_expired": _s(expired).upper() in ("Y", "YES", "1", "TRUE"),
            "password_lifetime": _num(lifetime),
            "plugin": _s(plugin) or None,
            "privileges": account_privs,
            "privilege_summary": (", ".join(account_privs[:8]) + ("…" if len(account_privs) > 8 else ""))
            if account_privs else "无全局权限",
            "issues": issues,
        })
    return items, findings


def evaluate_pg_accounts(account_rows: List[List[Any]]
                         ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """输入 pg_roles 行（rolname,rolsuper,rolcreaterole,rolcreatedb,rolcanlogin,rolvaliduntil,rolconnlimit）。"""
    items: List[Dict[str, Any]] = []
    findings: List[Dict[str, Any]] = []
    for row in account_rows:
        vals = list(row) + [None] * 7
        name, superu, createrole, createdb, canlogin, validuntil, connlimit = vals[:7]
        name_s = _s(name)
        is_super = _truthy(superu) is True
        is_createrole = _truthy(createrole) is True
        is_createdb = _truthy(createdb) is True
        issues: List[Dict[str, Any]] = []

        if validuntil is None or _s(validuntil).strip() == "":
            issues.append({"code": "no_password_policy", "level": "medium",
                           "message": "无密码过期策略（rolvaliduntil 为空）"})
        privs = []
        if is_super:
            privs.append("SUPERUSER")
        if is_createrole:
            privs.append("CREATEROLE")
        if is_createdb:
            privs.append("CREATEDB")
        if is_super and name_s != "postgres":
            issues.append({"code": "privilege_excessive", "level": "high",
                           "message": "非默认账号拥有超级用户权限"})
        elif is_createrole:
            issues.append({"code": "privilege_excessive", "level": "medium",
                           "message": "账号拥有 CREATEROLE 权限"})
        for it in issues:
            findings.append(dict(it, category="account", target=name_s))

        items.append({
            "user": name_s, "host": None,
            "locked": not (_truthy(canlogin) is True),
            "password_expired": False,
            "password_lifetime": None,
            "valid_until": _s(validuntil) or None,
            "connection_limit": _num(connlimit),
            "privileges": privs,
            "privilege_summary": ", ".join(privs) if privs else "普通登录账号",
            "issues": issues,
        })
    return items, findings


# ── 采集 ────────────────────────────────────────────────────────────────
async def _exec(db_type: str, instance: Any, password: str, sql: str,
                limit: int = 500) -> Dict[str, Any]:
    database = getattr(instance, "database", None) or (
        "postgres" if db_type in PG_TYPES else "mysql")
    if db_type in PG_TYPES:
        from services.db_executor import PostgreSQLExecutor
        return await PostgreSQLExecutor.execute_query(instance, password, database, sql, limit)
    from services.db_executor import MySQLExecutor
    return await MySQLExecutor.execute_query(instance, password, database, sql, limit)


def _param_values(res: Dict[str, Any]) -> Dict[str, str]:
    rows = res.get("rows") or []
    out: Dict[str, str] = {}
    for row in rows:
        if len(row) >= 2 and row[0] is not None:
            out[_s(row[0])] = _s(row[1])
    return out


async def _mysql_audit(instance: Any, password: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    params_res: Optional[Dict[str, Any]] = None
    # 参数（失败不阻塞账号）
    try:
        params_res = await _exec("mysql", instance, password, MYSQL_SQL_PARAMS)
        pvals = _param_values(params_res)
        items, pfind = evaluate_mysql_parameters(pvals)
        out["parameters"] = {"available": True, "error": None, "items": items}
    except Exception as e:  # noqa: BLE001
        pfind = []
        out["parameters"] = {"available": False, "error": str(e)[:300], "items": []}
        pvals = {}

    try:
        acc_res = await _exec("mysql", instance, password, MYSQL_SQL_ACCOUNTS)
        acc_rows = acc_res.get("rows") or []
    except Exception as e:  # noqa: BLE001
        out["accounts"] = {"available": False, "error": str(e)[:300], "items": [],
                           "note": "账号巡检需要 SELECT mysql.user 权限"}
        return {"accounts": out["accounts"], "parameters": out["parameters"],
                "findings": pfind}
    priv_rows: Optional[List[List[Any]]] = None
    priv_error = None
    try:
        priv_res = await _exec("mysql", instance, password, MYSQL_SQL_GLOBAL_PRIVS)
        priv_rows = priv_res.get("rows") or []
    except Exception as e:  # noqa: BLE001
        priv_error = str(e)[:200]
    items, afind = evaluate_mysql_accounts(
        acc_rows, priv_rows, pvals.get("default_password_lifetime"))
    out["accounts"] = {
        "available": True, "error": None, "items": items,
        "privileges_available": priv_rows is not None,
        "privileges_error": priv_error,
        "note": None if priv_rows is not None else "未取到全局权限，权限摘要为空（不代表无权限）",
    }
    return {"accounts": out["accounts"], "parameters": out["parameters"],
            "findings": afind + pfind}


async def _pg_audit(instance: Any, password: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    pfind: List[Dict[str, Any]] = []
    try:
        params_res = await _exec("postgresql", instance, password, PG_SQL_PARAMS)
        items, pfind = evaluate_pg_parameters(_param_values(params_res))
        out["parameters"] = {"available": True, "error": None, "items": items}
    except Exception as e:  # noqa: BLE001
        out["parameters"] = {"available": False, "error": str(e)[:300], "items": []}
    afind: List[Dict[str, Any]] = []
    try:
        acc_res = await _exec("postgresql", instance, password, PG_SQL_ACCOUNTS)
        items, afind = evaluate_pg_accounts(acc_res.get("rows") or [])
        out["accounts"] = {
            "available": True, "error": None, "items": items,
            "note": "PostgreSQL 无匿名账号概念；空密码由 pg_hba.conf 认证方式控制，SQL 侧不可判定",
        }
    except Exception as e:  # noqa: BLE001
        out["accounts"] = {"available": False, "error": str(e)[:300], "items": [],
                           "note": "账号巡检需要读取 pg_roles 权限"}
    return {"accounts": out["accounts"], "parameters": out["parameters"],
            "findings": afind + pfind}


async def inspect_instance(instance: Any, password: Optional[str] = None,
                           *, include_accounts: bool = True,
                           include_parameters: bool = True) -> Dict[str, Any]:
    """只读巡检一个实例。返回结构里**没有任何密码字段**。"""
    from services.instance_service import InstanceService

    db_type = (getattr(instance, "db_type", None) or "").lower()
    base = {
        "instance_id": getattr(instance, "id", None),
        "instance_name": getattr(instance, "name", None),
        "db_type": db_type,
        "checked_at": datetime.now().isoformat(),
        "readonly": True,
    }
    if db_type not in MYSQL_TYPES and db_type not in PG_TYPES:
        return {
            **base, "supported": False,
            "reason": f"{db_type or '未知'} 暂不支持账号/参数巡检（当前支持 MySQL 系与 PostgreSQL 系）",
            "accounts": None, "parameters": None, "findings": [], "summary": {},
        }
    if password is None:
        password = InstanceService.get_decrypted_password(instance) or ""

    runner = _mysql_audit if db_type in MYSQL_TYPES else _pg_audit
    res = await runner(instance, password)
    accounts = res["accounts"] if include_accounts else None
    parameters = res["parameters"] if include_parameters else None
    findings = []
    if accounts:
        findings += [f for f in res["findings"] if f.get("category") == "account"]
    if parameters:
        findings += [f for f in res["findings"] if f.get("category") == "parameter"]
    summary = {
        "critical": sum(1 for f in findings if f["level"] == "critical"),
        "high": sum(1 for f in findings if f["level"] == "high"),
        "medium": sum(1 for f in findings if f["level"] == "medium"),
        "warn": sum(1 for f in findings if f["level"] == "warn"),
        "info": sum(1 for f in findings if f["level"] == "info"),
        "total": len(findings),
    }
    return {
        **base, "supported": True,
        "accounts": accounts, "parameters": parameters,
        "findings": findings, "summary": summary,
    }


def baselines() -> Dict[str, Any]:
    """返回基线定义（供前端/接口展示「推荐值」）。"""
    return {
        "mysql": {
            "parameters": MYSQL_PARAM_BASELINES,
            "account_checks": [
                {"code": "anonymous_account", "level": "high", "description": "匿名账号（user 为空）"},
                {"code": "empty_password", "level": "critical", "description": "空密码账号"},
                {"code": "no_password_policy", "level": "medium", "description": "无密码过期策略"},
                {"code": "privilege_excessive", "level": "high", "description": "全局权限过大"},
                {"code": "root_remote", "level": "high", "description": "root 允许远程登录"},
                {"code": "password_expired", "level": "medium", "description": "密码已过期"},
            ],
        },
        "postgresql": {
            "parameters": PG_PARAM_BASELINES,
            "account_checks": [
                {"code": "no_password_policy", "level": "medium", "description": "无密码过期策略（rolvaliduntil 为空）"},
                {"code": "privilege_excessive", "level": "high", "description": "非 postgres 账号拥有 SUPERUSER"},
                {"code": "privilege_excessive", "level": "medium", "description": "账号拥有 CREATEROLE"},
            ],
            "note": "PG 无匿名账号概念；空密码由 pg_hba.conf 控制",
        },
        "supported_db_types": sorted(MYSQL_TYPES | PG_TYPES),
        "readonly": True,
    }


async def run_with_timeout(instance: Any, timeout: float = 8.0) -> Dict[str, Any]:
    """供巡检报告调用：超时/异常降级为不可用，不阻断报告生成。"""
    try:
        return await asyncio.wait_for(inspect_instance(instance), timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return {
            "instance_id": getattr(instance, "id", None),
            "instance_name": getattr(instance, "name", None),
            "db_type": getattr(instance, "db_type", None),
            "supported": False, "reason": f"巡检采集失败：{type(e).__name__}: {str(e)[:120]}",
            "accounts": None, "parameters": None, "findings": [],
            "summary": {"critical": 0, "high": 0, "medium": 0, "warn": 0, "info": 0, "total": 0},
        }
