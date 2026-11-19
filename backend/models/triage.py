"""
告警自动初诊（Step 27）

1 张表：alert_triage_reports

定位
----
到 Step 26 为止，诊断仍然是**被动**的：用户点「诊断」才有结论。告警夜里两点了，
值班人得先看到通知、再打开页面、再点一下，才有东西可看。Data Agent 和聊天机器人的
分水岭就在这里 —— 告警落地的那一刻，证据应该已经开始收集了。

这一步把链路反过来：`alert_events` 一旦进入 firing，后台 worker 在 30 秒内
自己跑一次 RCA，产出一份「初诊报告」挂到告警上。

设计要点
--------
1. **轮询而不是事件钩子**：告警有 4 个产生点（规则评估 / 基线检测 / SLO / 风暴合并），
   在每个点都插一次调用，早晚会漏一个（新增第 5 个产生点时没人记得改）。
   改成扫「已 firing 但还没有初诊记录的事件」，天然覆盖所有来源，还顺带解决了
   「后端重启期间触发的告警没人管」。
2. **`event_id` 唯一**：一张告警只允许一份初诊，靠数据库唯一键兜底，
   不靠内存去重（多 worker 下内存去重等于没有）。
3. **必须留痕，且必须能失败**：`status` 有 `pending/running/done/failed/skipped`。
   失败写 `error`，不重试、不静默 —— 初诊是辅助信息，绝不能因为跑挂了让告警链路
   一起挂，但也不能让用户以为「没初诊就是没问题」。
4. **结论不依赖 LLM**：`summarize()` 是确定性规则拼装（最可疑项 + 证据计数 +
   历史案例 + 建议动作）。没有 LLM 也必须能出初诊，否则「本机没配模型 = 功能不可用」。
"""
from sqlalchemy import (
    JSON, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text,
)
from sqlalchemy.sql import func

from db.database import Base


class AlertTriageReport(Base):
    """一条告警的初诊报告（一张告警最多一条）"""
    __tablename__ = "alert_triage_reports"

    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(
        Integer, ForeignKey("alert_events.id", ondelete="CASCADE"),
        nullable=False, unique=True,
    )
    instance_id = Column(
        Integer, ForeignKey("db_instances.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )

    # 事件快照：告警可能被改状态甚至清理，初诊要有自己的上下文
    instance_name = Column(String(100))
    rule_name = Column(String(100))
    metric = Column(String(50), nullable=False)
    level = Column(String(20), nullable=False, default="warning")
    event_source = Column(String(20))          # rule / anomaly / slo / topology
    trigger = Column(String(10), nullable=False, default="auto")  # auto / manual

    status = Column(String(16), nullable=False, default="pending", index=True)
    headline = Column(String(200))             # 一句话结论（列表直接展示）
    conclusion = Column(Text)                  # RCA 原文结论
    confidence = Column(Float, default=0.0)    # 由最可疑项分数折算，0~1

    suspects = Column(JSON)                    # 最可疑 Top3（RCA 原结构裁剪）
    evidence = Column(JSON)                    # 各证据源命中计数
    similar_cases = Column(JSON)               # 召回的历史案例（最多 2 条）
    suggestions = Column(JSON)                 # 建议动作（只给建议，不自动执行）

    window_minutes = Column(Integer, default=30)
    elapsed_ms = Column(Integer)
    error = Column(Text)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    started_at = Column(DateTime(timezone=True))
    finished_at = Column(DateTime(timezone=True))
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        Index("ix_triage_instance_created", "instance_id", "created_at"),
        Index("ix_triage_status_created", "status", "created_at"),
    )
