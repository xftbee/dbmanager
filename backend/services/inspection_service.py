"""
AI 巡检报告服务（P3）

每日定时（默认 09:00）或手动触发，把分散在健康分、告警、指标、容量里的信息
汇总成一份可读的 Markdown 巡检报告，并可推送到已配置的告警渠道。

设计要点
--------
- **先有数据再有叙述**：报告正文的事实部分完全由 SQL/PromQL 计算得出，
  LLM 只负责把事实写成「人话总结」，避免编造。模型不可用时降级为纯数据报告。
- **可控开销**：单实例最多 3 次 PromQL（磁盘首末值、连接峰值、慢查询速率），
  批量健康分复用 compute_health_batch 的正则多实例查询，避免 N+1。
- **落库可回溯**：每份报告存 ai_inspection_reports，前端可查看历史与导出。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import select, func, and_
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from models.ai import AIInspectionReport
from models.alert import AlertEvent, AlertChannel
from models.user import User
from services.health_score import compute_health_batch
from services.instance_service import InstanceService
from services.llm_provider import LLMConfig, LLMProvider
from services.notify_service import send_to_channel
from services.vm_client import VMClient, VMClientError, build_trend_promql

logger = logging.getLogger(__name__)

JOB_ID = "aiops_daily_inspection"

LEVEL_LABEL = {"good": "良好", "warn": "注意", "critical": "严重", "unknown": "未采集"}


def _fmt_bytes(mb: Optional[float]) -> str:
    if mb is None:
        return "—"
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


class InspectionService:

    # ── 主入口 ────────────────────────────────────────────────────
    @classmethod
    async def generate(
        cls,
        db: AsyncSession,
        user: Optional[User] = None,
        instance_id: Optional[int] = None,
        trigger: str = "manual",
        use_ai: bool = True,
        push: bool = False,
    ) -> Dict[str, Any]:
        started = time.time()
        period_end = datetime.now()
        period_start = period_end - timedelta(hours=24)

        # 1. 实例清单（system 触发 = 全部实例）
        if user is None:
            instances = list((await db.execute(select_instances_all())).scalars().all())
        else:
            instances = await InstanceService.get_instances(db, user.id, user.role)
        if instance_id:
            instances = [i for i in instances if i.id == instance_id]
            if not instances:
                raise ValueError("实例不存在或无权访问")

        ids = [i.id for i in instances]
        health_map: Dict[int, Dict[str, Any]] = {}
        if instances:
            try:
                health_map = await compute_health_batch(instances)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"批量健康分失败: {e}")

        # 2. 近 24h 告警统计
        alert_stats = await cls._alert_stats(db, ids, period_start)
        recent_alerts = await cls._recent_alerts(db, ids, period_start, limit=10)

        # 3. 每实例指标摘要
        vm_ok = await VMClient.is_available()
        metric_rows: List[Dict[str, Any]] = []
        for inst in instances:
            metric_rows.append(await cls._metric_summary(inst, vm_ok))

        # 3.5 账号与参数只读巡检（issue #16）：并发采集、单实例超时降级
        audit_rows: List[Dict[str, Any]] = []
        if instances:
            from services import instance_audit_service as ias
            try:
                audit_rows = list(await asyncio.gather(*[
                    ias.run_with_timeout(i, timeout=6.0) for i in instances
                ]))
            except Exception as e:  # noqa: BLE001
                logger.warning(f"账号与参数巡检采集失败（不阻断巡检报告）: {e}")
                audit_rows = []
        audit_summary = {
            "instances": len(audit_rows),
            "supported": sum(1 for r in audit_rows if r.get("supported")),
            "findings": sum(int((r.get("summary") or {}).get("total", 0)) for r in audit_rows),
            "critical": sum(int((r.get("summary") or {}).get("critical", 0)) for r in audit_rows),
            "high": sum(int((r.get("summary") or {}).get("high", 0)) for r in audit_rows),
        }

        # 4. 汇总
        scores = [h.get("score") for h in health_map.values() if h.get("score") is not None]
        overall = round(sum(scores) / len(scores), 1) if scores else None
        level = "critical" if overall is not None and overall < 70 else (
            "warn" if overall is not None and overall < 85 else ("good" if overall is not None else "unknown")
        )

        stats = {
            "instances": len(instances),
            "scored_instances": len(scores),
            "overall_score": overall,
            "alerts": alert_stats,
            "vm_available": vm_ok,
            "audit": audit_summary,
            "generated_ms": 0,
        }

        narrative = ""
        if use_ai:
            narrative = await cls._narrate(stats, health_map, metric_rows, recent_alerts)

        content = cls._render_markdown(period_start, period_end, level, overall,
                                       stats, health_map, metric_rows, recent_alerts, narrative,
                                       audit_rows=audit_rows)
        stats["generated_ms"] = int((time.time() - started) * 1000)

        title = f"数据库巡检报告 {period_end.strftime('%Y-%m-%d %H:%M')}"
        row = AIInspectionReport(
            title=title,
            trigger_type=trigger,
            scope="all" if not instance_id else f"instance:{instance_id}",
            instance_id=instance_id,
            period_start=period_start,
            period_end=period_end,
            score=overall,
            level=level,
            stats=json.dumps(stats, ensure_ascii=False, default=str),
            content=content,
            status="completed",
        )
        db.add(row)
        await db.flush()

        pushed = None
        if push:
            pushed = await cls._push(db, title, content, level)

        return {
            "id": row.id,
            "title": title,
            "level": level,
            "score": overall,
            "stats": stats,
            "content": content,
            "period": {"start": period_start.strftime("%Y-%m-%d %H:%M"),
                       "end": period_end.strftime("%Y-%m-%d %H:%M")},
            "pushed": pushed,
        }

    # ── 数据采集 ──────────────────────────────────────────────────
    @staticmethod
    async def _alert_stats(db: AsyncSession, ids: List[int], since: datetime) -> Dict[str, Any]:
        if not ids:
            return {"total": 0, "critical": 0, "warning": 0, "info": 0, "active": 0}
        rows = (await db.execute(
            select(AlertEvent.level, func.count()).where(and_(
                AlertEvent.instance_id.in_(ids), AlertEvent.fired_at >= since
            )).group_by(AlertEvent.level)
        )).all()
        out = {"total": 0, "critical": 0, "warning": 0, "info": 0, "active": 0}
        for lvl, cnt in rows:
            out[lvl if lvl in ("critical", "warning", "info") else "info"] = int(cnt)
            out["total"] += int(cnt)
        out["active"] = (await db.execute(
            select(func.count()).select_from(AlertEvent).where(and_(
                AlertEvent.instance_id.in_(ids),
                AlertEvent.status.in_(("pending", "firing", "ack")),
            ))
        )).scalar() or 0
        return out

    @staticmethod
    async def _recent_alerts(db: AsyncSession, ids: List[int], since: datetime,
                             limit: int = 10) -> List[Dict[str, Any]]:
        if not ids:
            return []
        rows = (await db.execute(
            select(AlertEvent).where(and_(
                AlertEvent.instance_id.in_(ids), AlertEvent.fired_at >= since
            )).order_by(AlertEvent.fired_at.desc()).limit(limit)
        )).scalars().all()
        return [{
            "id": r.id, "instance_id": r.instance_id, "level": r.level,
            "message": (r.message or r.metric or "")[:160],
            "status": r.status, "source": r.source,
            "fired_at": r.fired_at.strftime("%m-%d %H:%M") if r.fired_at else "",
        } for r in rows]

    @staticmethod
    async def _metric_summary(inst: Any, vm_ok: bool) -> Dict[str, Any]:
        row = {"instance_id": inst.id, "name": inst.name, "db_type": inst.db_type,
               "disk_mb": None, "disk_growth_mb": None, "conn_peak": None,
               "slow_rate": None, "up": None}
        if not vm_ok:
            return row
        try:
            end = time.time()
            disk = await VMClient.query_range(
                build_trend_promql("disk_used", inst.id), start=end - 7 * 86400, end=end, step="6h")
            vals = [float(v) for _t, v in (disk[0].get("values") if disk else []) if _safe_float(v) is not None]
            if vals:
                row["disk_mb"] = round(vals[-1], 1)
                row["disk_growth_mb"] = round(vals[-1] - vals[0], 1)
            conn = await VMClient.query_range(
                build_trend_promql("connections", inst.id), start=end - 86400, end=end, step="10m")
            cvals = [float(v) for _t, v in (conn[0].get("values") if conn else []) if _safe_float(v) is not None]
            if cvals:
                row["conn_peak"] = int(max(cvals))
            slow = await VMClient.query_range(
                build_trend_promql("slow_queries_rate", inst.id), start=end - 86400, end=end, step="10m")
            svals = [float(v) for _t, v in (slow[0].get("values") if slow else []) if _safe_float(v) is not None]
            if svals:
                row["slow_rate"] = round(max(svals), 4)
            up = await VMClient.query(build_trend_promql("up", inst.id))
            if up and up[0].get("value"):
                row["up"] = float(up[0]["value"][1])
        except VMClientError:
            pass
        return row

    # ── AI 叙述 ───────────────────────────────────────────────────
    @staticmethod
    async def _narrate(stats: Dict[str, Any], health_map: Dict[int, Dict[str, Any]],
                       metric_rows: List[Dict[str, Any]], alerts: List[Dict[str, Any]]) -> str:
        facts = {
            "实例数": stats["instances"],
            "整体健康分": stats["overall_score"],
            "告警统计": stats["alerts"],
            "实例健康": [
                {"实例": h.get("instance_name"), "分数": h.get("score"), "等级": h.get("level")}
                for h in health_map.values()
            ][:10],
            "指标": metric_rows[:10],
            "最近告警": alerts[:5],
        }
        prompt = (
            "你是数据库运维负责人。以下是过去 24 小时的巡检数据（JSON）：\n"
            f"{facts}\n\n"
            "请写一段不超过 200 字的中文巡检总结：先说整体状态，再点出最需要关注的 1-2 个问题及原因，"
            "最后给一条最优先的处置建议。只依据给定数据，不要编造数字，不要用 markdown 标题。"
        )
        try:
            res = await LLMProvider.chat(
                messages=[{"role": "system", "content": "你是严谨的数据库 SRE，只陈述数据支持的事实。"},
                          {"role": "user", "content": prompt}],
                config=LLMConfig.from_settings(),
            )
            return (res.content or "").strip()[:1200]
        except Exception as e:  # noqa: BLE001
            logger.warning(f"巡检叙述生成失败（降级为纯数据报告）: {e}")
            return ""

    # ── 渲染 ──────────────────────────────────────────────────────
    @staticmethod
    def _render_markdown(period_start: datetime, period_end: datetime, level: str,
                         overall: Optional[float], stats: Dict[str, Any],
                         health_map: Dict[int, Dict[str, Any]],
                         metric_rows: List[Dict[str, Any]],
                         alerts: List[Dict[str, Any]], narrative: str,
                         audit_rows: Optional[List[Dict[str, Any]]] = None) -> str:
        lines: List[str] = []
        lines.append(f"# 数据库巡检报告")
        lines.append("")
        lines.append(f"- 巡检周期：{period_start.strftime('%Y-%m-%d %H:%M')} ~ {period_end.strftime('%Y-%m-%d %H:%M')}")
        lines.append(f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        lines.append(f"- 整体评级：**{LEVEL_LABEL.get(level, level)}**"
                     + (f"（平均健康分 {overall}）" if overall is not None else "（无健康分数据）"))
        lines.append(f"- 覆盖实例：{stats['instances']} 个；近 24h 告警 {stats['alerts'].get('total', 0)} 条"
                     f"（严重 {stats['alerts'].get('critical', 0)} / 警告 {stats['alerts'].get('warning', 0)}）")
        if not stats.get("vm_available"):
            lines.append("- ⚠️ 指标库不可用，本次报告仅含健康分与告警数据")
        lines.append("")

        if narrative:
            lines.append("## 一、AI 总结")
            lines.append("")
            lines.append(narrative)
            lines.append("")

        lines.append("## 二、实例健康总览")
        lines.append("")
        lines.append("| 实例 | 类型 | 健康分 | 等级 | 磁盘 | 7d 增长 | 连接峰值 | 连通 |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for m in metric_rows:
            h = health_map.get(m["instance_id"], {})
            lines.append(
                f"| {m['name']} | {m['db_type']} | {h.get('score') if h.get('score') is not None else '—'} "
                f"| {LEVEL_LABEL.get(h.get('level', 'unknown'), '—')} "
                f"| {_fmt_bytes(m.get('disk_mb'))} "
                f"| {('+' if (m.get('disk_growth_mb') or 0) >= 0 else '') + _fmt_bytes(abs(m['disk_growth_mb'])) if m.get('disk_growth_mb') is not None else '—'} "
                f"| {m.get('conn_peak') if m.get('conn_peak') is not None else '—'} "
                f"| {'正常' if m.get('up') == 1 else ('异常' if m.get('up') == 0 else '—')} |"
            )
        lines.append("")

        bad = [h for h in health_map.values() if (h.get("score") or 100) < 85]
        lines.append("## 三、需要关注的问题")
        lines.append("")
        if not bad:
            lines.append("本周期内没有健康分低于 85 的实例。")
        else:
            for h in sorted(bad, key=lambda x: x.get("score") or 0):
                lines.append(f"### {h.get('instance_name')}（{h.get('score')} 分 / {LEVEL_LABEL.get(h.get('level'), '')}）")
                for d in h.get("dimensions", []):
                    if (d.get("score") or 100) < 100:
                        lines.append(f"- **{d.get('name')}**（{d.get('score')} 分）：{d.get('reason')}")
                lines.append("")

        lines.append("## 四、近 24h 告警")
        lines.append("")
        if not alerts:
            lines.append("无告警记录。")
        else:
            lines.append("| 时间 | 实例 | 级别 | 内容 | 状态 |")
            lines.append("|---|---|---|---|---|")
            for a in alerts:
                lines.append(f"| {a['fired_at']} | {a['instance_id']} | {a['level']} | {a['message']} | {a['status']} |")
        lines.append("")

        # 账号与参数基线（issue #16）
        audit_rows = audit_rows or []
        lines.append("## 五、账号与参数基线")
        lines.append("")
        audit_findings: List[Dict[str, Any]] = []
        if not audit_rows:
            lines.append("本周期未采集账号/参数基线。")
        else:
            lines.append("| 实例 | 类型 | 账号数 | 参数项 | 基线异常 |")
            lines.append("|---|---|---|---|---|")
            for r in audit_rows:
                if not r.get("supported"):
                    lines.append(f"| {r.get('instance_name')} | {r.get('db_type')} | — | — | 不支持/采集失败：{r.get('reason') or '—'} |")
                    continue
                acc = r.get("accounts") or {}
                par = r.get("parameters") or {}
                lines.append(
                    f"| {r.get('instance_name')} | {r.get('db_type')} "
                    f"| {len(acc.get('items') or []) if acc.get('available') else '不可用'} "
                    f"| {len(par.get('items') or []) if par.get('available') else '不可用'} "
                    f"| {int((r.get('summary') or {}).get('total', 0))} |"
                )
                for f in r.get("findings") or []:
                    audit_findings.append(dict(f, instance_name=r.get("instance_name")))
            if audit_findings:
                lines.append("")
                lines.append("基线异常明细：")
                for f in audit_findings[:30]:
                    lines.append(
                        f"- **[{f.get('level')}] {f.get('instance_name')}** "
                        f"{f.get('code')}（{f.get('target')}）：{f.get('message')}")
        lines.append("")

        lines.append("## 六、建议")
        lines.append("")
        tips: List[str] = []
        for m in metric_rows:
            growth = m.get("disk_growth_mb")
            if growth and growth > settings.CAPACITY_WARN_MB * 0.2:
                tips.append(f"{m['name']}：近 7 天磁盘增长 {_fmt_bytes(growth)}，建议排查大表写入或做归档")
            if m.get("slow_rate") and m["slow_rate"] > 0.5:
                tips.append(f"{m['name']}：慢查询速率峰值 {m['slow_rate']}/s，建议用「慢 SQL 归因」定位")
            if m.get("up") == 0:
                tips.append(f"{m['name']}：采集显示不可达，请检查实例状态与账号权限")
        if stats["alerts"].get("critical"):
            tips.append(f"存在 {stats['alerts']['critical']} 条严重告警，请优先在告警中心确认并关单")
        if audit_findings:
            tips.append(f"账号/参数基线发现 {len(audit_findings)} 项异常，可调用「实例账号与参数巡检」接口查看详情并按需上报告警")
        if not tips:
            tips.append("各项指标平稳，保持当前运维节奏即可。")
        for t in tips:
            lines.append(f"- {t}")
        lines.append("")
        return "\n".join(lines)

    # ── 推送 ──────────────────────────────────────────────────────
    @staticmethod
    async def _push(db: AsyncSession, title: str, content: str, level: str) -> Dict[str, Any]:
        channel_id = settings.INSPECTION_PUSH_CHANNEL_ID
        if not channel_id:
            return {"sent": False, "message": "未配置推送渠道（INSPECTION_PUSH_CHANNEL_ID=0）"}
        channel = await db.get(AlertChannel, channel_id)
        if not channel or not channel.enabled:
            return {"sent": False, "message": "推送渠道不存在或已禁用"}
        body = content[:3000] if len(content) > 3000 else content
        ok, detail = await send_to_channel(channel, title, body, level=level if level in ("good", "warn", "critical") else "warning")
        return {"sent": ok, "channel": channel.name, "detail": detail[:200]}

    # ── 调度 ──────────────────────────────────────────────────────
    @classmethod
    def start(cls, session_factory) -> bool:
        """每日 INSPECTION_HOUR 点执行一次"""
        if not settings.INSPECTION_ENABLED:
            return False
        try:
            from services.scheduler_service import get_scheduler
            sched = get_scheduler()

            async def _job():
                try:
                    async with session_factory() as db:
                        await cls.generate(db, user=None, trigger="daily", use_ai=True,
                                           push=settings.INSPECTION_PUSH_CHANNEL_ID > 0)
                        await db.commit()
                    logger.info("每日巡检报告生成完成")
                except Exception as e:  # noqa: BLE001
                    logger.error(f"每日巡检失败: {e}", exc_info=True)

            sched.add_job(
                _job,
                trigger="cron",
                hour=settings.INSPECTION_HOUR,
                minute=0,
                id=JOB_ID,
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning(f"巡检任务注册失败（不影响主服务）: {e}")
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


def select_instances_all():
    from models.instance import DbInstance
    return select(DbInstance)


def _safe_float(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f
