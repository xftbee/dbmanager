from sqlalchemy import Column, Integer, String, DateTime, Text, Float, ForeignKey
from sqlalchemy.sql import func
from db.database import Base


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    username = Column(String(50), nullable=False)
    # 操作类型：login / logout / query / export / import / schema_view
    action_type = Column(String(30), nullable=False, default="query", index=True)
    connection_id = Column(Integer, nullable=True)   # 不再强制外键，支持 db_instances 和 db_connections
    connection_name = Column(String(100), nullable=True)
    db_type = Column(String(20), nullable=True)
    database_name = Column(String(100), nullable=True)
    sql_text = Column(Text, nullable=True)           # 登录/登出等操作可以为空
    sql_type = Column(String(20), nullable=True)  # SELECT, INSERT, UPDATE, DELETE, etc.
    execution_time_ms = Column(Float, nullable=True)
    affected_rows = Column(Integer, nullable=True)
    rows_exported = Column(Integer, nullable=True)   # 导出行数
    export_format = Column(String(10), nullable=True)  # csv / json
    status = Column(String(20), default="success")  # success, error
    error_message = Column(Text, nullable=True)
    client_ip = Column(String(50), nullable=True)
    detail = Column(Text, nullable=True)             # 附加说明信息
    created_at = Column(DateTime(timezone=True), server_default=func.now())
