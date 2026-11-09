"""
告警相关数据模型

4 张表：
    alert_rules      告警规则（阈值 + 持续时长 + 级别）
    alert_events     告警事件（pending → firing → ack → resolved 状态机）
    alert_channels   通知渠道（webhook 地址 Fernet 加密存储）
    metric_targets   指标采集清单（开关 / 间隔 / 失败计数）

设计要点：
- 规则与事件分离：规则是"条件"，事件是"某次满足条件的事实"，
  这样同一规则的多次触发历史可追溯，且 ack/resolve 只作用于事件。
- `source` 区分 rule（阈值告警）与 baseline（动态基线异常），
  两类告警共用同一事件表，告警中心只有一个数据源。
- `dedup_key` 唯一索引实现抑制：同一规则同一实例在冷却期内不重复建事件。
"""
from sqlalchemy import (
    Column, Integer, String, Boolean, DateTime, Text, Float, ForeignKey, Index,
)
from sqlalchemy.sql import func
from db.database import Base


class AlertRule(Base):
    """告警规则"""
    __tablename__ = "alert_rules"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    instance_id = Column(Integer, ForeignKey("db_instances.id", ondelete="CASCADE"), nullable=False)

    # 指标语义名，与 services/vm_client.py 的 TREND_METRICS 保持一致
    metric = Column(String(50), nullable=False)
    operator = Column(String(5), nullable=False, default="gt")   # gt/gte/lt/lte/eq
    threshold = Column(Float, nullable=False)

    # 持续满足 N 秒才转 firing（避免瞬时抖动误报）；0 = 立即触发
    for_seconds = Column(Integer, default=0, nullable=False)
    level = Column(String(20), default="warning", nullable=False)  # critical/warning/info
    enabled = Column(Boolean, default=True, nullable=False)

    # 通知渠道 id 列表（JSON 数组字符串，如 "[1,2]"）
    channel_ids = Column(Text, default="[]")
    # 冷却期内同 dedup_key 不重复触发
    cooldown_minutes = Column(Integer, default=30, nullable=False)

    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class AlertEvent(Base):
    """告警事件（一次触发 = 一条事件）"""
    __tablename__ = "alert_events"

    id = Column(Integer, primary_key=True, index=True)
    rule_id = Column(Integer, ForeignKey("alert_rules.id", ondelete="SET NULL"), nullable=True)
    rule_name = Column(String(100), nullable=True)          # 冗余存储，规则删除后仍可读
    instance_id = Column(Integer, ForeignKey("db_instances.id", ondelete="CASCADE"), nullable=False)
    instance_name = Column(String(100), nullable=True)

    metric = Column(String(50), nullable=False)
    metric_value = Column(Float, nullable=True)
    threshold = Column(Float, nullable=True)
    level = Column(String(20), nullable=False, default="warning")
    message = Column(Text, nullable=True)

    # pending → firing → ack → resolved
    status = Column(String(20), default="pending", nullable=False, index=True)
    # rule = 阈值告警；baseline = 动态基线异常
    source = Column(String(20), default="rule", nullable=False)
    # rule_id:instance_id[:metric]，唯一索引 + 冷却期实现抑制
    dedup_key = Column(String(120), nullable=False)

    fired_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    # 首次满足条件的时间，用于 for_seconds 判定
    first_hit_at = Column(DateTime(timezone=True), nullable=True)
    acked_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    acked_at = Column(DateTime(timezone=True), nullable=True)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    notified = Column(Boolean, default=False, nullable=False)

    __table_args__ = (
        Index("ix_alert_events_dedup_status", "dedup_key", "status"),
    )


class AlertChannel(Base):
    """通知渠道"""
    __tablename__ = "alert_channels"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(50), nullable=False)
    # feishu / wecom / dingtalk / generic（统一走 Webhook 协议，只是消息体格式不同）
    channel_type = Column(String(20), default="generic", nullable=False)
    # Webhook 地址加密存储：URL 本身即凭据（含 key），明文入库属高危
    url_encrypted = Column(Text, nullable=False)
    # 自定义请求头（JSON，加密存储）
    headers_encrypted = Column(Text, nullable=True)
    enabled = Column(Boolean, default=True, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class MetricTarget(Base):
    """指标采集清单：控制哪些实例被采集、采集间隔、失败退避"""
    __tablename__ = "metric_targets"

    id = Column(Integer, primary_key=True, index=True)
    instance_id = Column(Integer, ForeignKey("db_instances.id", ondelete="CASCADE"),
                         nullable=False, unique=True)
    enabled = Column(Boolean, default=True, nullable=False)
    interval_seconds = Column(Integer, default=15, nullable=False)
    last_scrape_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)
    # 连续失败次数，达到阈值自动禁用（禁止死循环重试）
    consecutive_failures = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
