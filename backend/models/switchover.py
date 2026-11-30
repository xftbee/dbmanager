"""
切换编排（switchover_tasks）

一张表记录一次切换的**全部事实**：预检快照、执行计划、逐步执行结果、事后校验、
以及回滚是否还来得及。

设计要点
--------
1. **计划与执行分开存**：`plan` 是执行前定下来的步骤清单，`steps` 是实际跑出来的
   结果。两者分开才能回答「跑的和说的一样吗」——只存执行结果时，事后无法区分
   「跳过了一步」和「本来就没这一步」。
2. **状态机显式**：`pending → running → succeeded / failed / rolled_back / manual_required`。
   `precheck_failed` 是另一个入口态（预检没过，压根没碰数据库）。
   `manual_required` 表示已在「目标已提升」之后失败，**不能自动回滚**，
   必须人工收拾——把它和 `failed` 混在一起会让人误以为可以一键重试。
3. **不存密码**：复制账号的密码只在执行时从实例配置解密后使用，绝不落这张表。
   预检/步骤结果里出现的连接信息一律不含凭据。
4. **`task_no` 唯一且可读**：形如 `SW-20261130-8F3A2C`，值班时口头报号即可。
"""
from sqlalchemy import (
    Column, DateTime, ForeignKey, Index, Integer, String, Text,
)
from sqlalchemy.sql import func

from db.database import Base


class SwitchoverTask(Base):
    """一次切换任务（预检 + 执行 + 校验）"""

    __tablename__ = "switchover_tasks"

    id = Column(Integer, primary_key=True, index=True)
    task_no = Column(String(32), nullable=False, unique=True, index=True)

    # mysql_switchover / mgr_set_primary（oracle_dg_switchover 仅用于给出明确拒绝理由）
    action = Column(String(40), nullable=False)
    source_instance_id = Column(Integer, ForeignKey("db_instances.id", ondelete="SET NULL"),
                                nullable=True, index=True)
    source_instance_name = Column(String(100), nullable=True)
    target_instance_id = Column(Integer, ForeignKey("db_instances.id", ondelete="SET NULL"),
                                nullable=True, index=True)
    target_instance_name = Column(String(100), nullable=True)

    status = Column(String(24), nullable=False, default="pending", index=True)
    # 当前/最后停在的步骤 key，便于「卡在哪一步」一眼可见
    phase = Column(String(40), nullable=True)

    # JSON 字符串：预检明细 / 执行计划 / 实际步骤结果 / 事后校验
    precheck = Column(Text, nullable=True)
    plan = Column(Text, nullable=True)
    steps = Column(Text, nullable=True)
    verify = Column(Text, nullable=True)

    # 执行选项（JSON）：复制地址覆盖等。
    # 单独存一份而不是塞进 precheck，是因为 precheck 是「当时的快照」，
    # 而 options 是「本次执行的既定参数」，回滚时还要按它原样重放。
    options = Column(Text, nullable=True)

    # 失败原因（给人看的一句话 + 原始报文）
    error = Column(Text, nullable=True)

    operator_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    operator_name = Column(String(50), nullable=True)

    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_switchover_status_time", "status", "created_at"),
        Index("ix_switchover_pair", "source_instance_id", "target_instance_id"),
    )
