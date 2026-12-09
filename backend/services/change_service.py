"""
变更事件服务

职责：
1. `record_change()` —— 供各业务模块埋点调用（fire-and-forget）
2. `list_changes()`  —— 时间轴查询（按实例 / 来源 / 时间窗过滤）

为什么用独立 session 而不是复用调用方事务
--------------------------------------------
埋点散落在工单执行、处置执行、备份任务、实例编辑等关键路径上，一旦埋点抛错
就会把业务事务一起带崩。这里每次写入开一个独立的短 session，异常只记 warning
日志并返回 None —— **埋点失败绝不影响主流程**（遵循项目「不阻断、不死循环」约定）。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import select, and_, func
from sqlalchemy.ext.asyncio import AsyncSession

from db.database import AsyncSessionLocal
from models.alert import AlertEvent
from models.change import ChangeEvent

logger = logging.getLogger(__name__)

# 变更 → 告警的因果观察窗：变更后多少分钟内的告警算「可能由它引起」。
# 30 分钟是经验值（连接池打满、慢查询堆积通常在这个量级显现）；
# 只往前看、不往前后双向看 —— 变更**之前**的告警属于「变更是不是被叫来救火的」，
# 那是另一个问题，混进同一个计数只会让两边都说不清。
ALERT_WINDOW_MINUTES = 30

# 时间轴上一次最多带多少条告警。告警风暴时全量返回会把接口拖到几秒，
# 而时间轴本身也没法读；截断时把 alerts_truncated 置真，让前端如实提示，
# 不假装「就这么几条」。
ALERT_FETCH_LIMIT = 500

SOURCE_LABELS: Dict[str, str] = {
    "workflow": "SQL 工单",
    "remediation": "处置动作",
    "backup": "备份恢复",
    "config": "参数变更",
    "scale": "扩容调整",
    "replication": "主从变更",
    "manual": "人工登记",
}

VALID_SOURCES = set(SOURCE_LABELS)


def _now() -> datetime:
    """统一使用「本地朴素时间」，与项目其它表（server_default=func.now()）保持一致。

    注意：不能用 UTC —— RCA 的窗口用的是 datetime.now()（本地朴素时间），
    两边口径不一致会差出时区偏移（本机 +8h），变更事件就会落在窗口外。
    """
    return datetime.now()


def _to_local_naive(dt: Optional[datetime]) -> Optional[datetime]:
    """把带时区的入参转成本地朴素时间；朴素时间原样返回"""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone().replace(tzinfo=None)
    return dt


def _to_dict(row: ChangeEvent) -> Dict[str, Any]:
    detail: Any = None
    if row.detail:
        try:
            detail = json.loads(row.detail)
        except (TypeError, ValueError):
            detail = row.detail
    return {
        "id": row.id,
        "instance_id": row.instance_id,
        "instance_name": row.instance_name,
        "source": row.source,
        "source_label": SOURCE_LABELS.get(row.source, row.source),
        "title": row.title,
        "detail": detail,
        "trace_id": row.trace_id,
        "operator_id": row.operator_id,
        "operator_name": row.operator_name,
        "occurred_at": row.occurred_at.isoformat() if row.occurred_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        # 关联字段始终存在：不打开 include_alerts 时就是 0 / 空数组，
        # 让调用方不必区分「没查」和「查了没有」
        "related_alert_count": 0,
        "related_alerts": [],
    }


def _parse_dt(value: str) -> datetime:
    """把 isoformat 字符串还原成本地朴素时间。

    `alert_events.fired_at` 声明的是 `DateTime(timezone=True)`，MySQL 实际存朴素值，
    但换库（PG）/改驱动后可能读回带 tzinfo 的 datetime，此时和 change 的朴素时间
    直接比较会抛 `can't compare offset-naive and offset-aware datetimes`。
    统一收敛到本地朴素时间，别让库表声明的差异变成线上 500。
    """
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def _alert_to_dict(row: AlertEvent) -> Dict[str, Any]:
    """告警摘要。字段只保留时间轴要用的，不把阈值/去重键等内部结构带到前端"""
    return {
        "id": row.id,
        "instance_id": row.instance_id,
        "instance_name": row.instance_name,
        "level": row.level or "warning",
        "metric": row.metric,
        "message": row.message,
        "status": row.status or "firing",
        "source": row.source or "rule",
        "fired_at": row.fired_at.isoformat() if row.fired_at else None,
    }


def attach_related_alerts(
    items: List[Dict[str, Any]],
    alerts: List[Dict[str, Any]],
    window_minutes: int = ALERT_WINDOW_MINUTES,
) -> int:
    """给每条变更标注「其后 window 分钟内、同实例」的告警，返回被标注的条数。

    抽成纯函数是为了能离线测：窗口边界、平台级变更、跨实例这三类差错
    在页面上表现为「关联数少一条」，肉眼极难发现，只能靠用例钉住。

    口径（写死在这里，改的时候要一起改文档）：
    - 只往后看：`change.occurred_at <= alert.fired_at <= occurred_at + window`
    - 平台级变更（instance_id 为空）不参与：归不到实例，硬猜就是编故事
    - 时间统一转本地朴素时间后再比，避免 naive/aware 混比抛 TypeError
    """
    if not items or not alerts or window_minutes <= 0:
        return 0

    by_instance: Dict[int, List[Dict[str, Any]]] = {}
    for a in alerts:
        if a.get("fired_at") and a.get("instance_id") is not None:
            by_instance.setdefault(a["instance_id"], []).append(a)

    window = timedelta(minutes=window_minutes)
    marked = 0
    for it in items:
        if it.get("instance_id") is None or not it.get("occurred_at"):
            continue
        start = _parse_dt(it["occurred_at"])
        end = start + window
        hit = [
            a for a in (by_instance.get(it["instance_id"]) or [])
            if start <= _parse_dt(a["fired_at"]) <= end
        ]
        if not hit:
            continue
        hit.sort(key=lambda a: _parse_dt(a["fired_at"]), reverse=True)
        it["related_alert_count"] = len(hit)
        # 只带最近两条做摘要：卡片放得下，也够判断「是不是同一件事」
        it["related_alerts"] = hit[:2]
        marked += 1
    return marked


class ChangeService:

    @staticmethod
    async def record_change(
        source: str,
        title: str,
        instance_id: Optional[int] = None,
        instance_name: Optional[str] = None,
        detail: Optional[Dict[str, Any]] = None,
        trace_id: Optional[str] = None,
        operator_id: Optional[int] = None,
        operator_name: Optional[str] = None,
        occurred_at: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        写入一条变更事件，返回该事件的序列化结果（字段同 ChangeResponse）。

        **永不抛异常**，失败返回 None。返回值同时给端点直接回显用 ——
        调用方事务里的 MySQL REPEATABLE READ 快照看不到本函数新提交的行。

        调用方典型用法（一行）：
            await ChangeService.record_change("workflow", f"执行工单 #{wf.id}", instance_id=wf.instance_id, ...)
        """
        if source not in VALID_SOURCES:
            logger.warning("未知变更来源 %s，按 manual 记录", source)
            source = "manual"

        try:
            payload: Dict[str, Any] = {}
            if detail:
                payload = {k: v for k, v in detail.items() if v is not None}
                # 细节里的长文本统一截断，避免把整条 SQL/日志塞进时间轴
                for k, v in list(payload.items()):
                    if isinstance(v, str) and len(v) > 1000:
                        payload[k] = v[:1000] + "…"

            async with AsyncSessionLocal() as session:
                row = ChangeEvent(
                    instance_id=instance_id,
                    instance_name=(instance_name or None),
                    source=source,
                    title=title[:200],
                    detail=json.dumps(payload, ensure_ascii=False) if payload else None,
                    trace_id=(trace_id or None),
                    operator_id=operator_id,
                    operator_name=operator_name,
                    occurred_at=_to_local_naive(occurred_at) or _now(),
                )
                session.add(row)
                await session.commit()
                await session.refresh(row)
                return _to_dict(row)
        except Exception as e:  # noqa: BLE001 —— 埋点失败不得影响主流程
            logger.warning("变更事件写入失败（已忽略）：%s | %s | %s", source, title, e)
            return None

    @staticmethod
    async def list_changes(
        db: AsyncSession,
        accessible_instance_ids: Optional[Sequence[int]] = None,
        instance_id: Optional[int] = None,
        source: Optional[str] = None,
        hours: int = 24,
        page: int = 1,
        page_size: int = 20,
        include_alerts: bool = False,
        alert_window_minutes: int = ALERT_WINDOW_MINUTES,
    ) -> Dict[str, Any]:
        """
        时间轴查询。`accessible_instance_ids=None` 表示管理员（不做实例过滤）；
        传入列表时，只返回这些实例的事件 + 平台级事件（instance_id 为空）。

        `include_alerts` 打开时额外返回同窗口的告警，并给每条变更算出
        「其后 N 分钟内同实例的告警数」—— 时间轴只有变更、没有告警，
        值班人看到的仍然是两段时间线，得自己在脑子里对齐。
        """
        conds = []
        if instance_id is not None:
            conds.append(ChangeEvent.instance_id == instance_id)
        elif accessible_instance_ids is not None:
            ids = list(accessible_instance_ids)
            if ids:
                conds.append(
                    (ChangeEvent.instance_id.in_(ids)) | (ChangeEvent.instance_id.is_(None))
                )
            else:
                conds.append(ChangeEvent.instance_id.is_(None))

        if source:
            conds.append(ChangeEvent.source == source)

        since = _now() - timedelta(hours=max(1, min(hours, 24 * 30)))
        conds.append(ChangeEvent.occurred_at >= since)

        base = select(ChangeEvent)
        if conds:
            base = base.where(and_(*conds))

        total = (await db.execute(
            select(func.count()).select_from(base.subquery())
        )).scalar() or 0

        rows = (await db.execute(
            base.order_by(ChangeEvent.occurred_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )).scalars().all()

        items = [_to_dict(r) for r in rows]
        alerts: List[Dict[str, Any]] = []
        truncated = False

        if include_alerts:
            # 告警侧单独构造过滤条件：ChangeEvent 的 conds 里含 source（来源）与
            # 「平台级事件」，这两条对 alert_events 都不成立 —— 告警没有来源维度，
            # 也不存在 instance_id 为空的告警。直接复用会让查询恒空。
            aconds = [AlertEvent.fired_at >= since]
            if instance_id is not None:
                aconds.append(AlertEvent.instance_id == instance_id)
            elif accessible_instance_ids is not None:
                ids = list(accessible_instance_ids)
                if ids:
                    aconds.append(AlertEvent.instance_id.in_(ids))
                else:
                    # 无任何实例权限：不加条件会泄露全部告警，这里用一个恒假条件
                    aconds.append(AlertEvent.instance_id.is_(None))

            arows = (await db.execute(
                select(AlertEvent)
                .where(and_(*aconds))
                .order_by(AlertEvent.fired_at.desc())
                .limit(ALERT_FETCH_LIMIT + 1)
            )).scalars().all()

            if len(arows) > ALERT_FETCH_LIMIT:
                truncated = True
                arows = arows[:ALERT_FETCH_LIMIT]

            alerts = [_alert_to_dict(a) for a in arows]

            # 关联口径见 attach_related_alerts 的 docstring
            attach_related_alerts(items, alerts, alert_window_minutes)

        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": items,
            "alerts": alerts,
            "alert_window_minutes": alert_window_minutes,
            "alerts_truncated": truncated,
        }

    @staticmethod
    async def changes_between(
        db: AsyncSession,
        instance_id: int,
        start: datetime,
        end: datetime,
        lookback_hours: int = 2,
    ) -> List[ChangeEvent]:
        """
        RCA 用：取窗口内（含窗口前 lookback 的预热期）该实例的变更事件。
        变更导致的问题有滞后性，窗口前一小时内的变更同样要算进来。
        """
        rows = (await db.execute(
            select(ChangeEvent).where(and_(
                ChangeEvent.instance_id == instance_id,
                ChangeEvent.occurred_at >= start - timedelta(hours=lookback_hours),
                ChangeEvent.occurred_at <= end + timedelta(minutes=5),
            )).order_by(ChangeEvent.occurred_at.asc())
        )).scalars().all()
        return list(rows)
