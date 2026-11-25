"""StarRocks / Doris 共用的指标声明构造器（M7）

为什么两个库用同一套构造器
--------------------------
Doris 是 StarRocks 的前身，两者的 SHOW PROC 协议、列名、甚至字段取值格式
（`Alive` 返回 `"true"`、`UsedPct` 返回 `"8.23 %"` 这种带百分号的字符串）都一致。
声明层唯一的差别是库类型前缀（`dbm_sr_*` / `dbm_doris_*`）和个别能力的有无。

**只共享「同一条语义」的声明，不共享采集代码**。采集仍分别写在
`adapters/starrocks.py` 与 `adapters/doris.py`：两个产品的版本演进已经分叉
（Doris 2.x 的 `information_schema.loads` 与 StarRocks 2.4+ 的不是同一个东西），
共用采集函数会让「改一个库、静默影响另一个库」。M4 给 OceanBase 拆独立 adapter
就是这条教训。

为什么这两个库必须独立 adapter（不能继续复用 MySQLAdapter）
----------------------------------------------------------
M0~M6 期间 starrocks / doris 一直路由到 MySQLAdapter，而 MySQLAdapter 的第一条
SQL 是 `SHOW GLOBAL STATUS` —— **StarRocks 和 Doris 都不支持它**（它们的
`information_schema` 里也没有 GLOBAL_STATUS 表）。也就是说这两个库类型的监控
从接入至今一直是「目录写着覆盖率高、实际一条也采不到」。

它们的真实失效模式与 MySQL 完全不同：

1. **BE（Backend）掉线**。BE 是数据落盘节点，某个 BE 掉线后查询会**直接失败**
   （副本不足）或退化扫描，而 FE 侧的连接数、QPS 完全正常。
2. **磁盘打满**。OLAP 场景写入量远大于 OLTP，磁盘从 70% 到 100% 可能只有几小时；
   打满后导入直接失败，且 **compaction 停摆**会让后续读放大。
3. **tablet 分布倾斜**。tablet 是数据分布的最小单位，某个 BE 上 tablet 数远超
   其他节点时，该节点成为瓶颈而整体 CPU 看起来不高。这个信号只有
   `SHOW PROC '/backends'` 的 TabletNum 能给。
4. **unhealthy tablet 堆积**。副本修复跟不上（BE 频繁重启 / 磁盘满），
   `/cluster_balance` 的 pending 数持续 > 0 说明自愈能力已经跟不上了。
5. **导入（load）积压 / 失败**。这是 OLAP 库最典型的业务侧故障：
   任务一直 PENDING 或者大批 CANCELLED，而查询侧一切正常。

命名约定：`dbm_sr_<语义>` / `dbm_doris_<语义>`，`native=True`，只支持本库。

关于百分号与布尔值
------------------
`UsedPct` / `MaxDiskUsedPct` 在 StarRocks / Doris 里都是**字符串** `"8.23 %"`，
`Alive` 是字符串 `"true"`。直接 `float()` 会抛异常，直接 `if alive` 会把
`"false"` 判成真 —— 这两个坑在适配器里各写了一次，回归里各有一条断言。
"""
from typing import Tuple

from services.metrics.spec import MetricSpec

#: BE 磁盘水位告警参考
BACKEND_USED_WARN = 70.0
BACKEND_USED_CRIT = 85.0
#: tablet 分布倾斜容忍度：最多的 BE 是最少 BE 的多少倍
TABLET_SKEW_WARN = 2.0
#: 导入失败统计窗口（秒）
LOAD_WINDOW_SECONDS = 3600


def build_olap_metrics(prefix: str, db_type: str, engine: str, *, load: bool) -> Tuple[MetricSpec, ...]:
    """按库类型生成一套 OLAP 原生指标。

    Args:
        prefix:   指标名前缀，`dbm_sr` 或 `dbm_doris`
        db_type:  库类型字符串（tidb 之外的 starrocks / doris）
        engine:   人类可读的引擎名，用于 HELP 文本
        load:     是否声明导入（load）相关指标。Doris 无
                  `information_schema.loads`，只有逐库 `SHOW LOAD`，
                  本版未实现 —— 先不声明，而不是声明了永远不出数
    """
    p = prefix
    specs = [
        MetricSpec(
            name=f"{p}_fe_down",
            category="availability",
            layer="L0",
            unit="count",
            kind="gauge",
            help=f"状态异常的 {engine} FE 节点数",
            db_types=(db_type,),
            native=True,
            cloud_name="FE状态",
            note="SHOW PROC '/frontends' 中 Alive != true 的节点数。"
                 "FE 负责元数据与查询规划：非 Master 的 FE 挂掉对查询几乎无感，"
                 "但 Master 挂掉且没配 follower 时会**所有 DDL 与导入失败**。"
                 "这个视图在部分版本需要 admin 权限，读不到时整组跳过",
        ),
        MetricSpec(
            name=f"{p}_backend_down",
            category="availability",
            layer="L2",
            unit="count",
            kind="gauge",
            help=f"状态异常的 {engine} BE 节点数",
            db_types=(db_type,),
            native=True,
            cloud_name="BE状态",
            note="SHOW PROC '/backends' 中 Alive != true 的节点数（注意取值是字符串 "
                 "'true'/'false'，用 bool() 判断会把 'false' 判成真）。"
                 "BE 是数据落盘节点：副本不足时查询**直接失败**而不是变慢，"
                 "而 FE 侧的连接数/QPS 完全正常",
        ),
        MetricSpec(
            name=f"{p}_backend_count",
            category="capacity",
            layer="L2",
            unit="count",
            kind="gauge",
            help=f"{engine} BE 节点总数",
            db_types=(db_type,),
            native=True,
            note="SHOW PROC '/backends' 的行数。与 dbm_connections_limit 不同，"
                 "这里没有「上限」概念 —— 它的用途是**发现缩容/异常下线**："
                 "昨天 6 个今天 3 个，说明有节点掉了或被下线了",
        ),
        MetricSpec(
            name=f"{p}_backend_used_pct",
            category="capacity",
            layer="L3",
            unit="%",
            kind="gauge",
            help=f"{engine} 最满 BE 的磁盘使用率",
            db_types=(db_type,),
            native=True,
            derived=True,
            cloud_name="磁盘使用率",
            note=f"max(MaxDiskUsedPct)，取值是 '8.23 %' 这种带百分号的字符串。"
                 f"取最大值而不是平均值：OLAP 写入量大，{int(BACKEND_USED_WARN)}% 到 100% "
                 "可能只有几小时，**一个 BE 打满就足以让导入失败**，平均值会把这个信号稀释掉。"
                 "同时映射为标准层 dbm_disk_used_pct / dbm_disk_used_bytes",
        ),
        MetricSpec(
            name=f"{p}_disk_skew_pct",
            category="capacity",
            layer="L3",
            unit="%",
            kind="gauge",
            help=f"{engine} BE 之间的磁盘使用率差异",
            db_types=(db_type,),
            native=True,
            derived=True,
            note="(max(UsedPct) - min(UsedPct)) / max(UsedPct)。"
                 "倾斜本身不是故障，但会让「最满的那个 BE」先打满，"
                 "从而把整体水位判断提前。持续 > 20% 通常是分区/桶设计没打散，或某节点"
                 "被下线后数据重分布尚未完成",
        ),
        MetricSpec(
            name=f"{p}_tablet_count",
            category="capacity",
            layer="L3",
            unit="count",
            kind="gauge",
            help=f"{engine} tablet 总数",
            db_types=(db_type,),
            native=True,
            note="sum(TabletNum)（SHOW PROC '/backends'）。tablet 是数据分布的最小单位，"
                 "总数持续增长会让 FE 的元数据压力与 compaction 压力同步上升，"
                 "这是「分区建太细」最直接的量化信号",
        ),
        MetricSpec(
            name=f"{p}_tablet_skew_ratio",
            category="capacity",
            layer="L3",
            unit="ratio",
            kind="gauge",
            help=f"{engine} tablet 分布倾斜度（最多 / 平均）",
            db_types=(db_type,),
            native=True,
            derived=True,
            note=f"max(TabletNum) / avg(TabletNum)。超过 {TABLET_SKEW_WARN} 说明某节点承载了"
                 "远超平均的分片，它会先成为瓶颈，而**整体 CPU 看起来并不高**。"
                 "BE 数量为 0 或无 tablet 时不输出（无分母，不补 0）",
        ),
        MetricSpec(
            name=f"{p}_partition_count",
            category="capacity",
            layer="L2",
            unit="count",
            kind="gauge",
            help=f"{engine} 分区总数",
            db_types=(db_type,),
            native=True,
            note="sum(PartitionNum)（SHOW PROC '/statistic'）。与 tablet 数一起看："
                 "分区多但 tablet 少说明分区空转，两者同步暴涨说明建表策略有问题。"
                 "该视图在部分版本列名不同（缺 PartitionNum），取不到时跳过",
        ),
        MetricSpec(
            name=f"{p}_unhealthy_tablet",
            category="availability",
            layer="L3",
            unit="count",
            kind="gauge",
            help=f"{engine} 待修复的 tablet 数（副本不健康）",
            db_types=(db_type,),
            native=True,
            cloud_name="不健康 tablet 数",
            note="SHOW PROC '/cluster_balance' 里 pending 计数。副本修复任务跟不上"
                 "（BE 频繁重启、磁盘满、网络分区）时这个数会持续 > 0，"
                 "此时**查询仍能成功但随时可能失败** —— 是最典型的「提前量」指标。"
                 "该视图在不同版本用 `<pending>` / `PendingTabletNum` 等不同键名，"
                 "适配器按键名含 pending 模糊匹配，匹配不到就不输出",
        ),
    ]

    if load:
        specs += [
            MetricSpec(
                name=f"{p}_load_pending",
                category="throughput",
                layer="L2",
                unit="count",
                kind="gauge",
                help=f"{engine} 未完成的导入任务数（PENDING / LOADING）",
                db_types=(db_type,),
                native=True,
                cloud_name="导入任务数",
                note="information_schema.LOADS 中 STATE in ('PENDING','LOADING') 的条数。"
                     "导入积压意味着上游数据延迟：查询侧一切正常，但报表数据不再更新。"
                     "这是 OLAP 库最容易被忽略的故障形态（监控全绿、业务说数据不对）",
            ),
            MetricSpec(
                name=f"{p}_load_failed_recent",
                category="error",
                layer="L2",
                unit="count",
                kind="gauge",
                help=f"近 {LOAD_WINDOW_SECONDS // 60} 分钟失败的导入任务数",
                db_types=(db_type,),
                native=True,
                cloud_name="导入失败数",
                note="information_schema.LOADS 中 STATE = 'CANCELLED' 且 CREATE_TIME 在窗口内的条数。"
                     "失败通常是 schema 变更、脏数据、磁盘满；批量失败要先看 BE 磁盘水位。"
                     "窗口内没有任何导入任务时不输出（不报 0）",
            ),
        ]

    return tuple(specs)


__all__ = [
    "build_olap_metrics",
    "BACKEND_USED_WARN",
    "BACKEND_USED_CRIT",
    "TABLET_SKEW_WARN",
    "LOAD_WINDOW_SECONDS",
]
