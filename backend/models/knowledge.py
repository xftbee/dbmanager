from sqlalchemy import Column, Integer, String, Boolean, DateTime, Text, ForeignKey, Index
from sqlalchemy.sql import func
from db.database import Base


class KbCategory(Base):
    """知识库分类（数据库类型）"""
    __tablename__ = "kb_categories"

    id = Column(Integer, primary_key=True, index=True)
    db_type = Column(String(30), nullable=False, unique=True)  # mysql, postgresql...
    display_name = Column(String(50), nullable=False)
    icon = Column(String(10), nullable=True)   # emoji
    color = Column(String(20), nullable=True)  # hex color
    sort_order = Column(Integer, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class KbSection(Base):
    """知识库章节（安装/管理/SQL/监控）"""
    __tablename__ = "kb_sections"

    id = Column(Integer, primary_key=True, index=True)
    category_id = Column(Integer, ForeignKey("kb_categories.id"), nullable=False)
    title = Column(String(100), nullable=False)
    slug = Column(String(50), nullable=False)  # install / admin / sql / monitor
    sort_order = Column(Integer, default=0)
    icon = Column(String(20), nullable=True)


class KbArticle(Base):
    """知识库文章"""
    __tablename__ = "kb_articles"

    id = Column(Integer, primary_key=True, index=True)
    section_id = Column(Integer, ForeignKey("kb_sections.id"), nullable=False)
    category_id = Column(Integer, ForeignKey("kb_categories.id"), nullable=False)
    title = Column(String(200), nullable=False)
    content = Column(Text, nullable=False)     # Markdown content
    summary = Column(String(500), nullable=True)
    tags = Column(String(200), nullable=True)  # comma-separated
    sort_order = Column(Integer, default=0)
    view_count = Column(Integer, default=0)
    is_builtin = Column(Boolean, default=True)  # 内置文档不可删除
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class KbEmbedding(Base):
    """
    知识库分块向量（RAG 检索用）

    设计取舍：不引入向量数据库。内置文档 90+ 篇（含分片键设计专题 11 篇）、分块后约 600 条，
    1024 维向量在进程内做暴力余弦相似度只需几毫秒，比多部署一个 Milvus/Qdrant
    更符合本项目「只有一个外部进程（VictoriaMetrics）」的部署约束。
    向量以 JSON 文本存储，便于直接 dump 排查；后续文档量级上万时再换 pgvector/Milvus。
    """
    __tablename__ = "kb_embeddings"

    id = Column(Integer, primary_key=True, index=True)
    article_id = Column(Integer, ForeignKey("kb_articles.id", ondelete="CASCADE"), nullable=False, index=True)
    category_id = Column(Integer, nullable=True, index=True)
    db_type = Column(String(30), nullable=True, index=True)   # 冗余，便于按数据库类型过滤
    chunk_index = Column(Integer, default=0, nullable=False)
    title = Column(String(200), nullable=True)                # 所属文章标题（检索结果展示）
    content = Column(Text, nullable=False)                    # 分块原文
    embedding = Column(Text, nullable=False)                  # JSON 浮点数组
    dim = Column(Integer, default=0, nullable=False)
    model = Column(String(80), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_kb_emb_article_chunk", "article_id", "chunk_index"),
        Index("ix_kb_emb_model", "model"),
    )
