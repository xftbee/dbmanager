"""
统一变更事件模型（change_events）

所有「会改变系统状态的动作」都写进这一条时间轴：
    workflow      SQL 工单执行（DDL / DML）
    remediation   处置动作执行（kill session / analyze table / custom sql）
    backup        备份 / 恢复任务
    config        实例参数变更（主机、端口、默认库、连接上限等）
    scale         扩容 / 规格调整
    replication   主从切换 / 重建复制
    manual        人工登记（发版、上游应用变更等平台外动作）

设计要点：
- **与来源表解耦**：RCA 只查这一张表，新增变更来源不需要改 RCA 代码；
- `trace_id` 保存来源主键（如 `workflow#12`），需要细节时反查原表；
- `occurred_at` 是业务发生时间，`created_at` 是落库时间，二者可能不同（补录）；
- `instance_id` 可空：平台级变更（如整体发版）不绑定具体实例，实例级查询时自然被排除。
"""
from sqlalchemy import (
    Column, Integer, String, Text, DateTime, ForeignKey, Index,
)
from sqlalchemy.sql import func

from db.database import Base


class ChangeEvent(Base):
    """一条变更事件"""
    __tablename__ = "change_events"

    id = Column(Integer, primary_key=True, index=True)

    # 可空：平台级变更不绑定实例；实例删除后保留事件（历史时间轴不能被清掉）
    instance_id = Column(
        Integer, ForeignKey("db_instances.id", ondelete="SET NULL"), nullable=True, index=True
    )
    instance_name = Column(String(100), nullable=True)   # 冗余，实例改名/删除后仍可读

    source = Column(String(20), nullable=False, index=True)
    title = Column(String(200), nullable=False)

    # 结构化细节（JSON 字符串）：sql / 变更字段 diff / 影响行数 / 备份路径等
    detail = Column(Text, nullable=True)
    # 来源主键，如 workflow#12 / action#7 / backup#3
    trace_id = Column(String(64), nullable=True)

    operator_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    operator_name = Column(String(50), nullable=True)

    occurred_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_change_events_instance_time", "instance_id", "occurred_at"),
        Index("ix_change_events_source_time", "source", "occurred_at"),
    )
