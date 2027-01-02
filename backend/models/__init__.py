"""
模型包入口：**在这里把全部模型导入一遍**。

为什么要这么做
--------------
SQLAlchemy 的 `Base.metadata` 只有在模型类被导入时才认识这张表。外键是
延迟解析的：`alert_events.escalation_policy_id` 指向 `escalation_policies`，
如果 escalation 模型没被导入，第一次 flush 会抛

    Foreign key associated with column 'alert_events.escalation_policy_id'
    could not find table 'escalation_policies'

而且这个错**不会在建表时暴露**，只在某个恰好用到该模型的请求/用例里炸。
之前踩过两次：只 `import models.alert` 不够，还要 import 它外键指向的
`models.user`；每加一张有外键的表，就得让所有调用方一起改 import。

把导入集中到这里后，「import 任何子模块」都会先执行本文件，
metadata 永远是完整的。
"""
from models import (  # noqa: F401
    access,
    ai,
    alert,
    audit_log,
    backup,
    case,
    change,
    connection,
    data_classification,
    instance,
    knowledge,
    lease,
    masking_rule,
    oncall,
    ops,
    permission,
    playbook,
    query_favorite,
    scheduled_task,
    slow_log_import,
    slow_query,
    slo,
    sql_rule,
    switchover,
    tablespace,
    topology,
    triage,
    user,
    user_totp,
    verification,
    workflow,
)
