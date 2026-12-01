from pydantic import BaseModel
from typing import Optional, Any, List, Dict
from datetime import datetime


class InstanceCreate(BaseModel):
    name: str
    db_type: str
    host: str
    port: int
    database: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    description: Optional[str] = None
    color: str = "#1E90FF"
    group_name: Optional[str] = None
    limit: int = 200
    env: str = "dev"          # dev / test / staging / prod，决定审批级数与是否必须走工单
    extra_options: Optional[Dict[str, Any]] = None


class InstanceUpdate(BaseModel):
    name: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = None
    database: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    description: Optional[str] = None
    color: Optional[str] = None
    group_name: Optional[str] = None
    limit: Optional[int] = None
    is_favorite: Optional[bool] = None
    env: Optional[str] = None
    extra_options: Optional[Dict[str, Any]] = None


class InstanceResponse(BaseModel):
    id: int
    name: str
    db_type: str
    host: str
    port: int
    database: Optional[str] = None
    username: Optional[str] = None
    description: Optional[str] = None
    color: str
    group_name: Optional[str] = None
    limit: int = 200
    is_favorite: bool
    env: str = "dev"
    metadata_loaded: bool = False
    metadata_loaded_at: Optional[datetime] = None
    created_by: int
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class DatabaseResponse(BaseModel):
    """数据库响应"""
    id: int
    instance_id: int
    name: str
    charset: Optional[str] = None
    row_count: Optional[int] = None
    created_at: datetime

    class Config:
        from_attributes = True


class TableResponse(BaseModel):
    """表响应"""
    id: int
    database_id: int
    name: str
    engine: Optional[str] = None
    row_count: Optional[int] = None
    data_length: Optional[int] = None
    index_length: Optional[int] = None
    created_at: datetime

    class Config:
        from_attributes = True


class InstanceDetailResponse(BaseModel):
    """实例详情（含数据库列表）"""
    instance: InstanceResponse
    databases: List[DatabaseResponse] = []

    class Config:
        from_attributes = True


class InstanceTestResult(BaseModel):
    success: bool
    message: str
    latency_ms: Optional[float] = None


class InstanceWithDatabases(BaseModel):
    """实例带数据库选择（用于权限申请）"""
    id: int
    name: str
    db_type: str
    databases: List[str] = []  # 数据库名列表
