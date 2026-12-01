from sqlalchemy import Column, Integer, String, DateTime, Text, Enum, ForeignKey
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

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
