"""
根因分析（RCA）服务

目标：回答「这段时间到底发生了什么、最可能的原因是什么」。
做法不是让 LLM 猜，而是把四类事实按时间轴对齐后做加权打分：

    1. 指标异常（VictoriaMetrics 区间数据 → 基线 z-score）
    2. 告警事件（alert_events，阈值告警 + 基线异常）
    3. 变更事件（change_events 统一时间轴：工单/参数/备份/处置/人工登记）
    4. 拓扑证据（父实例与同集群成员的同窗口告警 / up=0）
    5. 当前现场（锁等待 / 慢查询 / 长事务，若窗口覆盖当前时刻）

输出：时间线 + 疑似根因列表（带分值与证据），供前端下钻；LLM 只用来润色叙述。
"""
from __future__ import annotations

import logging
import math
import json
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import select, and_
from sqlalchemy.ext.asyncio import AsyncSession

from models.alert import AlertEvent
from models.user import User
from services.instance_service import InstanceService
from services.permission_service import PermissionService
from services.vm_client import TREND_METRICS, VMClient, VMClientError, build_trend_promql

logger = logging.getLogger(__name__)

# 参与 RCA 的指标（up 是连通性，单独处理）
RCA_METRICS = [
    "qps", "connections", "connection_usage_pct", "threads_running",
    "slow_queries_rate", "buffer_pool_hit_ratio", "lock_waits", "disk_used",
]

# 指标异常的业务含义，用于生成"疑似根因"措辞
METRIC_MEANING = {
    "qps": ("QPS 波动", "查询量明显偏离基线，可能由业务高峰、批量任务或缓存击穿引起"),
    "connections": ("连接数波动", "连接数偏离基线，常见原因为连接池配置变化、连接泄漏或长事务占用"),
    "connection_usage_pct": ("连接使用率波动", "连接使用率偏离基线，需结合 max_connections 判断是否有打满风险"),
    "threads_running": ("活跃线程波动", "同时执行的 SQL 数量偏离基线，通常与慢 SQL 或锁竞争有关"),
    "slow_queries_rate": ("慢查询波动", "慢查询速率偏离基线，需检查是否有新上线 SQL 未走索引"),
    "buffer_pool_hit_ratio": ("缓冲池命中率波动", "命中率下降往往意味着内存不足或出现大范围扫描"),
    "lock_waits": ("锁等待变化", "出现锁等待通常源于长事务或缺少索引的批量更新"),
    "disk_used": ("磁盘占用跳变", "数据或日志快速增长，需排查大表写入、binlog 堆积"),
}

# 各指标「值得报警」的最小绝对偏离量：z 值只说明统计显著，
# 但 2 个连接涨到 4 个也是 8σ，对运维毫无意义。
MIN_DEVIATION = {
    "qps": 5.0,
    "connections": 5.0,
    "connection_usage_pct": 10.0,
    "threads_running": 3.0,
    "slow_queries_rate": 0.05,
    "buffer_pool_hit_ratio": 2.0,
    "lock_waits": 2.0,
    "disk_used": 100.0,      # MB
}

MIN_BASELINE_POINTS = 10
MIN_Z = 3.0


def _zscore_points(values: List[float], base_mean: float, base_std: float,
                   k: float = MIN_Z, min_delta: float = 0.0) -> List[Dict[str, Any]]:
    if base_std <= 1e-9:
        base_std = max(abs(base_mean) * 0.05, 1e-6)
    out = []
    for idx, v in enumerate(values):
        if abs(v - base_mean) < min_delta:
            continue
        z = (v - base_mean) / base_std
        if abs(z) >= k:
            out.append({"index": idx, "value": round(v, 4), "z": round(z, 2)})
    return out


class RCAService:

    @staticmethod
    async def _check_access(db: AsyncSession, user: User, instance_id: int) -> Any:
        inst = await InstanceService.get_instance(db, instance_id)
        if not inst:
            raise ValueError("实例不存在")
        if user.role != "admin":
            ok = await PermissionService.check_user_access(db, user.id, instance_id)
            if not ok:
                raise PermissionError("无权访问该实例")
        return inst

    @classmethod
    async def analyze(
        cls,
        db: AsyncSession,
        user: User,
        instance_id: int,
        end: Optional[datetime] = None,
        window_minutes: int = 60,
        lookback_hours: int = 24,
    ) -> Dict[str, Any]:
        end = end or datetime.now()
        start = end - timedelta(minutes=window_minutes)
        inst = await cls._check_access(db, user, instance_id)

        warnings: List[str] = []
        timeline: List[Dict[str, Any]] = []
        suspects: List[Dict[str, Any]] = []

        # ── 1. 指标异常 ────────────────────────────────────────────
        metric_summary: Dict[str, Any] = {}
        anomalies: List[Dict[str, Any]] = []
        if not await VMClient.is_available():
            warnings.append("指标库不可用（VictoriaMetrics 未启动），指标维度缺失")
        else:
            base_start = start - timedelta(hours=lookback_hours)
            for metric in RCA_METRICS:
                promql = build_trend_promql(metric, instance_id)
                try:
                    window_series = await VMClient.query_range(
                        promql, start=start.timestamp(), end=end.timestamp(), step="60s"
                    )
                    base_series = await VMClient.query_range(
                        promql, start=base_start.timestamp(), end=start.timestamp(), step="300s"
                    )
                except VMClientError as e:
                    warnings.append(f"{metric} 查询失败: {str(e)[:80]}")
                    continue

                win_vals = cls._values(window_series)
                base_vals = cls._values(base_series)
                if not win_vals:
                    continue
                summary = {
                    "last": round(win_vals[-1], 4),
                    "avg": round(sum(win_vals) / len(win_vals), 4),
                    "max": round(max(win_vals), 4),
                    "min": round(min(win_vals), 4),
                    "points": len(win_vals),
                    "unit": TREND_METRICS[metric]["unit"],
                    "title": TREND_METRICS[metric]["title"],
                }
                if base_vals:
                    mean = sum(base_vals) / len(base_vals)
                    var = sum((v - mean) ** 2 for v in base_vals) / len(base_vals)
                    std = math.sqrt(var)
                    summary["baseline"] = round(mean, 4)
                    summary["baseline_std"] = round(std, 4)
                    hits = (
                        _zscore_points(win_vals, mean, std, min_delta=MIN_DEVIATION.get(metric, 0.0))
                        if len(base_vals) >= MIN_BASELINE_POINTS else []
                    )
                    if hits:
                        peak = max(hits, key=lambda h: abs(h["z"]))
                        ts = start + timedelta(seconds=60 * peak["index"])
                        anomalies.append({
                            "metric": metric,
                            "title": TREND_METRICS[metric]["title"],
                            "unit": TREND_METRICS[metric]["unit"],
                            "peak_z": peak["z"],
                            "value": peak["value"],
                            "baseline": round(mean, 4),
                            "at": ts.strftime("%H:%M"),
                            "points": len(hits),
                        })
                metric_summary[metric] = summary

        for a in anomalies:
            title, meaning = METRIC_MEANING.get(a["metric"], (a["title"], ""))
            score = min(1.0, 0.45 + abs(a["peak_z"]) / 10)
            unit = a.get("unit") or ""
            suspects.append({
                "kind": "metric",
                "title": f"{title}（{a['at']}，偏离基线 {a['peak_z']}σ）",
                "detail": f"窗口峰值 {a['value']}{unit}，基线均值 {a['baseline']}{unit}。{meaning}",
                "score": round(score, 2),
                "evidence": [f"{a['metric']} z={a['peak_z']} at {a['at']}"],
            })
            timeline.append({"ts": a["at"], "type": "metric", "event": f"{a['title']} 偏离基线 {a['peak_z']}σ"})

        # ── 2. 告警事件 ────────────────────────────────────────────
        alert_rows = (await db.execute(
            select(AlertEvent).where(and_(
                AlertEvent.instance_id == instance_id,
                AlertEvent.fired_at >= start - timedelta(minutes=10),
                AlertEvent.fired_at <= end + timedelta(minutes=5),
            )).order_by(AlertEvent.fired_at)
        )).scalars().all()

        alerts = []
        for ev in alert_rows:
            level_weight = {"critical": 0.95, "warning": 0.65, "info": 0.35}.get(ev.level, 0.5)
            alerts.append({
                "id": ev.id,
                "level": ev.level,
                "metric": ev.metric,
                "value": ev.metric_value,
                "status": ev.status,
                "source": ev.source,
                "fired_at": ev.fired_at.strftime("%H:%M:%S") if ev.fired_at else None,
                "message": (ev.message or "")[:300],
            })
            suspects.append({
                "kind": "alert",
                "title": f"{'严重' if ev.level == 'critical' else '警告'}告警：{ev.message or ev.metric}",
                "detail": f"{ev.source} 来源，指标 {ev.metric}={ev.metric_value}",
                "score": round(level_weight, 2),
                "evidence": [f"alert_event#{ev.id} {ev.status}"],
            })
            timeline.append({
                "ts": ev.fired_at.strftime("%H:%M") if ev.fired_at else "",
                "type": "alert",
                "event": f"[{ev.level}] {ev.message or ev.metric}",
            })

        # ── 3. 变更事件（统一时间轴 change_events）────────────────
        # 不再只查工单：参数变更/备份/处置/人工登记都在同一条时间轴上，
        # 否则"什么变了"永远只看到 DDL 那一小块。
        from services.change_service import ChangeService, SOURCE_LABELS

        change_rows = await ChangeService.changes_between(
            db, instance_id, start, end, lookback_hours=2
        )

        # 不同来源对故障的解释力不同：DDL/参数变更最可疑，备份通常只是噪声
        SOURCE_WEIGHT = {
            "workflow": 0.70,
            "config": 0.68,
            "remediation": 0.62,
            "manual": 0.55,
            "replication": 0.50,
            "scale": 0.45,
            "backup": 0.28,
        }

        change_items = []
        for ch in change_rows:
            try:
                detail = json.loads(ch.detail) if ch.detail else {}
            except (TypeError, ValueError):
                detail = {"raw": ch.detail}

            label = SOURCE_LABELS.get(ch.source, ch.source)
            weight = SOURCE_WEIGHT.get(ch.source, 0.4)
            ts = ch.occurred_at.strftime("%H:%M") if ch.occurred_at else ""

            change_items.append({
                "id": ch.id,
                "source": ch.source,
                "source_label": label,
                "title": ch.title,
                "detail": detail,
                "operator_name": ch.operator_name,
                "occurred_at": ch.occurred_at.strftime("%Y-%m-%d %H:%M") if ch.occurred_at else None,
            })

            # 变更越接近异常出现时间，越可能是元凶：2 小时内线性递减
            minutes_before = (
                (end - ch.occurred_at).total_seconds() / 60 if ch.occurred_at else 999
            )
            proximity = max(0.0, 1 - minutes_before / 120) if minutes_before >= 0 else 0.0
            score = round(min(0.95, weight * (0.6 + 0.4 * proximity)), 2)

            suspects.append({
                "kind": "change",
                "title": f"窗口内有变更：{ch.title}",
                "detail": f"{label}"
                          + (f" / 操作人 {ch.operator_name}" if ch.operator_name else "")
                          + "。变更后 2 小时内出现异常时优先怀疑变更",
                "score": score,
                "evidence": [f"change_event#{ch.id} {ch.source}"],
            })
            timeline.append({
                "ts": ts,
                "type": "change",
                "event": f"[{label}] {ch.title}",
            })

        # ── 4. 拓扑证据（父实例 / 同集群成员）────────────────────
        # 从库延迟最常见的原因不是它自己，而是主库出问题；没有拓扑时
        # RCA 只能在单实例里打转，会把"主库磁盘打满"误判成"从库 IO 有问题"。
        topology_info: Dict[str, Any] = {}
        try:
            topology_info = await cls._topology_evidence(
                db, instance_id, start, end, suspects, timeline, warnings
            )
        except Exception as e:  # noqa: BLE001 - 拓扑异常不能让 RCA 整体失败
            logger.warning("拓扑证据收集失败 instance=%s: %s", instance_id, e)
            warnings.append(f"拓扑证据不可用: {str(e)[:80]}")

        # ── 5. 汇总 ───────────────────────────────────────────────
        suspects.sort(key=lambda s: s["score"], reverse=True)
        timeline.sort(key=lambda t: t["ts"] or "")

        # 指标异常去重：同一指标只保留最高分
        best: Dict[str, Dict[str, Any]] = {}
        for s in suspects:
            key = s["title"]
            if key not in best or s["score"] > best[key]["score"]:
                best[key] = s
        suspects = sorted(best.values(), key=lambda s: s["score"], reverse=True)[:6]

        conclusion = cls._conclude(suspects, anomalies, alerts, change_items, window_minutes)
        return {
            "instance_id": instance_id,
            "instance_name": inst.name,
            "db_type": inst.db_type,
            "window": {
                "start": start.strftime("%Y-%m-%d %H:%M"),
                "end": end.strftime("%Y-%m-%d %H:%M"),
                "minutes": window_minutes,
            },
            "metrics": metric_summary,
            "anomalies": anomalies,
            "alerts": alerts,
            "changes": change_items,
            "topology": topology_info,
            "suspects": suspects,
            "timeline": timeline[:40],
            "conclusion": conclusion,
            "warnings": warnings,
        }

    @classmethod
    async def _topology_evidence(
        cls,
        db: AsyncSession,
        instance_id: int,
        start: datetime,
        end: datetime,
        suspects: List[Dict[str, Any]],
        timeline: List[Dict[str, Any]],
        warnings: List[str],
    ) -> Dict[str, Any]:
        """
        第 4 类事实源：拓扑邻居的同窗口异常。

        判定规则（按解释力排序）：
            ancestor  （父/主库）异常 → 0.85：从库延迟、连接打满基本都能被主库解释
            sibling   （同集群兄弟）异常 → 0.60：共同上游故障，作为辅证
            downstream（从库）异常 → 0.35：主库的问题通常不体现在从库告警上
        另外单独查邻居的 `up` 指标：邻居 0 值说明是可达性故障，比阈值告警更硬。
        """
        from models.instance import DbInstance
        from services.topology_service import TopologyService

        root = await TopologyService.get_root(db, instance_id)
        ancestors = await TopologyService.get_parent_chain(db, instance_id)
        siblings = await TopologyService.get_cluster_members(db, instance_id)
        downstream = await TopologyService.get_subtree(db, instance_id)

        role_of: Dict[int, str] = {}
        for i in ancestors:
            role_of[i] = "ancestor"
        for i in siblings:
            role_of.setdefault(i, "sibling")
        for i in downstream:
            role_of.setdefault(i, "downstream")

        if not role_of:
            return {"has_topology": False, "root_instance_id": root, "peers": []}

        peers = list(role_of)
        name_rows = (await db.execute(
            select(DbInstance.id, DbInstance.name).where(DbInstance.id.in_(peers + [instance_id]))
        )).all()
        names = {int(i): n for i, n in name_rows}

        # 邻居在窗口内的告警
        peer_alerts = (await db.execute(
            select(AlertEvent).where(and_(
                AlertEvent.instance_id.in_(peers),
                AlertEvent.fired_at >= start,
                AlertEvent.fired_at <= end,
                AlertEvent.status.in_(("firing", "ack", "suppressed")),
            )).order_by(AlertEvent.fired_at)
        )).scalars().all()

        alerts_by_instance: Dict[int, List[AlertEvent]] = {}
        for ev in peer_alerts:
            alerts_by_instance.setdefault(int(ev.instance_id), []).append(ev)

        # 邻居 up 指标（唯一能证明"对方直接挂了"的硬证据）
        up_map: Dict[int, Optional[float]] = {}
        try:
            if await VMClient.is_available():
                for pid in peers:
                    series = await VMClient.query(build_trend_promql("up", pid))
                    try:
                        up_map[pid] = float(series[0]["value"][1]) if series else None
                    except (KeyError, IndexError, TypeError, ValueError):
                        up_map[pid] = None
            else:
                warnings.append("指标库不可用，拓扑邻居可达性未校验")
        except VMClientError as e:  # noqa: BLE001
            warnings.append(f"邻居 up 查询失败: {str(e)[:60]}")

        role_label = {"ancestor": "上游（主库/父节点）", "sibling": "同集群成员", "downstream": "下游从库"}
        base_score = {"ancestor": 0.85, "sibling": 0.60, "downstream": 0.35}

        peer_items: List[Dict[str, Any]] = []
        for pid in peers:
            role = role_of[pid]
            evs = alerts_by_instance.get(pid, [])
            up = up_map.get(pid)
            item = {
                "instance_id": pid,
                "name": names.get(pid, f"#{pid}"),
                "role": role,
                "role_label": role_label[role],
                "alert_count": len(evs),
                "up": up,
                "top_alert": (evs[0].message or evs[0].metric)[:160] if evs else None,
            }
            peer_items.append(item)

            if up is not None and up <= 0:
                suspects.append({
                    "kind": "topology",
                    "title": f"{role_label[role]} {item['name']} 不可达（dbm_up=0）",
                    "detail": f"{item['name']} 的采集指标 up=0，说明该实例已失联。"
                              f"本实例的异常很可能由其引发，优先恢复 {item['name']}",
                    "score": round(min(0.95, base_score[role] + 0.08), 2),
                    "evidence": [f"topology#{pid} up=0"],
                })
                timeline.append({"ts": end.strftime("%H:%M"), "type": "topology",
                                 "event": f"{role_label[role]} {item['name']} 不可达（up=0）"})

            if evs:
                lv = {"critical": 0.95, "warning": 0.65, "info": 0.35}.get(evs[0].level, 0.5)
                suspects.append({
                    "kind": "topology",
                    "title": f"{role_label[role]} {item['name']} 同时段有 {len(evs)} 条告警",
                    "detail": f"同窗口内 {item['name']} 触发告警：{item['top_alert']}。"
                              f"拓扑上本实例隶属于它，需先判断是否为同一故障扩散",
                    "score": round(min(0.92, base_score[role] * lv + 0.12), 2),
                    "evidence": [f"topology#{pid}", f"alert_event#{evs[0].id}"],
                })
                timeline.append({
                    "ts": evs[0].fired_at.strftime("%H:%M") if evs[0].fired_at else "",
                    "type": "topology",
                    "event": f"{role_label[role]} {item['name']} 告警：{(evs[0].message or evs[0].metric)[:60]}",
                })

        return {
            "has_topology": True,
            "root_instance_id": root,
            "root_name": names.get(root, f"#{root}"),
            "peers": peer_items,
        }

    @staticmethod
    def _values(series: List[Dict[str, Any]]) -> List[float]:
        if not series:
            return []
        vals = []
        for _ts, val in series[0].get("values") or []:
            try:
                v = float(val)
            except (TypeError, ValueError):
                continue
            if v == v:  # 非 NaN
                vals.append(v)
        return vals

    @staticmethod
    def _conclude(suspects, anomalies, alerts, changes, window_minutes) -> str:
        if not suspects:
            return f"最近 {window_minutes} 分钟未发现指标异常、告警或变更，实例运行平稳。"
        parts = []
        top = suspects[0]
        parts.append(f"最可能的原因：{top['title']}（置信度 {top['score']}）。")
        if top["kind"] == "topology":
            parts.append("该实例隶属于告警的上游节点，按「上游故障扩散」处理，恢复上游后复检本实例。")
        if changes and any(s["kind"] == "change" for s in suspects[:2]):
            parts.append("窗口内存在变更执行，建议先对比变更前后的指标曲线，必要时回滚。")
        if anomalies:
            names = "、".join(a["title"] for a in anomalies[:3])
            parts.append(f"异常指标：{names}。")
        if alerts:
            parts.append(f"期间共 {len(alerts)} 条告警，其中严重 {sum(1 for a in alerts if a['level'] == 'critical')} 条。")
        return " ".join(parts)
