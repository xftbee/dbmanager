"""
实例健康分（0-100）

数据源：VictoriaMetrics 中最近一次采集的 dbm_* 指标（即时查询），
不直连目标数据库 —— 健康分是"旁路轻量计算"，批量接口对多实例友好。

5 维度加权（与 AIOPS-DEV-PLAN.md 一致）：
    连接数使用率 25% / 慢查询 20% / 锁等待 20% / 磁盘 20% / 复制延迟 15%

分级：score >= 85 绿(good) / 70-84 黄(warn) / < 70 红(critical)
"""
import logging
import time
from typing import Any, Dict, List, Optional

from services.vm_client import VMClient

logger = logging.getLogger(__name__)

# 指标即时查询在 VM 侧有 5s latencyOffset，取最近 30s 内的最新点
_LOOKBACK = "30s"

WEIGHTS = {
    "connections": 0.25,
    "slow_queries": 0.20,
    "lock_waits": 0.20,
    "disk": 0.20,
    "replication": 0.15,
}


async def _last_value_async(promql: str) -> Optional[float]:
    try:
        series = await VMClient.query(f"last_over_time({promql}[{_LOOKBACK}])")
        if not series:
            return None
        return float(series[0]["value"][1])
    except (VMClientError, TypeError, ValueError, IndexError) as e:
        logger.debug("健康分取数失败 %s: %s", promql, e)
        return None


def _dim(score: float, reason: str) -> Dict[str, Any]:
    return {"score": round(score, 1), "reason": reason}


def _score_connections(cur: Optional[float], limit: Optional[float]) -> Dict[str, Any]:
    if cur is None or limit is None or limit <= 0:
        return _dim(100, "无连接数数据，不扣分")
    pct = cur / limit * 100
    if pct >= 90:
        return _dim(0, f"连接使用率 {pct:.0f}% ≥ 90%，接近上限")
    if pct >= 80:
        return _dim(40, f"连接使用率 {pct:.0f}% ≥ 80%，偏高")
    if pct >= 60:
        return _dim(80, f"连接使用率 {pct:.0f}%，中等")
    return _dim(100, f"连接使用率 {pct:.0f}%，健康")


def _score_slow_queries(rate_5m: Optional[float]) -> Dict[str, Any]:
    if rate_5m is None:
        return _dim(100, "无慢查询数据，不扣分")
    # 近 5 分钟慢查询速率（条/秒）：0.1/s = 5min 内 30 条
    per_min = rate_5m * 60
    if per_min >= 10:
        return _dim(0, f"慢查询 {per_min:.0f} 条/分钟，严重")
    if per_min >= 1:
        return _dim(50, f"慢查询 {per_min:.1f} 条/分钟，偏多")
    if per_min > 0:
        return _dim(90, f"慢查询 {per_min:.2f} 条/分钟，偶发")
    return _dim(100, "近 5 分钟无慢查询")


def _score_lock_waits(waits: Optional[float]) -> Dict[str, Any]:
    if waits is None:
        return _dim(100, "无锁等待数据，不扣分")
    if waits >= 20:
        return _dim(0, f"行锁等待 {waits:.0f} 个，可能存在锁风暴")
    if waits >= 5:
        return _dim(40, f"行锁等待 {waits:.0f} 个，偏多")
    if waits > 0:
        return _dim(80, f"行锁等待 {waits:.0f} 个")
    return _dim(100, "无行锁等待")


def _score_disk(used_mb: Optional[float], warn_mb: float = 10240, crit_mb: float = 20480) -> Dict[str, Any]:
    """按用户库数据+索引字节数分级（单机元数据规模，10GB/20GB 阈值合理）"""
    if used_mb is None:
        return _dim(100, "无磁盘数据，不扣分")
    if used_mb >= crit_mb:
        return _dim(0, f"数据量 {used_mb/1024:.1f}GB ≥ 20GB，建议归档或扩容")
    if used_mb >= warn_mb:
        return _dim(50, f"数据量 {used_mb/1024:.1f}GB ≥ 10GB，增长中")
    return _dim(100, f"数据量 {used_mb/1024:.1f}GB，健康")


def _score_replication(delay: Optional[float], has_repl: bool) -> Dict[str, Any]:
    if not has_repl:
        return _dim(100, "非主从架构或未检测到复制")  # 复制维度不适用 → 满分
    if delay is None:
        return _dim(50, "复制延迟未知（可能采集受限）")
    if delay >= 300:
        return _dim(0, f"复制延迟 {delay:.0f}s ≥ 5 分钟，严重")
    if delay >= 30:
        return _dim(40, f"复制延迟 {delay:.0f}s，偏高")
    return _dim(100, f"复制延迟 {delay:.1f}s，健康")


def _level(score: float) -> str:
    if score >= 85:
        return "good"
    if score >= 70:
        return "warn"
    return "critical"


async def compute_health(instance_id: int, instance_name: str = "") -> Dict[str, Any]:
    """
    计算单实例健康分。任何维度取数失败都视为"无数据"，按满分处理
    （旁路监控不该因为自身故障而把业务实例打成红色）。
    整体 VM 不可用时返回 score=100 + available=False，由前端提示。
    """
    iid = instance_id
    conn_cur = await _last_value_async(f'dbm_connections_current{{instance_id="{iid}"}}')
    conn_lim = await _last_value_async(f'dbm_connections_limit{{instance_id="{iid}"}}')
    slow_rate = await _last_value_async(f'rate(dbm_slow_queries_total{{instance_id="{iid}"}}[5m])')
    lock_waits = await _last_value_async(f'dbm_lock_waits_current{{instance_id="{iid}"}}')
    disk_mb = await _last_value_async(f'dbm_disk_used_bytes{{instance_id="{iid}"}} / 1024 / 1024')
    repl_delay = await _last_value_async(f'dbm_replication_delay_seconds{{instance_id="{iid}"}}')
    up = await _last_value_async(f'dbm_up{{instance_id="{iid}"}}')
    # SHOW SLAVE STATUS 在非从库上失败后不重试：无 repl 指标 → 视为非主从，复制维度满分
    has_repl = repl_delay is not None

    available = up is not None and up >= 1

    dims = [
        {"name": "连接数", "weight": WEIGHTS["connections"], **_score_connections(conn_cur, conn_lim)},
        {"name": "慢查询", "weight": WEIGHTS["slow_queries"], **_score_slow_queries(slow_rate)},
        {"name": "锁等待", "weight": WEIGHTS["lock_waits"], **_score_lock_waits(lock_waits)},
        {"name": "磁盘", "weight": WEIGHTS["disk"], **_score_disk(disk_mb)},
        {"name": "复制", "weight": WEIGHTS["replication"], **_score_replication(repl_delay, has_repl)},
    ]

    # 实例不通：直接 0 分
    if not available and up is not None:
        score = 0.0
        for d in dims:
            d["score"] = 0
            d["reason"] = "实例无法连接（dbm_up=0）"
    else:
        score = sum(d["score"] * d["weight"] for d in dims)

    return {
        "instance_id": iid,
        "instance_name": instance_name,
        "score": round(score, 1),
        "level": _level(score),
        "available": available,
        "dimensions": dims,
        "computed_at": time.time(),
    }


async def compute_health_batch(
    instances: List[Any],
) -> Dict[int, Dict[str, Any]]:
    """
    批量计算：一个 VM 即时查询同时取所有实例的同一指标，
    避免 N 实例 × 8 指标 = 8N 次往返（N+1 陷阱）。
    返回 {instance_id: health}
    """
    ids = [str(i.id) for i in instances]
    if not ids:
        return {}

    async def _batch(promql_tpl: str) -> Dict[str, float]:
        """正则匹配任一 instance_id，返回 {iid: value}"""
        import re
        alt = "|".join(re.escape(i) for i in ids)
        out: Dict[str, float] = {}
        try:
            series = await VMClient.query(promql_tpl.format(ids=alt))
        except Exception as e:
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
    disk = await _batch('dbm_disk_used_bytes{{instance_id=~"{ids}"}} / 1024 / 1024')
    repl = await _batch('dbm_replication_delay_seconds{{instance_id=~"{ids}"}}')
    up = await _batch('dbm_up{{instance_id=~"{ids}"}}')

    result: Dict[int, Dict[str, Any]] = {}
    for inst in instances:
        iid = str(inst.id)
        c, l = conn.get(iid), lim.get(iid)
        sr, lk = slow.get(iid), locks.get(iid)
        dk, rp = disk.get(iid), repl.get(iid)
        av = up.get(iid)

        dims = [
            {"name": "连接数", "weight": WEIGHTS["connections"], **_score_connections(c, l)},
            {"name": "慢查询", "weight": WEIGHTS["slow_queries"], **_score_slow_queries(sr)},
            {"name": "锁等待", "weight": WEIGHTS["lock_waits"], **_score_lock_waits(lk)},
            {"name": "磁盘", "weight": WEIGHTS["disk"], **_score_disk(dk)},
            {"name": "复制", "weight": WEIGHTS["replication"], **_score_replication(rp, rp is not None)},
        ]

        if av is not None and av < 1:
            score = 0.0
            for d in dims:
                d["score"] = 0
                d["reason"] = "实例无法连接（dbm_up=0）"
        elif av is None:
            # 从未被采集过：不评分，前端显示灰色"未采集"
            result[inst.id] = {
                "instance_id": inst.id,
                "instance_name": inst.name,
                "score": None,
                "level": "unknown",
                "available": False,
                "dimensions": [],
                "computed_at": time.time(),
            }
            continue
        else:
            score = sum(d["score"] * d["weight"] for d in dims)

        result[inst.id] = {
            "instance_id": inst.id,
            "instance_name": inst.name,
            "score": round(score, 1),
            "level": _level(score),
            "available": True,
            "dimensions": dims,
            "computed_at": time.time(),
        }

    return result
