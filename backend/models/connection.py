from sqlalchemy import Column, Integer, String, Boolean, DateTime, Text, ForeignKey
from sqlalchemy.sql import func
from db.database import Base


class DbConnection(Base):
    __tablename__ = "db_connections"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    db_type = Column(String(20), nullable=False)  # mysql, postgresql, mongodb, redis
    host = Column(String(255), nullable=False)
    port = Column(Integer, nullable=False)
    database = Column(String(100), nullable=True)
    username = Column(String(100), nullable=True)
    password_encrypted = Column(Text, nullable=True)
    description = Column(Text, nullable=True)
    color = Column(String(20), default="#1E90FF")
    group_name = Column(String(50), nullable=True)
    limit = Column(Integer, default=200)  # 默认返回记录数
    is_favorite = Column(Boolean, default=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    # Extra options (JSON string)
    extra_options = Column(Text, nullable=True)
