"""后台任务选主（多 worker 部署时只允许一个进程跑后台任务）。

背景
----
uvicorn --workers N 下每个 worker 都会执行 lifespan，main.py 里原来直接启动
APScheduler、告警规则评估、动态基线检测、SLO 评估、自动初诊、升级、剧本、
处置后验证、巡检、表空间快照 —— N 个 worker 就有 N 份：告警被评估 N 次、
升级被推进 N 次、同一条事件通知 N 次。进程内 max_instances=1 只在单进程内有效，
唯一键只兜住少数有唯一约束的表。

做法
----
`scheduler_leases` 表 + `INSERT ... ON DUPLICATE KEY UPDATE` 原子抢占；
leader 每 `LEADER_RENEW_SECONDS` 续租一次，失联超过 TTL 后其他进程可接管。
非 leader 进程不注册任何后台任务，只定期重试抢租约。

边界
----
租约丢失时不会自动停掉已在跑的任务（每个任务各自持有调度器句柄，统一 stop 需要
再抽一层）；但丢租约通常意味着数据库不可达，任务本身也读不到数据。日志会明确报错，
运维重启即可。真要做到接管即切换，后续再引入 on_lost 逐个停任务。
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy import text

from core.config import settings

logger = logging.getLogger(__name__)

LEASE_NAME = "background_jobs"

# 赋值顺序有讲究：先改 owner_token，后面的 IF 用「新 owner_token == :owner」
# 判断自己是否是当前持有者 —— 抢过期租约时第一条先把自己写进去，后两条才会跟着更新。
_SQL_ACQUIRE = text("""
INSERT INTO scheduler_leases (name, owner_token, acquired_at, expires_at)
VALUES (:name, :owner, :now, :exp)
ON DUPLICATE KEY UPDATE
  owner_token = IF(expires_at <= :now OR owner_token = :owner, :owner, owner_token),
  acquired_at = IF(owner_token = :owner, :now, acquired_at),
  expires_at  = IF(owner_token = :owner, :exp, expires_at)
""")


async def try_acquire(session_factory, owner: str, now: Optional[datetime] = None,
                      ttl_seconds: Optional[int] = None,
                      lease_name: Optional[str] = None) -> bool:
    """抢占或续租。拿到 / 仍持有返回 True，被别人持有返回 False。

    `lease_name` 默认 `LEASE_NAME`；测试可用独立租约名，避免与运行中的后端抢同一行。
    """
    name = lease_name or LEASE_NAME
    now = now or datetime.now()
    ttl = int(ttl_seconds if ttl_seconds is not None else settings.LEADER_LEASE_TTL_SECONDS)
    exp = now + timedelta(seconds=ttl)
    async with session_factory() as db:
        await db.execute(_SQL_ACQUIRE, {"name": name, "owner": owner,
                                        "now": now, "exp": exp})
        cur = (await db.execute(
            text("SELECT owner_token FROM scheduler_leases WHERE name = :name"),
            {"name": name},
        )).scalar_one_or_none()
        await db.commit()
    return cur == owner


async def release(session_factory, owner: str, lease_name: Optional[str] = None) -> None:
    """只释放自己持有的租约（owner_token 不符不动）。"""
    name = lease_name or LEASE_NAME
    async with session_factory() as db:
        await db.execute(
            text("DELETE FROM scheduler_leases WHERE name = :name AND owner_token = :owner"),
            {"name": name, "owner": owner},
        )
        await db.commit()


class LeaderGuard:
    def __init__(
        self,
        session_factory,
        on_leader: Callable[[], Awaitable[Any]],
        on_lost: Optional[Callable[[], Awaitable[Any]]] = None,
        owner: Optional[str] = None,
        lease_name: Optional[str] = None,
    ):
        self._factory = session_factory
        self.lease_name = lease_name or LEASE_NAME
        self._on_leader = on_leader
        self._on_lost = on_lost
        self.owner = owner or f"pid-{uuid.uuid4().hex[:16]}"
        self.is_leader = False
        self._task: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()

    async def start(self) -> bool:
        """启动：尝试抢一次租约并拉起续租循环。返回此刻是否 leader。"""
        if getattr(settings, "LEADER_ELECTION_ENABLED", True) is False:
            # 明确单 worker 部署：跳过选主直接启动（配置开关，不是故障降级）
            self.is_leader = True
            await self._on_leader()
            return True
        self.is_leader = await try_acquire(self._factory, self.owner,
                                           lease_name=self.lease_name)
        if self.is_leader:
            logger.info("本进程成为后台任务 leader（%s）", self.owner)
            try:
                await self._on_leader()
            except Exception as e:  # noqa: BLE001
                logger.error("后台任务启动失败（%s）: %s", self.owner, e, exc_info=True)
        else:
            logger.info("后台任务 leader 已由其他进程持有（本进程 %s 为 follower，不注册后台任务）",
                        self.owner)
        self._task = asyncio.create_task(self._loop())
        return self.is_leader

    async def _loop(self) -> None:
        renew = max(2, int(getattr(settings, "LEADER_RENEW_SECONDS", 15)))
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=renew)
                break
            except asyncio.TimeoutError:
                pass
            try:
                was_leader = self.is_leader
                now_ok = await try_acquire(self._factory, self.owner,
                                           lease_name=self.lease_name)
                self.is_leader = now_ok
                if now_ok and not was_leader:
                    logger.info("本进程成为后台任务 leader（%s），启动后台任务", self.owner)
                    await self._on_leader()
                elif not now_ok and was_leader:
                    logger.error(
                        "后台任务 leader 租约丢失（%s）—— 其他进程可能已接管；"
                        "本进程后台任务不会自动停止，需重启确认", self.owner)
                    if self._on_lost:
                        await self._on_lost()
            except Exception as e:  # noqa: BLE001 - DB 不可达时不立即放弃，下轮重试
                logger.warning("后台任务租约续期异常（%s）: %s", self.owner, e)

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=3.0)
            except Exception:  # noqa: BLE001
                self._task.cancel()
        if self.is_leader:
            try:
                await release(self._factory, self.owner, lease_name=self.lease_name)
            except Exception as e:  # noqa: BLE001
                logger.warning("释放后台任务租约失败（%s）: %s", self.owner, e)
            self.is_leader = False
