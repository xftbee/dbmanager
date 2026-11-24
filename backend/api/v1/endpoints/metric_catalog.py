"""
指标目录 API（M0 / M1）

5 条路由：
    GET /metrics/catalog            指标目录（按类别分组，可过滤库类型/类别/层级）
    GET /metrics/coverage           覆盖度与云厂商对齐率（含缺口原因）
    GET /metrics/categories         类别与层级的字典（前端筛选用）
    GET /metrics/unsupported        某库类型下「语义适用但尚未采集」的指标
    GET /metrics/trends             趋势图可选指标（按库类型过滤后分组）

为什么要这个 API
----------------
改造前前端硬编码 15 张趋势图，对 PG / OB / Oracle 实例也会画 InnoDB 命中率 ——
13 张空图。有了目录，前端可以只渲染「该实例真正支持且已采集」的指标，
并把「待接入」显式展示出来，而不是用一张空图假装监控正常。

`/trends` 是 M1 加的：趋势下拉原本也硬编码在 MonitorView.vue 里，加一个指标要改
前后端两处，而漏改的表现是「后端采集了、前端看不到」，没有任何测试会失败。

这是只读接口，不接触任何实例连接，也不需要实例权限（目录是平台元信息，
不含任何实例数据）。
"""
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query

from core.security import get_current_user
from models.user import User
from services.metrics import catalog, category_labels, coverage, layer_labels, supported_db_types
from services.vm_client import TREND_METRICS, available_trends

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
