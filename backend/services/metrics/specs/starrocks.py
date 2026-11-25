"""StarRocks 原生层指标（M7）

StarRocks 与 Doris 同源，SHOW PROC 协议一致，所以声明由
`specs/_olap.py` 的 `build_olap_metrics()` 统一生成 —— **只共享声明，不共享采集代码**。

与 Doris 的唯一能力差异：StarRocks 2.4+ 提供 `information_schema.loads`，
可以直接按 STATE 统计导入任务；Doris 没有这张表（只有逐库 `SHOW LOAD`），
所以 Doris 侧不声明导入指标。这个差异写在两个 specs 文件的 docstring 里。

为什么不能继续复用 MySQLAdapter：见 `specs/_olap.py` 顶部说明。
"""
from services.metrics.specs._olap import build_olap_metrics

STARROCKS_METRICS = build_olap_metrics("dbm_sr", "starrocks", "StarRocks", load=True)

__all__ = ["STARROCKS_METRICS"]
