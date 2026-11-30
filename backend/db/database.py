from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from core.config import settings

engine = create_async_engine(
    settings.DATABASE_URL,
    echo=settings.DEBUG,
    pool_size=20,            # 常驻连接数
    max_overflow=30,         # 突发时可额外创建 30 个连接（峰值共 50 个）
    pool_recycle=3600,       # 1 小时回收连接，防止 MySQL 断开
    pool_pre_ping=True,      # 每次从池中取出前先 ping，自动剔除死连接
    pool_timeout=30,         # 等待连接最多 30 秒
)

AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
    autocommit=False,
)


class Base(DeclarativeBase):
    pass


async def get_db():
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def init_db():
    from models import (user, connection, instance, permission, audit_log, query_favorite,
                        slow_query, knowledge, workflow, masking_rule, alert, ai, change,
                        topology, slo, case, triage, verification, sql_rule, switchover)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
