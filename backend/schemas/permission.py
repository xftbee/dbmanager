from pydantic import BaseModel
from typing import Any, Optional, List
from datetime import datetime


class PermissionCreate(BaseModel):
    """权限申请创建"""
    instance_id: int
    databases: List[str]  # 申请的数据库列表
    permission_type: str = "read"  # read, write, admin
    reason: Optional[str] = None
    # 表级/列级范围。三种写法：
    #   None                       库级（全表全列）
    #   ["orders", "users"]        这些表全列
    #   {"orders": ["id","amt"]}   逐表列清单
    # 用 Any 而不是 Union：Pydantic v2 的 Union 会按顺序尝试，
    # 数组写法可能被误判成 dict 派生的类型，报错信息也难读。
    table_scope: Optional[Any] = None
    # 行级过滤：{"orders": "tenant_id = 7"}，`*` 表示所有被授权表。None = 不限行。
    row_filter: Optional[Any] = None


class PermissionUpdate(BaseModel):
    """权限审批

    `table_scope` 可选：审批人可以借这一步把范围收紧（例如申请人要了整库、
    只批两张表）。不传则沿用申请单。
    """
    status: str  # approved, rejected
    reject_reason: Optional[str] = None
    table_scope: Optional[Any] = None
    row_filter: Optional[Any] = None


class PermissionResponse(BaseModel):
    """权限申请响应"""
    id: int
    user_id: int
    instance_id: int
    databases: str  # JSON string
    permission_type: str
    # 表级/列级范围（JSON 字符串）。前端自行解析：保持原样透出，
    # 免得接口层替调用方决定"空对象算不算授权"这种语义。
    table_scope: Optional[str] = None
    row_filter: Optional[str] = None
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
    table_scope: Optional[str] = None
    row_filter: Optional[str] = None
    granted_by: int
    granted_at: datetime
    expires_at: Optional[datetime] = None
    
    instance_name: Optional[str] = None
    
    class Config:
        from_attributes = True
