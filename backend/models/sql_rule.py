from sqlalchemy import Column, Integer, String, DateTime, Text, ForeignKey, Index
from sqlalchemy.sql import func
from db.database import Base


class SqlAuditRule(Base):
    """SQL 审核规则

    与 `masking_rules` / `alert_rules` 的区别：那两张表管的是「数据长什么样」和
    「指标超了怎么办」，这张表管的是「这条 SQL 能不能执行」—— 它是查询链路上的
    最后一道闸门，任何一条规则的误判都会直接体现为「该拦的没拦」或「不该拦的拦了」。

    几处字段的必要性说明：

    - `code`：内置规则的稳定标识（如 `builtin.drop`）。seed 靠它做幂等 upsert，
      避免「每次重启多插一批重复规则」。自定义规则此列为 NULL。
    - `is_builtin`：内置规则**允许禁用、禁止删除**。删掉一条护栏不会留下痕迹，
      而禁用它至少还能在列表里看见「这条被关掉了」，审计时有据可查。
    - `scope_type/scope_value`：护栏需要按库类型或单实例收紧。`global` 对全部生效，
      `db_type` 匹配 `scope_value` 里的库类型（逗号分隔），`instance` 匹配实例 id。
    - `severity` 与 `action` 分开：`severity` 决定工单里记的等级（给人看的），
      `action` 决定机器怎么处理。同一件事可能是「CRITICAL 但只警告」。
    - `hit_count/last_hit_at`：没有命中统计的规则库会不断膨胀——没人敢删一条
      「不知道有没有在用」的规则。
    """
    __tablename__ = "sql_audit_rules"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    code = Column(String(64), nullable=True, unique=True)
    enabled = Column(Integer, default=1, nullable=False)  # 0=禁用, 1=启用

    # 匹配方式：regex / keyword / no_where / any
    # - regex     : Python 正则在规范化后的 SQL 上 search
    # - keyword   : 关键词短语（按词边界匹配，不要求写正则）
    # - no_where  : 结构化判定，UPDATE/DELETE 但整句没有 WHERE
    # - any       : 无条件命中（仅用于「兜底记录等级」这类规则）
    match_type = Column(String(20), nullable=False, default="regex")
    pattern = Column(Text, nullable=True)

    # 限定只在哪些语句类型上评估（逗号分隔，空=不限）。
    # 为什么需要它：`no_where` 天然同时命中 UPDATE 与 DELETE，而「DELETE 无 WHERE
    # 必须走工单」不等于「UPDATE 无 WHERE 也必须走」—— 后者是绝大多数业务更新语句
    # 的正常形态，一起拦掉会让这个功能第二天就被关停。靠 action 取最大值也救不了
    # （只能加严不能放松），必须能在**规则层面**限定作用对象。
    applies_to_type = Column(String(100), nullable=True)

    # 处置动作：block / require_approval / warn / pass
    action = Column(String(20), nullable=False, default="pass")
    # 严重度：CRITICAL / HIGH / MEDIUM / LOW
    severity = Column(String(10), nullable=False, default="LOW")
    # 命中时把语句归到哪个类型（DROP/ALTER/...），为空则沿用代码分类结果
    statement_type = Column(String(20), nullable=True)

    scope_type = Column(String(20), nullable=False, default="global")  # global / db_type / instance
    scope_value = Column(String(100), nullable=True)

    description = Column(Text, nullable=True)
    suggestion = Column(Text, nullable=True)

    priority = Column(Integer, default=100, nullable=False)
    is_builtin = Column(Integer, default=0, nullable=False)

    hit_count = Column(Integer, default=0, nullable=False)
    last_hit_at = Column(DateTime(timezone=True), nullable=True)

    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


# 评估时按 enabled + priority 全表扫描，数据量小（几十条），一个复合索引足够
Index("ix_sql_audit_rules_enabled_priority", SqlAuditRule.enabled, SqlAuditRule.priority)
