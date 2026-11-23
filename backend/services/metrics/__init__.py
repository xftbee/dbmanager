"""指标框架：声明（spec）→ 注册（registry）→ 采集（adapters）→ 目录（catalog）。

对外只暴露四样东西：注册表查询、目录导出、覆盖度统计、adapter 路由。
采集本身仍由 `services.metrics_exporter.MetricsExporter` 编排（它是唯一
知道 Prometheus 文本格式的地方），本包不依赖任何 HTTP / 数据库元数据层。
"""
from services.metrics.registry import (
    REGISTRY,
    adapter_for,
    all_specs,
    catalog,
    category_labels,
    collected_metrics,
    coverage,
    get,
    layer_labels,
    supported_db_types,
    supports,
)

__all__ = [
    "REGISTRY",
    "adapter_for",
    "all_specs",
    "catalog",
    "category_labels",
    "collected_metrics",
    "coverage",
    "get",
    "layer_labels",
    "supported_db_types",
    "supports",
]
