from sqlalchemy import Column, Integer, String, DateTime, Text, Float, ForeignKey
from sqlalchemy.sql import func
from db.database import Base


class SlowQuery(Base):
    __tablename__ = "slow_queries"

    id = Column(Integer, primary_key=True, index=True)
    connection_id = Column(Integer, ForeignKey("db_connections.id"), nullable=True)
    connection_name = Column(String(100), nullable=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    username = Column(String(50), nullable=True)
    sql_text = Column(Text, nullable=False)
    execution_time_ms = Column(Float, nullable=False)
    threshold_ms = Column(Float, default=1000.0)
    database_name = Column(String(100), nullable=True)
    rows_examined = Column(Integer, nullable=True)
    rows_returned = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
