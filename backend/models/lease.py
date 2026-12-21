from sqlalchemy import Column, String, DateTime
from db.database import Base


class SchedulerLease(Base):
    """后台任务选主租约（多 worker 场景只让一个进程跑调度器/评估器/升级等）。

    一张表多行（按 name 区分不同用途），get/抢由 leader_service 用
    INSERT ... ON DUPLICATE KEY UPDATE 原子完成。
    """
    __tablename__ = "scheduler_leases"

    name = Column(String(64), primary_key=True)
    owner_token = Column(String(64), nullable=False)
    acquired_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=True)
