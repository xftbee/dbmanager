from pydantic_settings import BaseSettings
from typing import List
import secrets
import logging

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    # App
    APP_NAME: str = "DBManager"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False

    # Security
    # P0 修复：SECRET_KEY 必须从环境变量读取固定值
    # 开发时默认随机生成（重启后所有 JWT 失效），生产必须在 .env 中设置固定值
    SECRET_KEY: str = secrets.token_urlsafe(32)
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 24 hours
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Database (meta store) - MySQL
    DATABASE_URL: str = "mysql+aiomysql://root:@127.0.0.1:3306/dbmanager?charset=utf8mb4"

    # Encryption key for storing DB credentials
    # P0 修复：生产环境必须通过 .env 设置，否则每次重启密钥变化导致已加密密码无法解密
    ENCRYPTION_KEY: str = ""

    # CORS — P2 修复：生产环境必须通过 .env 明确配置允许的域名
    # 示例: BACKEND_CORS_ORIGINS=["https://dbmanager.example.com","https://admin.example.com"]
    BACKEND_CORS_ORIGINS: List[str] = ["http://localhost:3000", "http://localhost:5173"]

    # Query limits
    MAX_QUERY_ROWS: int = 5000
    QUERY_TIMEOUT_SECONDS: int = 30

    # Security headers
    # P2 修复：安全相关配置
    LOGIN_MAX_ATTEMPTS: int = 5       # 登录最大尝试次数
    LOGIN_WINDOW_SECONDS: int = 300   # 登录窗口（秒）
    LOGIN_LOCKOUT_SECONDS: int = 900  # 锁定时间（秒）

    # Concurrency & Performance
    WORKERS_COUNT: int = 1         # uvicorn worker 数量（生产建议 CPU*2+1）
    AI_CONCURRENCY_LIMIT: int = 5  # AI 请求最大并发数
    AI_REQUEST_TIMEOUT: int = 60   # AI 请求超时（秒）

    # AIOps · Prometheus 指标导出
    # /metrics 端点不走 JWT（由 vmagent/VM 抓取），改用固定 Token + IP 白名单双重保护
    # 生产环境必须在 .env 中设置随机 METRICS_TOKEN，且只允许抓取器所在 IP
    METRICS_TOKEN: str = ""
    METRICS_ALLOWED_IPS: List[str] = ["127.0.0.1", "::1"]
    METRICS_DISK_CACHE_TTL: int = 300   # 磁盘用量查询缓存（秒），避免频繁扫 information_schema
    METRICS_SCRAPE_TIMEOUT: int = 5     # 单次采集超时（秒）

    # VictoriaMetrics 地址（趋势查询 / 告警评估使用）
    VM_BASE_URL: str = "http://127.0.0.1:8428"
    VM_QUERY_TIMEOUT: int = 10

    class Config:
        env_file = ".env"
        case_sensitive = True


settings = Settings()

# P0 启动检查：密钥配置警告
def _warn_insecure_defaults():
    import os
    env_file = os.path.join(os.path.dirname(__file__), "..", ".env")
    has_env = os.path.exists(env_file)

    if not has_env or not os.environ.get("SECRET_KEY"):
        logger.warning(
            "⚠️  [SECURITY] SECRET_KEY 未从环境变量读取，使用随机临时密钥。"
            "重启服务后所有 JWT token 将失效！生产环境请在 .env 中设置固定 SECRET_KEY。"
        )
    if not settings.ENCRYPTION_KEY:
        logger.warning(
            "⚠️  [SECURITY] ENCRYPTION_KEY 未设置，将从 SECRET_KEY 派生。"
            "若 SECRET_KEY 变化，已存储的数据库密码将无法解密！"
            "生产环境请在 .env 中设置固定 ENCRYPTION_KEY（使用 Fernet.generate_key() 生成）。"
        )


_warn_insecure_defaults()

