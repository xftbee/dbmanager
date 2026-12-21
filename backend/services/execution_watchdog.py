"""工单执行超时扫描器：把超时未收尾的 EXECUTING 工单转成 RESULT_UNKNOWN。

为什么需要：执行器的调用在 HTTP 请求里；进程被 kill / OOM / 机器重启时，
attempt 永远停在 running、工单永远停在 EXECUTING。没有这个扫描器，
只能靠人肉发现「这张单怎么一直执行中」。

边界：只改状态、不重试、不重放 SQL —— 是否真的执行成功必须由人工核对
（`POST /workflows/{id}/reconcile`）确认。租约保留到核对完成。
"""
from __future__ import annotations

import logging
from typing import Optional

from core.config import settings

logger = logging.getLogger(__name__)

JOB_ID = "workflow_execution_watchdog"


class ExecutionWatchdog:
    _factory: Optional[object] = None

    @classmethod
    def start(cls, session_factory) -> bool:
        if not getattr(settings, "EXECUTION_WATCHDOG_ENABLED", True):
            logger.info("工单执行超时扫描已关闭（EXECUTION_WATCHDOG_ENABLED=false）")
            return False
        try:
            from services.scheduler_service import get_scheduler
            sched = get_scheduler()
            cls._factory = session_factory

            async def _job():
                try:
                    from services.workflow_service import WorkflowService
                    stats = await WorkflowService.scan_stale_executions(session_factory)
                    if stats.get("marked") or stats.get("skipped"):
                        logger.warning("工单执行超时扫描: %s", stats)
                except Exception as e:  # noqa: BLE001 - 单轮失败不拖垮调度器
                    logger.error("工单执行超时扫描异常: %s", e, exc_info=True)

            sched.add_job(
                _job, trigger="interval",
                seconds=int(getattr(settings, "EXECUTION_WATCHDOG_INTERVAL_SECONDS", 60)),
                id=JOB_ID, replace_existing=True,
                max_instances=1, coalesce=True,
            )
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("工单执行超时扫描注册失败: %s", e)
            return False
