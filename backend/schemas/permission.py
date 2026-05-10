from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime


class PermissionCreate(BaseModel):
    """权限申请创建"""
    instance_id: int
    databases: List[str]  # 申请的数据库列表
    permission_type: str = "read"  # read, write, admin
    reason: Optional[str] = None


class PermissionUpdate(BaseModel):
    """权限审批"""
    status: str  # approved, rejected
    reject_reason: Optional[str] = None


class PermissionResponse(BaseModel):
    """权限申请响应"""
    id: int
    user_id: int
    instance_id: int
    databases: str  # JSON string
    permission_type: str
    reason: Optional[str] = None
    status: str
    approved_by: Optional[int] = None
    approved_at: Optional[datetime] = None
    reject_reason: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime] = None
    
    # 关联信息
    username: Optional[str] = None
    instance_name: Optional[str] = None
    
    class Config:
        from_attributes = True


class UserAccessResponse(BaseModel):
    """用户访问权限响应"""
    id: int
    user_id: int
    instance_id: int
    databases: str  # JSON string
    permission_type: str
    granted_by: int
    granted_at: datetime
    expires_at: Optional[datetime] = None
    
    instance_name: Optional[str] = None
    
    class Config:
        from_attributes = True
