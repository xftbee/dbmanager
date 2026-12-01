"""实例健康分（0-100）

数据源：VictoriaMetrics 中最近一次采集的 dbm_* 指标（即时查询），
不直连目标数据库 —— 健康分是"旁路轻量计算"，批量接口对多实例友好。

## M2 修正：分母只算「有数据」的维度

改造前 5 维固定加权，任何一个维度取不到数就按 100 分计入：

    某个 PG 实例只有 dbm_up，其余 4 维全空 → 得分 100，显示「健康」。

这不是「乐观」而是**错误**：它把「没测」当成了「没问题」。更糟的是它让
「补采集」失去收益 —— 采了指标分数不变，没人有动力去接 PG adapter。

现在的口径：

    得分 = Σ(维度得分 × 原始权重) / Σ(已覆盖维度的原始权重)

未覆盖维度 `covered=false`、`score=null`，不进分子也不进分母，并在
`uncovered` 里列出原因，前端灰显。`coverage_ratio` 告诉读者这个分数
是在多少覆盖面上得出的 —— 60 分（1/5 维覆盖）和 60 分（5/5 维覆盖）
不是同一个结论，界面必须能区分。

## 磁盘口径修正

改造前用 `dbm_disk_used_bytes`（用户库数据量绝对值）按 10GB/20GB 打分，
这和云厂商的「磁盘使用率」是两件事：2GB 的小库磁盘满到 99% 也满分，
50GB 但磁盘还剩 80% 的大库反而扣分。M1 已采集 `dbm_disk_used_pct`
（数据目录所在磁盘使用率），M2 起健康分只认使用率，70% 预警 / 90% 危险。

使用率只在「实例与采集器同机」时可得；远程实例该维度未覆盖，
不计分而不是拿无关数字凑数。

分级：score >= 85 绿(good) / 70-84 黄(warn) / < 70 红(critical)
"""
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from services.vm_client import VMClient, VMClientError

logger = logging.getLogger(__name__)

# 指标即时查询在 VM 侧有 5s latencyOffset，取最近 30s 内的最新点
_LOOKBACK = "30s"

#: 磁盘使用率阈值（%）。与阿里云 RDS 告警推荐值一致。
DISK_WARN_PCT = 70.0
DISK_CRIT_PCT = 90.0

#: 「已经写不进去 / 还能写出分叉」这类状态的**总分上限**。
#:
#: 复制维度只占 0.15 权重，若只把这一维记 0 分，其余四维满分时总分仍有 85 ——
#: 落在 good 区间，大盘显示绿色。而实际情况是组已经拒绝写入、业务已停。
#: 分维度加权适合表达「劣化程度」，表达不了「一票否决」，所以这类状态额外封顶。
MAX_SCORE_ON_WRITE_RISK = 50.0

#: 数据节点（BE/CN）整组离线时的总分上限。
#:
#: 这类故障的特征是「越往上看越健康」：FE 正常、SQL 能解析、连接数正常、
#: 磁盘正常，只有 BE 全挂。加权平均会算出 85 分（落在 good），
#: 而实际上一条数据都读不出来。Doris 双 BE 全挂却给 100 分就是漏了这一维。
MAX_SCORE_ON_ALL_NODES_DOWN = 20.0

#: 部分节点离线的总分上限。副本还能顶住查询，但已经在靠冗余撑着，
#: 再掉一个就彻底不可用，不该显示成绿色。
MAX_SCORE_ON_NODE_DOWN = 60.0

#: 有「独立数据节点」概念的库类型 → (离线数指标, 节点总数指标)。
#:
#: 只有同时能拿到「离线几个」和「一共几个」才有资格算这一维：
#: 只拿到离线数，`down=0` 既可能是「全部在线」也可能是「一个节点都没读到」，
#: 这两种情况给同一个分数就是撒谎。TiDB / OceanBase 目前只采到了离线数，
#: 所以它们的这一维如实显示「已接入但未采集到数据」，而不是假装满分。
_NODE_METRICS: Dict[str, Tuple[str, str]] = {
    "doris": ("dbm_doris_backend_down", "dbm_doris_backend_count"),
    "starrocks": ("dbm_sr_backend_down", "dbm_sr_backend_count"),
}

#: 有「一组数据节点」这个概念、但当前还没凑齐 (离线数, 总数) 的库类型。
#:
#: 它们在语义上该有这一维，所以不能标成「不适用」（那等于说这个库不需要
#: 盯节点）；但也算不出比例，只能如实说明缺什么。
_DISTRIBUTED: frozenset = frozenset(
    {"doris", "starrocks", "tidb", "oceanbase", "clickhouse"}
)

#: 只采到离线数、没有节点总数的库类型。
_NODE_DOWN_ONLY: frozenset = frozenset({"tidb", "oceanbase"})

#: 维度声明。
#:
#: `weight` 是原始权重，最后按「已覆盖维度的权重和」归一化；`requires` 是该维度
#: 评分所需的最小指标集合，缺任何一个即视为未覆盖（例如没有 max_connections 就
#: 算不出连接使用率，返回「连接数 2000 个」而不给分比给个假分数更有用）。
DIMENSIONS: Tuple[Dict[str, Any], ...] = (
    {
        "key": "connections",
        "name": "连接数",
        "weight": 0.25,
        "requires": ("dbm_connections_current", "dbm_connections_limit"),
        "note": "连接使用率 = 当前连接 / max_connections",
    },
    {
        "key": "slow_queries",
        "name": "慢查询",
        "weight": 0.20,
        "requires": ("dbm_slow_queries_total",),
        "note": "近 5 分钟慢查询速率；Slow_queries 计数器差分",
    },
    {
        "key": "lock_waits",
        "name": "锁等待",
        "weight": 0.20,
        "requires": ("dbm_lock_waits_current",),
        "note": "InnoDB 行锁当前等待数",
    },
    {
        "key": "disk",
        "name": "磁盘",
        "weight": 0.20,
        "requires": ("dbm_disk_used_pct",),
        "note": "数据目录所在磁盘使用率（仅同机实例可得）",
    },
    {
        "key": "replication",
        "name": "复制",
        "weight": 0.15,
        "requires": ("dbm_replication_delay_seconds",),
        "note": "主备看延迟；MGR 看多数派与成员在线数；非复制架构不输出指标",
    },
    {
        "key": "nodes",
        "name": "节点存活",
        "weight": 0.15,
        "requires": ("dbm_doris_backend_down", "dbm_doris_backend_count"),
        "note": "数据节点（BE/CN）在线数 / 总数；单机部署无此概念，不适用",
    },
)

_WEIGHTS: Dict[str, float] = {d["key"]: d["weight"] for d in DIMENSIONS}


#: 「语义上根本没有这个概念」的维度。
#:
#: 这里只放**概念不存在**的情况，不放「我们还没实现」——后者是 adapter 缺失，
#: 文案必须说「待接入」，否则运维会以为自己的库不需要这个指标。
#: 改造前统一用 `registry.supports()`（= 目录里声明过）判断「适用性」，
#: 结果是 Oracle 明明有行锁、有会话、有慢 SQL，只因为我们还没写 M5 的
#: db_types 声明，界面就显示「该维度不适用」——把待办说成了结论。
_NO_SUCH_CONCEPT: Dict[str, Tuple[str, ...]] = {
    # 文档库没有 SQL 行锁。它自己的并发控制是文档级写锁 + WiredTiger，
    # 语义上与「等锁的行」不是一回事
    "mongodb": ("lock_waits",),
    # KV 库没有「慢查询」与「行锁等待」这两个 OLTP 概念
    "redis": ("slow_queries", "lock_waits"),
    "memcached": ("slow_queries", "lock_waits"),
}


def _dim_label(key: str) -> str:
    """维度中文名，给用户看的文案里不要出现 `lock_waits` 这种内部键。"""
    for d in DIMENSIONS:
        if d["key"] == key:
            return d["name"]
    return key


def _concept_missing(key: str, db_type: Optional[str]) -> bool:
    if not db_type:
        return False
    return key in _NO_SUCH_CONCEPT.get(db_type.lower(), ())


def _spec_applicable(metric: str, db_type: Optional[str]) -> bool:
    """该库类型语义上是否适用此指标。

    db_type 未知时按适用处理：宁可显示「未采集」，也不要因为拿不到库类型
    就把一个本该有的维度从分母里抹掉。
    """
    if not db_type:
        return True
    from services.metrics import registry

    return registry.supports(metric, db_type)


def _dim(
    key: str,
    score: Optional[float],
    reason: str,
    *,
    raw_weight: Optional[float] = None,
    applicable: bool = True,
    cap: Optional[float] = None,
) -> Dict[str, Any]:
    """构造维度结果。

    score=None 表示「不可评」：可能是指标未采集（applicable=True）或该库类型
    根本没有这个概念（applicable=False）。两者都不进分母，但原因文案不同 ——
    前者是待办（接 adapter），后者是正常（PG 没有 InnoDB）。

    `cap` 是**总分上限**（不是本维上限）：用于「一票否决」型故障，见
    `MAX_SCORE_ON_WRITE_RISK` 的说明。加权平均只能表达劣化，表达不了停机。
    """
    meta = next((d for d in DIMENSIONS if d["key"] == key), {})
    return {
        "key": key,
        "name": meta.get("name", key),
        "raw_weight": _WEIGHTS.get(key, raw_weight or 0.0),
        "weight": 0.0,          # 归一化后回填，未覆盖维度保持 0
        "score": round(score, 1) if score is not None else None,
        "covered": score is not None,
        "applicable": applicable,
        "reason": reason,
        "note": meta.get("note", ""),
        "cap": cap,
    }


def _adapter_emits(metrics: Tuple[str, ...], db_type: Optional[str]) -> bool:
    """该库类型的 adapter 是否声明会采这些指标（即「接入」了没有）。"""
    if not db_type:
        return False
    from services.metrics import registry

    adapter = registry.adapter_for(db_type)
    if adapter is None:
        return False
    emits = set(getattr(adapter, "EMITS", ()) or ())
    return any(m in emits for m in metrics)


def _uncovered(key: str, db_type: Optional[str], metrics: Tuple[str, ...]) -> Dict[str, Any]:
    """未覆盖维度的统一文案：区分「不该有」「还没采到」「接入但没数据」。

    第三种是 M3 之后才出现的：PG adapter 已接（EMITS 里有 `dbm_slow_queries_total`），
    但 `pg_stat_statements` 没 preload，取数为空。此时若统一说「adapter 待接入」，
    运维会去翻代码找不存在的 adapter，而真正的动作是去库里 `CREATE EXTENSION`
    / 改 `shared_preload_libraries`。文案必须指向正确的下一步。
    """
    for m in metrics:
        if not _spec_applicable(m, db_type):
            # 目录里没声明该库类型 → 仍要区分「概念不存在」与「还没接」
            if _concept_missing(key, db_type):
                return _dim(key, None,
                            f"{db_type} 没有「{_dim_label(key)}」这个概念，该维度不适用",
                            applicable=False)
            break
    if db_type and _concept_missing(key, db_type):
        return _dim(key, None,
                    f"{db_type} 没有「{_dim_label(key)}」这个概念，该维度不适用",
                    applicable=False)
    if db_type and _adapter_emits(metrics, db_type):
        return _dim(key, None,
                    f"{db_type} 已接入，但本次未采集到数据"
                    "（扩展未启用 / 无流量 / 权限不足），不计入得分")
    if db_type:
        return _dim(key, None, f"{db_type} 该指标尚未采集（adapter 待接入），不计入得分")
    return _dim(key, None, "尚无该指标数据，不计入得分")


def _score_connections(
    cur: Optional[float], limit: Optional[float], db_type: Optional[str]
) -> Dict[str, Any]:
    if cur is None or limit is None or limit <= 0:
        return _uncovered("connections", db_type, ("dbm_connections_current", "dbm_connections_limit"))
    pct = cur / limit * 100
    if pct >= 90:
        return _dim("connections", 0, f"连接使用率 {pct:.0f}% ≥ 90%，接近上限")
    if pct >= 80:
        return _dim("connections", 40, f"连接使用率 {pct:.0f}% ≥ 80%，偏高")
    if pct >= 60:
        return _dim("connections", 80, f"连接使用率 {pct:.0f}%，中等")
    return _dim("connections", 100, f"连接使用率 {pct:.0f}%（{cur:.0f}/{limit:.0f}），健康")


def _score_slow_queries(rate_5m: Optional[float], db_type: Optional[str]) -> Dict[str, Any]:
    if rate_5m is None:
        return _uncovered("slow_queries", db_type, ("dbm_slow_queries_total",))
    per_min = rate_5m * 60
    if per_min >= 10:
        return _dim("slow_queries", 0, f"慢查询 {per_min:.0f} 条/分钟，严重")
    if per_min >= 1:
        return _dim("slow_queries", 50, f"慢查询 {per_min:.1f} 条/分钟，偏多")
    if per_min > 0:
        return _dim("slow_queries", 90, f"慢查询 {per_min:.2f} 条/分钟，偶发")
    return _dim("slow_queries", 100, "近 5 分钟无慢查询")


def _score_lock_waits(waits: Optional[float], db_type: Optional[str]) -> Dict[str, Any]:
    if waits is None:
        return _uncovered("lock_waits", db_type, ("dbm_lock_waits_current",))
    if waits >= 20:
        return _dim("lock_waits", 0, f"行锁等待 {waits:.0f} 个，可能存在锁风暴")
    if waits >= 5:
        return _dim("lock_waits", 40, f"行锁等待 {waits:.0f} 个，偏多")
    if waits > 0:
        return _dim("lock_waits", 80, f"行锁等待 {waits:.0f} 个")
    return _dim("lock_waits", 100, "无行锁等待")


def _score_disk(used_pct: Optional[float], db_type: Optional[str]) -> Dict[str, Any]:
    """数据目录磁盘使用率（不是数据量绝对值）"""
    if used_pct is None:
        dim = _uncovered("disk", db_type, ("dbm_disk_used_pct",))
        if dim["applicable"]:
            dim["reason"] = "无磁盘使用率数据（远程实例无法读取数据目录，或为跨主机部署）"
        return dim
    if used_pct >= DISK_CRIT_PCT:
        return _dim("disk", 0, f"磁盘使用率 {used_pct:.0f}% ≥ {DISK_CRIT_PCT:.0f}%，需立即扩容")
    if used_pct >= DISK_WARN_PCT:
        return _dim("disk", 50, f"磁盘使用率 {used_pct:.0f}% ≥ {DISK_WARN_PCT:.0f}%，建议扩容或归档")
    return _dim("disk", 100, f"磁盘使用率 {used_pct:.0f}%，健康")


def _score_nodes(
    down: Optional[float], total: Optional[float], db_type: Optional[str]
) -> Dict[str, Any]:
    """数据节点存活维度。

    为什么单独成维而不是并进「复制」
    ------------------------------
    复制维度回答的是「从库跟得上吗」，节点存活回答的是「存储还在吗」。
    Doris / StarRocks 的 BE 掉线和主备延迟没有任何关系 —— 它们没有
    `dbm_replication_delay_seconds`，复制维度上永远是「未覆盖」，于是
    "两个 BE 全挂" 这件事在所有维度上都不出现，健康分照旧 100。
    这是「看着满分、实际不可用」的典型形态，必须有一维直接盯它。
    """
    t = (db_type or "").lower()
    if db_type and t not in _DISTRIBUTED:
        return _dim(
            "nodes", None,
            f"{db_type} 为单实例部署，没有独立的数据节点概念，该维度不适用",
            applicable=False,
        )

    pair = _NODE_METRICS.get(t)
    if pair is None:
        if t in _NODE_DOWN_ONLY:
            # 只采到「几个离线」，没有「一共几个」：down=0 既可能是全部在线，
            # 也可能是一个节点都没读到。这种情况给 100 分是在赌，不给分才对。
            return _dim(
                "nodes", None,
                f"{db_type} 只采到节点离线数、缺节点总数，凑不出在线比例，暂不计分",
            )
        # 拿不到库类型，或分布式库还没接节点指标
        return _uncovered("nodes", db_type, ())
    if down is None or total is None:
        return _uncovered("nodes", db_type, pair)

    bad = int(down)
    cnt = int(total)
    if cnt <= 0:
        # 读到 0 个节点不是「全部在线」，而是「一个都没读到」。
        # 这里给 100 等于把采集失败说成集群健康 —— 静默缺口的老套路。
        return _dim("nodes", None, "未读到节点列表（节点为空或采集失败），不计入得分")
    if bad >= cnt:
        return _dim(
            "nodes", 0,
            f"数据节点全部离线（0/{cnt} 在线），集群无法读写数据",
            cap=MAX_SCORE_ON_ALL_NODES_DOWN,
        )
    if bad > 0:
        alive = cnt - bad
        return _dim(
            "nodes", round(alive / cnt * 100, 1),
            f"{bad}/{cnt} 个数据节点离线，仅剩 {alive} 个在服务，副本可能不足",
            cap=MAX_SCORE_ON_NODE_DOWN,
        )
    return _dim("nodes", 100, f"数据节点全部在线（{cnt}/{cnt}）")


def _n(v: Optional[float]) -> str:
    """计数值的展示格式：整数不带小数点，未知显示 `?`。"""
    if v is None:
        return "?"
    return str(int(v)) if float(v).is_integer() else f"{v:.1f}"


def _score_mgr_replication(mgr: Dict[str, Optional[float]]) -> Dict[str, Any]:
    """MGR 节点的复制维度。

    为什么不能沿用延迟口径：MGR 没有「主备延迟」这个概念，节点上
    `SHOW REPLICA STATUS` 返回空集，`dbm_replication_delay_seconds` 永远不产出 ——
    于是复制维度在 MGR 上恒为「未覆盖」，等于把最需要盯的一维从分母里摘掉了。

    MGR 真正的健康信号是**多数派**：单主模式下失去多数派，组会拒绝写入，
    这不是「慢」而是「停」；反过来，节点脱离组却仍可写，是分叉的源头。
    两者的严重性都比延迟高一个量级，所以档位给得比延迟更硬。
    """
    is_member = mgr.get("is_member")
    online = mgr.get("members_online")
    size = mgr.get("view_size")
    majority = mgr.get("majority_ok")
    sro = mgr.get("super_read_only")

    # 1) 先分「在不在组里」。
    #    顺序不能反：游离节点的 majority_ok 也是 0（它根本没有组视图），
    #    若先判多数派，会把「这台机器掉队了」误报成「整个组写不进去了」——
    #    同一个 0 分，处置动作却完全相反（拉回节点 vs 全组止损）。
    if is_member is not None and is_member < 1:
        if sro is None:
            return _dim(
                "replication", 40,
                "组复制未启动，且无法确认是否已置只读 —— 存在写入分叉风险",
            )
        if sro >= 1:
            # 干净的停机态：既不在组里，也不接受写入。不扣分，但也不进分母 ——
            # 给它 100 分会让「已下线节点」看起来比在线节点还健康。
            return _dim(
                "replication", None,
                "组复制未启动且已置只读，视为停机状态，不计入得分",
            )
        return _dim(
            "replication", 0,
            "未加入任何组且仍可写 —— 写进去的数据永远进不了组，是典型的脑裂源",
            cap=MAX_SCORE_ON_WRITE_RISK,
        )

    # 2) 在组内（或身份未知但已有多数派信号）：失去多数派时组拒绝写入 ——
    #    这不是「慢」，是「停」。单主模式下 PRIMARY 自己还 ONLINE，光看本机状态
    #    一切正常，所以必须显式判这一条。
    if majority is not None and majority < 1:
        return _dim(
            "replication", 0,
            f"组内在线 {_n(online)}/{_n(size)}，未达多数派 —— 组已无法写入",
            cap=MAX_SCORE_ON_WRITE_RISK,
        )

    if size and online is not None and online < size:
        missing = size - online
        # 仍有多数派：还能写，但冗余已失。缺一个给 60，缺到只剩少数派给 30 ——
        # 这两种状态的运维动作完全不同（补节点 vs 先止损），分数要能区分。
        score = 60 if missing * 2 < size else 30
        return _dim(
            "replication", score,
            f"组内在线 {_n(online)}/{_n(size)}，缺 {_n(missing)} 个成员"
            "（仍有多数派，可写但冗余已失）",
        )
    return _dim("replication", 100, f"组内 {_n(online or size)}/{_n(size or online)} 成员在线，健康")


def _score_replication(
    delay: Optional[float],
    db_type: Optional[str],
    mgr: Optional[Dict[str, Optional[float]]] = None,
) -> Dict[str, Any]:
    mgr = mgr or {}
    # MGR 分支优先：只要有任一 MGR 指标（含 is_member=0 的游离态），就走组复制口径。
    # 普通 MySQL 不会产出这些 series（`replication_group_members` 空集时 adapter 直接跳过），
    # 所以这里不会把主从实例误判成 MGR。
    if mgr.get("is_member") is not None or mgr.get("majority_ok") is not None:
        return _score_mgr_replication(mgr)

    if delay is None:
        dim = _uncovered("replication", db_type, ("dbm_replication_delay_seconds",))
        if dim["applicable"]:
            # 非主从架构同样没有这个指标。不区分「没有从库」和「采集失败」，
            # 因为后端无法在不连库的前提下判断；两者都不该扣分。
            dim["reason"] = "未检测到复制（非主从架构，或从库采集受限），不计入得分"
        return dim
    if delay >= 300:
        return _dim("replication", 0, f"复制延迟 {delay:.0f}s ≥ 5 分钟，严重")
    if delay >= 30:
        return _dim("replication", 40, f"复制延迟 {delay:.0f}s，偏高")
    return _dim("replication", 100, f"复制延迟 {delay:.1f}s，健康")


def _level(score: float) -> str:
    if score >= 85:
        return "good"
    if score >= 70:
        return "warn"
    return "critical"


def _aggregate(dims: List[Dict[str, Any]]) -> Tuple[Optional[float], float]:
    """按已覆盖维度的权重和归一化，返回 (score, coverage_ratio)。

    全部维度都未覆盖时返回 (None, 0.0) —— 这正是改造前最严重的错误：
    返回 100 分会让一个「什么都没采到」的实例看起来比健康实例还好。
    """
    covered = [d for d in dims if d["covered"]]
    # 分母排除「不适用」的维度：`_dim` 的注释写着两者都不进分母，
    # 但改造前 total_raw 把不适用维度也算进去了 —— MySQL 单实例没有
    # 「节点存活」这个概念，却因此被算成 5/6 覆盖，界面上看像是漏采。
    # 不适用是结论（这个库没有这一维），不该计入"还差多少"。
    total_raw = sum(d["raw_weight"] for d in dims if d["applicable"])
    covered_raw = sum(d["raw_weight"] for d in covered)
    if covered_raw <= 0:
        return None, 0.0
    for d in dims:
        # 归一化权重：未覆盖维度显示 0%，读者一眼看出「这一维没参与打分」
        d["weight"] = round(d["raw_weight"] / covered_raw, 4) if d["covered"] else 0.0
    score = sum(d["score"] * d["raw_weight"] for d in covered) / covered_raw
    return score, round(covered_raw / total_raw, 4) if total_raw else 0.0


def _empty(instance_id: int, instance_name: str, reason: str) -> Dict[str, Any]:
    return {
        "instance_id": instance_id,
        "instance_name": instance_name,
        "db_type": None,
        "score": None,
        "level": "unknown",
        "available": False,
        "dimensions": [],
        "covered_dimensions": 0,
        "total_dimensions": len(DIMENSIONS),
        "coverage_ratio": 0.0,
        "uncovered": [],
        "not_applicable": [],
        "reason": reason,
        "computed_at": time.time(),
    }


def _build(values: Dict[str, Optional[float]], db_type: Optional[str]) -> List[Dict[str, Any]]:
    return [
        _score_connections(values.get("connections"), values.get("connections_limit"), db_type),
        _score_slow_queries(values.get("slow_queries_rate"), db_type),
        _score_lock_waits(values.get("lock_waits"), db_type),
        _score_disk(values.get("disk_used_pct"), db_type),
        _score_replication(
            values.get("replication_delay"), db_type,
            {
                "is_member": values.get("mgr_is_member"),
                "members_online": values.get("mgr_members_online"),
                "view_size": values.get("mgr_view_size"),
                "majority_ok": values.get("mgr_majority_ok"),
                "super_read_only": values.get("super_read_only"),
            },
        ),
        _score_nodes(values.get("node_down"), values.get("node_count"), db_type),
    ]


def _pack(
    instance_id: int,
    instance_name: str,
    db_type: Optional[str],
    values: Dict[str, Optional[float]],
    available: bool,
) -> Dict[str, Any]:
    """把取数结果组装成对外结构（单实例与批量共用，避免两条路径口径漂移）"""
    dims = _build(values, db_type)

    if not available:
        # 实例不通：这不是「未采集」，是确定性的 0 分，所有维度按 0 计。
        # 覆盖率记 100% —— 结论是确定的（连不上），不是「数据不足」。
        # 不适用维度（如单实例部署的「节点存活」）保持不适用：连不上
        # 不等于这个库突然有了「数据节点离线」这件事。
        for d in dims:
            if not d["applicable"]:
                continue
            d["score"] = 0.0
            d["covered"] = True
            d["reason"] = "实例无法连接（dbm_up=0）"
    score, ratio = _aggregate(dims)

    # 一票否决型故障：加权平均表达不了「组已经不接受写入了」，
    # 所以这类维度额外给总分封顶（见 MAX_SCORE_ON_WRITE_RISK）。
    caps = [d["cap"] for d in dims if d.get("covered") and d.get("cap") is not None]
    if score is not None and caps:
        score = min(score, min(caps))

    covered = [d for d in dims if d["covered"]]
    # `uncovered` 只放「本该有、但这次没测到」的维度 —— 它是待办清单。
    # 「不适用」是结论（这个库根本没有这一维），混进去会让 MySQL 实例
    # 永远挂着一条「节点存活：没有数据」，而排查动作根本不存在。
    uncovered = [
        {"key": d["key"], "name": d["name"], "reason": d["reason"], "applicable": d["applicable"]}
        for d in dims
        if not d["covered"] and d["applicable"]
    ]
    not_applicable = [
        {"key": d["key"], "name": d["name"], "reason": d["reason"]}
        for d in dims
        if not d["covered"] and not d["applicable"]
    ]

    return {
        "instance_id": instance_id,
        "instance_name": instance_name,
        "db_type": db_type,
        "score": round(score, 1) if score is not None else None,
        "level": _level(score) if score is not None else "unknown",
        "available": available,
        "dimensions": dims,
        "covered_dimensions": len(covered),
        "total_dimensions": len(DIMENSIONS),
        "coverage_ratio": ratio,
        "uncovered": uncovered,
        "not_applicable": not_applicable,
        "computed_at": time.time(),
    }


async def _last_value_async(promql: str, *, derived: bool = False) -> Optional[float]:
    """取即时值。`derived=True` 表示 promql 本身已是区间函数（rate 等）。

    不能对区间函数再套 `last_over_time(...[30s])`：子查询 `rate(x[5m])[30s]`
    在 VictoriaMetrics 上返回空向量（不是报错，静默为空），结果是
    「慢查询率」永远取不到 → 该维度被误判成「未采集」，健康分凭空少了一维。
    区间函数在查询时刻本就有值，直接取即可。
    """
    expr = promql if derived else f"last_over_time({promql}[{_LOOKBACK}])"
    try:
        series = await VMClient.query(expr)
        if not series:
            return None
        return float(series[0]["value"][1])
    except (VMClientError, TypeError, ValueError, IndexError) as e:
        logger.debug("健康分取数失败 %s: %s", expr, e)
        return None


async def compute_health(
    instance_id: int, instance_name: str = "", db_type: Optional[str] = None
) -> Dict[str, Any]:
    """计算单实例健康分。

    取数失败一律视为「无数据」→ 该维度不进分母，而不是扣分：
    旁路监控不该因为自身故障把业务实例打成红色。
    只有 `dbm_up=0`（实例确定不可用）才给 0 分。
    """
    iid = instance_id
    up = await _last_value_async(f'dbm_up{{instance_id="{iid}"}}')
    if up is None:
        # 从未采集过：没有任何数据可依，不给分（前端显示「未采集」）
        return _empty(iid, instance_name, "该实例尚未采集到任何指标")

    values: Dict[str, Optional[float]] = {
        "connections": await _last_value_async(f'dbm_connections_current{{instance_id="{iid}"}}'),
        "connections_limit": await _last_value_async(f'dbm_connections_limit{{instance_id="{iid}"}}'),
        "slow_queries_rate": await _last_value_async(
            f'rate(dbm_slow_queries_total{{instance_id="{iid}"}}[5m])', derived=True
        ),
        "lock_waits": await _last_value_async(f'dbm_lock_waits_current{{instance_id="{iid}"}}'),
        "disk_used_pct": await _last_value_async(f'dbm_disk_used_pct{{instance_id="{iid}"}}'),
        "replication_delay": await _last_value_async(
            f'dbm_replication_delay_seconds{{instance_id="{iid}"}}'
        ),
        # MGR 专属：这几条 series 只有 MySQL 系且判定为组复制节点时才会产出，
        # 普通 MySQL / 其他库查不到就返回 None，复制维度自动回落延迟口径。
        "mgr_is_member": await _last_value_async(f'dbm_mysql_mgr_is_member{{instance_id="{iid}"}}'),
        "mgr_members_online": await _last_value_async(f'dbm_mysql_mgr_members_online{{instance_id="{iid}"}}'),
        "mgr_view_size": await _last_value_async(f'dbm_mysql_mgr_view_size{{instance_id="{iid}"}}'),
        "mgr_majority_ok": await _last_value_async(f'dbm_mysql_mgr_majority_ok{{instance_id="{iid}"}}'),
        "super_read_only": await _last_value_async(f'dbm_mysql_super_read_only{{instance_id="{iid}"}}'),
    }
    # 节点存活只在 Doris / StarRocks 上成对可采（离线数 + 总数）。
    # 取不到就保持 None，`_score_nodes` 据此判「不适用」或「未采集」，
    # 而不是拿 0 当离线数 —— 那会把一次查询失败说成整组节点掉线。
    pair = _NODE_METRICS.get((db_type or "").lower())
    if pair:
        values["node_down"] = await _last_value_async(f'{pair[0]}{{instance_id="{iid}"}}')
        values["node_count"] = await _last_value_async(f'{pair[1]}{{instance_id="{iid}"}}')
    return _pack(iid, instance_name, db_type, values, available=up >= 1)


async def compute_health_batch(instances: List[Any]) -> Dict[int, Dict[str, Any]]:
    """批量计算：一个 VM 即时查询同时取所有实例的同一指标，
    避免 N 实例 × 5 指标 = 5N 次往返（N+1 陷阱）。
    返回 {instance_id: health}
    """
    ids = [str(i.id) for i in instances]
    if not ids:
        return {}

    async def _batch(promql_tpl: str) -> Dict[str, float]:
        """正则匹配任一 instance_id，返回 {iid: value}"""
        alt = "|".join(re.escape(i) for i in ids)
        out: Dict[str, float] = {}
        try:
            series = await VMClient.query(promql_tpl.format(ids=alt))
        except Exception as e:  # noqa: BLE001 —— VM 挂了不该让批量接口整体失败
            logger.debug("健康分批量取数失败 %s: %s", promql_tpl, e)
            return out
        for s in series:
            iid = s.get("metric", {}).get("instance_id")
            try:
                out[iid] = float(s["value"][1])
            except (TypeError, ValueError, KeyError, IndexError):
                continue
        return out

    conn = await _batch('dbm_connections_current{{instance_id=~"{ids}"}}')
    lim = await _batch('dbm_connections_limit{{instance_id=~"{ids}"}}')
    slow = await _batch('rate(dbm_slow_queries_total{{instance_id=~"{ids}"}}[5m])')
    locks = await _batch('dbm_lock_waits_current{{instance_id=~"{ids}"}}')
    disk_pct = await _batch('dbm_disk_used_pct{{instance_id=~"{ids}"}}')
    repl = await _batch('dbm_replication_delay_seconds{{instance_id=~"{ids}"}}')
    # MGR 五条一起批取：N 实例 × 5 次往返的代价比多 5 条 promql 高得多
    mgr_member = await _batch('dbm_mysql_mgr_is_member{{instance_id=~"{ids}"}}')
    mgr_online = await _batch('dbm_mysql_mgr_members_online{{instance_id=~"{ids}"}}')
    mgr_view = await _batch('dbm_mysql_mgr_view_size{{instance_id=~"{ids}"}}')
    mgr_majority = await _batch('dbm_mysql_mgr_majority_ok{{instance_id=~"{ids}"}}')
    sro = await _batch('dbm_mysql_super_read_only{{instance_id=~"{ids}"}}')
    up = await _batch('dbm_up{{instance_id=~"{ids}"}}')

    # 节点存活：指标名带库类型前缀，按类型分组各发两条，避免为每个实例
    # 单独往返（13 种库 × N 实例会变成 26N 次查询）。
    node_down: Dict[str, float] = {}
    node_count: Dict[str, float] = {}
    by_type: Dict[str, List[str]] = {}
    for inst in instances:
        t = (getattr(inst, "db_type", None) or "").lower()
        if t in _NODE_METRICS:
            by_type.setdefault(t, []).append(str(inst.id))
    type_ids = {t: "|".join(re.escape(x) for x in v) for t, v in by_type.items()}
    for t, alt in type_ids.items():
        dn_metric, cnt_metric = _NODE_METRICS[t]
        node_down.update(await _batch(f'{dn_metric}{{instance_id=~"{alt}"}}'))
        node_count.update(await _batch(f'{cnt_metric}{{instance_id=~"{alt}"}}'))

    result: Dict[int, Dict[str, Any]] = {}
    for inst in instances:
        iid = str(inst.id)
        av = up.get(iid)
        if av is None:
            result[inst.id] = _empty(inst.id, inst.name, "该实例尚未采集到任何指标")
            continue
        values = {
            "connections": conn.get(iid),
            "connections_limit": lim.get(iid),
            "slow_queries_rate": slow.get(iid),
            "lock_waits": locks.get(iid),
            "disk_used_pct": disk_pct.get(iid),
            "replication_delay": repl.get(iid),
            "mgr_is_member": mgr_member.get(iid),
            "mgr_members_online": mgr_online.get(iid),
            "mgr_view_size": mgr_view.get(iid),
            "mgr_majority_ok": mgr_majority.get(iid),
            "super_read_only": sro.get(iid),
            "node_down": node_down.get(iid),
            "node_count": node_count.get(iid),
        }
        result[inst.id] = _pack(
            inst.id, inst.name, getattr(inst, "db_type", None), values, available=av >= 1
        )

    return result
