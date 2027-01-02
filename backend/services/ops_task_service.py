"""运维长任务（无锁 DDL / 数据归档）的状态持久化。

背景
----
原来 `DDLService._tasks` / `ArchiveService._tasks` 是进程内字典：服务一重启，
任务状态全部丢失（前端永远查不到）；多 worker 下另一个进程既看不到状态，
也取消不了任务。这和登录限流/Token 黑名单曾经的问题一模一样，所以统一落库
（`ops_tasks` 表，见 `models/ops.py`）。

约定
----
- 每次读写各开一个短 session（`AsyncSessionLocal`），持久化异常只记日志不抛 ——
  任务执行路径不该因为「状态写不进去」而中断/误报成功。
- 运行中的任务由执行方定期刷新 `heartbeat_at`；启动时把心跳超时的任务标为
  `unknown`（DDL）/ `interrupted`（归档），绝不假装它还在跑。
- 终态写入用 `only_if_active=True`（WHERE status 仍为活动态）——
  防止「刚点了取消，后台进程退出后把状态又改回 failed/completed」。
- `params` / `state` 存 JSON；**不得写入连接密码**。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import select

from db.database import AsyncSessionLocal
from models.ops import OpsTask

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = ("starting", "running", "cancelling")
TERMINAL_STATUSES = ("completed", "failed", "cancelled", "unknown", "interrupted")

# 心跳超过这个时长视为执行方已失联（重启后调用 reconcile_stale_tasks 清理）
DEFAULT_STALE_SECONDS = 300


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat(sep=" ", timespec="seconds") if dt else None


def _row_to_dict(row: OpsTask, params: Optional[Dict[str, Any]] = None,
                 state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """统一对外字段（同时保留前端既有的 DDL / 归档字段名）。"""
    if params is None:
        try:
            params = json.loads(row.params or "{}")
        except Exception:  # noqa: BLE001
            params = {}
    if state is None:
        try:
            state = json.loads(row.state or "{}")
        except Exception:  # noqa: BLE001
            state = {}

    d: Dict[str, Any] = {
        "task_id": row.task_id,
        "kind": row.kind,
        "instance_id": row.instance_id,
        "instance_name": row.instance_name,
        "started_by": row.started_by,
        "started_by_name": row.started_by_name,
        "status": row.status,
        "phase": row.phase,
        "progress_pct": row.progress_pct,
        "total_rows": row.total_rows,
        "started_at": _iso(row.started_at),
        "completed_at": _iso(row.completed_at),
        "heartbeat_at": _iso(row.heartbeat_at),
        "error_message": row.error_message,
    }

    if row.kind == "ddl":
        d.update({
            "database": row.database_name,
            "table": row.table_name,
            "original_table": row.table_name,
            "alter_statement": params.get("alter_statement"),
            "ghost_table": state.get("ghost_table") or f"__{row.table_name}_ghc",
            "copied_rows": row.processed_rows or 0,
            "gh_ost_pid": row.pid,
            "binlog_format": state.get("binlog_format"),
            "last_log": state.get("last_log"),
            "trigger_count": state.get("trigger_count", 0),
        })
    else:
        d.update({
            "source_table": row.table_name,
            "dest_table": params.get("dest_table"),
            "source_database": row.database_name,
            "dest_database": params.get("dest_database"),
            "archived_rows": row.processed_rows or 0,
            "deleted_rows": row.deleted_rows or 0,
            "current_batch": row.current_batch or 0,
            "total_batches": row.total_batches or 0,
            "batches": state.get("batches", []),
        })
    return d


class OpsTaskService:

    @staticmethod
    async def create_task(
        *,
        task_id: str,
        kind: str,
        instance_id: int,
        instance_name: Optional[str] = None,
        started_by: Optional[int] = None,
        started_by_name: Optional[str] = None,
        database_name: Optional[str] = None,
        table_name: Optional[str] = None,
        status: str = "starting",
        phase: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
        state: Optional[Dict[str, Any]] = None,
        total_rows: int = 0,
        total_batches: int = 0,
    ) -> Optional[Dict[str, Any]]:
        now = datetime.now()
        try:
            async with AsyncSessionLocal() as session:
                row = OpsTask(
                    task_id=task_id,
                    kind=kind,
                    instance_id=instance_id,
                    instance_name=instance_name,
                    started_by=started_by,
                    started_by_name=started_by_name,
                    database_name=database_name,
                    table_name=table_name,
                    status=status,
                    phase=phase,
                    progress_pct=0.0,
                    total_rows=total_rows,
                    processed_rows=0,
                    deleted_rows=0,
                    current_batch=0,
                    total_batches=total_batches,
                    params=json.dumps(params or {}, ensure_ascii=False, default=str),
                    state=json.dumps(state or {}, ensure_ascii=False, default=str),
                    heartbeat_at=now,
                    started_at=now,
                )
                session.add(row)
                await session.commit()
                await session.refresh(row)
                return _row_to_dict(row, params or {}, state or {})
        except Exception as e:  # noqa: BLE001
            logger.error("ops_tasks 创建失败 task=%s kind=%s: %s", task_id, kind, e)
            return None

    @staticmethod
    async def update_task(
        task_id: str,
        *,
        only_if_active: bool = False,
        state_patch: Optional[Dict[str, Any]] = None,
        **fields: Any,
    ) -> bool:
        """更新任务字段（值为 None 的字段忽略，不覆盖原值）。

        `state_patch` 与既有 state 浅合并；`only_if_active=True` 时只在
        status ∈ (starting, running, cancelling) 时生效，用于终态/进度写入。
        """
        cols = {
            "status", "phase", "progress_pct", "total_rows", "processed_rows",
            "deleted_rows", "current_batch", "total_batches", "pid",
            "error_message", "heartbeat_at", "completed_at",
        }
        values: Dict[str, Any] = {k: v for k, v in fields.items() if k in cols and v is not None}
        try:
            async with AsyncSessionLocal() as session:
                row = (await session.execute(
                    select(OpsTask).where(OpsTask.task_id == task_id)
                )).scalar_one_or_none()
                if row is None:
                    return False
                if only_if_active and row.status not in ACTIVE_STATUSES:
                    return False
                if state_patch:
                    try:
                        state = json.loads(row.state or "{}")
                    except Exception:  # noqa: BLE001
                        state = {}
                    state.update(state_patch)
                    values["state"] = json.dumps(state, ensure_ascii=False, default=str)
                for k, v in values.items():
                    setattr(row, k, v)
                await session.commit()
                return True
        except Exception as e:  # noqa: BLE001
            logger.warning("ops_tasks 更新失败 task=%s: %s", task_id, e)
            return False

    @staticmethod
    async def get_task(task_id: str, kind: Optional[str] = None) -> Optional[Dict[str, Any]]:
        try:
            async with AsyncSessionLocal() as session:
                stmt = select(OpsTask).where(OpsTask.task_id == task_id)
                if kind:
                    stmt = stmt.where(OpsTask.kind == kind)
                row = (await session.execute(stmt)).scalar_one_or_none()
                return _row_to_dict(row) if row else None
        except Exception as e:  # noqa: BLE001
            logger.warning("ops_tasks 读取失败 task=%s: %s", task_id, e)
            return None

    @staticmethod
    async def list_tasks(kind: str, instance_id: Optional[int] = None,
                         limit: int = 100) -> List[Dict[str, Any]]:
        try:
            async with AsyncSessionLocal() as session:
                stmt = select(OpsTask).where(OpsTask.kind == kind)
                if instance_id is not None:
                    stmt = stmt.where(OpsTask.instance_id == instance_id)
                stmt = stmt.order_by(OpsTask.id.desc()).limit(max(1, min(int(limit), 200)))
                rows = (await session.execute(stmt)).scalars().all()
                return [_row_to_dict(r) for r in rows]
        except Exception as e:  # noqa: BLE001
            logger.warning("ops_tasks 列表失败 kind=%s: %s", kind, e)
            return []

    @staticmethod
    async def reconcile_stale_tasks(stale_seconds: int = DEFAULT_STALE_SECONDS) -> Dict[str, int]:
        """把失联（心跳超时）的活动任务标为 unknown / interrupted。

        启动时调用。只看心跳不看 pid —— 多 worker / 重启后 pid 可能被复用，
        而心跳是执行方真实在跑的痕迹；心跳新鲜的任务（别的 worker 正在跑）
        必须保持原样。
        """
        cutoff = datetime.now() - timedelta(seconds=max(30, int(stale_seconds)))
        result = {"ddl": 0, "archive": 0}
        try:
            async with AsyncSessionLocal() as session:
                rows = (await session.execute(
                    select(OpsTask).where(OpsTask.status.in_(ACTIVE_STATUSES))
                )).scalars().all()
                now = datetime.now()
                for row in rows:
                    hb = row.heartbeat_at or row.started_at
                    if hb is not None and hb >= cutoff:
                        continue
                    if row.kind == "ddl":
                        row.status = "unknown"
                        row.error_message = (
                            "服务重启或心跳超时，任务状态未知；"
                            "请到数据库核对 gh-ost 是否已完成切换（检查临时表/触发器）"
                        )
                        result["ddl"] += 1
                    else:
                        row.status = "interrupted"
                        row.error_message = (
                            "服务重启或心跳超时，归档任务中断；"
                            "请核对源表与归档表已处理的数据量"
                        )
                        result["archive"] += 1
                    row.completed_at = now
                await session.commit()
        except Exception as e:  # noqa: BLE001
            logger.warning("ops_tasks 失联任务清理失败: %s", e)
        return result
