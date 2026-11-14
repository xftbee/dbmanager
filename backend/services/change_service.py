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
from models.change import ChangeEvent

logger = logging.getLogger(__name__)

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
    }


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
    ) -> Dict[str, Any]:
        """
        时间轴查询。`accessible_instance_ids=None` 表示管理员（不做实例过滤）；
        传入列表时，只返回这些实例的事件 + 平台级事件（instance_id 为空）。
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

        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": [_to_dict(r) for r in rows],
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
