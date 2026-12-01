from pydantic import BaseModel
from typing import Optional
from datetime import datetime


class WorkflowCreate(BaseModel):
    title: str
    sql_content: str
    instance_id: int
    database_name: str
    description: Optional[str] = None


class WorkflowApprove(BaseModel):
    action: str  # "approve" | "reject"
    comment: Optional[str] = None


class WorkflowResponse(BaseModel):
    id: int
    title: str
    sql_content: str
    sql_type: Optional[str]
    risk_level: str
    instance_id: int
    database_name: str
    estimated_affected_rows: int
    status: str
    applicant_id: int
    applicant_name: Optional[str] = None
    approver_id: Optional[int]
    approver_name: Optional[str] = None
    approve_comment: Optional[str]
    executed_at: Optional[datetime]
    execution_result: Optional[str]
    # 多级审批（2026-12-01）：total_levels=0 表示 2026-12-01 之前的单级老工单
    env: Optional[str] = None
    current_level: Optional[int] = None
    total_levels: Optional[int] = None
    template_id: Optional[int] = None
    created_at: Optional[datetime]
    updated_at: Optional[datetime]

    class Config:
        from_attributes = True


class WorkflowListResponse(BaseModel):
    total: int
    items: list[WorkflowResponse]
