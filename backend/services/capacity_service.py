"""
容量预测服务

用「按日聚合 + 最小二乘线性回归」预测磁盘与连接数走势，回答：
- 按当前增速，多久会撞到预警/危险线？
- 7 / 30 / 90 天后大概是多少？

为什么用线性回归而不是 ARIMA
----------------------------
数据库容量增长是典型的近单调累积过程（数据 + 日志），带强趋势无强周期；
7~30 天尺度上线性外推的误差已小于运维决策所需精度，而 ARIMA 需要稳定长序列
（本项目刚接入时序库，历史长度不足）。等积累了 90 天以上数据再升级为
Holt-Winters/Prophet，接口保持不变。
"""
from __future__ import annotations

import logging
import math
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from models.user import User
from services.instance_service import InstanceService
from services.permission_service import PermissionService
from services.vm_client import VMClient, VMClientError, build_trend_promql

logger = logging.getLogger(__name__)

MIN_POINTS = 6          # 至少 6 个日聚合点（或 6 个小时点）才给预测
MIN_R2 = 0.3            # 拟合优度低于此值视为"无稳定趋势"，只给区间不给预测


def linear_fit(xs: List[float], ys: List[float]) -> Dict[str, float]:
    """最小二乘 y = a*x + b，返回 slope/intercept/r2"""
    n = len(xs)
    if n < 2:
        return {"slope": 0.0, "intercept": ys[0] if ys else 0.0, "r2": 0.0}
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    if sxx <= 1e-12:
        return {"slope": 0.0, "intercept": my, "r2": 0.0}
    slope = sxy / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys))
    r2 = 0.0 if ss_tot <= 1e-12 else max(0.0, 1 - ss_res / ss_tot)
    return {"slope": slope, "intercept": intercept, "r2": r2}


class CapacityService:

    @staticmethod
    async def _series(instance_id: int, metric: str, days: int, step: str = "1h") -> List[Dict[str, Any]]:
        promql = build_trend_promql(metric, instance_id)
        end = time.time()
        start = end - days * 86400
        series = await VMClient.query_range(promql, start=start, end=end, step=step)
        if not series:
            return []
        out = []
        for ts, val in series[0].get("values") or []:
            try:
                v = float(val)
            except (TypeError, ValueError):
                continue
            if v != v:
                continue
            out.append({"ts": float(ts), "value": v})
        return out

    @staticmethod
    def _daily_max(points: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        buckets: Dict[str, float] = {}
        for p in points:
            key = datetime.fromtimestamp(p["ts"]).strftime("%Y-%m-%d")
            buckets[key] = max(buckets.get(key, 0.0), p["value"])
        return [{"date": k, "value": v} for k, v in sorted(buckets.items())]

    @classmethod
    async def forecast(
        cls,
        db: AsyncSession,
        user: User,
        instance_id: int,
        days: int = 7,
        horizons: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        horizons = horizons or [7, 30, 90]
        inst = await InstanceService.get_instance(db, instance_id)
        if not inst:
            raise ValueError("实例不存在")
        if user.role != "admin":
            ok = await PermissionService.check_user_access(db, user.id, instance_id)
            if not ok:
                raise PermissionError("无权访问该实例")

        if not await VMClient.is_available():
            return {
                "instance_id": instance_id, "available": False,
                "message": "指标库不可用（VictoriaMetrics 未启动），无法做容量预测",
                "disk": None, "connections": None,
            }

        warnings: List[str] = []
        try:
            disk_points = await cls._series(instance_id, "disk_used", days)
        except VMClientError as e:
            return {"instance_id": instance_id, "available": False,
                    "message": f"指标查询失败: {str(e)[:120]}", "disk": None, "connections": None}

        disk_daily = cls._daily_max(disk_points)
        disk = cls._build_forecast(
            disk_daily, horizons,
            warn=settings.CAPACITY_WARN_MB, crit=settings.CAPACITY_CRIT_MB,
            unit="MB", label="磁盘占用",
        )
        if disk.get("insufficient"):
            warnings.append(
                f"磁盘历史仅 {len(disk_daily)} 个数据点，至少需要 {MIN_POINTS} 个日聚合点才能预测"
                f"（VictoriaMetrics 目前保留期内的数据可能不足 {days} 天）"
            )

        try:
            conn_points = await cls._series(instance_id, "connections", days)
        except VMClientError:
            conn_points = []
        conn_daily = cls._daily_max(conn_points)
        limit_series = []
        try:
            limit_series = await cls._series(instance_id, "connections", 1)
        except VMClientError:
            pass
        conn = cls._build_forecast(
            conn_daily, horizons, warn=None, crit=None, unit="count", label="连接数峰值",
        )
        conn["limit"] = None
        try:
            from services.vm_client import VMClient as _VM
            rows = await _VM.query('dbm_connections_limit{{instance_id="{}"}}'.format(int(instance_id)))
            if rows and rows[0].get("value"):
                conn["limit"] = float(rows[0]["value"][1])
        except Exception:  # noqa: BLE001
            pass

        verdict = cls._verdict(disk, conn)
        return {
            "instance_id": instance_id,
            "instance_name": inst.name,
            "available": True,
            "history_days": days,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "disk": disk,
            "connections": conn,
            "verdict": verdict,
            "warnings": warnings,
            "thresholds": {
                "warn_mb": settings.CAPACITY_WARN_MB,
                "crit_mb": settings.CAPACITY_CRIT_MB,
            },
        }

    @classmethod
    def _build_forecast(
        cls,
        daily: List[Dict[str, Any]],
        horizons: List[int],
        warn: Optional[float],
        crit: Optional[float],
        unit: str,
        label: str,
    ) -> Dict[str, Any]:
        if len(daily) < MIN_POINTS:
            return {
                "label": label, "unit": unit, "insufficient": True,
                "points": daily[-14:], "count": len(daily),
                "slope_per_day": None, "r2": None, "forecast": [], "eta": None,
            }

        xs = list(range(len(daily)))
        ys = [d["value"] for d in daily]
        fit = linear_fit(xs, ys)
        current = ys[-1]
        slope = fit["slope"]
        r2 = fit["r2"]

        forecast = []
        for h in horizons:
            value = max(0.0, current + slope * h)
            forecast.append({
                "days": h,
                "date": (datetime.now() + timedelta(days=h)).strftime("%Y-%m-%d"),
                "value": round(value, 2),
            })

        eta = None
        if slope > 1e-6:
            if crit is not None and current < crit:
                eta = {"to": "critical", "threshold": crit,
                       "days": int(math.ceil((crit - current) / slope))}
            if warn is not None and current < warn:
                d_warn = int(math.ceil((warn - current) / slope))
                if eta is None or d_warn < eta["days"]:
                    eta = {"to": "warning", "threshold": warn, "days": d_warn}
                elif eta and eta.get("to") == "critical":
                    eta["warning_days"] = d_warn

        return {
            "label": label,
            "unit": unit,
            "insufficient": False,
            "count": len(daily),
            "current": round(current, 2),
            "slope_per_day": round(slope, 3),
            "r2": round(r2, 3),
            "trend": "up" if slope > 1e-6 else ("down" if slope < -1e-6 else "flat"),
            "stable": r2 >= MIN_R2,
            "points": [{"date": d["date"], "value": round(d["value"], 2)} for d in daily[-30:]],
            "forecast": forecast,
            "eta": eta,
        }

    @staticmethod
    def _verdict(disk: Dict[str, Any], conn: Dict[str, Any]) -> str:
        bits: List[str] = []
        if disk.get("insufficient"):
            bits.append("磁盘历史数据不足，暂无法预测增长趋势")
        elif not disk.get("stable"):
            bits.append(f"磁盘增长趋势不稳定（R²={disk.get('r2')}），预测仅供参考")
        else:
            slope = disk.get("slope_per_day") or 0
            bits.append(f"磁盘当前 {disk.get('current')}MB，日增 {slope}MB")
            eta = disk.get("eta")
            if eta:
                bits.append(f"约 {eta['days']} 天后触及 {eta['to']} 阈值（{eta['threshold']}MB）")
            else:
                bits.append("按当前趋势短期不会触及阈值")

        if conn and not conn.get("insufficient"):
            limit = conn.get("limit")
            bits.append(f"连接数峰值 {conn.get('current')}" + (f"（上限 {limit:.0f}）" if limit else ""))
            if limit and conn.get("current", 0) > limit * 0.8:
                bits.append("连接使用率已超过 80%，建议核对连接池配置")
        return "；".join(bits) + "。"
