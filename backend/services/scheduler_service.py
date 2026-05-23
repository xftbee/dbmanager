"""
定时任务调度服务
基于 APScheduler（CronTrigger），任务配置持久化到 MySQL，运行态保持在内存
"""
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, insert

from models.scheduled_task import ScheduledTask, TaskExecution

logger = logging.getLogger(__name__)

# 全局调度器（单例）
_scheduler: Optional[AsyncIOScheduler] = None


def get_scheduler() -> AsyncIOScheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = AsyncIOScheduler(timezone="Asia/Shanghai")
    return _scheduler


class SchedulerService:
    """定时任务管理"""

    # ── 调度器启动/停止 ───────────────────────────────────────

    @staticmethod
    async def start(db_factory):
        """启动调度器，并重载所有已启用的任务"""
        sched = get_scheduler()
        if not sched.running:
            sched.start()
            logger.info("APScheduler 调度器已启动")

        # 重新加载所有已启用任务
        async with db_factory() as db:
            tasks = await SchedulerService.list_tasks(db, enabled_only=True)
            for task in tasks:
                SchedulerService._schedule_job(task)
            logger.info(f"已加载 {len(tasks)} 个定时任务")

        # 加载所有定时备份计划
        try:
            from services.backup_service import BackupService
            async with db_factory() as db:
                await BackupService.schedule_all_backups(db)
        except Exception as e:
            logger.warning(f"加载定时备份任务失败: {e}")

    @staticmethod
    def stop():
        sched = get_scheduler()
        if sched.running:
            sched.shutdown(wait=False)

    # ── CRUD ─────────────────────────────────────────────────

    @staticmethod
    async def list_tasks(
        db: AsyncSession,
        enabled_only: bool = False,
    ) -> List[ScheduledTask]:
        stmt = select(ScheduledTask)
        if enabled_only:
            stmt = stmt.where(ScheduledTask.enabled == True)
        result = await db.execute(stmt)
        return list(result.scalars().all())

    @staticmethod
    async def get_task(db: AsyncSession, task_id: int) -> Optional[ScheduledTask]:
        result = await db.execute(
            select(ScheduledTask).where(ScheduledTask.id == task_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def create_task(
        db: AsyncSession,
        data: Dict[str, Any],
        user_id: int,
    ) -> ScheduledTask:
        task = ScheduledTask(
            name=data["name"],
            description=data.get("description", ""),
            sql_content=data["sql_content"],
            instance_id=data["instance_id"],
            database_name=data["database_name"],
            cron_expression=data["cron_expression"],
            enabled=data.get("enabled", True),
            created_by=user_id,
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)

        # 注册到调度器
        if task.enabled:
            SchedulerService._schedule_job(task)

        return task

    @staticmethod
    async def update_task(
        db: AsyncSession,
        task_id: int,
        data: Dict[str, Any],
    ) -> Optional[ScheduledTask]:
        task = await SchedulerService.get_task(db, task_id)
        if not task:
            return None

        for field in ("name", "description", "sql_content", "instance_id",
                      "database_name", "cron_expression", "enabled"):
            if field in data:
                setattr(task, field, data[field])

        await db.commit()
        await db.refresh(task)

        # 重新调度
        SchedulerService._unschedule_job(task_id)
        if task.enabled:
            SchedulerService._schedule_job(task)

        return task

    @staticmethod
    async def delete_task(db: AsyncSession, task_id: int) -> bool:
        task = await SchedulerService.get_task(db, task_id)
        if not task:
            return False
        SchedulerService._unschedule_job(task_id)
        await db.delete(task)
        await db.commit()
        return True

    @staticmethod
    async def toggle_task(
        db: AsyncSession, task_id: int, enabled: bool
    ) -> Optional[ScheduledTask]:
        return await SchedulerService.update_task(db, task_id, {"enabled": enabled})

    # ── 执行历史 ─────────────────────────────────────────────

    @staticmethod
    async def list_executions(
        db: AsyncSession,
        task_id: int,
        limit: int = 20,
    ) -> List[TaskExecution]:
        stmt = (
            select(TaskExecution)
            .where(TaskExecution.task_id == task_id)
            .order_by(TaskExecution.started_at.desc())
            .limit(limit)
        )
        result = await db.execute(stmt)
        return list(result.scalars().all())

    # ── 内部调度逻辑 ─────────────────────────────────────────

    @staticmethod
    def _schedule_job(task: ScheduledTask):
        """向 APScheduler 注册一个定时任务"""
        sched = get_scheduler()
        job_id = f"task_{task.id}"

        # 移除旧的同名任务（如果存在）
        if sched.get_job(job_id):
            sched.remove_job(job_id)

        try:
            parts = task.cron_expression.strip().split()
            if len(parts) == 5:
                minute, hour, day, month, day_of_week = parts
            elif len(parts) == 6:
                second, minute, hour, day, month, day_of_week = parts
            else:
                logger.warning(f"任务 {task.id} Cron 表达式无效: {task.cron_expression}")
                return

            trigger = CronTrigger(
                minute=minute if len(parts) == 5 else minute,
                hour=hour,
                day=day,
                month=month,
                day_of_week=day_of_week,
                timezone="Asia/Shanghai",
            )
            sched.add_job(
                SchedulerService._execute_task,
                trigger,
                id=job_id,
                args=[task.id],
                name=task.name,
                replace_existing=True,
                misfire_grace_time=300,
            )
            logger.info(f"任务 {task.id}({task.name}) 已注册, cron={task.cron_expression}")
        except Exception as e:
            logger.error(f"注册任务 {task.id} 失败: {e}")

    @staticmethod
    def _unschedule_job(task_id: int):
        sched = get_scheduler()
        job_id = f"task_{task_id}"
        if sched.get_job(job_id):
            sched.remove_job(job_id)

    @staticmethod
    async def _execute_task(task_id: int):
        """实际执行定时任务的回调函数"""
        from db.database import AsyncSessionLocal
        from models.connection import DbConnection
        from services.connection_service import ConnectionService
        from services.db_executor import MySQLExecutor, PostgreSQLExecutor

        logger.info(f"开始执行定时任务 {task_id}")
        started = datetime.now()
        status = "RUNNING"
        error_msg = ""
        result_summary = ""

        async with AsyncSessionLocal() as db:
            # 获取任务
            task = await SchedulerService.get_task(db, task_id)
            if not task or not task.enabled:
                return

            # 写"运行中"记录
            exec_record = TaskExecution(
                task_id=task_id,
                status="RUNNING",
                started_at=started,
            )
            db.add(exec_record)
            await db.commit()
            await db.refresh(exec_record)
            exec_id = exec_record.id

            # 获取实例
            instance = await db.get(DbConnection, task.instance_id)
            if not instance:
                error_msg = f"实例 {task.instance_id} 不存在"
                status = "FAILED"
            else:
                try:
                    password = ConnectionService.get_decrypted_password(instance)
                    db_type = instance.db_type

                    if db_type in ("mysql", "tidb", "oceanbase", "starrocks", "doris"):
                        res = await MySQLExecutor.execute_query(
                            instance, password, task.database_name, task.sql_content, 1000
                        )
                    elif db_type in ("postgresql", "opengauss", "greenplum"):
                        res = await PostgreSQLExecutor.execute_query(
                            instance, password, task.database_name, task.sql_content, 1000
                        )
                    else:
                        raise ValueError(f"不支持的数据库类型: {db_type}")

                    affected = res.get("affected_rows", 0) or 0
                    rows = len(res.get("rows", []))
                    result_summary = f"影响行数: {affected}, 返回行数: {rows}"
                    status = "SUCCESS"
                    logger.info(f"任务 {task_id} 执行成功: {result_summary}")
                except Exception as e:
                    error_msg = str(e)[:500]
                    status = "FAILED"
                    logger.error(f"任务 {task_id} 执行失败: {e}")

            # 更新执行记录
            finished = datetime.now()
            duration_ms = int((finished - started).total_seconds() * 1000)

            await db.execute(
                update(TaskExecution)
                .where(TaskExecution.id == exec_id)
                .values(
                    status=status,
                    finished_at=finished,
                    duration_ms=duration_ms,
                    error_message=error_msg or None,
                    result_summary=result_summary or None,
                )
            )
            # 更新任务最后执行时间
            await db.execute(
                update(ScheduledTask)
                .where(ScheduledTask.id == task_id)
                .values(last_run_at=finished)
            )
            await db.commit()

    @staticmethod
    async def run_now(db: AsyncSession, task_id: int) -> Dict[str, Any]:
        """立即执行一次（不等待 Cron 触发）"""
        task = await SchedulerService.get_task(db, task_id)
        if not task:
            return {"success": False, "error": "任务不存在"}
        try:
            await SchedulerService._execute_task(task_id)
            return {"success": True, "message": "执行完成"}
        except Exception as e:
            return {"success": False, "error": str(e)}
