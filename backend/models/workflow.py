from sqlalchemy import (Column, Integer, String, DateTime, Text, Enum, ForeignKey,
                        UniqueConstraint, Index)
from sqlalchemy.sql import func
from db.database import Base
import enum


class WorkflowStatus(str, enum.Enum):
    DRAFT = "DRAFT"
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXECUTING = "EXECUTING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    # 执行中断/超时没回写结果：只有人工 reconcile 能离开，绝不自动重放 SQL
    RESULT_UNKNOWN = "RESULT_UNKNOWN"


class RiskLevel(str, enum.Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class SqlType(str, enum.Enum):
    SELECT = "SELECT"
    INSERT = "INSERT"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
    DROP = "DROP"
    ALTER = "ALTER"
    TRUNCATE = "TRUNCATE"
    OTHER = "OTHER"


class SqlWorkflow(Base):
    """SQL工单审批流"""
    __tablename__ = "sql_workflows"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(255), nullable=False)
    sql_content = Column(Text, nullable=False)
    sql_type = Column(String(20), nullable=True)
    risk_level = Column(String(20), default="LOW")
    instance_id = Column(Integer, ForeignKey("db_instances.id"), nullable=False)
    database_name = Column(String(100), nullable=False)
    estimated_affected_rows = Column(Integer, default=0)
    status = Column(String(20), default="DRAFT")

    # 申请人
    applicant_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    # 审批人（单级时代的字段，多级上线后仅记录「最后一位批准人」用于列表展示，
    # 真正的逐级结论在 workflow_approvals 里）
    approver_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    approve_comment = Column(Text, nullable=True)

    # ── 多级审批（2026-12-01）────────────────────────────────────────────
    # approval_plan 是施工单那一刻的**快照**：级数、每级模式、每级名单。
    # 模板随后怎么改都不影响这张在途工单 —— 否则管理员调一下模板，
    # 正在等签的工单会突然多出一级或换掉审批人，签过的意见就悬空了。
    approval_plan = Column(Text, nullable=True)      # JSON
    current_level = Column(Integer, default=1)       # 当前待签级（从 1 起）
    total_levels = Column(Integer, default=0)        # 快照里的总级数
    template_id = Column(Integer, nullable=True)     # 用了哪个模板（NULL=默认规则）
    env = Column(String(20), nullable=True)          # 目标实例环境快照

    # 执行信息
    executed_at = Column(DateTime(timezone=True), nullable=True)
    execution_result = Column(Text, nullable=True)
    # 审批时内容指纹 sha256(sql_content \x00 instance_id \x00 database_name)，
    # 执行前复核；老工单 NULL = 不校验（当年批准的内容已无法还原）。
    sql_hash = Column(String(64), nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class WorkflowExecutionAttempt(Base):
    """工单执行尝试：每次真正开始执行前先落一条 running，再调用执行器。

    为什么先落库再执行：进程崩溃/被杀时，否则数据库里只看到「EXECUTING」，
    分不清「SQL 到底跑没跑」。有这条记录，超时扫描才能把它和工单一起转成
    RESULT_UNKNOWN 并等人工核对，而不是自动重放一遍。
    """
    __tablename__ = "workflow_execution_attempts"
    __table_args__ = (
        UniqueConstraint("workflow_id", "attempt_no", name="uq_workflow_attempt_no"),
        Index("ix_workflow_attempts_outcome_started", "outcome", "started_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    workflow_id = Column(Integer, ForeignKey("sql_workflows.id"), nullable=False, index=True)
    attempt_no = Column(Integer, nullable=False)
    executor_id = Column(Integer, nullable=False)
    sql_hash = Column(String(64), nullable=False)
    started_at = Column(DateTime, nullable=False)
    finished_at = Column(DateTime, nullable=True)
    outcome = Column(String(20), nullable=False, default="running")
    affected_rows = Column(Integer, default=0)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class InstanceExecutionLease(Base):
    """单实例执行租约：同一实例同一时刻只允许一张工单在执行。

    instance_id 作主键保证「一实例一行」；抢占用 INSERT IGNORE + 条件 UPDATE
    原子完成，不依赖先查后改。TTL + 执行心跳兜底进程崩溃。
    RESULT_UNKNOWN 期间租约保留，直到人工 reconcile 才释放。
    """
    __tablename__ = "instance_execution_leases"

    instance_id = Column(Integer, primary_key=True)
    lease_token = Column(String(64), nullable=False)
    workflow_id = Column(Integer, nullable=False)
    owner_user_id = Column(Integer, nullable=False)
    acquired_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=True)
