"""
指标目录 API（M0 / M1 / M2）

7 条路由：
    GET /metrics/catalog            指标目录（按类别分组，可过滤库类型/类别/层级）
    GET /metrics/coverage           覆盖度与云厂商对齐率（含缺口原因）
    GET /metrics/categories         类别与层级的字典（前端筛选用）
    GET /metrics/unsupported        某库类型下「语义适用但尚未采集」的指标
    GET /metrics/trends             趋势图可选指标（按库类型过滤后分组）
    GET /metrics/live               某实例各指标最近一次采集值（目录页「最近值」列）
    GET /metrics/catalog/summary    一次取全库类型的覆盖度总览（首页/目录页顶栏）

为什么要这个 API
----------------
改造前前端硬编码 15 张趋势图，对 PG / OB / Oracle 实例也会画 InnoDB 命中率 ——
13 张空图。有了目录，前端可以只渲染「该实例真正支持且已采集」的指标，
并把「待接入」显式展示出来，而不是用一张空图假装监控正常。

`/trends` 是 M1 加的：趋势下拉原本也硬编码在 MonitorView.vue 里，加一个指标要改
前后端两处，而漏改的表现是「后端采集了、前端看不到」，没有任何测试会失败。

`/live` 是 M2 加的：目录页要回答「这个指标现在是多少」，否则读者只能看到
「已采集」三个字，还得自己跳去趋势图逐张点。一次 VM 查询取回该实例所有
`dbm_*` series —— 47 项若是逐指标查询就是 47 次往返。

这是只读接口，不接触目标数据库连接。`/live` 例外地需要实例权限：
它返回真实数值（含连接数、慢查询量），不是平台元信息。
"""
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_user
from db.database import get_db
from models.user import User
from services.metrics import (
    catalog,
    category_labels,
    coverage,
    layer_labels,
    supported_db_types,
)
from services.vm_client import TREND_METRICS, VMClient, VMClientError, available_trends

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/metrics", tags=["指标目录"])


@router.get("/catalog")
async def get_catalog(
    db_type: Optional[str] = Query(None, description="库类型，如 mysql / postgresql / oracle"),
    category: Optional[str] = Query(None, description="语义类别，如 connection / lock"),
    layer: Optional[str] = Query(None, description="层级 L0/L1/L2/L3/meta"),
    native: Optional[bool] = Query(None, description="true=只看原生层 false=只看标准层"),
    _: User = Depends(get_current_user),
) -> Dict[str, Any]:
    data = catalog(db_type=db_type, category=category, native=native)
    if layer:
        for group in data["groups"]:
            group["metrics"] = [m for m in group["metrics"] if m["layer"] == layer]
        data["groups"] = [g for g in data["groups"] if g["metrics"]]
    return data


@router.get("/coverage")
async def get_coverage(
    db_type: Optional[str] = Query(None),
    _: User = Depends(get_current_user),
) -> Dict[str, Any]:
    return coverage(db_type)


@router.get("/categories")
async def get_categories(_: User = Depends(get_current_user)) -> Dict[str, Any]:
    return {
        "categories": category_labels(),
        "layers": layer_labels(),
        "db_types": list(supported_db_types()),
    }


@router.get("/unsupported")
async def get_unsupported(
    db_type: str = Query(..., description="库类型"),
    _: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """语义适用但当前 adapter 尚未采集的指标 —— 前端用它渲染「待接入」提示。"""
    data = catalog(db_type=db_type)
    pending: List[Dict[str, Any]] = [
        m for g in data["groups"] for m in g["metrics"] if not m["collected"]
    ]
    return {
        "db_type": db_type,
        "pending": pending,
        "count": len(pending),
        "coverage": data["coverage"],
    }


@router.get("/trends")
async def get_trends(
    db_type: Optional[str] = Query(None, description="库类型，用于过滤该库不存在的指标"),
    _: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """趋势图可选的指标清单（已按库类型过滤并按语义类别分组）。

    前端趋势下拉直接渲染 `groups[].items[]`，`key` 传给 `/monitor/trend?metric=`。
    `host_only=true` 的项只在与采集器同机的实例上有数据，应单独提示。
    """
    groups = available_trends(db_type)
    return {
        "db_type": db_type or "*",
        "groups": groups,
        "count": sum(len(g["items"]) for g in groups),
        "total": len(TREND_METRICS),
    }


@router.get("/catalog/summary")
async def get_summary(_: User = Depends(get_current_user)) -> Dict[str, Any]:
    """全库类型覆盖度总览。

    目录页顶栏需要「哪种库已接入、对齐到几成」，前端逐个库类型调 `/coverage`
    会打出 13 个请求；这里一次返回，且口径与 `/coverage` 完全一致（同一个函数）。
    """
    rows: List[Dict[str, Any]] = []
    for t in supported_db_types():
        c = coverage(t)
        rows.append(
            {
                "db_type": t,
                "applicable": c["applicable"],
                "collected": c["collected"],
                "collected_platform": c.get("collected_platform", 0),
                "pct": c["pct"],
                "cloud_total": c["cloud_total"],
                "cloud_covered": c["cloud_covered"],
                "cloud_pct": c["cloud_pct"],
                # 有 adapter 才算「已接入」；没有 adapter 时 collected 恒为 0，
                # 不能用 pct==0 判断（Oracle 有 60 项适用指标全是 0，与 ClickHouse
                # 完全没实现，读者需要区分「差」和「没做」）。
                "adapter": c["collected"] > 0,
            }
        )
    return {"db_types": rows, "count": len(rows)}


#: `/live` 允许的回看窗口。白名单而非自由字符串：lookback 会拼进 PromQL，
#: 让客户端传任意值等于把查询语法的一部分交给前端。
_LIVE_LOOKBACKS = ("1m", "5m", "10m", "30m", "1h", "6h")


@router.get("/live")
async def get_live(
    instance_id: int = Query(..., description="实例 ID"),
    lookback: str = Query("10m", description="回看窗口：1m/5m/10m/30m/1h/6h"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """某实例所有 `dbm_*` 指标的最近一次采集值。

    目录页的「最近值」列用它填。一次查询取回全部 series（含宿主机层与带标签的
    多 series），而不是按指标逐个查 —— MySQL 有 47 项出数，逐个查就是 47 次往返。

    VM 不可用时返回 `degraded=true` + 空 series，而不是 5xx：
    目录的结构信息（有哪些指标、属于哪类）不依赖 VM，不该因为采集链路故障整页打不开。
    """
    from models.instance import DbInstance
    from services.permission_service import PermissionService

    inst = await db.get(DbInstance, instance_id)
    if not inst:
        raise HTTPException(status_code=404, detail="实例不存在")
    if current_user.role != "admin" and not await PermissionService.check_instance_access(
        db, current_user.id, instance_id
    ):
        raise HTTPException(status_code=403, detail="您没有权限查看此实例")

    lb = lookback if lookback in _LIVE_LOOKBACKS else "10m"
    promql = f'last_over_time({{__name__=~"dbm_.+",instance_id="{instance_id}"}}[{lb}])'

    series_out: List[Dict[str, Any]] = []
    degraded = False
    try:
        raw = await VMClient.query(promql)
    except VMClientError as e:
        logger.warning("目录实时值查询失败 instance=%s: %s", instance_id, e)
        raw, degraded = [], True

    by_name: Dict[str, Dict[str, Any]] = {}
    for s in raw:
        metric = dict(s.get("metric") or {})
        name = metric.pop("__name__", None)
        if not name:
            continue
        # 这三个标签每个 series 都带，重复返回只会让前端表格变宽
        for noisy in ("instance_id", "instance_name", "db_type"):
            metric.pop(noisy, None)
        try:
            value = float(s["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if value != value:  # NaN
            continue
        item = {"name": name, "labels": metric, "value": value}
        series_out.append(item)
        # 同指标多 series（repl_thread_up{thread}）时保留第一条作为「主值」，
        # 完整列表在 series 里，前端悬停可看
        by_name.setdefault(name, {"value": value, "labels": metric})

    return {
        "instance_id": instance_id,
        "instance_name": inst.name,
        "db_type": inst.db_type,
        "lookback": lb,
        "degraded": degraded,
        "count": len(series_out),
        "by_name": by_name,
        "series": series_out,
    }
