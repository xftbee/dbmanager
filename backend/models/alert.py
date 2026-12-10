"""
告警相关数据模型

6 张表：
    alert_rules        告警规则（阈值 + 持续时长 + 级别）
    alert_rule_templates 规则模板（按库类型的默认规则集，无实例维度）
    alert_events       告警事件（pending → firing → ack → resolved 状态机）
    alert_channels     通知渠道（webhook 地址 Fernet 加密存储）
    metric_targets     指标采集清单（开关 / 间隔 / 失败计数）
    maintenance_windows 维护窗口（计划内静默：不通知，但事件照常落库）

排班与升级在 models/oncall.py（oncall_schedules / oncall_overrides /
escalation_policies / alert_escalation_logs）。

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
    Column, Integer, String, Boolean, DateTime, Date, Text, Float, ForeignKey, Index,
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
    # 升级策略（NULL = 不升级）。策略是「多久没人理就叫下一个人」，
    # 与 channel_ids 是两件事：前者管「叫谁」，后者管「从哪个渠道叫」。
    escalation_policy_id = Column(Integer, ForeignKey("escalation_policies.id", ondelete="SET NULL"),
                                  nullable=True)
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

    # ── 维护窗口静默 ────────────────────────────────────────────
    # 事件照常落库（事后能复盘「维护期间到底报了什么」），只是不发通知。
    # 与 false_positive 相反，这里**应当**给默认值 False：沉默是默认事实，
    # 老事件确实没被任何窗口静默过。补发后保持 True 不动（记录「曾经被静默」），
    # 靠 notified 区分「已补发」—— 两个字段组合出三种状态，不需要再加列。
    silenced = Column(Boolean, default=False, nullable=False, index=True)
    silence_window_id = Column(Integer, ForeignKey("maintenance_windows.id", ondelete="SET NULL"),
                               nullable=True)
    # 窗口名的快照：窗口被删掉后，这条事件仍然能说清「当时被哪个窗口压住了」
    silence_reason = Column(String(255), nullable=True)

    # ── 升级（值班人没响应就叫下一级）────────────────────────────
    # 策略在事件创建时**快照到事件上**：之后规则改了策略，这条正在升级的
    # 事件仍按当时的配置走完，不会中途换一套步骤。
    escalation_policy_id = Column(Integer, ForeignKey("escalation_policies.id", ondelete="SET NULL"),
                                  nullable=True)
    # 已执行到的步骤下标（0 = 一步都还没发）
    escalation_step = Column(Integer, default=0, nullable=False)
    # 下一步的到期时刻（绝对时刻，= started_at + steps[i].delay_minutes）
    escalation_due_at = Column(DateTime, nullable=True, index=True)
    # 升级的时间基准：正常事件 = fired_at；静默后补发的事件 = 补发时刻。
    # 单独存一列是为了「窗口结束后才真正通知到人」这件事不把前几级的
    # 延迟白白消耗掉。
    escalation_started_at = Column(DateTime, nullable=True)
    # running / done / exhausted / stopped_ack / stopped_resolved / stopped_silenced
    escalation_state = Column(String(20), nullable=True, index=True)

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


class MaintenanceWindow(Base):
    """维护窗口：计划内变更期间（升级 / 迁库 / 主从切换 / 批量 DDL）静默告警。

    为什么单独一张表而不是给 `alert_rules` 加 `muted_until`
    ------------------------------------------------------
    静默的本质是「一段时间 + 一批对象 + 一个理由」，它的生命周期独立于规则：
    一次机房搬迁会同时压住几十条规则、多个实例，也可能只是「全实例 warning 都别吵」。
    挂在规则上就要逐条改、逐条恢复，漏一条就永远静默（比告警本身更危险）。

    为什么不复用 `alert_channels.enabled`
    ------------------------------------
    渠道开关是全局的，一关全静音；而维护窗口必须能只压住某几个实例的某几类指标，
    并且**默认不压 critical** —— 维护期间真炸了仍然要找得到人。

    时间语义
    --------
    `start_at` / `end_at` 是**本地朴素时间**，与 alert_events 一致（MySQL DATETIME
    无时区，写 UTC 会让窗口比预期早 8 小时生效且没人发现）。
    重复窗口（daily / weekly）复用 `start_at`~`end_at` 的**时刻与时长**，
    并以 `start_at` 所在日期为最早一次，`recur_until` 为最晚一天（含当天）。
    重复窗口不允许跨零点：跨零点 + 每日重复会得到连续不断的一条窗口，
    「每天维护 2 小时」会退化成「永远静默」，所以创建时直接拒绝。
    """
    __tablename__ = "maintenance_windows"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    # 变更单号 / 变更内容。人能看懂的理由比时间范围更重要，事后复盘全靠它
    reason = Column(Text, nullable=True)

    # 作用范围（JSON 数组）。NULL 或 [] = 全部实例，仅 admin 可创建这种窗口
    instance_ids = Column(Text, nullable=True)
    # NULL 或 [] = 全部指标
    metrics = Column(Text, nullable=True)
    # NULL = 默认 ["warning","info"]（不静默 critical）
    levels = Column(Text, nullable=True)

    start_at = Column(DateTime, nullable=False, index=True)
    end_at = Column(DateTime, nullable=False)

    recurrence = Column(String(10), default="none", nullable=False)  # none/daily/weekly
    recur_weekday = Column(Integer, nullable=True)                   # 0=周一 … 6=周日（weekly 必填）
    recur_until = Column(Date, nullable=True)                        # 重复截止日期（含）

    enabled = Column(Boolean, default=True, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        Index("ix_maintenance_windows_start_end", "start_at", "end_at"),
    )
