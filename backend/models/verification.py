"""
处置后验证（Step 28）

1 张表：ai_action_verifications

问题
----
P3 的处置链路到「执行成功」就结束了。可「执行成功」只说明 SQL 没报错，
不说明问题解决了：

- `KILL` 掉了长事务，锁等待可能 30 秒后又被新事务堵回来；
- 加了索引，慢查询可能只降了一半；
- 更糟的情况是动作本身把指标推得更高，而系统照样记一个 `succeeded`。

于是案例库里沉淀的「上次怎么修好的」全靠人的记忆，而这正是 Step 26 的
置信度一直停在 0.5 的原因 —— **没有任何机器产生的『有效 / 无效』证据**。

这一步补上闭环：动作执行成功 → 到点自动回采同一指标 → 对比执行前基线 →
判定「有效 / 无效 / 恶化 / 无法归因」，无效或恶化时给出回滚提示。

设计要点
--------
1. **一条动作一条验证**（`action_id` 唯一）：重查走「重新采样」而不是插新行，
   避免一个动作反复验证产生几十条互相矛盾的结论。
2. **必须能被判成「无法归因」**：如果执行前指标本来就在阈值内（或者已经自己
   回落了），事后变好不能算到这次处置头上。给不出结论比给出错结论更有价值。
3. **缺数据不等于有效**：`skipped`（该动作没有可量化指标）和 `inconclusive`
   （有指标但没数据/噪声内）都是**可见的**状态，不塞进 effective 里凑数。
4. **VM 抖动不烧掉验证**：采样失败按 `attempts` 延迟重试（上限 3 次），
   采不到数据才判 failed，且一定写 `error`。
"""
from sqlalchemy import (
    Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text,
)
from sqlalchemy.sql import func

from db.database import Base


class ActionVerification(Base):
    """一条处置动作的处置后验证（一动作一条）"""
    __tablename__ = "ai_action_verifications"

    id = Column(Integer, primary_key=True, index=True)
    action_id = Column(
        Integer, ForeignKey("ai_remediation_actions.id", ondelete="CASCADE"),
        nullable=False, unique=True,
    )
    instance_id = Column(
        Integer, ForeignKey("db_instances.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )

    # 动作快照：动作被改状态或删除时，验证记录仍要能独立阅读
    instance_name = Column(String(100))
    action_type = Column(String(40))
    action_title = Column(String(200))

    metric = Column(String(50))                # 语义指标名（TREND_METRICS 的 key）
    metric_title = Column(String(100))         # 中文名，界面直接展示
    direction = Column(String(16), default="lower_better")  # lower_better / higher_better
    threshold = Column(Float)                  # 触发告警时的阈值（可空：只做相对判定）

    baseline_value = Column(Float)             # 执行前基线（窗口均值）
    baseline_from = Column(DateTime(timezone=True))
    baseline_to = Column(DateTime(timezone=True))
    after_value = Column(Float)                # 执行后回采（窗口均值）
    after_from = Column(DateTime(timezone=True))
    after_to = Column(DateTime(timezone=True))
    delta_pct = Column(Float)                  # (after-before)/|before|*100

    # pending / done / failed / skipped
    status = Column(String(16), nullable=False, default="pending", index=True)
    # effective / ineffective / worsened / inconclusive（status=done 时才有值）
    verdict = Column(String(16), index=True)
    rollback_suggested = Column(Boolean, default=False, nullable=False)
    note = Column(Text)                        # 人话解释：为什么判成这个结论

    check_after_minutes = Column(Integer, default=5)
    due_at = Column(DateTime(timezone=True), index=True)
    attempts = Column(Integer, default=0, nullable=False)
    sampled_at = Column(DateTime(timezone=True))

    # 与案例库的联动（人工确认后回写，不自动改知识库权重）
    case_id = Column(Integer, ForeignKey("incident_cases.id", ondelete="SET NULL"))
    case_feedback_at = Column(DateTime(timezone=True))

    error = Column(Text)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    finished_at = Column(DateTime(timezone=True))
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        Index("ix_verify_instance_created", "instance_id", "created_at"),
        Index("ix_verify_status_due", "status", "due_at"),
        Index("ix_verify_verdict_created", "verdict", "created_at"),
    )
