"""
AI / AIOps 数据模型（P2 诊断层 + P3 处置层）

6 张表
------
ai_conversations        AI 会话（跨设备可续，含场景与实例绑定）
ai_messages             会话消息（含工具调用轨迹，便于回放诊断过程）
ai_diagnosis_reports    诊断报告（Agent 多步工具调用的结构化结论）
ai_remediation_actions  处置动作（建议 → 审批 → 执行 → 审计 的状态机）
ai_inspection_reports   AI 巡检报告（每日定时生成，Markdown 落库）
chatops_users           ChatOps 身份绑定（平台 open_id → 平台用户）

设计要点
--------
1. 会话与报告分离：会话是"对话流水"，报告是"可复核的结论"。
   同一会话可产出多份报告（多轮追问），报告独立可查、可引用、可下钻。
2. 处置动作必须经过 `status` 状态机，任何执行动作都要留 `approved_by` +
   `executed_at` + `result`，与 audit_logs 双向可查。
3. 所有 Text 字段存 JSON 字符串（MySQL 5.7 JSON 类型对中文与超长字段不友好，
   且本层只需读取不需索引 JSON 内部字段）。
"""
from sqlalchemy import (
    Column, Integer, String, Boolean, Float, DateTime, Text, ForeignKey, Index,
)
from sqlalchemy.sql import func
from db.database import Base


class AIConversation(Base):
    """AI 会话"""
    __tablename__ = "ai_conversations"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(200), nullable=False, default="新会话")
    # 场景：sql（NL2SQL） / diagnose（诊断） / chatops（机器人） / nlsql
    scene = Column(String(20), nullable=False, default="sql", index=True)
    instance_id = Column(Integer, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)

    message_count = Column(Integer, default=0, nullable=False)
    # 上下文压缩用：超长会话把早期消息蒸馏成摘要
    summary = Column(Text, nullable=True)
    pinned = Column(Boolean, default=False, nullable=False)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_ai_conv_user_scene", "created_by", "scene"),
    )


class AIMessage(Base):
    """会话消息"""
    __tablename__ = "ai_messages"

    id = Column(Integer, primary_key=True, index=True)
    conversation_id = Column(
        Integer, ForeignKey("ai_conversations.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    # user / assistant / tool / system
    role = Column(String(20), nullable=False)
    content = Column(Text, nullable=True)

    # 工具调用轨迹：assistant 侧存 [{"name":..., "arguments":{...}}]
    tool_calls = Column(Text, nullable=True)
    tool_name = Column(String(80), nullable=True)
    tool_args = Column(Text, nullable=True)
    tool_result = Column(Text, nullable=True)

    tokens = Column(Integer, default=0)
    latency_ms = Column(Integer, default=0)
    model = Column(String(80), nullable=True)
    error = Column(String(500), nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)


class AIDiagnosisReport(Base):
    """诊断报告"""
    __tablename__ = "ai_diagnosis_reports"

    id = Column(Integer, primary_key=True, index=True)
    instance_id = Column(Integer, nullable=True, index=True)
    conversation_id = Column(Integer, nullable=True)

    question = Column(Text, nullable=False)          # 用户原始问题
    summary = Column(Text, nullable=True)            # 一句话结论
    root_causes = Column(Text, nullable=True)        # JSON: [{cause, confidence, evidence[]}]
    evidence = Column(Text, nullable=True)           # JSON: [{source, detail}]
    actions = Column(Text, nullable=True)            # JSON: [{title, action_type, command, risk}]
    timeline = Column(Text, nullable=True)           # JSON: [{ts, event}]

    level = Column(String(20), default="info")       # critical/warning/info
    confidence = Column(Float, default=0.0)
    model = Column(String(80), nullable=True)
    steps = Column(Integer, default=0)               # 工具调用轮数
    tool_calls_count = Column(Integer, default=0)
    duration_ms = Column(Integer, default=0)

    # completed / partial（工具调用上限）/ failed
    status = Column(String(20), default="completed", nullable=False)
    error = Column(String(500), nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)

    __table_args__ = (
        Index("ix_ai_diag_instance_time", "instance_id", "created_at"),
    )


class AIRemediationAction(Base):
    """处置动作"""
    __tablename__ = "ai_remediation_actions"

    id = Column(Integer, primary_key=True, index=True)
    report_id = Column(Integer, nullable=True, index=True)
    instance_id = Column(Integer, nullable=False, index=True)

    title = Column(String(200), nullable=False)
    # kill_session / create_index / analyze_table / update_param / custom_sql / collect_stats
    action_type = Column(String(40), nullable=False, index=True)
    risk_level = Column(String(20), default="medium", nullable=False)  # low/medium/high/critical
    command = Column(Text, nullable=True)      # 实际执行的 SQL 或参数片段
    params = Column(Text, nullable=True)       # JSON 结构化参数
    rationale = Column(Text, nullable=True)    # 为什么要做这件事

    # suggested → pending_approval → approved → executing → succeeded/failed
    #                              ↘ rejected              ↘ skipped
    status = Column(String(30), default="suggested", nullable=False, index=True)
    workflow_id = Column(Integer, nullable=True, index=True)
    approved_by = Column(Integer, nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    executed_at = Column(DateTime(timezone=True), nullable=True)
    result = Column(Text, nullable=True)
    error = Column(String(500), nullable=True)

    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)


class AIInspectionReport(Base):
    """AI 巡检报告"""
    __tablename__ = "ai_inspection_reports"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(200), nullable=False)
    # daily（每日定时） / manual（手动触发）
    trigger_type = Column(String(20), default="daily", nullable=False)
    scope = Column(String(100), default="all")     # all 或 instance:<id>
    instance_id = Column(Integer, nullable=True, index=True)

    period_start = Column(DateTime(timezone=True), nullable=True)
    period_end = Column(DateTime(timezone=True), nullable=True)

    score = Column(Float, nullable=True)           # 整体健康分（加权平均）
    level = Column(String(20), default="good")     # good/warn/critical
    stats = Column(Text, nullable=True)            # JSON: 各项汇总数字
    content = Column(Text, nullable=True)          # Markdown 正文

    status = Column(String(20), default="completed", nullable=False)
    error = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)


class ChatOpsUser(Base):
    """ChatOps 身份绑定"""
    __tablename__ = "chatops_users"

    id = Column(Integer, primary_key=True, index=True)
    platform = Column(String(20), nullable=False, default="feishu")  # feishu/wecom/dingtalk
    open_id = Column(String(120), nullable=False, index=True)
    display_name = Column(String(120), nullable=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)
    last_active_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_chatops_platform_openid", "platform", "open_id", unique=True),
    )


class ChatOpsConfirmation(Base):
    """ChatOps 工单审批/驳回的二次确认记录（issue #14）。

    两步确认要跨请求保持状态，落库而不是放进程内 dict —— 多 worker 下
    「第一步记在 A 进程、第二步落到 B 进程」会让确认永远失效。单次使用靠
    `UPDATE ... WHERE status='pending'` 的原子占坑，并发确认只会有一次成功。
    """
    __tablename__ = "chatops_confirmations"

    id = Column(Integer, primary_key=True, index=True)
    platform = Column(String(20), nullable=False, default="feishu")
    open_id = Column(String(120), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    action = Column(String(20), nullable=False)          # approve / reject
    workflow_id = Column(Integer, nullable=False, index=True)
    comment = Column(Text, nullable=True)
    status = Column(String(20), nullable=False, default="pending", index=True)
    # pending / consumed / cancelled / expired
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=False)
    consumed_at = Column(DateTime(timezone=True), nullable=True)
