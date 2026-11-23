"""指标注册表与 adapter 路由。

两条硬规则（写在这里是因为最容易被违反）
----------------------------------------
1. **adapter 的 EMITS 必须与注册表一致**。adapter 输出的每个指标名都要在
   `EMITS` 里声明，且 `EMITS` 里的名字都要能在注册表查到。反向也查：
   声明了却没输出，说明实现漏了。这两种偏差在运行期都是静默的（少一张图、
   多一个没 HELP 的 series），所以放到测试里断言（tests/metrics_catalog_regression.py）。

2. **catalog 区分「语义适用」与「已实现」**。PG 实例的 catalog 会列出
   `dbm_connections_current`（语义适用），但 `collected=false`（adapter 未注册）。
   如果只报告前者，前端会画出空图；只报告后者，又看不出 roadmap。
"""
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

from services.metrics.spec import ALL_DB_TYPES, CATEGORIES, LAYERS, MetricSpec
from services.metrics.specs import ALL_SPECS

logger = logging.getLogger(__name__)

#: name -> MetricSpec。重复注册直接抛错：两个模块定义同名指标属于设计错误，
#: 静默覆盖会让「谁生效」取决于 import 顺序，是最难查的一类 bug。
REGISTRY: Dict[str, MetricSpec] = {}
for _spec in ALL_SPECS:
    if _spec.name in REGISTRY:
        raise ValueError(f"指标重复注册: {_spec.name}")
    REGISTRY[_spec.name] = _spec


def get(name: str) -> Optional[MetricSpec]:
    return REGISTRY.get(name)


def all_specs() -> Sequence[MetricSpec]:
    return tuple(REGISTRY.values())


def supports(name: str, db_type: Optional[str]) -> bool:
    spec = REGISTRY.get(name)
    return bool(spec and spec.supports(db_type))


def adapter_for(db_type: Optional[str]):
    """按库类型取 adapter 类；未实现返回 None。

    延迟导入：adapters 依赖具体驱动（aiomysql / asyncpg / oracledb），
    在模块加载期导入会让「没装某个驱动」变成整个服务起不来。
    """
    key = (db_type or "").lower()
    if key in ("mysql", "tidb", "starrocks", "doris"):
        from services.metrics.adapters.mysql import MySQLAdapter

        return MySQLAdapter
    if key == "postgresql":
        # M3 之前该模块不存在。catalog 要能正常工作（PG 指标显示「待接入」），
        # 所以这里捕获 ImportError 而不是让目录页 500。
        try:
            from services.metrics.adapters.postgresql import PostgreSQLAdapter
        except ImportError:
            logger.debug("PostgreSQL adapter 尚未实现")
            return None
        return PostgreSQLAdapter
    # OceanBase 目前复用 MySQL 协议采集（M4 换成独立 adapter：
    # 合并状态 / memstore / 副本分布这些指标在 information_schema 里根本没有）
    if key == "oceanbase":
        from services.metrics.adapters.mysql import MySQLAdapter

        return MySQLAdapter
    return None


def collected_metrics(db_type: Optional[str]) -> Tuple[str, ...]:
    """该库类型当前 adapter 实际会输出的指标名"""
    adapter = adapter_for(db_type)
    return tuple(getattr(adapter, "EMITS", ())) if adapter else ()


def _platform_metrics(db_type: Optional[str]) -> List[MetricSpec]:
    """平台统一输出、与 db_type 无关的指标（up / scrape / host）。

    这些指标由 exporter 直接 emit，不在 adapter 的 EMITS 里。
    """
    out: List[MetricSpec] = []
    for spec in REGISTRY.values():
        if spec.name in ("dbm_up", "dbm_scrape_duration_seconds", "dbm_exporter_errors_total"):
            out.append(spec)
        elif spec.name.startswith("dbm_host_"):
            out.append(spec)
    return out


def catalog(
    db_type: Optional[str] = None,
    category: Optional[str] = None,
    native: Optional[bool] = None,
) -> Dict[str, Any]:
    """指标目录。

    Args:
        db_type:  过滤到某个库类型；None = 全部
        category: 过滤到某个语义类别
        native:   True 只看原生层 / False 只看标准层 / None 全看

    Returns:
        {"db_type", "groups": [{category, label, metrics: [...]}], "coverage": {...}}
    """
    key = (db_type or "").lower() or None
    emitted = set(collected_metrics(key)) if key else set()
    # 平台指标（up / scrape / errors / host）由 exporter 直接产出，不在 adapter EMITS 里，
    # 但对任何库都存在。不单独处理的话目录页会把 dbm_up 标成「未采集」。
    platform = {s.name for s in _platform_metrics(key)} if key else set()

    items: List[Dict[str, Any]] = []
    for spec in REGISTRY.values():
        if key and not spec.supports(key):
            continue
        if category and spec.category != category:
            continue
        if native is not None and spec.native != native:
            continue
        item = spec.to_dict()
        if not key:
            item["collected"] = True
        else:
            item["collected"] = spec.name in emitted or spec.name in platform
        items.append(item)

    # 平台统一指标补齐到 catalog（它们不属于任何 adapter，但对任何库都存在）
    if key:
        known = {i["name"] for i in items}
        for spec in _platform_metrics(key):
            if spec.name in known:
                continue
            if category and spec.category != category:
                continue
            if native is not None and spec.native != native:
                continue
            item = spec.to_dict()
            item["collected"] = True
            items.append(item)

    groups: List[Dict[str, Any]] = []
    for ckey, clabel in CATEGORIES.items():
        bucket = [i for i in items if i["category"] == ckey]
        if bucket:
            groups.append({"category": ckey, "label": clabel, "metrics": bucket})

    return {
        "db_type": key or "*",
        "groups": groups,
        "coverage": coverage(db_type),
    }


def coverage(db_type: Optional[str] = None) -> Dict[str, Any]:
    """覆盖度统计。

    两个口径不同，不能混：
    - **指标覆盖率** = 已采集指标数 / 语义适用指标数（回答「实现了多少」）
    - **云厂商对齐率** = 已覆盖的阿里云监控项 / 已声明的阿里云监控项
      （回答「和云上差多少」；按**监控项**去重，因为读写吞吐两项对应同一个
      「磁盘吞吐量」，按指标数会重复计数虚高）

    未指定 db_type 时只统计注册表本身，不对齐（没有「实现」的概念）。
    """
    if not db_type:
        total = len(REGISTRY)
        return {
            "db_type": "*",
            "applicable": total,
            "collected": total,
            "pct": 100.0,
            "cloud_total": len({s.cloud_name for s in REGISTRY.values() if s.cloud_name}),
            "cloud_covered": 0,
            "cloud_pct": None,
            "by_category": {},
            "by_layer": {},
        }

    key = db_type.lower()
    applicable = [s for s in REGISTRY.values() if s.supports(key)]
    emitted = set(collected_metrics(key))
    # 平台统一指标不计入 adapter 覆盖度：它们与库类型无关，恒为已采集
    platform = {s.name for s in _platform_metrics(key)}
    adapter_scope = [s for s in applicable if s.name not in platform]
    collected = [s for s in adapter_scope if s.name in emitted]

    by_category: Dict[str, Dict[str, int]] = {}
    for spec in applicable:
        b = by_category.setdefault(spec.category, {"applicable": 0, "collected": 0})
        b["applicable"] += 1
        if spec.name in emitted or spec.name in platform:
            b["collected"] += 1

    by_layer: Dict[str, Dict[str, int]] = {}
    for spec in applicable:
        b = by_layer.setdefault(spec.layer, {"applicable": 0, "collected": 0})
        b["applicable"] += 1
        if spec.name in emitted or spec.name in platform:
            b["collected"] += 1

    cloud_items = {s.cloud_name for s in applicable if s.cloud_name}
    covered = {s.cloud_name for s in collected if s.cloud_name}

    def pct(a: int, b: int) -> float:
        return round(a / b * 100, 1) if b else 0.0

    return {
        "db_type": key,
        "applicable": len(applicable),
        # collected 只统计 adapter 范围：把 11 个平台指标算进来会让「PG 已采集 0 项」
        # 变成 11，读者会以为 PG 已经接了一半。
        "collected": len(collected),
        "collected_platform": len([n for n in platform if supports(n, key)]),
        "pct": pct(len(collected), len(adapter_scope)),
        "cloud_total": len(cloud_items),
        "cloud_covered": len(covered),
        "cloud_pct": pct(len(covered), len(cloud_items)) if cloud_items else None,
        "by_category": by_category,
        "by_layer": by_layer,
    }


def supported_db_types() -> Tuple[str, ...]:
    return ALL_DB_TYPES


def category_labels() -> Dict[str, str]:
    return dict(CATEGORIES)


def layer_labels() -> Dict[str, str]:
    return dict(LAYERS)
