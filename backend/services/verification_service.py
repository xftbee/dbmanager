"""
处置后验证服务（Step 28）

    执行成功 ──▶ 排一条待验证 ──(N 分钟后)──▶ 回采同一指标 ──▶ 判定
                                                        │
                        ┌───────────────────────────────┼──────────────┐
                    effective                      ineffective      worsened
                  （案例可标有效）              （改善未达标/无效）  （建议回滚）

三条不肯让步的原则
------------------
1. **「执行成功」不等于「问题解决」**：SQL 没报错只说明语法和权限没问题。真正的验证
   必须回到同一个指标上，用同一个口径看。
2. **归因不能想当然**：执行前指标本来就在阈值内（或已自行回落）时，事后变好不能算到
   这次处置头上。这种场景一律判 `inconclusive`，并在 note 里说清楚。
3. **采不到数据不凑数**：`skipped`（该动作没有可量化指标）与 `inconclusive`（有指标但
   没数据/变化在噪声内）都保留为可见状态，绝不被算进 `effective` 的计数里。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from models.ai import AIRemediationAction
from models.user import User
from models.verification import ActionVerification
from services.vm_client import TREND_METRICS, VMClient, VMClientError, build_trend_promql

logger = logging.getLogger(__name__)

JOB_ID = "aiops_action_verification"

# 动作类型 → 该动作应该改善的指标（决定「拿什么指标验证」）
# 只映射有明确因果关系的：KILL 会话看活跃线程与锁等待，建索引/统计信息看慢查询，
# 归档看磁盘占用。custom_sql / update_param 的目标不确定，必须由参数显式指定。
ACTION_METRICS: Dict[str, Tuple[str, str]] = {
    "kill_session": ("threads_running", "lower_better"),
    "create_index": ("slow_queries_rate", "lower_better"),
    "analyze_table": ("slow_queries_rate", "lower_better"),
    "collect_stats": ("slow_queries_rate", "lower_better"),
    "archive_data": ("disk_used", "lower_better"),
}

BASELINE_MINUTES = 30      # 执行前基线窗口
AFTER_MINUTES = 10         # 重查时的回采窗口
MAX_ATTEMPTS = 3           # 采样失败重试上限（VM 抖动不该烧掉验证）
RETRY_DELAY_MINUTES = 2
MIN_ABS_CHANGE = 3.0       # 绝对变化低于此值视为噪声（1→3 这种量级没有运维意义）
IMPROVE_PCT = 30.0         # 改善判定阈值（相对基线，非百分比类指标）
PCT_POINT_CHANGE = 5.0     # 百分比类指标的判定门槛（百分点）
NOISE_PCT = 10.0           # 噪声带


def _loads(raw: Optional[str]) -> Dict[str, Any]:
    import json

    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def resolve_metric(action: AIRemediationAction) -> Optional[Tuple[str, str, Optional[float]]]:
    """决定这条动作该拿什么指标验证。

    返回 (metric, direction, threshold)；None 表示「这个动作没有可量化目标」——
    这种情况要落一条 skipped 记录，让「没验证」是可见的，而不是悄悄消失。
    """
    params = _loads(action.params)
    metric = params.get("metric")
    threshold = params.get("threshold")
    try:
        threshold = float(threshold) if threshold is not None else None
    except (TypeError, ValueError):
        threshold = None

    if metric:
        if metric not in TREND_METRICS:
            return None
        direction = params.get("direction") or "lower_better"
        return metric, direction, threshold

    pair = ACTION_METRICS.get(action.action_type)
    if not pair:
        return None
    return pair[0], pair[1], threshold


def judge(
    before: Optional[float],
    after: Optional[float],
    direction: str = "lower_better",
    threshold: Optional[float] = None,
    unit: str = "count",
) -> Dict[str, Any]:
    """纯函数：基线 vs 回采 → 判定。

    两个刻意的口径选择：

    1. **「无法归因」排在最前**：执行前指标已在阈值内时，任何事后变化都不能证明是
       这次处置起作用。给出错误结论比不给结论更有害。
    2. **百分比类指标按「百分点」判定，不按相对变化**：命中率 99% → 70% 相对只跌 29%，
       看起来「没到 30% 阈值」，但这是 29 个百分点的硬崩，必须判恶化。反过来
       命中率 1% → 0.7% 相对跌 30%，实际毫无意义。
    """
    if before is None and after is None:
        return {"verdict": "inconclusive", "delta_pct": None,
                "note": "执行前后两个窗口都采不到数据，无法判定（可能该实例不产出此指标）",
                "rollback_suggested": False}
    if before is None:
        return {"verdict": "inconclusive", "delta_pct": None,
                "note": "执行前窗口无数据，缺少对比基线", "rollback_suggested": False}
    if after is None:
        return {"verdict": "inconclusive", "delta_pct": None,
                "note": "回采窗口内无数据，可能采集未跟上", "rollback_suggested": False}

    delta = None
    if abs(before) > 1e-9:
        delta = (after - before) / abs(before) * 100.0
    abs_change = abs(after - before)
    is_pct = unit == "%"

    if threshold is not None and direction == "lower_better" and before <= threshold:
        return {"verdict": "inconclusive", "delta_pct": delta,
                "note": (f"执行前指标 {before:.1f} 已在阈值 {threshold:.1f} 以内，"
                         f"本次变化无法归因于处置"),
                "rollback_suggested": False}

    # 噪声下限：计数类看绝对变化，百分比类看百分点
    noise_floor = 2.0 if is_pct else MIN_ABS_CHANGE
    if abs_change < noise_floor:
        return {"verdict": "inconclusive", "delta_pct": delta,
                "note": (f"绝对变化 {abs_change:.2f}{' 个百分点' if is_pct else ''}"
                         f"不足 {noise_floor:g}，视为噪声"),
                "rollback_suggested": False}

    if is_pct:
        moved = abs_change >= PCT_POINT_CHANGE
    else:
        moved = delta is not None and abs(delta) >= IMPROVE_PCT

    if direction == "lower_better":
        improved = moved and after < before
        worsened = moved and after > before
    else:
        improved = moved and after > before
        worsened = moved and after < before

    if is_pct:
        amount = f"{abs_change:.1f} 个百分点"
        change_txt = f"{before:.1f}% → {after:.1f}%"
    else:
        amount = f"{abs(delta):.0f}%" if delta is not None else f"{abs_change:.2f}"
        change_txt = f"{before:.1f} → {after:.1f}"

    if direction == "lower_better":
        if threshold is not None and after <= threshold:
            return {"verdict": "effective", "delta_pct": delta,
                    "note": f"已回落到阈值 {threshold:.1f} 以内（{change_txt}）",
                    "rollback_suggested": False}
        if improved:
            if threshold is not None:
                return {"verdict": "ineffective", "delta_pct": delta,
                        "note": (f"下降 {amount}，但仍高于阈值 {threshold:.1f}"
                                 f"（{change_txt}）"),
                        "rollback_suggested": False}
            return {"verdict": "effective", "delta_pct": delta,
                    "note": f"下降 {amount}（{change_txt}）",
                    "rollback_suggested": False}
        if worsened:
            return {"verdict": "worsened", "delta_pct": delta,
                    "note": f"上升 {amount}（{change_txt}），处置后反而更差",
                    "rollback_suggested": True}
        tail = f"，仍高于阈值 {threshold:.1f}" if threshold is not None and after > threshold else ""
        return {"verdict": "ineffective" if threshold is not None else "inconclusive",
                "delta_pct": delta,
                "note": f"变化 {amount}，未达有效阈值{tail}",
                "rollback_suggested": False}

    # higher_better（命中率、QPS 之类）
    if threshold is not None and after >= threshold:
        return {"verdict": "effective", "delta_pct": delta,
                "note": f"已回到阈值 {threshold:.1f} 以上（{change_txt}）",
                "rollback_suggested": False}
    if improved:
        return {"verdict": "effective", "delta_pct": delta,
                "note": f"上升 {amount}（{change_txt}）",
                "rollback_suggested": False}
    if worsened:
        return {"verdict": "worsened", "delta_pct": delta,
                "note": f"下降 {amount}（{change_txt}），处置后反而更差",
                "rollback_suggested": True}
    return {"verdict": "ineffective" if threshold is not None else "inconclusive",
            "delta_pct": delta,
            "note": f"变化 {amount}，未达有效阈值",
            "rollback_suggested": False}


class VerificationService:

    _factory = None
    _running = False

    # ── 序列化 ──────────────────────────────────────────────────
    @staticmethod
    def serialize(row: ActionVerification) -> Dict[str, Any]:
        def _dt(v):
            return v.isoformat() if v else None

        return {
            "id": row.id,
            "action_id": row.action_id,
            "instance_id": row.instance_id,
            "instance_name": row.instance_name,
            "action_type": row.action_type,
            "action_title": row.action_title,
            "metric": row.metric,
            "metric_title": row.metric_title,
            "direction": row.direction,
            "threshold": row.threshold,
            "baseline_value": row.baseline_value,
            "baseline_from": _dt(row.baseline_from),
            "baseline_to": _dt(row.baseline_to),
            "after_value": row.after_value,
            "after_from": _dt(row.after_from),
            "after_to": _dt(row.after_to),
            "delta_pct": row.delta_pct,
            "status": row.status,
            "verdict": row.verdict,
            "rollback_suggested": bool(row.rollback_suggested),
            "note": row.note,
            "check_after_minutes": row.check_after_minutes,
            "due_at": _dt(row.due_at),
            "attempts": row.attempts,
            "sampled_at": _dt(row.sampled_at),
            "case_id": row.case_id,
            "case_feedback_at": _dt(row.case_feedback_at),
            "error": row.error,
            "created_at": _dt(row.created_at),
            "finished_at": _dt(row.finished_at),
        }

    # ── 排期 ────────────────────────────────────────────────────
    @classmethod
    async def schedule_for_action(
        cls,
        db: AsyncSession,
        action: AIRemediationAction,
        *,
        delay_minutes: Optional[int] = None,
        instance_name: Optional[str] = None,
    ) -> Tuple[ActionVerification, bool]:
        """给一条已执行成功的动作排一条验证（幂等：已有则原样返回）"""
        existing = (await db.execute(
            select(ActionVerification).where(ActionVerification.action_id == action.id)
        )).scalars().first()
        if existing:
            return existing, False

        delay = int(delay_minutes if delay_minutes is not None
                    else settings.VERIFY_DELAY_MINUTES)
        now = datetime.now()
        executed_at = action.executed_at or now

        row = ActionVerification(
            action_id=action.id,
            instance_id=action.instance_id,
            instance_name=instance_name,
            action_type=action.action_type,
            action_title=(action.title or "")[:200],
            threshold=None,
            check_after_minutes=delay,
            due_at=executed_at + timedelta(minutes=delay),
            status="pending",
        )

        resolved = resolve_metric(action)
        if not resolved:
            # 「没验证」也要写清楚原因，否则看起来像功能漏了
            row.status = "skipped"
            row.note = ("该动作没有可量化的目标指标（custom_sql / update_param 需在参数里"
                        "指定 metric），需人工确认效果")
            row.finished_at = now
        else:
            metric, direction, threshold = resolved
            row.metric = metric
            row.metric_title = TREND_METRICS.get(metric, {}).get("title", metric)
            row.direction = direction
            row.threshold = threshold
            row.baseline_from = executed_at - timedelta(minutes=BASELINE_MINUTES)
            row.baseline_to = executed_at

        try:
            async with db.begin_nested():
                db.add(row)
                await db.flush()
        except IntegrityError:
            # 并发排期（执行接口与扫描同时触发）：别人已建过，取回来即可
            logger.debug("动作 %s 已有验证记录，跳过", action.id)
            existing = (await db.execute(
                select(ActionVerification).where(ActionVerification.action_id == action.id)
            )).scalars().first()
            if existing:
                return existing, False
            raise
        # created_at 由数据库 server_default 生成，flush 后仍是「未加载」状态；
        # 序列化时访问它会触发隐式 IO，在异步上下文里直接抛 greenlet 错误。
        await db.refresh(row)
        return row, True

    # ── 采样 ────────────────────────────────────────────────────
    @classmethod
    async def _window_mean(
        cls, metric: str, instance_id: int, start: datetime, end: datetime
    ) -> Optional[float]:
        """窗口内所有采样点的均值；无数据返回 None，VM 故障抛 VMClientError"""
        try:
            promql = build_trend_promql(metric, instance_id)
        except KeyError:
            return None
        span = max(60, int((end - start).total_seconds()))
        step = max(15, min(300, span // 20))
        series = await VMClient.query_range(
            promql, start=start.timestamp(), end=end.timestamp(), step=f"{step}s",
        )
        values: List[float] = []
        for s in series or []:
            for _, v in (s.get("values") or []):
                try:
                    values.append(float(v))
                except (TypeError, ValueError):
                    continue
        if not values:
            return None
        return round(sum(values) / len(values), 3)

    # ── 单条验证 ────────────────────────────────────────────────
    @classmethod
    async def run_one(cls, db: AsyncSession, row: ActionVerification, *,
                      force_now: bool = False) -> ActionVerification:
        """执行一次验证。采样失败按次数重试，不无限重试。"""
        now = datetime.now()
        action = await db.get(AIRemediationAction, row.action_id)
        if action is None:
            row.status = "failed"
            row.error = "关联的处置动作已不存在"
            row.finished_at = now
            await db.flush()
            return row

        if row.baseline_from is None or row.baseline_to is None:
            base_to = action.executed_at or now
            row.baseline_from = base_to - timedelta(minutes=BASELINE_MINUTES)
            row.baseline_to = base_to

        # 回采窗口：首次验证取「执行后 delay/2 → 执行后 delay」，重查取「最近 10 分钟」
        if row.after_from is None:
            exec_at = action.executed_at or row.baseline_to
            row.after_from = exec_at + timedelta(
                minutes=max(1, (row.check_after_minutes or 5) // 2))
            row.after_to = exec_at + timedelta(minutes=max(2, row.check_after_minutes or 5))
        if force_now:
            row.after_from = now - timedelta(minutes=AFTER_MINUTES)
            row.after_to = now
        elif row.after_to and row.after_to > now:
            row.after_to = now
        if row.after_to <= row.after_from:
            row.after_to = row.after_from + timedelta(minutes=1)

        try:
            before = await cls._window_mean(
                row.metric, row.instance_id, row.baseline_from, row.baseline_to)
            after = await cls._window_mean(
                row.metric, row.instance_id, row.after_from, row.after_to)
        except VMClientError as e:
            return await cls._retry_or_fail(db, row, f"采样失败：{e}", now)
        except Exception as e:  # noqa: BLE001
            return await cls._retry_or_fail(db, row, f"采样异常：{e}", now)

        row.baseline_value = before
        row.after_value = after

        # 基线就采不到：多半是该实例不产出这个指标（如远程实例的宿主机指标），
        # 重试没有意义，直接判 skipped 并写明原因
        if before is None and after is None:
            row.attempts = (row.attempts or 0) + 1
            row.status = "skipped"
            row.note = "该实例在基线窗口内没有此指标数据（远程实例不采集宿主机指标）"
            row.finished_at = now
            row.sampled_at = now
            await db.flush()
            return row

        if after is None:
            # 基线有数据、回采没数据：可能只是采集还没跟上，给有限次重试
            if (row.attempts or 0) + 1 >= MAX_ATTEMPTS:
                row.attempts = (row.attempts or 0) + 1
                row.status = "skipped"
                row.note = "回采窗口始终无数据（该实例可能不产出此指标，或采集未跟上）"
                row.finished_at = now
                row.sampled_at = now
                await db.flush()
                return row
            return await cls._retry_or_fail(db, row, "回采窗口暂无数据，稍后重试", now)

        row.attempts = (row.attempts or 0) + 1
        unit = (TREND_METRICS.get(row.metric or "") or {}).get("unit", "count")
        result = judge(before, after, row.direction or "lower_better",
                       row.threshold, unit)
        row.status = "done"
        row.verdict = result["verdict"]
        row.delta_pct = None if result["delta_pct"] is None else round(result["delta_pct"], 1)
        row.note = result["note"]
        row.rollback_suggested = bool(result["rollback_suggested"])
        row.sampled_at = now
        row.finished_at = now
        row.error = None
        await db.flush()
        return row

    @classmethod
    async def _retry_or_fail(
        cls, db: AsyncSession, row: ActionVerification, error: str, now: datetime
    ) -> ActionVerification:
        row.attempts = (row.attempts or 0) + 1
        row.error = error[:500]
        if (row.attempts or 0) >= MAX_ATTEMPTS:
            row.status = "failed"
            row.finished_at = now
        else:
            # 保持 pending，推迟到下一次扫描 —— VM 抖动不该烧掉这次验证
            row.status = "pending"
            row.due_at = now + timedelta(minutes=RETRY_DELAY_MINUTES)
        await db.flush()
        return row

    # ── 批量扫描 ────────────────────────────────────────────────
    @classmethod
    async def run_due(cls, session_factory, limit: Optional[int] = None) -> Dict[str, int]:
        limit = limit or settings.VERIFY_MAX_PER_ROUND
        stats = {"done": 0, "failed": 0, "skipped": 0, "retried": 0}
        now = datetime.now()
        async with session_factory() as db:
            rows = (await db.execute(
                select(ActionVerification)
                .where(ActionVerification.status == "pending",
                       ActionVerification.due_at <= now)
                .order_by(ActionVerification.due_at)
                .limit(limit)
            )).scalars().all()

            for row in rows:
                before_status = row.status
                try:
                    await cls.run_one(db, row)
                except Exception as e:  # noqa: BLE001
                    logger.warning("处置验证 #%s 异常: %s", row.id, e)
                    row.status = "failed"
                    row.error = str(e)[:500]
                    row.finished_at = datetime.now()
                if row.status == "done":
                    stats["done"] += 1
                elif row.status == "failed":
                    stats["failed"] += 1
                elif row.status == "skipped":
                    stats["skipped"] += 1
                elif before_status == "pending" and row.status == "pending":
                    stats["retried"] += 1
            await db.commit()
        return stats

    # ── 人工重查 / 案例回写 ─────────────────────────────────────
    @classmethod
    async def recheck(
        cls, db: AsyncSession, verification_id: int, user: User
    ) -> ActionVerification:
        row = await db.get(ActionVerification, verification_id)
        if row is None:
            raise LookupError("验证记录不存在")
        await cls._check_access(db, user, row.instance_id)
        if row.status == "skipped" and not row.metric:
            raise ValueError("该动作没有可量化指标，无法重查；请在动作参数里指定 metric")
        row.attempts = 0
        row.status = "pending"
        await cls.run_one(db, row, force_now=True)
        await db.flush()
        return row

    @classmethod
    async def feedback_case(
        cls, db: AsyncSession, verification_id: int, user: User,
        case_id: int, effective: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """把验证结论回写到案例库（人工确认触发，不自动改知识库权重）。

        自动回写看起来更「智能」，但会让一次采样抖动永久污染案例的置信度；
        案例库是企业的知识资产，权重只能由人确认过的证据来改。
        """
        from services.case_service import CaseService

        row = await db.get(ActionVerification, verification_id)
        if row is None:
            raise LookupError("验证记录不存在")
        await cls._check_access(db, user, row.instance_id)
        if row.verdict not in ("effective", "ineffective", "worsened"):
            raise ValueError("验证尚未得出结论，无法回写案例库")

        eff = (row.verdict == "effective") if effective is None else bool(effective)
        case = await CaseService.feedback(db, user, case_id, eff)
        row.case_id = case_id
        row.case_feedback_at = datetime.now()
        await db.flush()
        return {"verification": cls.serialize(row), "case": case}

    @classmethod
    async def _check_access(cls, db: AsyncSession, user: User, instance_id: int) -> None:
        from services.permission_service import PermissionService

        if getattr(user, "role", "") in ("admin", "superadmin"):
            return
        if not await PermissionService.check_user_access(db, user.id, instance_id):
            raise PermissionError("无权访问该实例")

    # ── 列表 / 统计 ─────────────────────────────────────────────
    @classmethod
    async def list_rows(
        cls, db: AsyncSession, accessible: Optional[List[int]], *,
        instance_id: Optional[int] = None,
        status: Optional[str] = None,
        verdict: Optional[str] = None,
        page: int = 1, page_size: int = 20,
    ) -> Dict[str, Any]:
        conds = []
        if accessible is not None:
            if not accessible:
                return {"items": [], "total": 0, "page": page, "page_size": page_size}
            conds.append(ActionVerification.instance_id.in_(accessible))
        if instance_id:
            conds.append(ActionVerification.instance_id == instance_id)
        if status:
            conds.append(ActionVerification.status == status)
        if verdict:
            conds.append(ActionVerification.verdict == verdict)

        total = await db.scalar(
            select(func.count(ActionVerification.id)).where(*conds))
        rows = (await db.execute(
            select(ActionVerification)
            .where(*conds)
            .order_by(desc(ActionVerification.created_at), desc(ActionVerification.id))
            .offset((page - 1) * page_size).limit(page_size)
        )).scalars().all()
        return {
            "items": [cls.serialize(r) for r in rows],
            "total": int(total or 0),
            "page": page,
            "page_size": page_size,
        }

    @classmethod
    async def stats(cls, db: AsyncSession, accessible: Optional[List[int]]) -> Dict[str, Any]:
        conds = []
        if accessible is not None:
            if not accessible:
                return {"today": {"total": 0, "done": 0, "pending": 0, "failed": 0,
                                  "skipped": 0},
                        "verdicts": {"effective": 0, "ineffective": 0,
                                     "worsened": 0, "inconclusive": 0},
                        "effective_rate": None, "rollback_suggested": 0}
            conds.append(ActionVerification.instance_id.in_(accessible))

        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        status_rows = (await db.execute(
            select(ActionVerification.status, func.count(ActionVerification.id))
            .where(*conds, ActionVerification.created_at >= today)
            .group_by(ActionVerification.status)
        )).all()
        by_status = {str(k): int(v) for k, v in status_rows}

        verdict_rows = (await db.execute(
            select(ActionVerification.verdict, func.count(ActionVerification.id))
            .where(*conds, ActionVerification.verdict.isnot(None))
            .group_by(ActionVerification.verdict)
        )).all()
        by_verdict = {str(k): int(v) for k, v in verdict_rows}

        rollback = await db.scalar(
            select(func.count(ActionVerification.id))
            .where(*conds, ActionVerification.rollback_suggested.is_(True))
        )

        decided = by_verdict.get("effective", 0) + by_verdict.get("ineffective", 0) + \
            by_verdict.get("worsened", 0)
        return {
            "today": {
                "total": sum(by_status.values()),
                "done": by_status.get("done", 0),
                "pending": by_status.get("pending", 0),
                "failed": by_status.get("failed", 0),
                "skipped": by_status.get("skipped", 0),
            },
            "verdicts": {
                "effective": by_verdict.get("effective", 0),
                "ineffective": by_verdict.get("ineffective", 0),
                "worsened": by_verdict.get("worsened", 0),
                "inconclusive": by_verdict.get("inconclusive", 0),
            },
            # 分母只算「有明确结论」的：把 inconclusive 塞进分母会让有效率高得没有意义
            "effective_rate": round(by_verdict.get("effective", 0) / decided, 3)
            if decided else None,
            "rollback_suggested": int(rollback or 0),
        }

    # ── 启停 ────────────────────────────────────────────────────
    @classmethod
    def start(cls, session_factory) -> bool:
        if not settings.VERIFY_ENABLED:
            logger.info("处置后验证已关闭（VERIFY_ENABLED=false）")
            return False
        try:
            from services.scheduler_service import get_scheduler

            sched = get_scheduler()
            cls._factory = session_factory

            async def _job():
                if cls._running:
                    return
                cls._running = True
                try:
                    stats = await cls.run_due(session_factory)
                    if any(stats.values()):
                        logger.info("处置后验证: %s", stats)
                except Exception as e:  # noqa: BLE001
                    logger.error("处置验证轮次异常: %s", e, exc_info=True)
                finally:
                    cls._running = False

            sched.add_job(
                _job, trigger="interval", seconds=settings.VERIFY_INTERVAL_SECONDS,
                id=JOB_ID, replace_existing=True, max_instances=1, coalesce=True,
            )
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("处置后验证注册失败（不影响主服务）: %s", e)
            return False

    @classmethod
    def stop(cls) -> None:
        try:
            from services.scheduler_service import get_scheduler

            get_scheduler().remove_job(JOB_ID)
        except Exception:  # noqa: BLE001
            pass
