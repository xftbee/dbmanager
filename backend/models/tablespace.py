from sqlalchemy import (
    BigInteger, Column, Date, DateTime, Integer, String, UniqueConstraint, Index,
)
from sqlalchemy.sql import func

from db.database import Base


class TablespaceSnapshot(Base):
    """表空间日快照：同一实例的同一张表，一天一行。

    为什么落库而不是进指标：表大小是「每张表一个标签」的维度，进 VictoriaMetrics
    会让序列基数按「实例 × 库 × 表」膨胀；而增长预测只需要日粒度，
    一天一次采样足够，还能保留「上个月这表多大」这类事后取证。

    唯一键含 captured_on：同一天多次采样取最后一次（最新测量值），
    不做累加，也不保留一天内的多条 —— 否则斜率会被同日的密集采样拉偏。
    """

    __tablename__ = "tablespace_snapshots"

    id = Column(Integer, primary_key=True, index=True)
    instance_id = Column(Integer, nullable=False, index=True)
    db_type = Column(String(20), nullable=True)
    schema_name = Column(String(128), nullable=False)
    table_name = Column(String(128), nullable=False)
    data_bytes = Column(BigInteger, default=0)
    index_bytes = Column(BigInteger, default=0)
    total_bytes = Column(BigInteger, default=0)
    data_free_bytes = Column(BigInteger, default=0)
    row_count = Column(BigInteger, default=0)
    captured_on = Column(Date, nullable=False, index=True)
    captured_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "instance_id", "schema_name", "table_name", "captured_on",
            name="uq_tablespace_snapshot_day",
        ),
        Index("ix_tablespace_snapshot_inst_day", "instance_id", "captured_on"),
    )
