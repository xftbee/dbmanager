from sqlalchemy import Column, Integer, String, DateTime, Text, ForeignKey, Boolean
from sqlalchemy.sql import func
from db.database import Base


class QueryFavorite(Base):
    __tablename__ = "query_favorites"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    connection_id = Column(Integer, ForeignKey("db_instances.id"), nullable=True)
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    sql_text = Column(Text, nullable=False)
    db_type = Column(String(20), nullable=True)
    database_name = Column(String(100), nullable=True)
    tags = Column(String(500), nullable=True)  # comma separated
    is_public = Column(Boolean, default=False)  # shared with team
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
