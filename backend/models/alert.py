"""
告警相关数据模型

5 张表：
    alert_rules        告警规则（阈值 + 持续时长 + 级别）
    alert_rule_templates 规则模板（按库类型的默认规则集，无实例维度）
    alert_events       告警事件（pending → firing → ack → resolved 状态机）
    alert_channels     通知渠道（webhook 地址 Fernet 加密存储）
    metric_targets     指标采集清单（开关 / 间隔 / 失败计数）

设计要点：
- 规则与事件分离：规则是"条件"，事件是"某次满足条件的事实"，
  这样同一规则的多次触发历史可追溯，且 ack/resolve 只作用于事件。
- `source` 区分 rule（阈值告警）与 baseline（动态基线异常），
  两类告警共用同一事件表，告警中心只有一个数据源。
- `dedup_key` 唯一索引实现抑制：同一规则同一实例在冷却期内不重复建事件。
- **模板与规则分离**：模板回答「这类库该配哪些告警」，是跨实例的知识；
  规则回答「本实例当前生效什么」。改造前 `alert_rules` 有 0 条，
  告警评估器每 30s 空转一轮 —— 规则链路「能跑但没内容」，
  没有任何报错，也没有任何告警。模板让新实例一键获得一套经过校准的规则。
"""
from sqlalchemy import (
    Column, Integer, String, Boolean, DateTime, Text, Float, ForeignKey, Index,
    UniqueConstraint,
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


class AlertRuleTemplate(Base):
    """告警规则模板：按库类型的默认规则集。

    为什么单独一张表而不是给 `alert_rules.instance_id` 加 NULL：
    规则表有 `instance_id NOT NULL` 的外键约束与 `idx_rule_instance` 索引，
    让同一张表既存「某实例的规则」又存「某库类型的模板」，查询时每个消费者
    都要记得加 `WHERE instance_id IS NOT NULL` —— 漏一次就会把模板当规则去评估
    （评估器取 enabled 规则时不带实例过滤，模板会被当成 instance_id=NULL 的规则
    去查 PromQL，然后静默失败）。分表后两个概念各自干净。

    `metric` 用 TREND_METRICS 的语义名，不是 PromQL —— 与 alert_rules 一致，
    阈值可被前端直接展示和编辑。
    """
    __tablename__ = "alert_rule_templates"

    id = Column(Integer, primary_key=True, index=True)
    db_type = Column(String(20), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    metric = Column(String(50), nullable=False)
    operator = Column(String(5), nullable=False, default="gt")
    threshold = Column(Float, nullable=False)
    for_seconds = Column(Integer, default=0, nullable=False)
    level = Column(String(20), default="warning", nullable=False)
    description = Column(String(255), nullable=True)
    enabled = Column(Boolean, default=True, nullable=False)
    sort_order = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        # 幂等 seed 的锚点：同一库类型下同名模板只有一条，重复 seed 走 update
        UniqueConstraint("db_type", "name", name="uq_alert_tpl_db_name"),
    )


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

    # ── 误报判定（质量看板的数据源，三态）──────────────────────
    # NULL  = 还没人判过（分母之外，绝不当作「真实告警」计入）
    # True  = 误报（噪声）
    # False = 真实告警
    # 为什么不用默认 False：默认值会让「没人看过」的告警显得都判准了，
    # 误报率被系统性压低 —— 这是质量看板最容易骗自己的地方。
    false_positive = Column(Boolean, nullable=True, index=True)
    feedback_note = Column(Text, nullable=True)
    feedback_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    feedback_at = Column(DateTime(timezone=True), nullable=True)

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
