from sqlalchemy import Column, Integer, String, Boolean, DateTime, Text, ForeignKey, JSON
from sqlalchemy.sql import func
from db.database import Base


class DbInstance(Base):
    """数据库实例"""
    __tablename__ = "db_instances"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    db_type = Column(String(20), nullable=False)  # mysql, postgresql, mongodb, redis
    host = Column(String(255), nullable=False)
    port = Column(Integer, nullable=False)
    database = Column(String(100), nullable=True)  # 默认连接数据库
    username = Column(String(100), nullable=True)
    password_encrypted = Column(Text, nullable=True)
    description = Column(Text, nullable=True)
    color = Column(String(20), default="#1E90FF")
    group_name = Column(String(50), nullable=True)
    limit = Column(Integer, default=200)  # 默认返回记录数
    is_favorite = Column(Boolean, default=False)
    
    # 元数据状态
    metadata_loaded = Column(Boolean, default=False)
    metadata_loaded_at = Column(DateTime(timezone=True), nullable=True)
    
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    
    # Extra options (JSON string)
    extra_options = Column(Text, nullable=True)


class InstanceDatabase(Base):
    """实例中的数据库"""
    __tablename__ = "instance_databases"

    id = Column(Integer, primary_key=True, index=True)
    instance_id = Column(Integer, ForeignKey("db_instances.id"), nullable=False)
    name = Column(String(100), nullable=False)
    charset = Column(String(50), nullable=True)
    row_count = Column(Integer, nullable=True)  # 表数量
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class InstanceTable(Base):
    """数据库中的表"""
    __tablename__ = "instance_tables"

    id = Column(Integer, primary_key=True, index=True)
    database_id = Column(Integer, ForeignKey("instance_databases.id"), nullable=False)
    name = Column(String(100), nullable=False)
    engine = Column(String(50), nullable=True)
    row_count = Column(Integer, nullable=True)
    data_length = Column(Integer, nullable=True)
    index_length = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
