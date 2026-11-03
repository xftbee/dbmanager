"""
运维管理相关 Pydantic Schema
包含：Binlog解析、数据归档、无锁DDL、复制关系
"""
from pydantic import BaseModel, field_validator
from typing import Optional, Any, List, Dict
from datetime import datetime
from enum import Enum

from core.sql_safety import SqlSafetyError, validate_identifier, validate_where_condition


_IDENT_LABELS = {
    "source_database": "源库名",
    "source_table": "源表名",
    "dest_database": "目标库名",
    "dest_table": "目标表名",
    "time_column": "时间列",
    "database": "库名",
    "table": "表名",
}


def _v_ident(value: Optional[str], label: str) -> Optional[str]:
    """库名/表名/列名白名单校验（Pydantic 层，命中即 422）"""
    if value is None or value == "":
        return value
    try:
        return validate_identifier(value, label)
    except SqlSafetyError as e:
        raise ValueError(str(e))


def _v_condition(value: Optional[str]) -> Optional[str]:
    """WHERE 条件黑名单校验（挡堆叠语句、注释截断、UNION 取值）"""
    if not value:
        return value
    try:
        return validate_where_condition(value)
    except SqlSafetyError as e:
        raise ValueError(str(e))


# ========================
# 1. Binlog 解析
# ========================

class BinlogFileInfo(BaseModel):
    """Binlog 文件信息"""
    Log_name: Optional[str] = None       # 文件名
    File_size: Optional[int] = None       # 文件大小（字节）
    Encrypted: Optional[str] = None        # 是否加密
    Status: Optional[str] = None          # 状态

    class Config:
        from_attributes = True


class BinlogEventInfo(BaseModel):
    """Binlog Event 信息"""
    log_name: Optional[str] = None
    event_pos: Optional[int] = None        # Position
    event_type: Optional[str] = None      # Event Type (WriteRows/UpdateRows/DeleteRows...)
    server_id: Optional[int] = None
    event_size: Optional[int] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    database: Optional[str] = None
    table: Optional[str] = None
    primary_key: Optional[str] = None
    sql_statement: Optional[str] = None   # 原始 SQL 或可读化 SQL
    row_data: Optional[Dict[str, Any]] = None  # 行数据
    rollback_sql: Optional[str] = None     # 对应回滚 SQL

    class Config:
        from_attributes = True


class BinlogParseRequest(BaseModel):
    """Binlog 解析请求"""
    instance_id: int
    start_file: Optional[str] = None      # 起始 binlog 文件
    start_pos: int = 4                   # 起始位置
    end_file: Optional[str] = None
    end_pos: Optional[int] = None
    database: Optional[str] = None        # 过滤数据库
    table: Optional[str] = None           # 过滤表名
    keyword: Optional[str] = None          # 关键字过滤
    start_time: Optional[str] = None      # 格式: YYYY-MM-DD HH:MM:SS
    end_time: Optional[str] = None
    limit: int = 500                      # 最多返回事件数


class BinlogUploadRequest(BaseModel):
    """Binlog 本地上传解析请求（仅包含过滤条件，不含文件）"""
    database: Optional[str] = None        # 过滤数据库
    table: Optional[str] = None            # 过滤表名
    keyword: Optional[str] = None          # 关键字过滤
    limit: int = 500                       # 最多返回事件数


class BinlogFilesResponse(BaseModel):
    """Binlog 文件列表响应"""
    files: List[BinlogFileInfo]
    total_count: int
    total_size: int                       # 字节
    current_log_file: Optional[str] = None # 当前正在写入的 binlog


# ========================
# 2. 数据归档
# ========================

class ArchiveTableInfo(BaseModel):
    """归档表信息"""
    database: str
    table_name: str
    engine: Optional[str] = None
    row_count: Optional[int] = None
    avg_row_length: Optional[int] = None
    data_length: Optional[int] = None
    index_length: Optional[int] = None
    create_time: Optional[datetime] = None
    columns: List[Dict[str, Any]] = []    # 列信息 [{name, type, nullable, key}]

    class Config:
        from_attributes = True


class ArchivePreviewRequest(BaseModel):
    """归档预览请求"""
    instance_id: int
    source_database: str
    source_table: str
    dest_database: Optional[str] = None    # 默认同库
    dest_table: Optional[str] = None      # 默认 source_table_archive
    time_column: str                      # 时间分区列（用于排序和条件）
    condition: Optional[str] = None       # WHERE 额外条件，如 "status = 'completed'"
    max_rows: int = 100000               # 最大归档行数
    batch_size: int = 1000                # 每批处理行数

    # 安全：这些值会拼进 SQL（`SHOW COLUMNS FROM db.tb`、`WHERE {condition}`），
    # 不校验时 `dest_table=x` DROP TABLE ... --` 可直接删表。
    @field_validator("source_database", "source_table", "dest_database",
                     "dest_table", "time_column")
    @classmethod
    def _check_idents(cls, v, info):
        return _v_ident(v, _IDENT_LABELS.get(info.field_name, info.field_name))

    @field_validator("condition")
    @classmethod
    def _check_condition(cls, v):
        return _v_condition(v)


class ArchivePreviewResponse(BaseModel):
    """归档预览响应"""
    source_table: str
    dest_table: str
    estimated_rows: int                   # 预估待归档行数
    batch_count: int                      # 预估批次数
    sample_rows: List[Dict[str, Any]] = [] # 样本数据（前5条）
    primary_key: Optional[str] = None
    time_range: Optional[Dict[str, str]] = None  # {min, max}


class ArchiveTaskRequest(BaseModel):
    """执行归档任务请求"""
    instance_id: int
    source_database: str
    source_table: str
    dest_database: Optional[str] = None
    dest_table: Optional[str] = None
    time_column: str
    condition: Optional[str] = None
    max_rows: int = 100000
    batch_size: int = 1000
    delete_after: bool = False            # 归档后是否删除源数据（需二次确认）

    @field_validator("source_database", "source_table", "dest_database",
                     "dest_table", "time_column")
    @classmethod
    def _check_idents(cls, v, info):
        return _v_ident(v, _IDENT_LABELS.get(info.field_name, info.field_name))

    @field_validator("condition")
    @classmethod
    def _check_condition(cls, v):
        return _v_condition(v)


class ArchiveTaskStatus(BaseModel):
    """归档任务状态"""
    task_id: str
    status: str                           # running / completed / failed / cancelled
    source_table: str
    dest_table: str
    total_rows: int
    archived_rows: int                    # 已归档行数
    deleted_rows: int                     # 已删除行数（delete_after=True时）
    current_batch: int                    # 当前批次
    total_batches: int
    progress_pct: float                  # 进度百分比
    started_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    error_message: Optional[str] = None
    batches: List[Dict[str, Any]] = []    # 每批次详情

    class Config:
        from_attributes = True


class ArchiveHistoryItem(BaseModel):
    """归档历史记录"""
    task_id: str
    source_table: str
    dest_table: str
    total_rows: int
    archived_rows: int
    deleted_rows: int
    status: str
    delete_after: bool
    started_at: datetime
    completed_at: Optional[datetime] = None
    error_message: Optional[str] = None

    class Config:
        from_attributes = True


# ========================
# 3. 无锁 DDL (gh-ost)
# ========================

class DDLPhase(str, Enum):
    """DDL 阶段"""
    PENDING = "pending"
    CHECKING = "checking"
    DUMPING = "dumping"
    COPIED = "copied"
    CUT_OVER = "cut_over"
    FINALIZE = "finalize"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class OnlineDDLRequest(BaseModel):
    """启动无锁 DDL 请求"""
    instance_id: int
    database: str
    table: str
    alter_statement: str                 # 目标 DDL，如 "ADD COLUMN col1 INT"
    gh_ost_path: Optional[str] = None    # gh-ost 二进制路径，默认 PATH 中查找
    batch_size: int = 1000               # gh-ost --chunk-size
    max_load: str = "Threads_running=16" # gh-ost --max-load
    critical_load: str = "Threads_running=64"  # gh-ost --critical-load
    timeout: int = 3600                  # 超时秒数

    # 安全：database / table 会作为 --database= --table= 传给 gh-ost，并被
    # get_table_info 拼进 SQL；不校验时可用反引号逃逸
    @field_validator("database", "table")
    @classmethod
    def _check_idents(cls, v, info):
        return _v_ident(v, _IDENT_LABELS.get(info.field_name, info.field_name))


class OnlineDDLTask(BaseModel):
    """DDL 任务详情"""
    task_id: str
    database: str
    table: str
    alter_statement: str
    original_table: str                   # 原始表名
    ghost_table: str                     # 影子表名
    status: str                          # running / completed / failed / cancelled
    phase: DDLPhase                      # 当前阶段
    progress_pct: float
    copied_rows: int
    total_rows: int
    started_at: Optional[datetime] = None
    heartbeat: Optional[datetime] = None  # 最后心跳时间
    completed_at: Optional[datetime] = None
    error_message: Optional[str] = None
    # gh-ost 状态
    gh_ost_pid: Optional[int] = None
    binlog_format: Optional[str] = None
    trigger_count: int = 0
    last_log: Optional[str] = None

    class Config:
        from_attributes = True


class OnlineDDLLog(BaseModel):
    """DDL 日志条目"""
    timestamp: datetime
    level: str                            # INFO / WARN / ERROR
    message: str
    details: Optional[Dict[str, Any]] = None

    class Config:
        from_attributes = True


# ========================
# 4. 复制关系
# ========================

class ReplicationNode(BaseModel):
    """复制拓扑节点"""
    server_id: int
    host: str
    port: int
    role: str                             # master / slave
    is_local: bool = False                # 是否是当前连接节点
    binlog_file: Optional[str] = None
    binlog_pos: Optional[int] = None
    gtidExecuted: Optional[str] = None
    slave_hosts: List["ReplicationNode"] = []  # 从库的从库（N级）

    class Config:
        from_attributes = True


# 解决前向引用
ReplicationNode.model_rebuild()


class ReplicationStatus(BaseModel):
    """复制状态（SHOW SLAVE STATUS / SHOW REPLICA STATUS）"""
    # 通用字段（5.6/5.7 和 8.0 兼容）
    master_host: Optional[str] = None
    master_port: Optional[int] = None
    master_user: Optional[str] = None
    master_server_id: Optional[int] = None
    master_uuid: Optional[str] = None    # MySQL 8.0+

    # IO/SQL 线程状态
    io_running: Optional[str] = None     # 8.0: Replica_IO_Running, 5.7: Slave_IO_Running
    sql_running: Optional[str] = None     # 8.0: Replica_SQL_Running, 5.7: Slave_SQL_Running
    io_running_error: Optional[str] = None
    sql_running_error: Optional[str] = None

    # Binlog 位置
    master_log_file: Optional[str] = None   # 8.0: Source_Log_File, 5.7: Master_Log_File
    read_master_log_pos: Optional[int] = None  # 8.0: Read_Source_Log_Pos, 5.7: Read_Master_Log_Pos
    relay_master_log_file: Optional[str] = None
    exec_master_log_pos: Optional[int] = None  # 8.0: Exec_Source_Log_Pos, 5.7: Exec_Master_Log_Pos

    # GTID 模式
    gtid_mode: Optional[str] = None
    gtid_purged: Optional[str] = None
    auto_position: Optional[str] = None   # 8.0: Auto_Position, 5.7: Auto_Position

    # 延迟
    seconds_behind_master: Optional[int] = None  # 8.0: Seconds_Behind_Source, 5.7: Seconds_Behind_Master
    sql_delay: Optional[int] = None       # MySQL 8.0+ 复制延迟配置

    # 心跳
    heartbeat_period: Optional[float] = None
    last_heartbeat_timestamp: Optional[str] = None  # 8.0+

    # 队列
    relay_log_space: Optional[int] = None
    slave_received_heartbeats: Optional[int] = None

    # 其他
    skip_counter: Optional[int] = None
    until_condition: Optional[str] = None
    until_log_file: Optional[str] = None
    until_log_pos: Optional[int] = None
    channel_name: Optional[str] = None   # 多源复制通道名

    # 计算字段
    is_running: bool = False
    is_error: bool = False
    delay_sec: int = 0

    class Config:
        from_attributes = True


class ReplicationTopologyResponse(BaseModel):
    """复制拓扑响应"""
    local_server_id: int
    local_host: str
    local_port: int
    is_master: bool                       # 是否是主库
    is_slave: bool                       # 是否是从库
    replication_status: Optional[ReplicationStatus] = None
    slave_hosts: List[ReplicationNode] = []  # 当前节点的所有从库
    version: int                         # MySQL 主版本号 (50735, 80028 等)

    class Config:
        from_attributes = True


# ========================
# 通用响应
# ========================

class OpsApiResponse(BaseModel):
    """运维 API 通用响应"""
    success: bool
    message: str
    data: Optional[Any] = None
    error_code: Optional[str] = None
