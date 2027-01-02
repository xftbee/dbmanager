"""运维长任务（gh-ost 无锁 DDL / 数据归档）持久化表。

原先 `DDLService._tasks` / `ArchiveService._tasks` 都是进程内字典：
服务重启状态全丢、多 worker 下另一个进程看不到也取消不了。
这里落一张 `ops_tasks` 表统一承载，`kind` 区分 ddl / archive。

字段口径：
- `task_id`   对外任务号（DDL_xxx / ARCH_xxx），全局唯一
- `status`    starting / running / cancelling / cancelled / completed / failed / unknown / interrupted
- `pid`       仅 DDL（gh-ost 子进程 pid），用于同机取消
- `params`    JSON：用户提交的任务参数（**不含连接密码**）
- `state`     JSON：进度附属信息（last_log / batches / ghost_table / binlog_format 等）
- `heartbeat_at` 执行方定期刷新；启动时心跳超时的任务会被标为 unknown/interrupted
"""
from datetime import datetime

from sqlalchemy import Column, DateTime, Float, Integer, String, Text

from db.database import Base


class OpsTask(Base):
    """运维长任务（DDL / 归档）状态。"""
    __tablename__ = "ops_tasks"

    id = Column(Integer, primary_key=True, index=True)
    task_id = Column(String(48), unique=True, nullable=False, index=True)
    kind = Column(String(16), nullable=False, index=True)       # ddl | archive
    instance_id = Column(Integer, nullable=False, index=True)
    instance_name = Column(String(100), nullable=True)
    started_by = Column(Integer, nullable=True)
    started_by_name = Column(String(64), nullable=True)

    database_name = Column(String(128), nullable=True)
    table_name = Column(String(128), nullable=True)

    status = Column(String(24), nullable=False, default="running", index=True)
    phase = Column(String(32), nullable=True)
    progress_pct = Column(Float, nullable=False, default=0.0)

    total_rows = Column(Integer, nullable=True, default=0)
    processed_rows = Column(Integer, nullable=True, default=0)   # DDL: copied_rows / archive: archived_rows
    deleted_rows = Column(Integer, nullable=True, default=0)     # 仅归档
    current_batch = Column(Integer, nullable=True, default=0)
    total_batches = Column(Integer, nullable=True, default=0)

    pid = Column(Integer, nullable=True)

    params = Column(Text, nullable=True)    # JSON
    state = Column(Text, nullable=True)     # JSON
    error_message = Column(Text, nullable=True)

    heartbeat_at = Column(DateTime, nullable=True)
    started_at = Column(DateTime, default=datetime.now)
    completed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)
