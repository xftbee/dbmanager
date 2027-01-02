"""慢日志文本导入记录（issue #18）。

每次导入落一行：
- `content_sha256` 是**原始文件字节**的哈希，与 `instance_id` 组成唯一键 ——
  重复上传同一个文件直接返回历史结果并标记 `duplicate=true`，不重复累加；
- `result_json` 存归因结果（已脱敏：SQL 字面量掩码，不含明文数据），
  重复导入时原样返回，保证「幂等」不只是不重复写，还返回同一份结论；
- 解析失败不落记录（只写审计），避免把坏文件当成「已导入」卡住重试。
"""
from sqlalchemy import (
    Column, Integer, String, Text, DateTime, ForeignKey, UniqueConstraint, Index,
)
from sqlalchemy.sql import func

from db.database import Base


class SlowLogImport(Base):
    __tablename__ = "slow_log_imports"

    id = Column(Integer, primary_key=True, index=True)
    instance_id = Column(Integer, ForeignKey("db_instances.id"), nullable=False, index=True)
    # 实际识别出的格式：aliyun_rds / tencent_cdb / mysql_slow
    format = Column(String(20), nullable=False)
    filename = Column(String(255), nullable=True)
    content_sha256 = Column(String(64), nullable=False)
    file_size = Column(Integer, nullable=False, default=0)
    line_count = Column(Integer, nullable=False, default=0)
    total_entries = Column(Integer, nullable=False, default=0)
    bad_lines = Column(Integer, nullable=False, default=0)
    bad_samples = Column(Text, nullable=True)       # JSON 列表，最多 10 条
    result_json = Column(Text, nullable=True)       # 归因结果（脱敏后）
    imported_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("instance_id", "content_sha256", name="uq_slow_log_import_inst_sha"),
        Index("ix_slow_log_import_inst_created", "instance_id", "created_at"),
    )
