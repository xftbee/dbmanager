from pydantic import BaseModel
from typing import Optional, Any, Dict
from datetime import datetime


class ConnectionCreate(BaseModel):
    name: str
    db_type: str  # mysql, postgresql, mongodb, redis
    host: str
    port: int
    database: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    description: Optional[str] = None
    color: str = "#1E90FF"
    group_name: Optional[str] = None
    limit: int = 200  # 默认返回记录数
    extra_options: Optional[Dict[str, Any]] = None


class ConnectionUpdate(BaseModel):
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
    extra_options: Optional[Dict[str, Any]] = None


class ConnectionResponse(BaseModel):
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
    created_by: int
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class ConnectionTestResult(BaseModel):
    success: bool
    message: str
    latency_ms: Optional[float] = None
