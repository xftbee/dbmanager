from sqlalchemy import Column, Integer, String, DateTime, Text, ForeignKey
from sqlalchemy.sql import func
from db.database import Base


class BackupTask(Base):
    __tablename__ = "backup_tasks"

    id = Column(Integer, primary_key=True, index=True)
    instance_id = Column(Integer, ForeignKey("db_instances.id"), nullable=False)
    database_name = Column(String(100), nullable=True)
    backup_type = Column(String(20), nullable=False)
    file_path = Column(String(500), nullable=True)
    file_size = Column(Integer, nullable=True)
    status = Column(String(20), default="pending")
    error_message = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    executed_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class ScheduledBackup(Base):
    __tablename__ = "scheduled_backups"

    id = Column(Integer, primary_key=True, index=True)
    instance_id = Column(Integer, ForeignKey("db_instances.id"), nullable=False)
    database_name = Column(String(100), nullable=True)
    backup_type = Column(String(20), default="full")
    schedule_cron = Column(String(50), nullable=False)
    enabled = Column(Integer, default=1)
    retention_days = Column(Integer, default=7)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
