"""
AIOps 只读工具集（诊断 Agent / MCP Server 共用）

设计原则
--------
1. **只读**：本模块所有工具都不修改业务数据，处置动作一律走 remediation_service
   的「建议 → 审批 → 执行」链路。这样即使模型跑偏，最坏结果也只是多查几次。
2. **单一注册表**：`SPECS` 是给 LLM 看的函数签名，`HANDLERS` 是真实实现，
   两者由 `@tool` 装饰器同步注册；MCP Server 直接复用同一份注册表，
   保证「平台内 Agent」与「外部 AI 通过 MCP 调用」能力完全一致。
3. **有界执行**：每个工具 15s 超时；结果列表截断到 N 条、单字段截断到 300 字，
   防止一次慢查询把上下文窗口撑爆。
4. **IDOR 校验**：任何带 instance_id 的工具都会校验当前用户对该实例的访问权限，
   与 REST 接口同一套 PermissionService 逻辑。

工具清单
--------
    list_instances          列出当前用户可访问的实例
    get_instance_health     实例健康分 + 5 维扣分原因
    get_metric_trend        指标区间聚合（last/avg/max/峰值时刻/突增点）
    get_active_sessions     活跃会话（长事务、锁等待、Sleep 堆积）
    get_slow_queries        当前慢查询 Top-N
    get_lock_waits          锁等待链 / 阻塞源
    get_table_sizes         表空间 Top-N（大表、碎片率）
    get_topology            拓扑关系（上游主库 / 下游从库 / 同集群兄弟 / 爆炸半径）
    list_recent_alerts      近 N 小时告警事件
    search_knowledge        知识库语义检索（RAG）
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import asdict, is_dataclass
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import select, desc
from sqlalchemy.ext.asyncio import AsyncSession

from models.alert import AlertEvent
from models.user import User
from services.instance_service import InstanceService
from services.permission_service import PermissionService

logger = logging.getLogger(__name__)

TOOL_TIMEOUT = 15.0
MAX_ITEMS = 15


class ToolError(Exception):
    """工具执行失败（会作为 observation 回灌给模型，不中断诊断）"""


# ── 注册表 ────────────────────────────────────────────────────────────
SPECS: Dict[str, Dict[str, Any]] = {}
HANDLERS: Dict[str, Callable] = {}


def tool(name: str, description: str, parameters: Dict[str, Any], requires_instance: bool = False):
    """注册一个只读工具"""
    def deco(fn: Callable):
        SPECS[name] = {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": parameters,
            },
        }
        HANDLERS[name] = fn
        fn._tool_requires_instance = requires_instance  # type: ignore[attr-defined]
        return fn
    return deco


class ToolContext:
    """一次诊断会话的执行上下文"""

    def __init__(self, db: AsyncSession, user: User, instance_id: Optional[int] = None):
        self.db = db
        self.user = user
        self.default_instance_id = instance_id
        self.calls: List[Dict[str, Any]] = []

    async def ensure_access(self, instance_id: int) -> Any:
        inst = await InstanceService.get_instance(self.db, instance_id)
        if not inst:
            raise ToolError(f"实例 {instance_id} 不存在")
        if self.user.role != "admin":
            ok = await PermissionService.check_user_access(self.db, self.user.id, instance_id)
            if not ok:
                raise ToolError(f"当前用户无权访问实例 {instance_id}")
        return inst


# ── 工具实现辅助 ──────────────────────────────────────────────────────
def _to_dict(obj: Any) -> Any:
    if obj is None:
        return None
    if is_dataclass(obj):
        return asdict(obj)
    if isinstance(obj, dict):
        return obj
    if isinstance(obj, (str, int, float, bool)):
        return obj
    data = getattr(obj, "__dict__", None)
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if not k.startswith("_")}
    return str(obj)


def _trim(value: Any, max_len: int = 300) -> Any:
    if isinstance(value, str):
        return value if len(value) <= max_len else value[:max_len] + "…"
    return value


def _trim_records(records: Any, limit: int = MAX_ITEMS, max_len: int = 300) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for r in (records or [])[:limit]:
        d = _to_dict(r)
        if isinstance(d, dict):
            out.append({k: (_trim(v, max_len) if isinstance(v, str) else v) for k, v in d.items()})
        else:
            out.append({"value": _trim(d, max_len)})
    return out


def _resolve_instance_id(ctx: ToolContext, args: Dict[str, Any]) -> int:
    raw = args.get("instance_id") or ctx.default_instance_id
    if raw in (None, "", 0, "0"):
        raise ToolError("缺少 instance_id，且当前会话未绑定实例")
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ToolError(f"instance_id 非法: {raw}")


async def _mysql_version(inst: Any, password: Optional[str]) -> int:
    from services.monitor_service import MonitorService
    try:
        version_num, _ = await asyncio.wait_for(
            MonitorService._get_mysql_version(inst, password), timeout=8
        )
        return int(version_num)
    except Exception:  # noqa: BLE001 - 版本探测失败按 5.7 口径兜底
        return 50700


# ── 工具：实例列表 ────────────────────────────────────────────────────
@tool(
    "list_instances",
    "列出当前用户可访问的数据库实例（id、名称、类型、健康分）。当用户没指明实例时先调用它。",
    {"type": "object", "properties": {}, "required": []},
)
async def list_instances(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    from services.health_score import compute_health_batch
    rows = await InstanceService.get_instances(ctx.db, ctx.user.id, ctx.user.role)
    items = [
        {"instance_id": r.id, "name": r.name, "db_type": r.db_type,
         "host": f"{r.host}:{r.port}" if getattr(r, "host", None) else ""}
        for r in rows
    ]
    try:
        hmap = await compute_health_batch(rows)
        for it in items:
            h = hmap.get(it["instance_id"]) or {}
            it["health_score"] = h.get("score")
            it["health_level"] = h.get("level")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"批量健康分失败: {e}")
    return {"instances": items, "total": len(items)}


# ── 工具：健康分 ──────────────────────────────────────────────────────
@tool(
    "get_instance_health",
    "获取实例健康分（0-100）与 5 个维度的扣分原因：连接数、慢查询、锁等待、磁盘、复制。用于快速定位“哪个方面不健康”。",
    {
        "type": "object",
        "properties": {"instance_id": {"type": "integer", "description": "实例 ID，省略则用会话默认实例"}},
        "required": [],
    },
    requires_instance=True,
)
async def get_instance_health(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    from services.health_score import compute_health
    iid = _resolve_instance_id(ctx, args)
    inst = await ctx.ensure_access(iid)
    health = await compute_health(iid, inst.name, getattr(inst, "db_type", None))
    return {
        "instance_id": iid,
        "instance_name": inst.name,
        "score": health.get("score"),
        "level": health.get("level"),
        "available": health.get("available"),
        "covered_dimensions": health.get("covered_dimensions"),
        "total_dimensions": health.get("total_dimensions"),
        "dimensions": [
            {"name": d.get("name"), "score": d.get("score"), "weight": d.get("weight"),
             "covered": d.get("covered"), "reason": _trim(d.get("reason"), 200)}
            for d in health.get("dimensions", [])
        ],
    }


# ── 工具：指标趋势 ────────────────────────────────────────────────────
@tool(
    "get_metric_trend",
    "查询指标在一段时间内的聚合统计与突变点。metric 取值：qps/connections/connection_usage_pct/"
    "threads_running/slow_queries_rate/buffer_pool_hit_ratio/lock_waits/disk_used/up。range 取值 1h/24h/7d。",
    {
        "type": "object",
        "properties": {
            "instance_id": {"type": "integer"},
            "metric": {"type": "string", "enum": [
                "qps", "connections", "connection_usage_pct", "threads_running",
                "slow_queries_rate", "buffer_pool_hit_ratio", "lock_waits", "disk_used", "up",
            ]},
            "range": {"type": "string", "enum": ["1h", "24h", "7d"]},
        },
        "required": ["metric"],
    },
    requires_instance=True,
)
async def get_metric_trend(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    from services.vm_client import RANGE_PRESETS, TREND_METRICS, VMClient, VMClientError, build_trend_promql
    iid = _resolve_instance_id(ctx, args)
    await ctx.ensure_access(iid)
    metric = str(args.get("metric") or "qps")
    rng = str(args.get("range") or "24h")
    if metric not in TREND_METRICS:
        raise ToolError(f"不支持的指标: {metric}，可选 {list(TREND_METRICS)}")
    if rng not in RANGE_PRESETS:
        raise ToolError(f"不支持的时间范围: {rng}")
    offset, step = RANGE_PRESETS[rng]
    promql = build_trend_promql(metric, iid)
    try:
        series = await VMClient.query_range(promql, start=time.time() - offset, step=step)
    except VMClientError as e:
        raise ToolError(f"指标库不可用（VictoriaMetrics 未启动？）: {e}")

    points: List[float] = []
    if series:
        for ts, val in series[0].get("values") or []:
            try:
                v = float(val)
            except (TypeError, ValueError):
                continue
            if v == v:  # 排除 NaN
                points.append(v)
    if not points:
        return {"instance_id": iid, "metric": metric, "range": rng,
                "message": "该区间无数据（采集未运行或指标尚未入库）", "points": 0}

    avg = sum(points) / len(points)
    peak = max(points)
    low = min(points)
    peak_idx = points.index(peak)
    # 突变点：相邻采样变化超过区间均值 50% 的时刻（最多 5 个）
    spikes = []
    for i in range(1, len(points)):
        if points[i - 1] and abs(points[i] - points[i - 1]) > max(abs(points[i - 1]) * 0.5, 1e-9):
            spikes.append({"point": i, "from": round(points[i - 1], 4), "to": round(points[i], 4)})
        if len(spikes) >= 5:
            break
    return {
        "instance_id": iid,
        "metric": metric,
        "title": TREND_METRICS[metric]["title"],
        "unit": TREND_METRICS[metric]["unit"],
        "range": rng,
        "points": len(points),
        "last": round(points[-1], 4),
        "avg": round(avg, 4),
        "max": round(peak, 4),
        "min": round(low, 4),
        "max_position_pct": round(peak_idx / max(1, len(points) - 1) * 100, 1),
        "recent_spikes": spikes,
    }


# ── 工具：活跃会话 ────────────────────────────────────────────────────
@tool(
    "get_active_sessions",
    "获取实例当前活跃会话，按执行时长倒序，包含 state、执行时长、SQL 片段、是否在等锁。用于定位“谁把数据库拖慢了”。",
    {
        "type": "object",
        "properties": {
            "instance_id": {"type": "integer"},
            "min_seconds": {"type": "integer", "description": "只看执行时长超过 N 秒的会话，默认 5"},
            "limit": {"type": "integer", "description": "返回条数，默认 10，最大 15"},
        },
        "required": [],
    },
    requires_instance=True,
)
async def get_active_sessions(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    from services.monitor_service import MonitorService
    iid = _resolve_instance_id(ctx, args)
    inst = await ctx.ensure_access(iid)
    password = InstanceService.get_decrypted_password(inst)
    min_seconds = int(args.get("min_seconds") or 5)
    limit = min(int(args.get("limit") or 10), MAX_ITEMS)
    try:
        version = await _mysql_version(inst, password) if inst.db_type == "mysql" else 50700
        rows = await asyncio.wait_for(
            MonitorService.get_sessions(inst, password, inst.db_type, version_num=version),
            timeout=TOOL_TIMEOUT,
        )
    except asyncio.TimeoutError:
        raise ToolError("获取会话超时（15s），实例可能负载过高")
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"获取会话失败: {_trim(str(e), 200)}")

    items = []
    for r in rows or []:
        d = _to_dict(r) or {}
        seconds = 0
        for key in ("time", "seconds", "duration", "query_time"):
            if d.get(key) is not None:
                try:
                    seconds = int(float(d[key]))
                    break
                except (TypeError, ValueError):
                    continue
        if seconds < min_seconds:
            continue
        items.append({
            "session_id": d.get("id") or d.get("process_id") or d.get("pid"),
            "user": d.get("user") or d.get("username"),
            "db": d.get("db") or d.get("database"),
            "state": d.get("state") or d.get("command"),
            "seconds": seconds,
            "host": d.get("host"),
            "sql": _trim(d.get("info") or d.get("query") or d.get("sql"), 300),
        })
    items.sort(key=lambda x: x.get("seconds") or 0, reverse=True)
    return {"instance_id": iid, "total_sessions": len(rows or []),
            "long_running": items[:limit], "threshold_seconds": min_seconds}


# ── 工具：慢查询 ──────────────────────────────────────────────────────
@tool(
    "get_slow_queries",
    "获取实例当前慢查询 Top-N（耗时、扫描行数、返回行数、SQL 原文）。用于判断慢在哪条 SQL。",
    {
        "type": "object",
        "properties": {
            "instance_id": {"type": "integer"},
            "min_time_sec": {"type": "number", "description": "慢查询阈值（秒），默认 1"},
            "limit": {"type": "integer", "description": "条数，默认 10"},
        },
        "required": [],
    },
    requires_instance=True,
)
async def get_slow_queries(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    from services.monitor_service import MonitorService
    iid = _resolve_instance_id(ctx, args)
    inst = await ctx.ensure_access(iid)
    if inst.db_type not in ("mysql", "postgresql", "opengauss", "greenplum", "tidb", "oceanbase"):
        raise ToolError(f"{inst.db_type} 暂不支持慢查询采集")
    password = InstanceService.get_decrypted_password(inst)
    min_time = float(args.get("min_time_sec") or 1.0)
    limit = min(int(args.get("limit") or 10), MAX_ITEMS)
    try:
        version = await _mysql_version(inst, password) if inst.db_type == "mysql" else 50700
        rows = await asyncio.wait_for(
            MonitorService.get_slow_queries(inst, password, inst.db_type,
                                            version_num=version, min_time_sec=min_time, limit=limit),
            timeout=TOOL_TIMEOUT,
        )
    except asyncio.TimeoutError:
        raise ToolError("获取慢查询超时（15s）")
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"获取慢查询失败: {_trim(str(e), 200)}")
    items = []
    for r in rows or []:
        d = _to_dict(r) or {}
        items.append({
            "sql": _trim(d.get("sql") or d.get("query"), 300),
            "time_sec": d.get("time") or d.get("duration") or d.get("query_time"),
            "rows_examined": d.get("rows_examined") or d.get("rows"),
            "rows_sent": d.get("rows_sent") or d.get("rows"),
            "db": d.get("db") or d.get("database"),
            "user": d.get("user"),
            "timestamp": _trim(str(d.get("timestamp") or d.get("start_time") or ""), 40),
        })
    return {"instance_id": iid, "count": len(items), "threshold_seconds": min_time, "items": items}


# ── 工具：锁等待 ──────────────────────────────────────────────────────
@tool(
    "get_lock_waits",
    "获取实例当前的锁与锁等待链（谁阻塞了谁、等待多久）。用于判断是否发生行锁竞争或长事务阻塞。",
    {
        "type": "object",
        "properties": {"instance_id": {"type": "integer"}},
        "required": [],
    },
    requires_instance=True,
)
async def get_lock_waits(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    from services.lock_service import LockService
    iid = _resolve_instance_id(ctx, args)
    inst = await ctx.ensure_access(iid)
    password = InstanceService.get_decrypted_password(inst)
    try:
        data = await asyncio.wait_for(
            LockService.get_lock_analysis(inst, password), timeout=TOOL_TIMEOUT
        )
    except asyncio.TimeoutError:
        raise ToolError("锁分析超时（15s）")
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"锁分析失败: {_trim(str(e), 200)}")

    waits = data.get("lock_waits") or data.get("waits") or []
    locks = data.get("locks") or []
    deadlocks = data.get("deadlocks") or []
    return {
        "instance_id": iid,
        "waits_count": len(waits),
        "locks_count": len(locks),
        "deadlocks_recent": len(deadlocks),
        "waits": _trim_records(waits, 8, 200),
        "deadlocks": _trim_records(deadlocks, 3, 200),
        "summary": _trim(data.get("summary") or "", 300),
    }


# ── 工具：表空间 ──────────────────────────────────────────────────────
@tool(
    "get_table_sizes",
    "获取实例中最大的表（数据量、索引大小、碎片率）。用于判断磁盘增长来源、是否需要归档或 OPTIMIZE。",
    {
        "type": "object",
        "properties": {
            "instance_id": {"type": "integer"},
            "database": {"type": "string", "description": "限定库名，省略则全部库"},
            "limit": {"type": "integer", "description": "条数，默认 10"},
        },
        "required": [],
    },
    requires_instance=True,
)
async def get_table_sizes(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    from services.tablespace_service import TablespaceService
    iid = _resolve_instance_id(ctx, args)
    inst = await ctx.ensure_access(iid)
    password = InstanceService.get_decrypted_password(inst)
    database = args.get("database") or None
    import re as _re
    if database and not _re.match(r"^[A-Za-z0-9_$]+$", str(database)):
        raise ToolError("database 名包含非法字符")
    limit = min(int(args.get("limit") or 10), MAX_ITEMS)
    try:
        data = await asyncio.wait_for(
            TablespaceService.get_tablespace(inst, password, database, limit),
            timeout=TOOL_TIMEOUT,
        )
    except asyncio.TimeoutError:
        raise ToolError("表空间查询超时（15s）")
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"表空间查询失败: {_trim(str(e), 200)}")
    tables = _trim_records(data.get("tables"), limit, 120)
    return {
        "instance_id": iid,
        "summary": _trim_records([data.get("summary")], 1, 300),
        "top_tables": tables,
        "fragmentation": _trim_records(data.get("fragmentation"), 5, 120),
        "suggestions": [str(s)[:200] for s in (data.get("suggestions") or [])[:5]],
    }


# ── 工具：拓扑 ────────────────────────────────────────────────────────
@tool(
    "get_topology",
    "查询实例的拓扑关系：上游父节点/主库、下游从库、同集群兄弟与爆炸半径。"
    "排查「从库延迟」「集群一起告警」时先调用它，判断问题是否来自上游而不是本实例。",
    {
        "type": "object",
        "properties": {"instance_id": {"type": "integer", "description": "实例 ID，省略则用会话默认实例"}},
        "required": [],
    },
    requires_instance=True,
)
async def get_topology(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    from services.topology_service import TopologyService

    iid = _resolve_instance_id(ctx, args)
    await ctx.ensure_access(iid)
    scope = await TopologyService.get_affected_scope(ctx.db, iid)

    has_topology = bool(scope.get("downstream") or scope.get("upstream") or scope.get("siblings"))

    # 邻居名称补齐（受权限约束：只返回本人的可访问实例，避免越权泄露拓扑）
    candidates = {x["instance_id"] for key in ("downstream", "upstream", "siblings")
                  for x in scope.get(key) or []}
    if ctx.user.role != "admin" and candidates:
        allowed = set(await PermissionService.get_accessible_instance_ids(ctx.db, ctx.user.id))
        for key in ("downstream", "upstream", "siblings"):
            scope[key] = [x for x in scope.get(key) or [] if x["instance_id"] in allowed]
        scope["blast_radius"] = len(scope.get("downstream") or [])

    if not has_topology:
        return {"instance_id": iid, "has_topology": False,
                "message": "该实例未配置拓扑关系，告警按单实例处理"}

    return {
        "instance_id": iid,
        "has_topology": True,
        "relation_label": scope.get("relation_label"),
        "parent_instance_id": scope.get("parent_instance_id"),
        "upstream": scope.get("upstream") or [],
        "downstream": scope.get("downstream") or [],
        "siblings": scope.get("siblings") or [],
        "blast_radius": scope.get("blast_radius", 0),
    }


# ── 工具：告警事件 ────────────────────────────────────────────────────
@tool(
    "list_recent_alerts",
    "查询最近 N 小时的告警事件（阈值告警 + 动态基线异常），含级别、指标值、触发时间。用于复盘“最近发生过什么”。",
    {
        "type": "object",
        "properties": {
            "instance_id": {"type": "integer", "description": "实例 ID（必填，告警按实例隔离）"},
            "hours": {"type": "integer", "description": "回看小时数，默认 24"},
            "limit": {"type": "integer", "description": "条数，默认 10"},
        },
        "required": ["instance_id"],
    },
)
async def list_recent_alerts(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    from datetime import datetime, timedelta
    iid = args.get("instance_id") or ctx.default_instance_id
    # P0 修复：告警查询必须限定实例，禁止不传实例返回全库告警（跨租户泄露）
    if not iid:
        raise ToolError("instance_id 不能为空：告警查询必须限定实例")
    hours = int(args.get("hours") or 24)
    limit = min(int(args.get("limit") or 10), MAX_ITEMS)
    since = datetime.now() - timedelta(hours=hours)
    q = select(AlertEvent).where(AlertEvent.fired_at >= since)
    if iid:
        await ctx.ensure_access(int(iid))
        q = q.where(AlertEvent.instance_id == int(iid))
    rows = (await ctx.db.execute(q.order_by(desc(AlertEvent.fired_at)).limit(limit))).scalars().all()
    items = [{
        "id": r.id,
        "instance_id": r.instance_id,
        "level": r.level,
        "metric": r.metric,
        "value": r.metric_value,
        "status": r.status,
        "source": r.source,
        "fired_at": r.fired_at.strftime("%Y-%m-%d %H:%M:%S") if r.fired_at else None,
        "message": _trim(getattr(r, "message", "") or "", 200),
    } for r in rows]
    return {"hours": hours, "count": len(items), "events": items}


# ── 工具：知识库检索 ──────────────────────────────────────────────────
@tool(
    "search_knowledge",
    "在平台知识库（各数据库的安装/管理/SQL/监控文档）中做语义检索，用于查证参数含义、故障处理手册。",
    {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "检索问题，例如“主从延迟如何排查”"},
            "db_type": {"type": "string", "description": "限定数据库类型，如 mysql / postgresql"},
        },
        "required": ["query"],
    },
)
async def search_knowledge(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    from services.rag_service import RAGService
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("query 不能为空")
    hits = await RAGService.search(ctx.db, query, top_k=4, db_type=args.get("db_type"))
    if not hits:
        return {"query": query, "hits": 0,
                "message": "知识库尚无匹配内容（可能未构建向量索引，或问题与内置文档无关）"}
    return {
        "query": query,
        "hits": len(hits),
        "results": [{"title": h["title"], "score": h["score"],
                     "content": _trim(h["content"], 500)} for h in hits],
    }


# ── 统一调用入口 ──────────────────────────────────────────────────────
class AITools:

    @staticmethod
    def specs(only: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        names = only or list(SPECS)
        return [SPECS[n] for n in names if n in SPECS]

    @staticmethod
    def manifest() -> str:
        """给 JSON 协议用的紧凑工具清单（一行一个工具）"""
        lines = []
        for name, spec in SPECS.items():
            fn = spec["function"]
            params = fn["parameters"].get("properties") or {}
            required = set(fn["parameters"].get("required") or [])
            args = ", ".join(
                f"{k}{'' if k in required else '?'}:{v.get('type', 'string')}"
                for k, v in params.items()
            ) or "无参数"
            lines.append(f"- {name}({args})：{fn['description']}")
        return "\n".join(lines)

    @staticmethod
    async def call(ctx: ToolContext, name: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if name not in HANDLERS:
            raise ToolError(f"未知工具: {name}。可用工具: {list(HANDLERS)}")
        args = args or {}
        started = time.time()
        try:
            result = await asyncio.wait_for(HANDLERS[name](ctx, args), timeout=TOOL_TIMEOUT + 5)
        except ToolError as e:
            result = {"error": str(e)}
        except asyncio.TimeoutError:
            result = {"error": f"工具 {name} 执行超时"}
        except Exception as e:  # noqa: BLE001 - 任何异常都回灌给模型，不打断诊断
            logger.warning(f"工具 {name} 异常: {e}", exc_info=True)
            result = {"error": _trim(str(e), 200)}
        elapsed = int((time.time() - started) * 1000)
        ctx.calls.append({"tool": name, "args": args, "ms": elapsed,
                          "error": bool(isinstance(result, dict) and result.get("error"))})
        return result

    @staticmethod
    def summarise(result: Dict[str, Any], max_chars: int) -> str:
        """把工具结果压成字符串，控制注入上下文的体积"""
        try:
            text = json.dumps(result, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(result)
        if len(text) > max_chars:
            return text[:max_chars] + "…(截断)"
        return text
