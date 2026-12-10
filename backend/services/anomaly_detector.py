"""
动态基线异常检测（无需人工设阈值）

算法
----
1. 从 VictoriaMetrics 取近 7 天历史（5 分钟步长）
2. 只保留与"当前小时"同小时段的历史点 —— 规避业务周期性（白天高峰 vs 凌晨低谷）
3. 计算 μ / σ，样本数 < MIN_SAMPLES(30) 直接跳过（冷启动不判定）
4. 当前值做 EWMA 平滑（防单点毛刺），偏离 |x - μ| > K·σ 判为异常
5. 偏离倍数决定级别：> 5σ 为 critical，否则 warning
6. 恢复正常时自动关闭该 key 下未关闭事件

为什么用 VM 而不是本地窗口
--------------------------
基线需要 7 天历史，只有时序库里有；且规则告警与基线告警共用同一事件表，
前端告警中心天然统一（`source` 字段区分）。

事件键：`baseline:{instance_id}:{metric}`，与规则告警互不干扰。
"""
import logging
import math
import statistics
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import select

from models.alert import AlertEvent, MetricTarget
from services.alert_service import AlertService
from services.maintenance_service import apply_silence, find_active_window, load_enabled_windows
from services.vm_client import VMClient, VMClientError, build_trend_promql

logger = logging.getLogger(__name__)

JOB_ID = "aiops_anomaly_detector"
INTERVAL_SECONDS = 300        # 5 分钟一轮
MIN_SAMPLES = 30              # 同小时段最小样本数
SIGMA_K = 3.0                 # 3σ 判定
EWMA_ALPHA = 0.3              # 当前值平滑系数
HISTORY_DAYS = 7
STEP = "300s"

# 参与基线检测的指标（up 不适用：它是 0/1 状态量）
# host_* 只在本机部署的实例上有数据，远程实例自动 skipped，不会误报。
# 注意 macOS/Windows 的 iowait 恒为 0，该序列实际只在 Linux 上产生价值；
# 因此同时纳入 host_cpu / host_mem，保证「宿主机资源类异常」在各平台都可检出。
BASELINE_METRICS = [
    "qps",
    "connections",
    "slow_queries_rate",
    "lock_waits",
    "buffer_pool_hit_ratio",
    "disk_used",
    "host_cpu",
    "host_iowait",
    "host_mem",
]


def _now() -> datetime:
    """本地朴素时间，与 alert_events 列口径一致（写 UTC 会早 8 小时）"""
    return datetime.now()


def _as_aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


def _sigma_level(dev: float) -> str:
    return "critical" if dev > 5.0 else "warning"


class AnomalyDetector:
    """基线异常检测器"""

    @classmethod
    async def detect_once(cls, session_factory) -> Dict[str, int]:
        """执行一轮检测"""
        result = {"series": 0, "anomalies": 0, "created": 0, "resolved": 0,
                  "skipped": 0, "silenced": 0, "errors": 0}

        async with session_factory() as db:
            targets = {
                t.instance_id: t
                for t in (await db.execute(select(MetricTarget))).scalars().all()
            }
            from models.instance import DbInstance
            instances = list((await db.execute(select(DbInstance))).scalars().all())
            # 维护窗口一轮取一次（实例 × 9 个指标，逐条查库不划算）
            windows = await load_enabled_windows(db)

            anomalous_instances = []
            for inst in instances:
                target = targets.get(inst.id)
                if target is not None and not target.enabled:
                    continue

                for metric in BASELINE_METRICS:
                    result["series"] += 1
                    try:
                        action = await cls._check_series(
                            db, inst.id, inst.name or f"#{inst.id}", metric, windows)
                        if action == "skipped":
                            result["skipped"] += 1
                        elif action in ("anomaly", "anomaly_silenced"):
                            result["anomalies"] += 1
                            result["created"] += 1
                            if action == "anomaly_silenced":
                                result["silenced"] += 1
                            if inst.id not in anomalous_instances:
                                anomalous_instances.append(inst.id)
                        elif action == "resolved":
                            result["resolved"] += 1
                    except VMClientError as e:
                        result["errors"] += 1
                        logger.debug("基线检测 VM 异常 %s/%s: %s", inst.id, metric, e)
                    except Exception as e:
                        result["errors"] += 1
                        logger.warning("基线检测异常 %s/%s: %s", inst.id, metric, e)

            # 基线告警同样参与风暴合并：主库 down 会同时打出多条基线异常
            if anomalous_instances:
                try:
                    merged = await AlertService.merge_storms_for(
                        db, anomalous_instances, windows=windows)
                    result["merged"] = sum(1 for m in merged if not m.get("deduplicated"))
                except Exception as e:  # noqa: BLE001 - 合并失败不影响检测结果落库
                    logger.warning("基线风暴合并失败: %s", e)

            await db.commit()

        return result

    @classmethod
    async def _check_series(cls, db, instance_id: int, instance_name: str, metric: str,
                            windows: Sequence[Any] = ()) -> str:
        """返回 skipped / anomaly / anomaly_silenced / resolved / normal"""
        promql = build_trend_promql(metric, instance_id)

        # 当前值
        current_series = await VMClient.query(promql)
        if not current_series:
            return "skipped"
        try:
            current = float(current_series[0]["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            return "skipped"

        # 历史窗口
        end = time.time()
        start = end - HISTORY_DAYS * 86400
        hist = await VMClient.query_range(promql, start=start, end=end, step=STEP)
        if not hist:
            return "skipped"

        points: List[Tuple[int, float]] = []
        for ts, val in hist[0].get("values", []):
            try:
                points.append((int(float(ts)), float(val)))
            except (TypeError, ValueError):
                continue
        if len(points) < MIN_SAMPLES:
            return "skipped"

        # 同小时段过滤（本地时区，规避业务周期）
        current_hour = datetime.now().hour
        same_hour = [
            v for ts, v in points
            if datetime.fromtimestamp(ts).hour == current_hour
        ]
        if len(same_hour) < MIN_SAMPLES:
            # 同小时段样本不足时退化为全量基线（仅当全量样本足够）
            same_hour = [v for _, v in points]

        mu = statistics.fmean(same_hour)
        sigma = statistics.pstdev(same_hour) if len(same_hour) > 1 else 0.0

        # σ 过小（指标几乎恒定的常数序列）时用相对容差，避免任何微小抖动都算异常
        if sigma < 1e-9:
            sigma = max(abs(mu) * 0.05, 1e-6)

        smoothed = EWMA_ALPHA * current + (1 - EWMA_ALPHA) * mu
        dev = abs(smoothed - mu) / sigma

        dedup_key = AlertService.build_dedup_key(None, instance_id, metric, source="baseline")
        active = await AlertService.get_active_event(db, dedup_key)

        if dev <= SIGMA_K:
            if active is not None:
                n = await AlertService.resolve_active_by_key(db, dedup_key)
                if n:
                    logger.info("基线恢复正常 %s/%s，关闭 %s 条事件", instance_id, metric, n)
                    return "resolved"
            return "normal"

        level = _sigma_level(dev)
        if active is not None:
            # 已有未关闭事件：只更新幅度，不重复建
            active.metric_value = smoothed
            if level == "critical" and active.level != "critical":
                active.level = "critical"
            return "normal"

        event = AlertEvent(
            rule_id=None,
            rule_name=f"基线异常：{cls._metric_title(metric)}",
            instance_id=instance_id,
            instance_name=instance_name,
            metric=metric,
            metric_value=round(smoothed, 4),
            threshold=round(mu + (SIGMA_K if smoothed >= mu else -SIGMA_K) * sigma, 4),
            level=level,
            message=(
                f"{cls._metric_title(metric)} 偏离同时段 7 天基线 {dev:.1f}σ"
                f"（当前 {smoothed:.4g}，基线均值 {mu:.4g}，σ={sigma:.4g}，样本 {len(same_hour)} 点）"
            ),
            status="firing",
            source="baseline",
            dedup_key=dedup_key,
            fired_at=_now(),
            first_hit_at=_now(),
            notified=False,
        )
        db.add(event)
        # 基线事件本身不走通知（没有渠道配置），但仍然标记静默：
        # 一是让「维护期间报了什么」在事件流里一眼可分，二是给后续
        # 统一通知能力留好数据 —— 标记成本是一次内存比较。
        silenced = apply_silence(
            event, find_active_window(windows, instance_id, metric, level, _now()))
        await db.flush()
        logger.info("基线异常 %s/%s dev=%.1fσ level=%s%s", instance_id, metric, dev, level,
                    "（维护窗口静默）" if silenced else "")
        return "anomaly_silenced" if silenced else "anomaly"

    @staticmethod
    def _metric_title(metric: str) -> str:
        from services.vm_client import TREND_METRICS
        return TREND_METRICS.get(metric, {}).get("title", metric)

    # ── 调度 ────────────────────────────────────────────────────

    @classmethod
    def start(cls, session_factory, interval_seconds: int = INTERVAL_SECONDS) -> bool:
        try:
            from services.scheduler_service import get_scheduler
            sched = get_scheduler()

            async def _job():
                try:
                    stats = await cls.detect_once(session_factory)
                    if stats["created"] or stats["resolved"]:
                        logger.info("基线检测: %s", stats)
                except Exception as e:
                    logger.error("基线检测轮次异常: %s", e, exc_info=True)

            sched.add_job(
                _job,
                trigger="interval",
                seconds=interval_seconds,
                id=JOB_ID,
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            return True
        except Exception as e:
            logger.warning("基线检测器注册失败（不影响主服务）: %s", e)
            return False

    @classmethod
    def stop(cls) -> None:
        try:
            from services.scheduler_service import get_scheduler
            job = get_scheduler().get_job(JOB_ID)
            if job:
                job.remove()
        except Exception:
            pass
