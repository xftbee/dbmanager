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


#: 云厂商监控项基准清单（外部标准，不随我们实现了什么而变）。
#:
#: 为什么必须写死在这里：如果分母取「我们自己声明了 cloud_name 的指标」，那删掉一个
#: 指标就能让对齐率从 90% 涨到 100% —— 等于自证。有了这份固定清单，`cloud_pct` 才是
#: 「和阿里云 RDS 还差多少」的答案，`cloud_missing` 才是下一步该补什么。
#:
#: 来源：阿里云 RDS MySQL「标准监控」（2026-11 核对）。腾讯云 CDB 的并集差异项
#: （代理层、备份进度、线程池队列深度）不在此列 —— 它们是云产品自身的组件指标，
#: 自建实例上不存在，硬凑没有意义。
CLOUD_BASELINE: Dict[str, Tuple[str, ...]] = {
    "mysql": (
        # 资源与可用性
        "CPU使用率", "内存使用率", "磁盘使用率", "磁盘吞吐量", "IOPS使用率",
        "网络流入带宽", "网络流出带宽", "实例状态", "运行时长",
        # 连接
        "连接数", "活跃连接数", "连接使用率", "最大连接数", "最大连接数（历史峰值）",
        "连接失败数", "线程池中线程数", "创建线程数",
        # 吞吐与延迟
        "QPS", "TPS", "读QPS", "写QPS", "慢查询数", "慢SQL占比", "全表扫描", "平均响应时间",
        # 缓存
        "InnoDB缓冲池命中率", "脏页占比", "缓冲池使用量", "磁盘临时表占比",
        "磁盘排序占比", "表缓存命中率", "打开表数",
        # 锁与事务
        "InnoDB行锁等待次数", "InnoDB行锁等待时间", "行锁平均等待时间",
        "死锁次数", "InnoDB日志等待次数", "事务回滚率",
        # 复制与日志
        "主备延迟", "复制线程状态", "binlog日志占用量", "binlog日志生成量",
        # 容量
        "表空间使用量",
    ),
}

#: 已知缺口的原因。放这里而不是散在文档里，是为了让 `/metrics/unsupported` 能
#: 直接回答「为什么这项没有」，而不是让运维自己去翻代码。
CLOUD_GAPS: Dict[str, Dict[str, str]] = {
    "mysql": {
        "IOPS使用率": "宿主机只采了字节速率，没有 IOPS 计数器（需 /proc/diskstats 的 "
                      "reads/writes completed，M2 补 dbm_host_disk_iops）",
        "binlog日志生成量": "MySQL 不暴露 binlog 写入字节的累计计数器；用文件总量差分会被 "
                            "purge 打断（总量下降 → rate 为负），需在查询侧加 clamp 估算",
        "连接使用率": "已具备数据（connections_current / connections_limit），"
                      "但由前端 PromQL 现算，未固化为独立指标",
    },
}


def cloud_baseline(db_type: Optional[str]) -> Tuple[str, ...]:
    return CLOUD_BASELINE.get((db_type or "").lower(), ())


_WARNED: set = set()


def _warn_once(key: str, message: str, *args: Any) -> None:
    """同一个原因只告警一次。

    `adapter_for()` 在目录页、规则可用性校验、每次采集里都会被调用。缺驱动时
    每调用一次打一条 warning，一次页面刷新就能刷出几十行，真正需要看到的错误
    反而被埋掉了。
    """
    if key in _WARNED:
        return
    _WARNED.add(key)
    logger.warning(message, *args)


def adapter_for(db_type: Optional[str]):
    """按库类型取 adapter 类；未实现返回 None。

    延迟导入：adapters 依赖具体驱动（aiomysql / asyncpg / oracledb），
    在模块加载期导入会让「没装某个驱动」变成整个服务起不来。
    """
    key = (db_type or "").lower()
    if key == "mysql":
        from services.metrics.adapters.mysql import MySQLAdapter

        return MySQLAdapter
    # TiDB：M7 起独立 adapter。协议仍是 MySQL，但**没有 InnoDB** ——
    # 复用 MySQLAdapter 会让 Innodb_* 那批指标永远静默为空，
    # 而目录页按 EMITS 判断「已采集」，于是显示覆盖正常、图上一条平线。
    if key == "tidb":
        try:
            from services.metrics.adapters.tidb import TiDBAdapter
        except ImportError:
            _warn_once("tidb", "TiDB adapter 导入失败（检查 aiomysql 是否安装）")
            return None
        return TiDBAdapter
    # StarRocks / Doris：M7 起各自独立 adapter。MySQLAdapter 依赖
    # `SHOW GLOBAL STATUS`，而这两个库**不支持该语句**，M0~M6 期间它们的采集
    # 实际上一直是空转。真实指标在 SHOW PROC 里（BE / tablet / 导入）。
    if key in ("starrocks", "doris"):
        try:
            if key == "starrocks":
                from services.metrics.adapters.starrocks import StarRocksAdapter

                return StarRocksAdapter
            from services.metrics.adapters.doris import DorisAdapter

            return DorisAdapter
        except ImportError:
            _warn_once(key, "%s adapter 导入失败（检查 aiomysql 是否安装）", key)
            return None
    if key == "postgresql":
        # M3 起已实现。保留 ImportError 捕获：漏装 asyncpg 时目录页要能降级为
        # 「待接入」，而不是让 /metrics 与目录页整批 500。
        try:
            from services.metrics.adapters.postgresql import PostgreSQLAdapter
        except ImportError:
            _warn_once("pg", "PostgreSQL adapter 导入失败（检查 asyncpg 是否安装）")
            return None
        return PostgreSQLAdapter
    # OceanBase：M4 起独立 adapter。协议仍是 MySQL（aiomysql 直连 2881/2883），
    # 但指标源完全不同（合并 / memstore / 日志流在 information_schema 里根本没有），
    # 复用 MySQLAdapter 会让 OB 页面上大量指标「静默为空」而没有任何提示。
    if key == "oceanbase":
        try:
            from services.metrics.adapters.oceanbase import OceanBaseAdapter
        except ImportError:
            _warn_once("ob", "OceanBase adapter 导入失败（检查 aiomysql 是否安装）")
            return None
        return OceanBaseAdapter
    # Oracle：M5 起接入。驱动是 python-oracledb（thin 模式，不需要 Instant Client），
    # 同步 API，adapter 内部整轮丢进线程池。漏装驱动时降级为「待接入」而不是 500。
    if key == "oracle":
        try:
            from services.metrics.adapters.oracle import OracleAdapter
        except ImportError:
            _warn_once("oracle", "Oracle adapter 导入失败（检查 oracledb 是否安装）")
            return None
        return OracleAdapter
    # Greenplum / openGauss：M6 起复用 PG adapter。它们跑的是 PostgreSQL 协议，
    # 系统视图（pg_stat_database / pg_stat_activity / pg_settings / pg_database）
    # 基本一致 —— 之前不映射，导致这两个库类型在目录页恒为「0% 覆盖」，
    # 而实例上其实一堆 pg_* 指标是能采到的。少数专属能力（pg_stat_statements
    # 扩展、bgwriter）本身就是可选降级，不影响主链路。
    if key in ("greenplum", "opengauss"):
        try:
            from services.metrics.adapters.postgresql import PostgreSQLAdapter
        except ImportError:
            _warn_once(key, "%s adapter 导入失败（检查 asyncpg 是否安装）", key)
            return None
        return PostgreSQLAdapter
    # MongoDB：驱动 motor 是异步的，adapter 模块内按需导入，所以这里不需要捕
    # ImportError 来防「服务起不来」；真的缺驱动会在采集时显式报错。
    if key == "mongodb":
        from services.metrics.adapters.mongodb import MongoDBAdapter

        return MongoDBAdapter
    if key == "redis":
        from services.metrics.adapters.redis import RedisAdapter

        return RedisAdapter
    if key == "clickhouse":
        from services.metrics.adapters.clickhouse import ClickHouseAdapter

        return ClickHouseAdapter
    # DM8：驱动 dmPython 由达梦随安装包分发，不在 PyPI。缺驱动时按 PG / Oracle
    # 的先例降级为「待接入」（dbm_up 仍为 1、只是没有业务指标），
    # 而不是让每个 DM8 实例都报「实例不可用」——那会把「驱动没装」误报成「库挂了」。
    if key == "dm8":
        from services.metrics.adapters.dm8 import DM8Adapter, driver_available

        if not driver_available():
            _warn_once("dm8", "DM8 指标暂不可采：未安装 dmPython 驱动（随 DM 安装包分发）")
            return None
        return DM8Adapter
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

    # 平台指标（dbm_up / dbm_host_*）与云监控项直接对应（「实例状态」「CPU 使用率」），
    # 它们由 exporter 直接产出、不在 adapter EMITS 里。不算进来的话，阿里云 19 项里会有
    # 6 项永远显示「未对齐」，而实际上这些图早就在画了。
    covered = {
        s.cloud_name
        for s in applicable
        if s.cloud_name and (s.name in emitted or s.name in platform)
    }
    # 分母用外部基准而不是「自己声明过的项」：前者固定，删指标不会让比例变好看。
    # 没有基准的库类型返回 None 而不是 100% —— 「没建基准」和「全部对齐」是两件事，
    # 把前者显示成后者，正是这个项目一开始犯的错（无数据的维度按满分算）。
    baseline = cloud_baseline(key)
    missing = [c for c in baseline if c not in covered]
    cloud_total = len(baseline)
    cloud_covered = len([c for c in baseline if c in covered])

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
        # 「语义上适用但本版没实现」的指标名。给出名单而不是只给百分比，
        # 是为了让 roadmap 可核对：adapter 的 KNOWN_GAPS 必须与这个列表逐项相等
        # （tests/ob_regression.py 会断言），新增缺口不会静默消失在百分比后面。
        "missing": [s.name for s in adapter_scope if s.name not in emitted],
        "cloud_total": cloud_total,
        "cloud_covered": cloud_covered,
        "cloud_pct": pct(cloud_covered, cloud_total) if cloud_total else None,
        "cloud_missing": missing,
        "cloud_gaps": CLOUD_GAPS.get(key, {}),
        "by_category": by_category,
        "by_layer": by_layer,
    }


def supported_db_types() -> Tuple[str, ...]:
    return ALL_DB_TYPES


def category_labels() -> Dict[str, str]:
    return dict(CATEGORIES)


def layer_labels() -> Dict[str, str]:
    return dict(LAYERS)
