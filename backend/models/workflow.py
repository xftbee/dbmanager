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
    # 审批人
    approver_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    approve_comment = Column(Text, nullable=True)

    # 执行信息
    executed_at = Column(DateTime(timezone=True), nullable=True)
    execution_result = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
