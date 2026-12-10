"""
值班排班与告警升级数据模型

4 张表：
    oncall_schedules      值班排班（成员轮转顺序 + 轮转周期 + 实例范围）
    oncall_overrides      临时顶班（出差/请假时覆盖轮转结果）
    escalation_policies   升级策略（步骤 JSON：延迟多久、这次找谁）
    alert_escalation_logs 升级留痕（每次尝试的结果，含未送达与跳过）

设计要点：
- **轮转只存「顺序」，不存「谁哪天值班」**。把未来 365 天的班次全部物化成行，
  等于每次有人调整顺序都要重排历史；而值班表的本质是「第 N 个周期第 k 个人」，
  一个除法就能算出来，且永远与当前成员表一致。
- **顶班（override）是独立的表，不是排班里的一行**。轮转是规则，顶班是例外：
  例外有起止时间、有原因、会过期。混进 members 数组里，过期了就没人知道该删。
- **升级策略的步骤用 JSON 存整组**，因为步骤必须整体校验（延迟单调不减、
  目标类型合法），逐行编辑会让「保存到一半的非法组合」进库。渠道 id 沿用
  alert_rules.channel_ids 的 JSON 存法，保持同一套解析函数。
- **升级状态的判定依据是「绝对时刻」而不是「上一级 + 间隔」**。每级都按
  started_at + delay 计算到期时刻，所以服务停机再恢复后只需要算「现在应该
  处于第几级」，不需要累加，也不会因为一轮延迟 30 秒而让后面每一级都漂移。
"""
from sqlalchemy import (
    Column, Integer, String, Boolean, DateTime, Text, ForeignKey, Index,
)

from db.database import Base
from sqlalchemy.sql import func


class OncallSchedule(Base):
    """值班排班（一条 = 一组成员 + 一种轮转方式）"""
    __tablename__ = "oncall_schedules"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False, unique=True)
    description = Column(Text, nullable=True)

    # 生效范围：NULL = 全部实例；否则是实例 id 的 JSON 数组。
    # 「实例专属排班优先于全局排班」——只在某个集群上值班的人，
    # 不该被全局排班的轮转结果盖掉。
    instance_ids = Column(Text, nullable=True)

    # daily = 每天交接一次；weekly = 每周交接一次。
    # 不提供「每 8 小时三班倒」：那需要班次模板 + 工作日历，
    # 半成品实现只会算错班次还让人以为配好了。
    rotation = Column(String(10), nullable=False, default="daily")
    # 第一班的开始时刻（含交接时刻本身属于新班次），后续班次由周期递推
    anchor_at = Column(DateTime, nullable=False)
    # 成员用户 id 的 JSON 数组，**顺序即轮转顺序**
    members = Column(Text, nullable=False)

    enabled = Column(Boolean, default=True, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        Index("ix_oncall_schedules_enabled", "enabled"),
    )


class OncallOverride(Base):
    """临时顶班：在 [start_at, end_at) 内由 user_id 代替轮转结果"""
    __tablename__ = "oncall_overrides"

    id = Column(Integer, primary_key=True, index=True)
    schedule_id = Column(Integer, ForeignKey("oncall_schedules.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    start_at = Column(DateTime, nullable=False)
    end_at = Column(DateTime, nullable=False)
    reason = Column(String(255), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_oncall_overrides_window", "schedule_id", "start_at", "end_at"),
    )


class EscalationPolicy(Base):
    """升级策略（steps 为 JSON 数组，整体校验）"""
    __tablename__ = "escalation_policies"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    # 形如：
    # [{"delay_minutes": 0, "target_type": "oncall", "schedule_id": null,
    #   "user_ids": [], "channel_ids": [1], "note": "先找值班人"},
    #  {"delay_minutes": 15, "target_type": "users", "user_ids": [2],
    #   "channel_ids": [1], "note": "值班人未响应，找组长"}]
    steps = Column(Text, nullable=False, default="[]")
    enabled = Column(Boolean, default=True, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class AlertEscalationLog(Base):
    """升级留痕：每一次「尝试通知某一级」都留一行，包括没送到的那些

    outcome 取值：
        sent               已推送（notified_channels = 成功渠道数，>=1）
        send_failed        有渠道但全部投递失败（网络 / token 失效）
        no_channel         目标解析到了，但没有可用的通知渠道
        duplicate_target   与上一级是同一批人，跳过不重复打扰（仍记一行）
        unresolved_target  目标解析不到人（排班未开始 / 成员已停用 / 排班不存在）
        missed             服务停机期间错过的级别：**不补发**，只记事实
    为什么不把 missed 也发出去：值班人停机两小时后一次收到 4 条同一故障的
    重复内容，等于把「升级」变成了刷屏；真正该收到的是「现在这一级」。
    """
    __tablename__ = "alert_escalation_logs"

    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(Integer, ForeignKey("alert_events.id", ondelete="CASCADE"),
                      nullable=False, index=True)
    policy_id = Column(Integer, ForeignKey("escalation_policies.id", ondelete="SET NULL"),
                       nullable=True)
    step_index = Column(Integer, nullable=False)
    target_type = Column(String(20), nullable=True)      # oncall / users / channel / manual
    # 「谁」的可读快照：用户名拼接或渠道名拼接。策略/排班/用户改名删号后仍能复盘
    target_label = Column(String(255), nullable=True)
    outcome = Column(String(30), nullable=False)
    notified_channels = Column(Integer, default=0, nullable=False)
    note = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
