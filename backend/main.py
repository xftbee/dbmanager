import os
import sys
from pathlib import Path

# 确保 backend/ 目录在 sys.path 中，无论从哪里启动
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from contextlib import asynccontextmanager
from api.v1.router import api_router
from core.config import settings
from db.database import init_db, AsyncSessionLocal
from core.logger import logger


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("🚀 DBManager 启动中...")
    await init_db()
    # Create default admin user & init knowledge base
    async with AsyncSessionLocal() as db:
        from services.user_service import UserService
        from services.knowledge_service import init_knowledge_data
        await UserService.ensure_admin_exists(db)
        await init_knowledge_data(db)
        await db.commit()
    logger.info("✅ 数据库初始化完成")
    os.makedirs("logs", exist_ok=True)

    # 启动 APScheduler（定时任务）
    try:
        from services.scheduler_service import SchedulerService
        from db.database import AsyncSessionLocal as SessionFactory
        await SchedulerService.start(SessionFactory)
        logger.info("✅ 定时任务调度器已启动")
    except Exception as e:
        logger.warning(f"⚠️ 调度器启动失败（不影响主服务）: {e}")

    yield

    # 停止调度器
    try:
        from services.scheduler_service import SchedulerService
        SchedulerService.stop()
    except Exception:
        pass
    logger.info("👋 DBManager 关闭")


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="企业级数据库管理平台 - 支持 MySQL、PostgreSQL、MongoDB、Redis",
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url="/api/redoc",
)

app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)


@app.get("/api/health")
async def health_check():
    return {"status": "ok", "version": settings.APP_VERSION}
