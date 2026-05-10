"""
数据库监控相关 Pydantic Schema
"""
from pydantic import BaseModel
from typing import Optional, Any, List, Dict
from datetime import datetime


# ========================
# 进程 / 会话 通用模型
# ========================

class ProcessInfo(BaseModel):
    """当前进程/连接信息"""
    id: Optional[int] = None          # PROCESSLIST_ID / Thread ID
    user: Optional[str] = None         # 用户
    host: Optional[str] = None         # 客户端地址
    database: Optional[str] = None     # 当前数据库
    command: Optional[str] = None      # 连接类型 (Sleep/Query/...)
    state: Optional[str] = None        # 状态
    time: Optional[int] = None         # 持续时间（秒）
    info: Optional[str] = None         # 当前执行的 SQL
    rows_sent: Optional[int] = None    # 发送行数
    rows_examined: Optional[int] = None # 扫描行数

    class Config:
        from_attributes = True


class SessionInfo(BaseModel):
    """活跃会话信息"""
    id: Optional[int] = None
    user: Optional[str] = None
    host: Optional[str] = None
    database: Optional[str] = None
    command: Optional[str] = None
    state: Optional[str] = None
    time: Optional[int] = None
    current_sql: Optional[str] = None
    rows_sent: Optional[int] = None
    rows_examined: Optional[int] = None
    # MySQL 8.0+ 特有字段
    thread_id: Optional[int] = None
    connection_type: Optional[str] = None

    class Config:
        from_attributes = True


class TransactionInfo(BaseModel):
    """长事务信息"""
    trx_id: Optional[int] = None       # 事务 ID
    trx_state: Optional[str] = None     # 事务状态
    trx_started: Optional[datetime] = None  # 事务开始时间
    trx_requested_lock_id: Optional[str] = None
    trx_waited_for_lock_id: Optional[str] = None
    trx_mysql_thread_id: Optional[int] = None  # 对应进程 ID
    trx_rows_locked: Optional[int] = None     # 锁定行数
    trx_rows_modified: Optional[int] = None   # 修改行数
    trx_concurrency_tickets: Optional[int] = None
    trx_weight: Optional[float] = None
    # MySQL 8.0+ performance_schema 字段
    thread_id: Optional[int] = None
    event_id: Optional[int] = None
    duration_sec: Optional[float] = None  # 计算得出的持续时长

    class Config:
        from_attributes = True


class LockInfo(BaseModel):
    """锁信息"""
    lock_id: Optional[str] = None       # 锁 ID
    lock_trx_id: Optional[int] = None    # 持有锁的事务 ID
    lock_mode: Optional[str] = None      # 锁模式 (IX/IS/X/S/...)
    lock_type: Optional[str] = None      # 锁类型 (RECORD/TABLE)
    lock_table: Optional[str] = None     # 锁定的表
    lock_index: Optional[str] = None     # 锁定的索引
    lock_space: Optional[int] = None     # 表空间 ID
    lock_page: Optional[int] = None      # 页号
    lock_rec: Optional[int] = None       # 记录号
    lock_data: Optional[str] = None      # 锁定的行数据（主键）
    # MySQL 8.0+ data_locks 特有
    engine: Optional[str] = None
    object_schema: Optional[str] = None
    object_name: Optional[str] = None
    index_name: Optional[str] = None
    count: Optional[int] = None          # 同一类型锁的数量

    class Config:
        from_attributes = True


class LockWaitInfo(BaseModel):
    """锁等待信息（谁在等谁的锁）"""
    requesting_trx_id: Optional[int] = None     # 请求锁的事务
    blocking_trx_id: Optional[int] = None        # 阻塞的事务
    requesting_lock_id: Optional[str] = None    # 请求的锁
    blocking_lock_id: Optional[str] = None       # 阻塞的锁
    requesting_thread_id: Optional[int] = None
    blocking_thread_id: Optional[int] = None
    lock_mode: Optional[str] = None

    class Config:
        from_attributes = True


class DeadlockInfo(BaseModel):
    """死锁信息"""
    detected_time: Optional[datetime] = None   # 检测时间
    transaction_1: Optional[str] = None         # 事务 1 的 SQL / 信息
    transaction_2: Optional[str] = None         # 事务 2 的 SQL / 信息
    victim_thread: Optional[int] = None         # 被回滚的线程 ID
    victim_transaction: Optional[str] = None   # 被回滚的事务信息
    wait_graph: Optional[str] = None            # 死锁等待图（原始文本）
    raw_status: Optional[str] = None           # SHOW ENGINE INNODB STATUS 原始输出

    class Config:
        from_attributes = True


class SlowQueryInfo(BaseModel):
    """慢查询信息（复用已有 slow_queries 表结构）"""
    id: Optional[int] = None
    sql_text: Optional[str] = None
    db_name: Optional[str] = None
    last_seen: Optional[datetime] = None
    query_time_sec: Optional[float] = None      # 查询耗时（秒）
    lock_time_sec: Optional[float] = None       # 锁等待时间
    rows_sent: Optional[int] = None
    rows_examined: Optional[int] = None
    user: Optional[str] = None
    client: Optional[str] = None
    hostname: Optional[str] = None
    count: Optional[int] = None                 # 执行次数
    sample_sql: Optional[str] = None           # 示例 SQL

    class Config:
        from_attributes = True


# ========================
# 汇总统计
# ========================

class MonitorStats(BaseModel):
    """监控汇总统计"""
    instance_id: int
    instance_name: str
    db_type: str
    mysql_version: Optional[str] = None
    uptime_seconds: Optional[int] = None
    total_connections: int = 0
    active_connections: int = 0
    max_connections: int = 0
    connection_usage_pct: float = 0.0
    threads_connected: int = 0
    threads_running: int = 0
    threads_cached: int = 0
    open_tables: int = 0
    slow_query_count: int = 0
    long_transaction_count: int = 0
    lock_count: int = 0
    deadlock_count: int = 0

    class Config:
        from_attributes = True


class MonitorOverviewResponse(BaseModel):
    """监控概览响应"""
    stats: MonitorStats
    recent_deadlocks: List[DeadlockInfo] = []
    long_transactions: List[TransactionInfo] = []

    class Config:
        from_attributes = True


# ========================
# 请求参数模型
# ========================

class MonitorProcessRequest(BaseModel):
    instance_id: int
    database: Optional[str] = None
    keyword: Optional[str] = None  # 过滤关键字


class MonitorSessionRequest(BaseModel):
    instance_id: int
    database: Optional[str] = None
    keyword: Optional[str] = None
    state_filter: Optional[str] = None  # 过滤特定状态


class MonitorTransactionRequest(BaseModel):
    instance_id: int
    min_duration_sec: int = 10  # 超过多少秒视为长事务


class MonitorLockRequest(BaseModel):
    instance_id: int
    include_waiting: bool = True  # 是否包含锁等待


class MonitorDeadlockRequest(BaseModel):
    instance_id: int
    limit: int = 5  # 最近几条死锁记录


class MonitorSlowQueryRequest(BaseModel):
    instance_id: int
    min_query_time_sec: float = 1.0
    limit: int = 100
    start_date: Optional[str] = None
    end_date: Optional[str] = None
