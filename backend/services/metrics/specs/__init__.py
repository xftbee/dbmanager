"""指标声明汇总。

按库类型分文件，新增一种库只加一个 specs 文件，不动注册表逻辑。
M0 只登记已实现的指标；M1（MySQL 补齐）、M3（PG）、M4（OB）、M5（Oracle）
各自追加自己的文件并在 ALL_SPECS 里加一行。
"""
from services.metrics.specs.canonical import CANONICAL_METRICS
from services.metrics.specs.common import COMMON_METRICS

ALL_SPECS = COMMON_METRICS + CANONICAL_METRICS

__all__ = ["ALL_SPECS", "COMMON_METRICS", "CANONICAL_METRICS"]
