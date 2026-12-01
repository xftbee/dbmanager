"""表空间增长趋势与写满预测。

表空间分析本身只回答「现在多大」，而运维真正要决策的是「什么时候要扩容或归档」。
历史不落库就算不出斜率：指标侧的 `dbm_disk_used_bytes` 是整盘口径，
对不上「哪张表在膨胀」这个粒度，所以这里单独落表 + 单独算。

三条不变量
----------
1. **采样缺失不插值**。斜率只用真实采样点算，缺口照实报（`span_days` / `samples`），
   不补点、不插零 —— 补出来的平滑曲线会让「中间三天没采到」看起来像稳定增长。
2. **样本不足不给预测**。少于 `MIN_SAMPLES` 个不同日期就只报当前值。
   两个点算出来的东西是「这两天之差」，不是趋势；拿它推 60 天等于编数。
3. **分母不明不给天数**。拿不到实例磁盘余量时只报增长速率，`days_to_full` 置空
   并写明原因。凭空假设一个容量算出的「还有 12 天」，比不给结论更危险。
"""
import logging
import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.tablespace import TablespaceSnapshot

logger = logging.getLogger(__name__)

#: 少于这个不同日期数，只报当前值，不做外推
MIN_SAMPLES = 3
#: 采样跨度至少这么多天，否则斜率没有意义（同一天的三次采样仍是一条竖线）
MIN_SPAN_DAYS = 2
#: 快照保留天数
KEEP_DAYS = 180
#: days_to_full 超过这个值就不算了（>10 年等于「看不到头」，给数字反而误导）
MAX_FORECAST_DAYS = 3650

#: 预测等级 → 前端徽标
LEVELS = {
    "critical": "7 天内写满",
    "warning": "30 天内写满",
    "notice": "90 天内写满",
    "ok": "余量充足",
    "unknown": "无法预测",
}


@dataclass
class TrendPoint:
    """一个采样点。只存必要字段，便于纯函数单测。"""

    day: date
    total_bytes: int
    data_bytes: int = 0
    index_bytes: int = 0
    data_free_bytes: int = 0
    row_count: int = 0


# ── 纯函数：斜率与预测 ────────────────────────────────────────────


def linear_slope(points: Sequence[TrendPoint]) -> Optional[float]:
    """最小二乘斜率，单位 bytes/天。点数不足 2 时返回 None。

    用最小二乘而不是「首尾相减」：首尾法只看两个端点，对最后一次采样
    里的一次大批量导入毫无抵抗力 —— 最后一天恰好灌了 200GB，斜率立刻翻倍。
    最小二乘让中间点也参与，单点噪声按距离加权摊薄。
    （注意它不是「抗异常值」的万能药：中间点被抬高同样会拉高斜率，
    只是比只看端点稳定一些。）
    """
    if len(points) < 2:
        return None
    base = points[0].day
    xs = [float((p.day - base).days) for p in points]
    ys = [float(p.total_bytes) for p in points]
    n = len(xs)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    denom = sum((x - mean_x) ** 2 for x in xs)
    if denom == 0:
        # 所有采样在同一天 —— 无法定义「每天增长多少」
        return None
    num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    return num / denom


def classify_days(days_to_full: Optional[float]) -> str:
    """按剩余天数分档。None → unknown（不假设、不猜）。"""
    if days_to_full is None:
        return "unknown"
    if days_to_full <= 7:
        return "critical"
    if days_to_full <= 30:
        return "warning"
    if days_to_full <= 90:
        return "notice"
    return "ok"


def forecast(points: Sequence[TrendPoint], free_bytes: Optional[int]) -> Dict[str, Any]:
    """对单张表做预测。

    `free_bytes` 是**实例磁盘剩余量**，不是表剩余量 —— 表没有「上限」这个概念，
    写满的是盘。所以 `days_to_full` 的语义是「按这个表当前的增速，
    盘还能撑多少天」，同一实例上的表共用一个分母。
    """
    ordered = sorted(points, key=lambda p: p.day)
    latest = ordered[-1] if ordered else None
    out: Dict[str, Any] = {
        "current_bytes": latest.total_bytes if latest else 0,
        "current_rows": int(latest.row_count) if latest else 0,
        "samples": len(ordered),
        "span_days": (ordered[-1].day - ordered[0].day).days if len(ordered) >= 2 else 0,
        "last_captured_on": latest.day.isoformat() if latest else None,
        "growth_bytes_per_day": None,
        "growth_pct_per_day": None,
        "days_to_full": None,
        "level": "unknown",
        "level_label": LEVELS["unknown"],
        "note": "",
    }

    if len(ordered) < MIN_SAMPLES or out["span_days"] < MIN_SPAN_DAYS:
        out["note"] = (
            f"采样不足（{len(ordered)} 个日期 / 跨 {out['span_days']} 天，"
            f"至少需 {MIN_SAMPLES} 个日期且跨 {MIN_SPAN_DAYS} 天），暂不预测"
        )
        return out

    slope = linear_slope(ordered)
    if slope is None:
        out["note"] = "采样点集中在同一天，无法计算日增速"
        return out

    out["growth_bytes_per_day"] = int(round(slope))
    if out["current_bytes"] > 0:
        out["growth_pct_per_day"] = round(slope / out["current_bytes"] * 100, 3)

    if slope <= 0:
        # 负增长可能是真的（归档/分区清理），也可能只是当天统计口径回退。
        # 两种情况都不该报「永不写满」，所以只陈述事实。
        out["note"] = "近期未增长（斜率为 0 或负），不预测写满时间"
        out["level"] = "ok"
        out["level_label"] = "未增长"
        return out

    if free_bytes is None:
        out["note"] = "拿不到实例磁盘余量（采集未覆盖该库类型或未上报），只给增速不给天数"
        return out

    if free_bytes <= 0:
        out["note"] = "实例磁盘已无剩余空间，需立刻扩容或清理"
        out["days_to_full"] = 0.0
        out["level"] = "critical"
        out["level_label"] = LEVELS["critical"]
        return out

    days = free_bytes / slope
    if days > MAX_FORECAST_DAYS:
        # 不打印具体天数：在 10 年以上的尺度上，任何一位数字都没有决策价值，
        # 反而会让人以为「算得很准」
        out["note"] = "按当前增速 10 年内不会写满（超过推算上限，不再给具体天数）"
        out["level"] = "ok"
        out["level_label"] = LEVELS["ok"]
        return out

    out["days_to_full"] = round(days, 1)
    out["level"] = classify_days(days)
    out["level_label"] = LEVELS[out["level"]]
    return out


# ── 落库：写入 / 查询 / 裁剪 ──────────────────────────────────────


def _rows_from_tablespace(result: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把 get_tablespace() 的 tables 转成快照行。字段缺失按 0，不臆造。"""
    rows: List[Dict[str, Any]] = []
    for t in result.get("tables") or []:
        schema = str(t.get("schema") or "").strip()
        table = str(t.get("table") or "").strip()
        if not schema or not table:
            continue
        data_len = int(t.get("data_length") or 0)
        idx_len = int(t.get("index_length") or 0)
        total = int(t.get("total_size") or (data_len + idx_len))
        rows.append({
            "schema_name": schema,
            "table_name": table,
            "data_bytes": data_len,
            "index_bytes": idx_len,
            "total_bytes": total,
            "data_free_bytes": int(t.get("data_free") or 0),
            "row_count": int(t.get("rows") or 0),
        })
    return rows


async def record_snapshot(
    db: AsyncSession,
    instance_id: int,
    db_type: Optional[str],
    tables: Iterable[Dict[str, Any]],
    captured_on: Optional[date] = None,
) -> Dict[str, int]:
    """把一次表空间分析的明细写成当日快照。

    同日重复调用是「更新」而不是「新增」：一天的采样取最后一次，
    这样即使一天内点了几次「分析」，日序列仍然一天一个点。

    用数据库原生 upsert（`ON DUPLICATE KEY UPDATE` / `ON CONFLICT`）而不是
    「先查再写」：后者在两个请求挨着打的时候会撞唯一键 —— 第一个请求的提交
    还没对第二个请求的读视图可见，查不到就插，提交时才炸 Duplicate entry。
    这类错误复现率极低、日志里只有一句 1062，排查成本远高于写 upsert。
    """
    day = captured_on or date.today()
    rows = [
        {
            "instance_id": instance_id,
            "db_type": db_type,
            "captured_on": day,
            "schema_name": t["schema_name"],
            "table_name": t["table_name"],
            "data_bytes": t.get("data_bytes", 0),
            "index_bytes": t.get("index_bytes", 0),
            "total_bytes": t.get("total_bytes", 0),
            "data_free_bytes": t.get("data_free_bytes", 0),
            "row_count": t.get("row_count", 0),
        }
        for t in tables
    ]
    if not rows:
        return {"saved": 0, "captured_on": day.isoformat()}

    # 更新列不包含唯一键（instance/schema/table/day），也不包含 id
    update_cols = ("db_type", "data_bytes", "index_bytes", "total_bytes",
                   "data_free_bytes", "row_count")

    try:
        dialect = db.get_bind().dialect.name
    except Exception:  # noqa: BLE001 - 拿不到方言时走保守路径
        dialect = ""

    if dialect == "mysql":
        from sqlalchemy.dialects.mysql import insert as mysql_insert
        stmt = mysql_insert(TablespaceSnapshot).values(rows)
        stmt = stmt.on_duplicate_key_update(
            **{c: getattr(stmt.inserted, c) for c in update_cols},
            captured_at=func.now(),
        )
        await db.execute(stmt)
        return {"saved": len(rows), "captured_on": day.isoformat()}

    if dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert
        stmt = sqlite_insert(TablespaceSnapshot).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=["instance_id", "schema_name", "table_name", "captured_on"],
            set_={c: getattr(stmt.excluded, c) for c in update_cols},
        )
        await db.execute(stmt)
        return {"saved": len(rows), "captured_on": day.isoformat()}

    # 其它方言：逐条「查-改-插」。没有并发保证，但至少不会静默丢数据。
    for row in rows:
        stmt = select(TablespaceSnapshot).where(
            TablespaceSnapshot.instance_id == row["instance_id"],
            TablespaceSnapshot.schema_name == row["schema_name"],
            TablespaceSnapshot.table_name == row["table_name"],
            TablespaceSnapshot.captured_on == row["captured_on"],
        )
        existing = (await db.execute(stmt)).scalar_one_or_none()
        if existing is None:
            db.add(TablespaceSnapshot(**row))
        else:
            for c in update_cols:
                setattr(existing, c, row[c])
    return {"saved": len(rows), "captured_on": day.isoformat()}


async def load_history(
    db: AsyncSession,
    instance_id: int,
    schema: Optional[str] = None,
    table: Optional[str] = None,
    days: int = 90,
) -> List[TablespaceSnapshot]:
    since = date.today() - timedelta(days=max(days, 1))
    stmt = select(TablespaceSnapshot).where(
        TablespaceSnapshot.instance_id == instance_id,
        TablespaceSnapshot.captured_on >= since,
    )
    if schema:
        stmt = stmt.where(TablespaceSnapshot.schema_name == schema)
    if table:
        stmt = stmt.where(TablespaceSnapshot.table_name == table)
    stmt = stmt.order_by(TablespaceSnapshot.captured_on)
    return list((await db.execute(stmt)).scalars().all())


async def prune(db: AsyncSession, keep_days: int = KEEP_DAYS) -> int:
    """删除过期快照：日粒度 180 天足够做趋势，再久只会在库里堆数字。"""
    cutoff = date.today() - timedelta(days=keep_days)
    res = await db.execute(
        delete(TablespaceSnapshot).where(TablespaceSnapshot.captured_on < cutoff)
    )
    return int(res.rowcount or 0)


def build_series(rows: Sequence[TablespaceSnapshot]) -> Dict[Tuple[str, str], List[TrendPoint]]:
    """按 (库, 表) 分组。分组键用元组而不是字符串拼接：表名里带点也不会串组。"""
    grouped: Dict[Tuple[str, str], List[TrendPoint]] = {}
    for r in rows:
        key = (r.schema_name, r.table_name)
        grouped.setdefault(key, []).append(TrendPoint(
            day=r.captured_on,
            total_bytes=int(r.total_bytes or 0),
            data_bytes=int(r.data_bytes or 0),
            index_bytes=int(r.index_bytes or 0),
            data_free_bytes=int(r.data_free_bytes or 0),
            row_count=int(r.row_count or 0),
        ))
    for pts in grouped.values():
        pts.sort(key=lambda p: p.day)
    return grouped


# ── 剩余空间：从 VictoriaMetrics 取实例磁盘余量 ──────────────────


async def resolve_free_bytes(instance_id: int) -> Tuple[Optional[int], str]:
    """返回 (剩余字节, 来源说明)。取不到时返回 (None, 原因)，由上层照实告知。

    口径：`dbm_disk_used_bytes` 是数据盘已用，`dbm_disk_used_pct` 是使用率，
    总量 = used / pct * 100，余量 = 总量 - used。
    不用「1 - pct」反推：pct 有两位小数的截断误差，在 TB 级盘上会被放大成几十 GB。
    """
    try:
        from services.vm_client import VMClient, VMClientError
    except Exception:  # pragma: no cover - 依赖缺失时按不可用处理
        return None, "指标客户端不可用"

    try:
        used_series = await VMClient.query(
            f'dbm_disk_used_bytes{{instance_id="{instance_id}"}}'
        )
        pct_series = await VMClient.query(
            f'dbm_disk_used_pct{{instance_id="{instance_id}"}}'
        )
    except VMClientError as e:
        return None, f"指标查询失败：{e}"
    except Exception as e:  # noqa: BLE001
        return None, f"指标查询异常：{type(e).__name__}"

    def _val(series: List[Dict[str, Any]]) -> Optional[float]:
        if not series:
            return None
        try:
            return float(series[0]["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            return None

    used = _val(used_series)
    pct = _val(pct_series)
    if used is None or pct is None:
        return None, "该实例未上报磁盘用量指标（集群型数据库按 BE/节点维度采集，无整盘口径）"
    if pct <= 0:
        return None, "磁盘使用率上报为 0，无法反推总量"
    total = used / (pct / 100.0)
    free = total - used
    if not math.isfinite(free) or free < 0:
        return None, "磁盘余量计算异常（总量小于已用）"
    return int(free), "指标：dbm_disk_used_bytes / dbm_disk_used_pct"
