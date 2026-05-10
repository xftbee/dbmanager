from pydantic import BaseModel
from typing import Optional, Any, List, Dict
from datetime import datetime


class QueryExecuteRequest(BaseModel):
    connection_id: int
    database: Optional[str] = None
    sql: str
    limit: Optional[int] = 1000
    offset: Optional[int] = 0


class QueryResult(BaseModel):
    columns: List[str]
    rows: List[List[Any]]
    total_rows: Optional[int] = None
    execution_time_ms: float
    affected_rows: Optional[int] = None
    sql_type: str
    message: Optional[str] = None


class DatabaseListResponse(BaseModel):
    databases: List[str]


class TableListResponse(BaseModel):
    tables: List[Dict[str, Any]]


class TableSchemaResponse(BaseModel):
    columns: List[Dict[str, Any]]
    indexes: List[Dict[str, Any]]
    row_count: Optional[int] = None


class QueryFavoriteCreate(BaseModel):
    title: str
    description: Optional[str] = None
    sql_text: str
    connection_id: Optional[int] = None
    db_type: Optional[str] = None
    database_name: Optional[str] = None
    tags: Optional[str] = None
    is_public: bool = False


class QueryFavoriteUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    sql_text: Optional[str] = None
    tags: Optional[str] = None
    is_public: Optional[bool] = None


class QueryFavoriteResponse(BaseModel):
    id: int
    user_id: int
    connection_id: Optional[int] = None
    title: str
    description: Optional[str] = None
    sql_text: str
    db_type: Optional[str] = None
    database_name: Optional[str] = None
    tags: Optional[str] = None
    is_public: bool
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class ExportRequest(BaseModel):
    connection_id: int
    database: str
    table: Optional[str] = None
    sql: Optional[str] = None
    format: str = "csv"  # csv, json, sql


class ImportRequest(BaseModel):
    connection_id: int
    database: str
    table: str
    format: str = "csv"
