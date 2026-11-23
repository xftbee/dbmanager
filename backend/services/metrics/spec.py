"""
指标声明（MetricSpec）

为什么要有这一层
----------------
改造前，指标是一串散落在 f-string 里的字符串：名字写在 `values["dbm_xxx"] = ...`，
HELP 写在另一个 `_HELP` 字典，类型靠 `name.endswith("_total")` 猜，前端要画哪些图
又硬编码在 `TREND_METRICS`。四份信息四个地方，任何一处不一致都不会报错，只会
悄悄少一张图或错一个单位。

这条链路上真正需要回答的问题是：
  - 这个实例**支持**哪些指标？（不能对 PG 实例画 InnoDB 命中率）
  - 这个指标属于哪一类？（告警模板、巡检报告、目录页都按类别组织）
  - 它对齐的是阿里云 RDS 的哪个监控项？（与云厂商对齐是验收标准，必须可核对）

所以把「指标」变成一个显式对象：声明一次，导出、目录、前端、文档全部读它。
"""
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

#: 语义类别（跨库统一）。顺序即目录页展示顺序 —— 从「能不能用」到「用得怎么样」。
CATEGORIES: Dict[str, str] = {
    "availability": "可用性",
    "resource": "资源",
    "connection": "连接与会话",
    "throughput": "吞吐量",
    "latency": "响应耗时",
    "cache": "缓存与内存池",
    "lock": "锁与并发",
    "transaction": "事务与日志",
    "replication": "复制与高可用",
    "capacity": "容量与增长",
    "error": "错误与失败",
    "meta": "采集自身",
}

#: 层级。L0/L1 与库类型无关，L2 大部分可标准化，L3 是各库差异所在。
LAYERS: Dict[str, str] = {
    "L0": "可用性探活",
    "L1": "主机资源",
    "L2": "数据库服务层",
    "L3": "存储引擎层",
    "meta": "采集自身",
}

#: 「所有库类型都适用」的哨兵。用元组而非 list，保证 MetricSpec 可哈希、可缓存。
ANY = ("*",)

#: 当前平台支持的库类型（与前端实例类型下拉保持一致）
ALL_DB_TYPES: Tuple[str, ...] = (
    "mysql",
    "postgresql",
    "oracle",
    "oceanbase",
    "tidb",
    "starrocks",
    "doris",
    "greenplum",
    "opengauss",
    "clickhouse",
    "mongodb",
    "redis",
    "dm8",
)


@dataclass(frozen=True)
class MetricSpec:
    """一条指标的完整声明。

    Attributes:
        name:        最终暴露给 Prometheus 的指标名（含 dbm_ 前缀）
        category:    语义类别，见 CATEGORIES
        layer:       层级，见 LAYERS
        unit:        单位（count / % / s / bytes / bytes/s / ratio / bool）
        kind:        gauge 或 counter。counter 必须单调递增，名字以 _total 结尾
        help:        HELP 文本（中文，给人看）
        db_types:    语义上适用的库类型；ANY 表示全部
        native:      True = 原生层指标（`dbm_<dbtype>_*`），只在特定库存在，
                     不参与跨库标准化。False = 标准层，前端/告警/健康分只依赖标准层
        derived:     True = 由其他指标计算得出（如命中率、使用率），不是引擎原始计数器
        cloud_name:  阿里云 RDS 对应的监控项名称；None 表示云厂商无对应项。
                     与云厂商对齐是验收标准，这个字段让「对齐了几项」可被程序核对
        note:        口径说明。凡是容易算错的地方（分母、去重、时间窗口）必须写在这里
    """

    name: str
    category: str
    layer: str
    unit: str
    kind: str
    help: str
    db_types: Tuple[str, ...] = ANY
    native: bool = False
    derived: bool = False
    cloud_name: Optional[str] = None
    note: str = ""
    labels: Tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if self.category not in CATEGORIES:
            raise ValueError(f"{self.name}: 未知类别 {self.category}")
        if self.layer not in LAYERS:
            raise ValueError(f"{self.name}: 未知层级 {self.layer}")
        if self.kind not in ("gauge", "counter"):
            raise ValueError(f"{self.name}: kind 必须是 gauge 或 counter")
        # counter 必须单调递增，名字不带 _total 会让下游 rate() 用错、也无法与
        # 官方 exporter 的命名约定保持一致。反过来 gauge 带 _total 更危险：
        # rate() 会作用在瞬时值上，算出来的数毫无意义。
        if self.kind == "counter" and not self.name.endswith("_total"):
            raise ValueError(f"{self.name}: counter 必须以 _total 结尾")
        if self.kind == "gauge" and self.name.endswith("_total"):
            raise ValueError(f"{self.name}: 以 _total 结尾的指标不能声明为 gauge")
        if not self.name.startswith("dbm_"):
            raise ValueError(f"{self.name}: 指标名必须以 dbm_ 开头")

    def supports(self, db_type: Optional[str]) -> bool:
        """语义上是否适用于该库类型"""
        if self.db_types == ANY:
            return True
        if not db_type:
            return False
        return db_type.lower() in self.db_types

    def to_dict(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "category": self.category,
            "category_label": CATEGORIES[self.category],
            "layer": self.layer,
            "layer_label": LAYERS[self.layer],
            "unit": self.unit,
            "kind": self.kind,
            "help": self.help,
            "db_types": list(self.db_types),
            "native": self.native,
            "derived": self.derived,
            "cloud_name": self.cloud_name,
            "note": self.note,
            "labels": list(self.labels),
        }
