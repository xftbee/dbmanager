"""表空间日快照任务。

增长预测的价值取决于历史长度，而历史不会自己出现：如果只在有人打开
「表空间分析」页时才采样，一个三个月没人看的库就永远是「采样不足」。
所以这里加一个每日一次的后台采集。

三条克制的设计
--------------
1. **只连能给出表级占用的库**（`TablespaceService.SUPPORTED_TYPES`）。
   Redis / MongoDB 没有「表大小」这回事，连上去也只能得到一个空结果。
2. **单个实例 90 秒超时**。某个实例网络不通时不能拖住整轮，
   否则后面的实例永远轮不到。
3. **连续 3 次失败就停**。失败通常是共性原因（网络断、账号密码轮换），
   继续试只是把同一段错误日志刷 10 遍。
"""
import asyncio
import logging
from typing import Any, Dict

from sqlalchemy import select

from core.config import settings
from models.instance import DbInstance

logger = logging.getLogger(__name__)

JOB_ID = "tablespace_snapshot_daily"
#: 单实例采集超时（秒）
PER_INSTANCE_TIMEOUT = 90
#: 连续失败到这个数就停（继续试只会重复同一段错误）
MAX_CONSECUTIVE_FAILURES = 3


class TablespaceSnapshotJob:
    @classmethod
    def start(cls, session_factory) -> bool:
        """注册到既有 AsyncIOScheduler（与定时 SQL 任务、告警评估共用）。"""
        try:
            from services.scheduler_service import get_scheduler

            sched = get_scheduler()

            async def _job():
                try:
                    stats = await cls.run_once(session_factory)
                    if stats.get("saved"):
                        logger.info("表空间日快照: %s", stats)
                    elif stats.get("failed"):
                        logger.warning("表空间日快照: %s", stats)
                except Exception as e:  # noqa: BLE001
                    logger.error("表空间日快照轮次异常: %s", e, exc_info=True)

            sched.add_job(
                _job,
                trigger="cron",
                hour=settings.TABLESPACE_SNAPSHOT_HOUR,
                minute=settings.TABLESPACE_SNAPSHOT_MINUTE,
                id=JOB_ID,
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("表空间日快照注册失败（不影响主服务）: %s", e)
            return False

    @classmethod
    async def run_once(cls, session_factory) -> Dict[str, Any]:
        from services import tablespace_trend
        from services.instance_service import InstanceService
        from services.tablespace_service import TablespaceService

        stats = {"instances": 0, "saved": 0, "skipped": 0, "failed": 0, "pruned": 0}
        consecutive_failures = 0

        async with session_factory() as db:
            rows = (await db.execute(select(DbInstance))).scalars().all()
            stats["instances"] = len(rows)

            for inst in rows:
                db_type = (inst.db_type or "").lower()
                if db_type not in TablespaceService.SUPPORTED_TYPES:
                    stats["skipped"] += 1
                    continue
                try:
                    password = InstanceService.get_decrypted_password(inst)
                    result = await asyncio.wait_for(
                        TablespaceService.get_tablespace(inst, password, None, 300),
                        timeout=PER_INSTANCE_TIMEOUT,
                    )
                    tables = tablespace_trend._rows_from_tablespace(result)
                    if not tables:
                        stats["skipped"] += 1
                        continue
                    saved = await tablespace_trend.record_snapshot(
                        db, inst.id, db_type, tables,
                    )
                    await db.commit()
                    stats["saved"] += saved["saved"]
                    consecutive_failures = 0
                except asyncio.TimeoutError:
                    await db.rollback()
                    stats["failed"] += 1
                    consecutive_failures += 1
                    logger.warning("表空间快照超时（%ss）: %s#%s",
                                   PER_INSTANCE_TIMEOUT, inst.name, inst.id)
                except Exception as e:  # noqa: BLE001
                    await db.rollback()
                    stats["failed"] += 1
                    consecutive_failures += 1
                    logger.warning("表空间快照失败 %s#%s: %s", inst.name, inst.id, str(e)[:160])

                if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    logger.warning(
                        "表空间快照连续 %s 次失败，本轮提前结束（剩余实例跳过）",
                        consecutive_failures,
                    )
                    break

            try:
                stats["pruned"] = await tablespace_trend.prune(db)
                await db.commit()
            except Exception as e:  # noqa: BLE001
                await db.rollback()
                logger.warning("表空间快照裁剪失败: %s", e)

        return stats
