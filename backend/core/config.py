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
    APP_ENV: str = "development"   # development / production，生产环境强制校验密钥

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

    # 允许非管理员访问的内网主机白名单（主机名 / IP / CIDR）。
    # 留空时普通用户只能测试公网地址；管理员不受此限（仅禁云元数据与链路本地）。
    DB_ALLOWED_HOSTS: List[str] = []

    # Security headers
    # P2 修复：安全相关配置
    LOGIN_MAX_ATTEMPTS: int = 5       # 登录最大尝试次数
    LOGIN_WINDOW_SECONDS: int = 300   # 登录窗口（秒）
    LOGIN_LOCKOUT_SECONDS: int = 900  # 锁定时间（秒）

    # ── 本地账号 TOTP 二次验证（issue #17）─────────────────────────────
    # 仅 local 账号启用；SSO/LDAP/OIDC 账号由外部 IdP 管认证，不启用本地 2FA
    TOTP_ISSUER: str = "DBManager"
    TOTP_PERIOD: int = 30             # 时间步长（秒）
    TOTP_DIGITS: int = 6
    TOTP_WINDOW: int = 1              # 允许前后各 N 个时间窗（手机时钟漂移）
    TOTP_BACKUP_CODE_COUNT: int = 10  # 一次性备份码数量
    # 管理员默认要求 2FA：未绑定时默认放行但登录响应标记 two_factor_setup_required=true
    # 提示绑定（避免存量部署升级后全体管理员被锁死）；置 True 则严格拦截（403 +
    # 仅能用于绑定 2FA 的短期 setup_token），存量部署启用前需先自行绑定。
    TOTP_ENFORCE_ADMIN_BINDING: bool = False
    TOTP_SETUP_TOKEN_TTL: int = 600   # 严格模式绑定票据有效期（秒）

    # ── 云 RDS 慢日志文本导入（issue #18）───────────────────────────────
    SLOW_LOG_IMPORT_MAX_BYTES: int = 5 * 1024 * 1024   # 单文件上限 5MB
    SLOW_LOG_IMPORT_MAX_LINES: int = 50000             # 单文件最大行数
    SLOW_LOG_IMPORT_DIR: str = ""                      # 目录导入根目录；留空=禁用目录拉取
    SLOW_LOG_IMPORT_DIR_MAX_FILES: int = 20            # 单次目录导入最多处理文件数
    # 反向代理场景：仅当直连对端在 TRUSTED_PROXIES 内时才信任 X-Forwarded-For，
    # 否则客户端可伪造 XFF 绕过按 IP 的维度。直连公网部署请保持 false。
    # gh-ost 二进制路径（留空则使用默认白名单路径 / PATH 中查找）
    GH_OST_PATH: str = ""
    TRUST_PROXY_HEADERS: bool = False
    TRUSTED_PROXIES: List[str] = ["127.0.0.1", "::1"]

    # OIDC redirect 模式落点白名单：允许跳转到的外部 origin（如 https://dbm.example.com）。
    # 留空时只允许站内相对路径（/...），防止 post_login_redirect 变成开放重定向。
    SSO_ALLOWED_REDIRECT_ORIGINS: List[str] = []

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

    # 服务发现回报给 vmagent 的抓取地址。必须是**抓取端能访问到本服务**的地址：
    # 同机部署填 127.0.0.1，分机部署填本机内网 IP。写成外网地址会让 vmagent 绕一圈
    # 出口再回来，既浪费带宽也容易被安全组拦。
    METRICS_SD_HOST: str = "127.0.0.1"
    METRICS_SD_PORT: int = 8000

    # AIOps · 宿主机层指标（psutil 采本机，远程实例不采）
    # 开关：关闭后 /metrics 不再输出 dbm_host_*（例如多实例共用宿主时想只看 DB 指标）
    HOST_METRICS_ENABLED: bool = True
    # 磁盘使用率观测的分区，留空则自动选（macOS 优先 /System/Volumes/Data，Linux/Windows 选根分区）
    HOST_DISK_MOUNT: str = ""

    # VictoriaMetrics 地址（趋势查询 / 告警评估使用）
    VM_BASE_URL: str = "http://127.0.0.1:8428"
    VM_QUERY_TIMEOUT: int = 10

    # ── 表空间日快照（增长预测的历史来源） ───────────────────────────
    # 关掉也不会失去功能：手动「分析/采集」时仍会记当天快照，只是历史变稀疏。
    TABLESPACE_SNAPSHOT_ENABLED: bool = True
    TABLESPACE_SNAPSHOT_HOUR: int = 3
    TABLESPACE_SNAPSHOT_MINUTE: int = 30

    # ── AI Provider（P2 诊断层） ──────────────────────────────────────
    # 主 provider：ollama（本地）/ openai / deepseek / zhipu / qwen / custom
    AI_PROVIDER: str = "ollama"
    AI_MODEL: str = "qwen3.5:latest"
    AI_BASE_URL: str = "http://127.0.0.1:11434"
    AI_API_KEY: str = ""
    # 降级 provider（主 provider 超时或报错时尝试一次，留空则关闭降级）
    AI_FALLBACK_PROVIDER: str = "ollama"
    AI_FALLBACK_MODEL: str = "gpt-oss:20b"
    AI_FALLBACK_BASE_URL: str = "http://127.0.0.1:11434"
    # 工具调用协议：json（小模型更稳） / native（OpenAI function calling） / auto
    AI_TOOL_MODE: str = "auto"
    # 关闭思考链（qwen3.5 / deepseek-r1 等）：诊断只需结论，实测 17s → 5.8s
    AI_DISABLE_THINKING: bool = True
    # 是否允许访问回环地址（本地 Ollama 必需；纯云端部署可关闭）
    AI_ALLOW_LOCAL: bool = True
    AI_LLM_TIMEOUT: int = 120          # 单次 LLM 调用超时（秒）
    AI_DIAGNOSIS_MAX_STEPS: int = 6    # 诊断 Agent 最大工具调用轮数
    AI_DIAGNOSIS_TIMEOUT: int = 240    # 单次诊断总超时（秒）
    AI_TOOL_RESULT_MAX_CHARS: int = 2000  # 单条工具结果注入上下文的最大长度

    # RAG（知识增强）
    AI_EMBED_PROVIDER: str = "ollama"
    AI_EMBED_MODEL: str = "bge-m3:latest"
    AI_EMBED_BASE_URL: str = "http://127.0.0.1:11434"
    AI_EMBED_DIM: int = 1024
    AI_RAG_TOP_K: int = 5
    AI_RAG_CHUNK_SIZE: int = 600
    AI_RAG_CHUNK_OVERLAP: int = 80
    AI_RAG_REINDEX_ON_START: bool = False   # 启动时自动补齐未索引文章

    # ── P3 处置层 ────────────────────────────────────────────────────
    CHATOPS_ENABLED: bool = False
    CHATOPS_TOKEN: str = ""            # 入站回调校验串（飞书 Verification Token）
    CHATOPS_REQUIRE_BINDING: bool = True  # 未绑定 open_id 一律拒绝
    CHATOPS_TIMEOUT: int = 60
    # 工单审批/驳回二次确认有效期（秒）：超时后需重新发起（issue #14）
    CHATOPS_CONFIRM_TTL: int = 120

    INSPECTION_ENABLED: bool = True
    INSPECTION_HOUR: int = 9           # 每日巡检触发小时（本地时区）
    INSPECTION_PUSH_CHANNEL_ID: int = 0  # 巡检报告推送的告警渠道 ID，0 = 不推送

    # AIOps · 告警自动初诊（Step 27）：告警 firing 后自动跑一次 RCA 产出初诊报告
    # 关闭后 alert_triage_reports 不再新增，手动触发接口仍可用
    TRIAGE_ENABLED: bool = True
    TRIAGE_INTERVAL_SECONDS: int = 30    # 扫描间隔
    TRIAGE_WINDOW_MINUTES: int = 30      # 初诊回看的 RCA 窗口
    TRIAGE_MAX_PER_ROUND: int = 5        # 每轮最多处理条数（防风暴打爆 RCA）
    TRIAGE_COOLDOWN_MINUTES: int = 10    # 同实例同指标冷却窗口

    # AIOps · 告警升级：firing 后按策略逐级通知（值班排班 + 升级策略）
    # 关闭后不再自动升级，事件仍保留 escalation_state 便于事后复盘
    ESCALATION_ENABLED: bool = True
    ESCALATION_INTERVAL_SECONDS: int = 30   # 扫描间隔（与评估器同频，避免两级都慢半拍）

    # AIOps · 剧本编排：人工触发后按步骤推进（诊断→处置→等待→验证→通知）
    # 关闭后已创建的运行不再自动推进，但历史记录与手动续跑仍可用
    PLAYBOOK_ENABLED: bool = True
    PLAYBOOK_INTERVAL_SECONDS: int = 10     # 等待型步骤的续跑粒度

    # AIOps · 处置后验证（Step 28）：动作执行成功后 N 分钟回采同一指标判定效果
    # 关闭后不再自动排期，手动 recheck 接口仍可用
    VERIFY_ENABLED: bool = True
    VERIFY_INTERVAL_SECONDS: int = 60    # 扫描间隔
    VERIFY_DELAY_MINUTES: int = 5        # 执行后多久回采（也是告警链路恢复的常见量级）
    VERIFY_MAX_PER_ROUND: int = 10       # 每轮最多验证条数

    # AIOps · 工单执行加固（CHG-2026-12-18-01 4.1）
    EXECUTION_STALE_SECONDS: int = 900          # running attempt 超期阈值 → RESULT_UNKNOWN
    EXECUTION_LEASE_TTL_SECONDS: int = 1800     # 实例执行租约 TTL
    EXECUTION_LEASE_HEARTBEAT_SECONDS: int = 60  # 执行期间续租间隔
    EXECUTION_WATCHDOG_ENABLED: bool = True
    EXECUTION_WATCHDOG_INTERVAL_SECONDS: int = 60

    # 工单回滚预案（CHG-2026-12-18-01 4.2）
    # 反向语句上限：超过就不再自动生成（标 unavailable），避免一条大 UPDATE 生成
    # 上万条回滚语句拖垮规则评估与审批页
    ROLLBACK_MAX_STATEMENTS: int = 500

    # 审核证据快照（CHG-2026-12-18-01 4.3）
    # 快照最多保存多少条命中（超出保留 hit_total，且不改变 risk/action 结论）
    REVIEW_SNAPSHOT_MAX_HITS: int = 200
    # 建单时 SQL 语句数上限：超限直接拒绝提交，避免评估与快照被超大脚本拖垮
    SQL_MAX_STATEMENTS: int = 1000

    # CI 只读 SQL 审核（issue #13）：批量扫描的上限，超限直接 400
    SQL_AUDIT_MAX_FILE_BYTES: int = 1_000_000      # 单文件 1MB
    SQL_AUDIT_MAX_TOTAL_BYTES: int = 4_000_000     # 单次请求全部内容 4MB
    SQL_AUDIT_MAX_FILES: int = 50
    SQL_AUDIT_MAX_INLINE: int = 200                # 内联 SQL 条数
    SQL_AUDIT_MAX_STATEMENTS: int = 1000           # 切分后语句总数

    # 后台任务选主（多 worker 下只让一个进程注册调度器/评估器/升级/巡检等）
    # 关闭后每个 worker 都会启动后台任务 —— 只在明确单 worker 部署时关闭
    LEADER_ELECTION_ENABLED: bool = True
    LEADER_LEASE_TTL_SECONDS: int = 60
    LEADER_RENEW_SECONDS: int = 15

    # 容量预测阈值（无磁盘总量指标，用绝对占用预警）
    CAPACITY_WARN_MB: float = 20480.0    # 20GB
    CAPACITY_CRIT_MB: float = 51200.0    # 50GB

    class Config:
        env_file = ".env"
        case_sensitive = True


settings = Settings()

# P0 启动检查：密钥配置警告
def _env_file_value(env_file: str, key: str) -> str:
    """读取 .env 中某个键的值（.env 由 pydantic 消费，不会进 os.environ，故需直接读文件）"""
    try:
        with open(env_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                if k.strip() == key:
                    return v.strip().strip("\"'").strip()
    except OSError:
        return ""
    return ""


# 仓库里出现过的公开示例值：任何人拿到源码都知道，生产环境出现即视为未配置
_INSECURE_SECRETS = {
    "change-this-in-production-32chars-min",
    "CHANGE_ME_USE_A_LONG_RANDOM_STRING_AT_LEAST_32_CHARS",
}
_INSECURE_ENCRYPTION_KEYS = {
    "CHANGE_ME_USE_FERNET_GENERATE_KEY_OUTPUT",
}


def _warn_insecure_defaults():
    import os
    env_file = os.path.join(os.path.dirname(__file__), "..", ".env")

    secret = os.environ.get("SECRET_KEY") or _env_file_value(env_file, "SECRET_KEY")
    enc = settings.ENCRYPTION_KEY or ""
    is_prod = str(settings.APP_ENV or "").lower() in ("production", "prod")

    if is_prod:
        problems = []
        if not secret or secret in _INSECURE_SECRETS:
            problems.append("SECRET_KEY 未设置或仍为公开示例值")
        if not enc or enc in _INSECURE_ENCRYPTION_KEYS:
            problems.append("ENCRYPTION_KEY 未设置或仍为示例值")
        if problems:
            raise RuntimeError(
                "生产环境（APP_ENV=production）密钥配置不合规：" + "；".join(problems)
                + "。请按 README「Docker 部署」生成并固定 SECRET_KEY / ENCRYPTION_KEY。"
            )

    if not secret:
        logger.warning(
            "⚠️  [SECURITY] SECRET_KEY 未从环境变量或 .env 读取，使用随机临时密钥。"
            "重启服务后所有 JWT token 将失效！生产环境请在 backend/.env 中设置固定 SECRET_KEY。"
        )
    elif secret in _INSECURE_SECRETS:
        logger.warning("⚠️  [SECURITY] SECRET_KEY 仍为公开示例值，请立即更换为随机密钥。")
    if not enc:
        logger.warning(
            "⚠️  [SECURITY] ENCRYPTION_KEY 未设置，将从 SECRET_KEY 派生。"
            "若 SECRET_KEY 变化，已存储的数据库密码将无法解密！"
            "生产环境请在 .env 中设置固定 ENCRYPTION_KEY（使用 Fernet.generate_key() 生成）。"
        )
    elif enc in _INSECURE_ENCRYPTION_KEYS:
        logger.warning("⚠️  [SECURITY] ENCRYPTION_KEY 仍为示例值，请立即更换。")


_warn_insecure_defaults()

