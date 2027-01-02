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
                        topology, slo, case, triage, verification, sql_rule, switchover,
                        access, tablespace, oncall, playbook, lease, ops,
                        data_classification, user_totp, slow_log_import)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await _apply_light_migrations(conn)


# ── 轻量迁移 ────────────────────────────────────────────────────────────
# `create_all` 只建**缺失的表**，不会给已有表补列。模型加了字段而库里没有，
# 启动不报错、第一次查询才炸 `Unknown column` —— 这是最难定位的一类事故
# （服务看着起来了，一用就 500）。所以这里显式对老库做 ADD/MODIFY。
#
# 口径：只做「加列」与「放宽可空」，不做删列改名 —— 后者需要人工判断数据去留，
# 交给 alembic 或 DBA，不能由启动流程擅自决定。
_ADD_COLUMNS = [
    # (表, 列, 列定义)
    ("db_instances", "env", "VARCHAR(20) NOT NULL DEFAULT 'dev'"),
    ("users", "auth_source", "VARCHAR(20) NOT NULL DEFAULT 'local'"),
    ("users", "external_id", "VARCHAR(200) NULL"),
    ("users", "sso_provider_id", "INT NULL"),
    # 会话版本号：登出时 +1，令该用户已签发的 access/refresh token 全部失效
    ("users", "token_version", "INT NOT NULL DEFAULT 0"),
    ("sql_workflows", "approval_plan", "TEXT NULL"),
    ("sql_workflows", "current_level", "INT DEFAULT 1"),
    ("sql_workflows", "total_levels", "INT DEFAULT 0"),
    ("sql_workflows", "template_id", "INT NULL"),
    ("sql_workflows", "env", "VARCHAR(20) NULL"),
    # 工单执行内容指纹（sha256(sql+实例+库)）：执行前复核，老单 NULL = 不校验
    ("sql_workflows", "sql_hash", "VARCHAR(64) NULL"),
    # 审核证据快照（4.3）：建单时规则判定留痕 JSON；老单 NULL = 无留痕，不补造
    ("sql_workflows", "review_snapshot", "TEXT NULL"),
    # 回滚单（4.2）：kind='change'|'rollback'；老单按变更单处理
    ("sql_workflows", "kind", "VARCHAR(20) NOT NULL DEFAULT 'change'"),
    ("sql_workflows", "parent_id", "INT NULL"),
    ("sql_workflows", "rollback_workflow_id", "INT NULL"),
    ("sql_workflows", "rollback_override", "TINYINT(1) NOT NULL DEFAULT 0"),
    # 表级 / 列级授权范围（JSON）。NULL = 库级授权（全表全列），
    # 老数据全是 NULL，语义正好等价于「改造前就有的库级权限」，无需回填。
    ("instance_permissions", "table_scope", "TEXT NULL"),
    ("user_instance_access", "table_scope", "TEXT NULL"),
    # 行级过滤（JSON）。NULL = 不限行，与改造前语义一致，无需回填。
    ("instance_permissions", "row_filter", "TEXT NULL"),
    ("user_instance_access", "row_filter", "TEXT NULL"),
    # 误报判定（质量看板）。false_positive 必须可空：NULL = 未判定，
    # 若给 DEFAULT 0，历史告警会被当成「已判定且真实」，误报率直接失真。
    ("alert_events", "false_positive", "TINYINT(1) NULL"),
    ("alert_events", "feedback_note", "TEXT NULL"),
    ("alert_events", "feedback_by", "INT NULL"),
    ("alert_events", "feedback_at", "DATETIME NULL"),
    # 维护窗口静默。这里的默认值 0 是**对的**：老事件确实没被任何窗口压过，
    # 与上面 false_positive 的「不能给默认值」刚好相反 —— 沉默是默认事实，
    # 而「没人判过」不是「判为真实」。
    ("alert_events", "silenced", "TINYINT(1) NOT NULL DEFAULT 0"),
    ("alert_events", "silence_window_id", "INT NULL"),
    ("alert_events", "silence_reason", "VARCHAR(255) NULL"),
    # 升级状态。escalation_step 给 DEFAULT 0 是安全的：0 就是「一步都没发」，
    # 老事件也确实没有升级过；escalation_state 留 NULL 表示「这个事件压根不升级」，
    # 与 'running'（配了策略、正在等）是两件事，不能合并成一个值。
    ("alert_rules", "escalation_policy_id", "INT NULL"),
    ("alert_events", "escalation_policy_id", "INT NULL"),
    ("alert_events", "escalation_step", "INT NOT NULL DEFAULT 0"),
    ("alert_events", "escalation_due_at", "DATETIME NULL"),
    ("alert_events", "escalation_started_at", "DATETIME NULL"),
    ("alert_events", "escalation_state", "VARCHAR(20) NULL"),
]

# 放宽可空：SSO 用户没有本地密码
_LOOSEN_NULLABLE = [
    ("users", "hashed_password", "VARCHAR(200) NULL"),
    # 登录失败/限流/SSO 失败等匿名审计事件没有 user_id；原先 NOT NULL 会让
    # 「记录审计」这一步本身 500，反而把限流/失败响应变成内部错误
    ("audit_logs", "user_id", "INT NULL"),
]

_ADD_INDEXES = [
    ("db_instances", "ix_db_instances_env", "env"),
    ("users", "ix_users_external_id", "external_id"),
    ("alert_events", "ix_alert_events_silenced", "silenced"),
    ("alert_events", "ix_alert_events_escalation_due_at", "escalation_due_at"),
    ("alert_events", "ix_alert_events_escalation_state", "escalation_state"),
]


async def _apply_light_migrations(conn):
    from sqlalchemy import inspect, text
    from core.logger import logger

    def _run(sync_conn):
        insp = inspect(sync_conn)
        tables = set(insp.get_table_names())

        for table, column, ddl in _ADD_COLUMNS:
            if table not in tables:
                continue
            cols = {c["name"] for c in insp.get_columns(table)}
            if column in cols:
                continue
            sync_conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
            logger.info(f"🔧 迁移：{table}.{column} 已补列")

        for table, column, ddl in _LOOSEN_NULLABLE:
            if table not in tables:
                continue
            cols = {c["name"]: c for c in insp.get_columns(table)}
            info = cols.get(column)
            if info is None or info.get("nullable", True):
                continue
            # SQLite 不支持 MODIFY COLUMN，且测试库不会跑到这里，直接跳过即可
            if sync_conn.dialect.name != "mysql":
                continue
            sync_conn.execute(text(f"ALTER TABLE {table} MODIFY COLUMN {column} {ddl}"))
            logger.info(f"🔧 迁移：{table}.{column} 已放宽为可空")

        # Inspector 会把表结构反射结果缓存住，而上面刚加的列不在缓存里 ——
        # 不换一个 inspector，新列的索引会在「第一次启动」被跳过，
        # 第二次启动才补上（看起来能自愈，实际是首启窗口期缺索引）。
        insp = inspect(sync_conn)

        for table, index_name, column in _ADD_INDEXES:
            if table not in tables:
                continue
            existing = {i["name"] for i in insp.get_indexes(table)}
            if index_name in existing:
                continue
            cols = {c["name"] for c in insp.get_columns(table)}
            if column not in cols:
                continue
            sync_conn.execute(text(
                f"CREATE INDEX {index_name} ON {table} ({column})"))
            logger.info(f"🔧 迁移：{table} 已补索引 {index_name}")

    await conn.run_sync(_run)
