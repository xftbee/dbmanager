from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime


class AuditLogResponse(BaseModel):
    id: int
    user_id: int
    username: str
    action_type: str = "query"
    connection_id: Optional[int] = None
    connection_name: Optional[str] = None
    db_type: Optional[str] = None
    database_name: Optional[str] = None
    sql_text: Optional[str] = None
    sql_type: Optional[str] = None
    execution_time_ms: Optional[float] = None
    affected_rows: Optional[int] = None
    rows_exported: Optional[int] = None
    export_format: Optional[str] = None
    status: str
    error_message: Optional[str] = None
    client_ip: Optional[str] = None
    detail: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


class AuditLogFilter(BaseModel):
    user_id: Optional[int] = None
    connection_id: Optional[int] = None
    action_type: Optional[str] = None   # login / logout / query / export / import
    sql_type: Optional[str] = None
    status: Optional[str] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    keyword: Optional[str] = None
    page: int = 1
    page_size: int = 20


class SlowQueryResponse(BaseModel):
    id: int
    connection_id: Optional[int] = None
    connection_name: Optional[str] = None
    username: Optional[str] = None
    sql_text: str
    execution_time_ms: float
    database_name: Optional[str] = None
    rows_examined: Optional[int] = None
    rows_returned: Optional[int] = None
    created_at: datetime

    class Config:
        from_attributes = True


class PaginatedResponse(BaseModel):
    items: List
    total: int
    page: int
    page_size: int
    total_pages: int
