"""各库采集适配器。

新增一种库的步骤：
1. 在本目录加 `<db_type>.py`，实现 `BaseAdapter` 子类并声明 `EMITS`；
2. 在 `specs/` 加对应的 MetricSpec（原生层 `dbm_<dbtype>_*` + 可映射的标准层）；
3. 在 `registry.adapter_for()` 加一行路由；
4. 跑 `tests/metrics_catalog_regression.py` —— 它会双向校验 EMITS 与注册表一致。
"""
from services.metrics.adapters.base import BaseAdapter

__all__ = ["BaseAdapter"]
