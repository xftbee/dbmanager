"""
告警自动初诊服务（Step 27）

三件事：
    1. 扫「已 firing 但还没有初诊记录」的告警 —— 轮询而不是事件钩子；
    2. 对每条跑一次 RCA，把结果压成一份可读的初诊报告；
    3. 失败留痕、冷却去重、并发限流，保证这套东西绝不会把告警链路拖垮。

为什么轮询而不是在告警产生处挂钩子
----------------------------------
告警有 4 个产生点：规则评估、基线检测、SLO、拓扑风暴合并。每个点插一次
`TriageService.enqueue()` 也能跑，但新增第 5 个来源时没人会记得改 —— 漏掉的
症状是「某些告警永远没有初诊」，而且没有任何报错。轮询只认一条事实：
**alert_events 里有 firing 且没有初诊行**，与谁写的无关。顺带还解决了
「后端重启期间触发的告警没人处理」这个坑。

为什么结论不用 LLM
------------------
本机不一定配了模型，而「没配模型就等于功能不可用」是不可接受的。所以
`summarize()` 是确定性拼装：最可疑项 + 各证据源计数 + 历史相似案例 + 建议动作。
LLM 只适合在此基础上做润色，不该成为初诊能否产出的前提。

并发与频控（都不做无限重试）
---------------------------
- 每轮最多处理 `MAX_PER_ROUND` 条，避免一次风暴把 RCA 打爆；
- 全局并发 `CONCURRENCY=2`，且单条 `RUN_TIMEOUT=90s` 超时即判 failed；
- 同实例 + 同指标在 `COOLDOWN_MINUTES` 内已有初诊时，新事件只落一条 `skipped`
  记录而不重复跑 —— 抖动导致的反复触发不该重复消耗同一次推理；
- **失败不重试**（重试由人决定），但一定写 `error`，避免「静默没初诊」。
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import case, desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from models.alert import AlertEvent
from models.triage import AlertTriageReport
from models.user import User
from services.rca_service import RCAService

logger = logging.getLogger(__name__)

JOB_ID = "aiops_auto_triage"
CONCURRENCY = 2
RUN_TIMEOUT = 90
LOOKBACK_MINUTES = 30        # 只补最近半小时的告警，不追历史
ACTIVE_STATUSES = ("firing", "ack")

# 建议动作映射：按最可疑项的关键词匹配。只给建议，不自动执行 ——
# 自动执行属于 remediation 的审批链路，初诊不越权。
SUGGEST_RULES: List[Tuple[Tuple[str, ...], List[Tuple[str, str]]]] = [
    (("锁", "lock"), [
        ("kill_session", "先 KILL 阻塞源会话，再确认是否有长事务未提交"),
        ("analyze_table", "统计信息陈旧会放大扫描范围，间接拉长持锁时间"),
    ]),
    (("慢查询", "慢 sql", "slow", "全表扫描"), [
        ("analyze_table", "更新统计信息，确认执行计划是否走偏"),
        ("collect_stats", "补齐统计信息后再复测"),
    ]),
    (("连接", "connection", "threads"), [
        ("kill_session", "清理空闲长连接，确认连接池上限与泄漏"),
        ("update_param", "评估 max_connections（人工，需变更窗口）"),
    ]),
    (("磁盘", "disk", "空间"), [
        ("archive_data", "归档历史数据（人工，需变更窗口）"),
        ("analyze_table", "先确认是否有大表膨胀"),
    ]),
    (("复制", "replication", "延迟", "slave", "从库"), [
        ("update_param", "检查复制参数与主从网络（人工）"),
    ]),
    (("cpu", "iowait", "宿主机", "host"), [
        ("analyze_table", "先定位慢 SQL，再谈扩容"),
        ("collect_stats", "统计信息缺失会放大 CPU 消耗"),
    ]),
]
DEFAULT_SUGGESTIONS: List[Tuple[str, str]] = [
    ("analyze_table", "确认表统计信息与执行计划"),
    ("collect_stats", "补齐统计信息"),
]

_RISK_CACHE: Optional[Dict[str, str]] = None


def _risk_of(action_type: str) -> str:
    """延迟导入，避免服务层之间的循环依赖"""
    global _RISK_CACHE
    if _RISK_CACHE is None:
        from services.remediation_service import RemediationService
        _RISK_CACHE = dict(RemediationService.RISK_BY_TYPE)
    return _RISK_CACHE.get(action_type, "medium")


def _manual_only(action_type: str) -> bool:
    from services.remediation_service import RemediationService
    return action_type in RemediationService.MANUAL_ONLY


# ── 纯函数：结论拼装（可单测，不碰数据库/网络） ──────────────────────────

def suggest_actions(suspects: List[Dict[str, Any]], metric: str) -> List[Dict[str, Any]]:
    """按最可疑项 + 触发指标给出建议动作。刻意保守：只给平台内存在的动作类型。"""
    haystack = " ".join(
        f"{s.get('title') or ''} {s.get('detail') or ''}" for s in (suspects or [])[:3]
    ).lower()
    haystack += " " + (metric or "").lower()

    rules = DEFAULT_SUGGESTIONS
    for keywords, actions in SUGGEST_RULES:
        if any(k in haystack for k in keywords):
            rules = actions
            break

    out: List[Dict[str, Any]] = []
    for action_type, reason in rules:
        out.append({
            "action_type": action_type,
            "risk": _risk_of(action_type),
            "manual_only": _manual_only(action_type),
            "reason": reason,
        })
    return out


def _metric_aliases(metric: str) -> List[str]:
    """指标的可用别名：原始 key + 中文标题。

    RCA 的可疑项标题是给人看的（「锁等待数（14:32，偏离基线 6.2σ）」），
    里面不会出现 `lock_waits` 这种内部 key。只按 key 字面匹配的话，
    `trigger_matched` 永远 False，每条告警都会挂一句「最可疑项与告警不一致」——
    狼来了喊多了，这个提示就没人看了。
    """
    metric = (metric or "").strip()
    if not metric:
        return []
    aliases = {metric.lower()}
    try:
        from services.vm_client import TREND_METRICS
        title = str((TREND_METRICS.get(metric) or {}).get("title") or "")
        if title:
            # 「QPS（每秒查询数）」→ 同时收全称与括号前的短名
            aliases.add(title.lower())
            short = title.split("（")[0].split("(")[0].strip()
            if short:
                aliases.add(short.lower())
    except Exception:  # noqa: BLE001 - 别名缺失不该影响初诊
        pass
    return [a for a in aliases if a]


def _contiguous_cover(alias: str, seg: str) -> float:
    """别名有多大比例能以「一段连续字符」出现在 seg 里（分母是别名长度）。

    为什么不用普通 LCS：LCS 允许中间跳字，会把「宿主机**内存**使用率」和
    「宿主机**磁盘**使用率」算成 6/8 = 0.75 正中阈值 —— 而这是两个完全不同的
    故障。一旦误判成 matched，初诊就不再提示「告警指标与最可疑项不一致」，
    值班人看到的是一句自信的错误结论。

    真正想容忍的只是「行锁等待数 vs 锁等待数」这类前后缀增减，它们的共同部分
    在原文里是**连成一片**的；中间被换掉一个词的（内存→CPU）不连片，就该拒绝。

    分母取别名长度而不是两者较长者：这里问的是「这段文字有没有提到该指标」，
    用 max() 会让长句子（「锁等待数（14:32，偏离基线 6.2σ）」）永远达不到阈值。
    """
    a = "".join((alias or "").split()).lower()
    b = "".join((seg or "").split()).lower()
    if not a or not b:
        return 0.0
    best = 0
    for i in range(len(a)):
        for j in range(i + best + 1, len(a) + 1):
            if a[i:j] in b:
                best = j - i
            else:
                break
    return best / len(a)


MATCH_THRESHOLD = 0.75


def _matches_metric(aliases: List[str], segments: List[str]) -> bool:
    for alias in aliases:
        for seg in segments:
            if alias and alias in seg:
                return True
            if len(alias) >= 4 and _contiguous_cover(alias, seg) >= MATCH_THRESHOLD:
                return True
    return False


def summarize(rca: Dict[str, Any], event: AlertEvent) -> Dict[str, Any]:
    """把 RCA 结果压成初诊：一句话结论 + 置信度 + 证据计数 + 相似案例 + 建议动作"""
    rca = rca or {}
    suspects = (rca.get("suspects") or [])[:3]
    top = suspects[0] if suspects else None
    instance_name = rca.get("instance_name") or getattr(event, "instance_name", None) or \
        f"#{rca.get('instance_id') or getattr(event, 'instance_id', '?')}"
    level = (getattr(event, "level", None) or "warning").lower()
    trigger_metric = str(getattr(event, "metric", "") or "")

    top_score = float((top or {}).get("score") or 0.0)
    confidence = round(min(0.95, 0.30 + 0.65 * top_score), 3) if top else 0.15

    # 触发指标是否被 RCA 的结论覆盖。运维打开告警时第一关心的是「这条告警本身」，
    # 而 RCA 给的是全局最可疑项 —— 两者不一致时必须显式说出来，否则值班人会把
    # 「告警是锁等待、初诊说宿主机内存」当成系统胡说。
    #
    # 匹配文本要包含 suspect.evidence：RCA 的标题是给人看的（「行锁等待数（14:32…）」，
    # 与指标中文名不一定逐字相同），而 evidence 里带的是原始指标 key（`lock_waits z=6.2`），
    # 那才是可靠锚点。只认标题会漏判，只认 key 又会漏掉纯中文标题。
    #
    # 而且只拿**首位**可疑项做判定：告警指标排在第二位时，结论其实是「根因是别人，
    # 你告警的这个只是症状」。这种情况按 matched 处理会让 headline 变成
    # 「· 宿主机内存使用率…」，完全不提那条把值班人叫起来的 CPU 告警 —— 正是
    # 这个字段本来要防的困惑。所以 secondary 单独记，措辞也单独给。
    aliases = _metric_aliases(trigger_metric)

    def _segments_of(suspect: Dict[str, Any]) -> List[str]:
        out: List[str] = []
        for part in (suspect.get("title"), suspect.get("detail")):
            if part:
                out.append(str(part).lower())
        for e in (suspect.get("evidence") or []):
            out.append(str(e).lower())
        return out

    trigger_matched = _matches_metric(aliases, _segments_of(top)) if top else False
    trigger_secondary = False
    if not trigger_matched and trigger_metric:
        rest: List[str] = []
        for s in suspects[1:]:
            rest.extend(_segments_of(s))
        trigger_secondary = _matches_metric(aliases, rest)

    if top:
        top_title = str(top.get("title") or "")[:100]
        if trigger_matched or not trigger_metric:
            headline = f"[{level}] {instance_name} · {top_title}"
        else:
            suffix = "（该指标为次要嫌疑）" if trigger_secondary else ""
            headline = (f"[{level}] {instance_name} · 「{trigger_metric}」触发，"
                        f"最可疑：{top_title}{suffix}")
    else:
        headline = (f"[{level}] {instance_name} · 「{trigger_metric}」触发，"
                    f"窗口内未见显著异常（疑似瞬时抖动或采集缺口）")

    topology = rca.get("topology") or {}
    host = rca.get("host") or {}
    similar = ((rca.get("similar_cases") or {}).get("items") or [])[:2]

    return {
        "headline": headline[:200],
        "conclusion": rca.get("conclusion") or "",
        "confidence": confidence,
        "trigger_metric": trigger_metric,
        "trigger_matched": trigger_matched,
        "trigger_secondary": trigger_secondary,
        "suspects": [
            {
                "kind": s.get("kind"),
                "title": s.get("title"),
                "detail": s.get("detail"),
                "score": s.get("score"),
            }
            for s in suspects
        ],
        "evidence": {
            "trigger_metric": trigger_metric,
            "trigger_matched": trigger_matched,
            "trigger_secondary": trigger_secondary,
            "anomalies": len(rca.get("anomalies") or []),
            "alerts": len(rca.get("alerts") or []),
            "changes": len(rca.get("changes") or []),
            "topology": 1 if topology.get("has_topology") else 0,
            "host_watermark": 1 if host.get("supported") else 0,
            "warnings": len(rca.get("warnings") or []),
        },
        "similar_cases": [
            {
                "id": c.get("id"),
                "title": c.get("title"),
                "similarity": c.get("similarity"),
                "confidence": c.get("confidence"),
                "resolution": c.get("resolution"),
            }
            for c in similar
        ],
        "suggestions": suggest_actions(suspects, trigger_metric),
    }


class TriageService:
    """告警自动初诊：扫描 → 推理 → 落报告"""

    _factory = None
    _running = False

    # ── 序列化 ──────────────────────────────────────────────────
    @staticmethod
    def serialize(row: AlertTriageReport, *, full: bool = False) -> Dict[str, Any]:
        data = {
            "id": row.id,
            "event_id": row.event_id,
            "instance_id": row.instance_id,
            "instance_name": row.instance_name,
            "rule_name": row.rule_name,
            "metric": row.metric,
            "level": row.level,
            "event_source": row.event_source,
            "trigger": row.trigger,
            "status": row.status,
            "headline": row.headline,
            "confidence": row.confidence,
            "elapsed_ms": row.elapsed_ms,
            "window_minutes": row.window_minutes,
            "error": row.error,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        }
        if full:
            data.update({
                "conclusion": row.conclusion,
                "suspects": row.suspects or [],
                "evidence": row.evidence or {},
                "similar_cases": row.similar_cases or [],
                "suggestions": row.suggestions or [],
            })
        return data

    # ── 扫描 ────────────────────────────────────────────────────
    @classmethod
    async def _pick_events(cls, db: AsyncSession, limit: int) -> List[AlertEvent]:
        """已 firing/ack、近半小时内、且还没有初诊行的告警；严重的先处理"""
        since = datetime.now() - timedelta(minutes=LOOKBACK_MINUTES)
        has_report = (
            select(AlertTriageReport.id)
            .where(AlertTriageReport.event_id == AlertEvent.id)
            .exists()
        )
        # 用 CASE 而不是 MySQL 的 FIELD()：排序规则属于业务语义，
        # 不该绑在某个方言上（测试库换成 PG 时 FIELD 会直接报错）
        level_rank = case(
            (AlertEvent.level == "critical", 0),
            (AlertEvent.level == "warning", 1),
            else_=2,
        )
        rows = await db.execute(
            select(AlertEvent)
            .where(
                AlertEvent.status.in_(ACTIVE_STATUSES),
                AlertEvent.fired_at >= since,
                ~has_report,
            )
            .order_by(level_rank.asc(), desc(AlertEvent.fired_at))
            .limit(limit)
        )
        return list(rows.scalars().all())

    @classmethod
    async def _open_report(cls, db: AsyncSession, event: AlertEvent) -> Optional[AlertTriageReport]:
        """为事件开一条初诊记录；命中冷却则记 skipped（可见但不重复推理）"""
        cooldown_since = datetime.now() - timedelta(minutes=settings.TRIAGE_COOLDOWN_MINUTES)
        recent = await db.execute(
            select(AlertTriageReport)
            .where(
                AlertTriageReport.instance_id == event.instance_id,
                AlertTriageReport.metric == event.metric,
                AlertTriageReport.status == "done",
                AlertTriageReport.created_at >= cooldown_since,
            )
            .order_by(desc(AlertTriageReport.created_at))
            .limit(1)
        )
        dup = recent.scalars().first()

        row = AlertTriageReport(
            event_id=event.id,
            instance_id=event.instance_id,
            instance_name=event.instance_name,
            rule_name=event.rule_name,
            metric=event.metric,
            level=event.level or "warning",
            event_source=event.source,
            trigger="auto",
            window_minutes=settings.TRIAGE_WINDOW_MINUTES,
            status="pending",
        )
        if dup is not None:
            row.status = "skipped"
            row.headline = (
                f"同实例同指标 {settings.TRIAGE_COOLDOWN_MINUTES} 分钟内已有初诊"
                f"（#{dup.id}），本次不重复推理"
            )[:200]
            row.finished_at = datetime.now()

        try:
            # SAVEPOINT：唯一键冲突只回滚这一条，不牵连同一轮里已 flush 的其它记录
            async with db.begin_nested():
                db.add(row)
                await db.flush()
        except IntegrityError:
            # 并发/多 worker 下唯一键兜底：别人已经建过，放弃这条即可
            logger.debug("事件 %s 已有初诊记录，跳过", event.id)
            return None
        return row

    @classmethod
    async def scan_once(cls, session_factory) -> Dict[str, int]:
        """一轮扫描：开记录 → 逐条推理。上一轮没跑完不叠加（_running 保护）。"""
        if cls._running:
            return {"skipped_round": 1, "created": 0, "done": 0, "failed": 0}

        cls._running = True
        stats = {"created": 0, "done": 0, "failed": 0, "skipped": 0, "skipped_round": 0}
        try:
            async with session_factory() as db:
                events = await cls._pick_events(db, settings.TRIAGE_MAX_PER_ROUND)
                pending_ids: List[int] = []
                for ev in events:
                    row = await cls._open_report(db, ev)
                    if row is None:
                        continue
                    stats["created"] += 1
                    if row.status == "skipped":
                        stats["skipped"] += 1
                    else:
                        pending_ids.append(row.id)
                await db.commit()

            sem = asyncio.Semaphore(CONCURRENCY)

            async def _one(rid: int):
                async with sem:
                    ok = await cls.run_report(rid, session_factory)
                    stats["done" if ok else "failed"] += 1

            if pending_ids:
                await asyncio.gather(*(_one(rid) for rid in pending_ids))
            return stats
        finally:
            cls._running = False

    # ── 执行 ────────────────────────────────────────────────────
    @classmethod
    async def _system_user(cls, db: AsyncSession) -> Optional[User]:
        """初诊以系统身份运行：它替用户先看一眼，不是替用户做决定"""
        res = await db.execute(
            select(User).where(User.role.in_(("admin", "superadmin"))).limit(1)
        )
        return res.scalars().first()

    @classmethod
    async def execute(cls, db: AsyncSession, row: AlertTriageReport,
                      user: Optional[User] = None) -> bool:
        """在给定 session 上跑一次初诊。返回 True=成功。异常一律落 failed。"""
        row.status = "running"
        row.started_at = datetime.now()
        await db.commit()

        started = time.perf_counter()
        try:
            user = user or await cls._system_user(db)
            if user is None:
                raise RuntimeError("系统内没有 admin 用户，无法以系统身份执行初诊")
            rca = await asyncio.wait_for(
                RCAService.analyze(
                    db, user, row.instance_id,
                    window_minutes=row.window_minutes or settings.TRIAGE_WINDOW_MINUTES,
                ),
                timeout=RUN_TIMEOUT,
            )
            event = await db.get(AlertEvent, row.event_id)
            summary = summarize(rca, event)

            row = await db.get(AlertTriageReport, row.id)
            row.status = "done"
            row.error = None
            row.headline = summary["headline"]
            row.conclusion = summary["conclusion"]
            row.confidence = summary["confidence"]
            row.suspects = summary["suspects"]
            row.evidence = summary["evidence"]
            row.similar_cases = summary["similar_cases"]
            row.suggestions = summary["suggestions"]
            row.elapsed_ms = int((time.perf_counter() - started) * 1000)
            row.finished_at = datetime.now()
            await db.commit()
            return True
        except Exception as e:  # noqa: BLE001
            # 失败也要能在界面上看见：先回滚被污染的事务，再落错误
            await db.rollback()
            logger.warning("初诊失败 report=%s: %s", row.id, e)
            fresh = await db.get(AlertTriageReport, row.id)
            if fresh is not None:
                fresh.status = "failed"
                fresh.error = f"{type(e).__name__}: {e}"[:1000]
                fresh.elapsed_ms = int((time.perf_counter() - started) * 1000)
                fresh.finished_at = datetime.now()
                await db.commit()
            return False

    @classmethod
    async def run_report(cls, report_id: int, session_factory) -> bool:
        """worker 用：独立 session，避免一轮里多条报告互相污染事务"""
        async with session_factory() as db:
            row = await db.get(AlertTriageReport, report_id)
            if row is None or row.status not in ("pending", "failed"):
                return False
            return await cls.execute(db, row)

    # ── 手动触发 ────────────────────────────────────────────────
    @classmethod
    async def trigger(cls, db: AsyncSession, user: User, event_id: int) -> AlertTriageReport:
        """人工补一次初诊（自动没跑、或想重跑）。已存在 done 报告则拒绝。"""
        event = await db.get(AlertEvent, event_id)
        if event is None:
            raise LookupError("告警事件不存在")

        existing = await db.execute(
            select(AlertTriageReport).where(AlertTriageReport.event_id == event_id)
        )
        row = existing.scalars().first()
        if row is not None and row.status == "done":
            raise ValueError("该告警已有成功的初诊，如需更新请用重跑接口")

        if row is None:
            row = AlertTriageReport(
                event_id=event.id,
                instance_id=event.instance_id,
                instance_name=event.instance_name,
                rule_name=event.rule_name,
                metric=event.metric,
                level=event.level or "warning",
                event_source=event.source,
                trigger="manual",
                window_minutes=settings.TRIAGE_WINDOW_MINUTES,
                status="pending",
            )
            db.add(row)
        else:
            row.trigger = "manual"
            row.status = "pending"
            row.error = None
        await db.commit()
        await db.refresh(row)
        await cls.execute(db, row, user)
        await db.refresh(row)
        return row

    @classmethod
    async def rerun(cls, db: AsyncSession, user: User, report_id: int) -> AlertTriageReport:
        row = await db.get(AlertTriageReport, report_id)
        if row is None:
            raise LookupError("初诊报告不存在")
        if row.status == "running":
            raise ValueError("该初诊正在执行中，请稍后")
        row.status = "pending"
        row.error = None
        row.trigger = "manual"
        await db.commit()
        await cls.execute(db, row, user)
        await db.refresh(row)
        return row


    # ── 查询 ────────────────────────────────────────────────────
    @classmethod
    async def list_reports(
        cls,
        db: AsyncSession,
        accessible: Optional[List[int]],
        *,
        instance_id: Optional[int] = None,
        status: Optional[str] = None,
        level: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        """列表。accessible=None 表示 admin 不限制；空列表表示一个实例都没有权限。"""
        conds = []
        if accessible is not None:
            if not accessible:
                return {"items": [], "total": 0, "page": page, "page_size": page_size}
            conds.append(AlertTriageReport.instance_id.in_(accessible))
        if instance_id:
            conds.append(AlertTriageReport.instance_id == instance_id)
        if status:
            conds.append(AlertTriageReport.status == status)
        if level:
            conds.append(AlertTriageReport.level == level)

        total = await db.scalar(
            select(func.count(AlertTriageReport.id)).where(*conds)
        )
        rows = (await db.execute(
            select(AlertTriageReport)
            .where(*conds)
            .order_by(desc(AlertTriageReport.created_at), desc(AlertTriageReport.id))
            .offset((page - 1) * page_size)
            .limit(page_size)
        )).scalars().all()

        return {
            "items": [cls.serialize(r) for r in rows],
            "total": int(total or 0),
            "page": page,
            "page_size": page_size,
        }

    @classmethod
    async def stats(cls, db: AsyncSession, accessible: Optional[List[int]]) -> Dict[str, Any]:
        """概览：今日初诊量、成功率、平均耗时、最常触发的指标"""
        conds = []
        if accessible is not None:
            if not accessible:
                return {"today": {"total": 0, "done": 0, "failed": 0, "skipped": 0},
                        "avg_elapsed_ms": 0, "top_metrics": []}
            conds.append(AlertTriageReport.instance_id.in_(accessible))

        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        rows = (await db.execute(
            select(AlertTriageReport.status, func.count(AlertTriageReport.id))
            .where(*conds, AlertTriageReport.created_at >= today)
            .group_by(AlertTriageReport.status)
        )).all()
        by_status = {str(k): int(v) for k, v in rows}

        avg_ms = await db.scalar(
            select(func.avg(AlertTriageReport.elapsed_ms)).where(
                *conds, AlertTriageReport.status == "done",
            )
        )

        top = (await db.execute(
            select(AlertTriageReport.metric, func.count(AlertTriageReport.id).label("n"))
            .where(*conds)
            .group_by(AlertTriageReport.metric)
            .order_by(func.count(AlertTriageReport.id).desc())
            .limit(5)
        )).all()

        done = by_status.get("done", 0)
        failed = by_status.get("failed", 0)
        return {
            "today": {
                "total": sum(by_status.values()),
                "done": done,
                "failed": failed,
                "skipped": by_status.get("skipped", 0),
                "pending": by_status.get("pending", 0) + by_status.get("running", 0),
            },
            "avg_elapsed_ms": int(avg_ms) if avg_ms else 0,
            "success_rate": round(done / (done + failed), 3) if (done + failed) else None,
            "top_metrics": [{"metric": str(m), "count": int(n)} for m, n in top],
        }

    # ── 启停 ────────────────────────────────────────────────────
    @classmethod
    def start(cls, session_factory) -> bool:
        if not settings.TRIAGE_ENABLED:
            logger.info("自动初诊已关闭（TRIAGE_ENABLED=false）")
            return False
        try:
            from services.scheduler_service import get_scheduler
            sched = get_scheduler()
            cls._factory = session_factory

            async def _job():
                try:
                    stats = await cls.scan_once(session_factory)
                    if stats["created"] or stats["done"] or stats["failed"]:
                        logger.info("自动初诊: %s", stats)
                except Exception as e:  # noqa: BLE001
                    logger.error("自动初诊轮次异常: %s", e, exc_info=True)

            sched.add_job(
                _job,
                trigger="interval",
                seconds=settings.TRIAGE_INTERVAL_SECONDS,
                id=JOB_ID,
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("自动初诊注册失败（不影响主服务）: %s", e)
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
