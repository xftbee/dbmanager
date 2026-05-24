from pydantic_settings import BaseSettings
from typing import List
import secrets


class Settings(BaseSettings):
    # App
    APP_NAME: str = "DBManager"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False

    # Security
    SECRET_KEY: str = secrets.token_urlsafe(32)
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 24 hours
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Database (meta store) - MySQL
    DATABASE_URL: str = "mysql+aiomysql://root:@127.0.0.1:3306/dbmanager?charset=utf8mb4"

    # Encryption key for storing DB credentials
    ENCRYPTION_KEY: str = ""

    # CORS
    BACKEND_CORS_ORIGINS: List[str] = ["http://localhost:3000", "http://localhost:5173"]

    # Query limits
    MAX_QUERY_ROWS: int = 5000
    QUERY_TIMEOUT_SECONDS: int = 30

    # Concurrency & Performance
    WORKERS_COUNT: int = 1         # uvicorn worker 数量（生产建议 CPU*2+1）
    AI_CONCURRENCY_LIMIT: int = 5  # AI 请求最大并发数
    AI_REQUEST_TIMEOUT: int = 60   # AI 请求超时（秒）

    class Config:
        env_file = ".env"
        case_sensitive = True


settings = Settings()
