"""
监控大盘相关 Pydantic Schema
"""
from pydantic import BaseModel
from typing import Optional, List, Dict, Any
from datetime import datetime


class MetricPoint(BaseModel):
    """单个指标数据点"""
    timestamp: str          # ISO 时间字符串
    value: float


class MetricSeries(BaseModel):
    """指标时间序列"""
    name: str
    unit: str
    points: List[MetricPoint]


class QpsTpsData(BaseModel):
    """QPS/TPS 指标"""
    connections: MetricSeries          # 连接数
    queries: MetricSeries              # 总查询数
    com_select: MetricSeries           # SELECT
    com_insert: MetricSeries           # INSERT
    com_update: MetricSeries           # UPDATE
    com_delete: MetricSeries           # DELETE


class InnoDBMetrics(BaseModel):
    """InnoDB 核心指标"""
    buffer_pool_size: int = 0               # 缓冲池总大小(字节)
    buffer_pool_used: int = 0               # 缓冲池使用(字节)
    buffer_pool_usage_pct: float = 0.0      # 缓冲池使用率(%)
    data_read: int = 0                       # 物理读(字节/s)
    data_written: int = 0                    # 物理写(字节/s)
    log_written: int = 0                      # 日志写(字节)
    pending_log_writes: int = 0
    buffer_pool_pages_total: int = 0
    buffer_pool_pages_free: int = 0
    buffer_pool_pages_data: int = 0
    innodb_row_lock_waits: int = 0
    innodb_row_lock_time: int = 0
    innodb_deadlocks: int = 0


class SystemMetrics(BaseModel):
    """系统层面指标（MySQL PROCESSLIST 统计）"""
    threads_running: int = 0
    threads_connected: int = 0
    threads_cached: int = 0
    max_used_connections: int = 0
    connections_total: int = 0
    connections_aborted: int = 0
    connections_timeout: int = 0


class SlowQueryStats(BaseModel):
    """慢查询统计"""
    total_count: int = 0
    avg_query_time: float = 0.0
    avg_rows_examined: float = 0.0


class DashboardMetrics(BaseModel):
    """完整监控大盘数据"""
    instance_id: int
    instance_name: str
    db_type: str
    mysql_version: Optional[str] = None
    uptime_seconds: Optional[int] = None
    collected_at: str                          # 当前采集时间

    # 实时快照
    system: SystemMetrics
    innodb: InnoDBMetrics
    slow_stats: SlowQueryStats

    # 时间序列（最近 N 个点，用于折线图）
    qps_tps: QpsTpsData

    # 告警检查
    alerts: List[str] = []


class ExplainPlanNode(BaseModel):
    """执行计划单个节点"""
    id: Optional[int] = None
    select_type: Optional[str] = None
    table: Optional[str] = None
    partitions: Optional[str] = None
    type: Optional[str] = None
    possible_keys: Optional[str] = None
    key: Optional[str] = None
    key_len: Optional[str] = None
    ref: Optional[str] = None
    rows: Optional[int] = None
    filtered: Optional[float] = None
    extra: Optional[str] = None
    cost: Optional[float] = None              # MySQL 8.0+ 成本
    parent_id: Optional[int] = None            # 用于构建树
    children: List[Dict[str, Any]] = []       # 子节点


class ExplainResult(BaseModel):
    """执行计划完整结果"""
    sql: str
    database: str
    analyzed_sql: str                         # 实际执行的 SQL（如加 EXPLAIN）
    explain_format: str = "traditional"       # traditional / json / tree
    rows: List[Dict[str, Any]]
    summary: Dict[str, Any]                   # 汇总信息
    warnings: List[str] = []
    suggestions: List[str] = []               # 优化建议


class TableEditRequest(BaseModel):
    """表数据编辑请求"""
    instance_id: int
    database: str
    table_name: str
    primary_key: str
    operation: str                             # insert / update / delete
    row_data: Dict[str, Any]                  # 行数据
    where_values: Optional[Dict[str, Any]] = None  # WHERE 条件（用于 UPDATE/DELETE）


class TableEditResponse(BaseModel):
    """表数据编辑响应"""
    success: bool
    operation: str
    affected_rows: int = 0
    preview_sql: str = ""
    message: str = ""
    error: Optional[str] = None
