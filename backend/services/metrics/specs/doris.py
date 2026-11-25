"""Doris 原生层指标（M7）

Doris 是 StarRocks 的前身，SHOW PROC 协议与列名一致，声明由
`specs/_olap.py` 的 `build_olap_metrics()` 统一生成 —— **只共享声明，不共享采集代码**。

为什么比 StarRocks 少两项（导入指标）
-------------------------------------
`dbm_doris_load_pending` / `dbm_doris_load_failed_recent` 没有声明，原因是
Doris 没有 `information_schema.loads`，只能对**每个库**执行 `SHOW LOAD`。
逐库遍历在实例库数量多时开销不可控，本版不实现。

这里选择「不声明」而不是「声明了但永远不出数」：后者会让目录页显示
「已采集」，实际一条也拿不到 —— 那正是 M7 要修的那类问题。

为什么不能继续复用 MySQLAdapter：见 `specs/_olap.py` 顶部说明。
"""
from services.metrics.specs._olap import build_olap_metrics

DORIS_METRICS = build_olap_metrics("dbm_doris", "doris", "Doris", load=False)

__all__ = ["DORIS_METRICS"]
