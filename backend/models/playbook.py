"""
Playbook 多步编排数据模型

3 张表：
    playbooks           剧本定义（步骤 JSON：诊断 → 处置 → 等待 → 验证 → 通知）
    playbook_runs       一次执行（绑定告警事件，含跨步骤上下文与当前进度）
    playbook_step_runs  每一步的执行留痕（状态 / 输出 / 错误）

设计要点：
- **步骤用 JSON 存整组，不拆表**。理由与升级策略相同：步骤是「一条完整路径」，
  逐行编辑允许「存到一半的非法组合」进库；整体校验能保证「保存的即能跑的」。
- **执行留痕落表、不落 JSON**。「第几步失败、失败在哪一分钟、当时输出是什么」
  是排查时唯一想查的东西，塞进一个大 JSON 就只能整条读出来肉眼找。
- **上下文（report_id / action_id / verification_id）存 run 上**。步骤之间有依赖：
  处置要用诊断的报告、验证要用处置的动作。把依赖显式记下来，才能回答
  「这个动作是哪次剧本的第几步生成的」；靠「最近一条」猜，并发两跑就错。
- **没有自动回滚**。处置动作（kill_session / create_index / custom_sql）没有反向
  操作可调，标一个 `rollback` 选项只会让人以为「失败会自动恢复」。
  失败策略只提供 stop / continue / abort 三种真实语义。
"""
from sqlalchemy import (
    Column, Integer, String, Boolean, DateTime, Text, ForeignKey, Index,
)
from sqlalchemy.sql import func

from db.database import Base


class Playbook(Base):
    """剧本定义"""
    __tablename__ = "playbooks"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False, unique=True)
    description = Column(Text, nullable=True)

    # 步骤 JSON 数组，形如：
    # [{"type": "diagnose", "title": "先跑初诊"},
    #  {"type": "remediate", "action_index": 0, "auto_submit": true,
    #   "on_fail": "stop"},
    #  {"type": "wait", "seconds": 60},
    #  {"type": "verify", "wait_for_execution": true, "max_wait_minutes": 30},
    #  {"type": "notify", "channel_ids": [1], "note": "剧本执行完毕"}]
    steps = Column(Text, nullable=False, default="[]")

    # 适用实例范围：NULL = 不限；否则是实例 id 的 JSON 数组。
    # 只是「能不能在这台实例上跑」的门槛，不做自动触发匹配。
    instance_ids = Column(Text, nullable=True)

    enabled = Column(Boolean, default=True, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class PlaybookRun(Base):
    """一次剧本执行

    status 取值：
        pending    已创建，等定时器推进
        running    正在跑（步骤之间不停留）
        waiting    卡在等待型步骤（wait / 等处置执行完），下次到期继续
        succeeded  全部步骤完成
        failed     某步失败且策略为 stop
        aborted    某步失败且策略为 abort（后续步骤标 skipped）
        cancelled  人工取消

    为什么不设 `rolling_back`：见文件头「没有自动回滚」。
    """
    __tablename__ = "playbook_runs"

    id = Column(Integer, primary_key=True, index=True)
    playbook_id = Column(Integer, ForeignKey("playbooks.id", ondelete="SET NULL"),
                         nullable=True, index=True)
    # 剧本名快照：剧本改名/删除后，历史执行记录仍能看懂跑的是什么
    playbook_name = Column(String(100), nullable=True)

    event_id = Column(Integer, ForeignKey("alert_events.id", ondelete="SET NULL"),
                      nullable=True, index=True)
    instance_id = Column(Integer, ForeignKey("db_instances.id", ondelete="SET NULL"),
                         nullable=True, index=True)

    status = Column(String(20), nullable=False, default="pending", index=True)
    current_step = Column(Integer, nullable=False, default=0)
    total_steps = Column(Integer, nullable=False, default=0)
    # 下一步到期时刻（仅 waiting 时有值）；到点由定时器续跑
    next_due_at = Column(DateTime, nullable=True, index=True)

    # 跨步骤上下文：{"report_id": 12, "action_id": 7, "verification_id": 3,
    #               "verify_deadline": "2026-12-10 16:30:00"}
    context = Column(Text, nullable=True)

    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    triggered_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    error = Column(Text, nullable=True)

    __table_args__ = (
        Index("ix_playbook_runs_status_due", "status", "next_due_at"),
    )


class PlaybookStepRun(Base):
    """单步执行留痕

    status 取值：pending / running / waiting / done / failed / skipped
    """
    __tablename__ = "playbook_step_runs"

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(Integer, ForeignKey("playbook_runs.id", ondelete="CASCADE"),
                    nullable=False, index=True)
    step_index = Column(Integer, nullable=False)
    step_type = Column(String(20), nullable=False)
    title = Column(String(200), nullable=True)
    status = Column(String(20), nullable=False, default="pending")
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    # 步骤输出 / 依据，JSON 文本（诊断报告 id、动作 id、验证结论、通知渠道数）
    detail = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)

    __table_args__ = (
        Index("ix_playbook_step_runs_run_step", "run_id", "step_index"),
    )
