from sqlalchemy import Column, Integer, String, DateTime, Text, Boolean, ForeignKey
from sqlalchemy.sql import func
from db.database import Base


class AlertRule(Base):
    """告警规则"""
    __tablename__ = "alert_rules"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    instance_id = Column(Integer, ForeignKey("db_instances.id"), nullable=False)
    metric = Column(String(50), nullable=False)       # 连接数使用率 / 慢查询数 / 锁等待 / 磁盘使用率 / ...
    operator = Column(String(10), nullable=False)     # gt / lt / eq / gte / lte
    threshold = Column(String(50), nullable=False)   # 数值或百分比
    severity = Column(String(20), default="warning")  # critical / warning / info
    enabled = Column(Integer, default=1)             # 0=禁用, 1=启用
    channels = Column(String(200), default="")       # 逗号分隔: email,feishu,webhook
    cooldown_minutes = Column(Integer, default=30)   # 告警冷却时间（分钟）
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class AlertChannel(Base):
    """告警渠道配置"""
    __tablename__ = "alert_channels"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(50), nullable=False)         # 渠道名称
    channel_type = Column(String(20), nullable=False) # email / feishu / webhook
    config = Column(Text, nullable=False)            # JSON配置，如 {"webhook_url": "..."}
    enabled = Column(Integer, default=1)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class AlertHistory(Base):
    """告警触发历史"""
    __tablename__ = "alert_history"

    id = Column(Integer, primary_key=True, index=True)
    rule_id = Column(Integer, ForeignKey("alert_rules.id"), nullable=False)
    rule_name = Column(String(100), nullable=False)
    instance_id = Column(Integer, ForeignKey("db_instances.id"), nullable=False)
    metric = Column(String(50), nullable=False)
    current_value = Column(String(50), nullable=False)
    threshold = Column(String(50), nullable=False)
    severity = Column(String(20), nullable=False)
    message = Column(Text, nullable=True)
    status = Column(String(20), default="firing")  # firing / resolved
    fired_at = Column(DateTime(timezone=True), server_default=func.now())
    resolved_at = Column(DateTime(timezone=True), nullable=True)
