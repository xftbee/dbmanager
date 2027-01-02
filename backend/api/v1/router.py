from fastapi import APIRouter, Depends
from core.token_guard import enforce_token_scope
from .endpoints import auth, users, connections, instances, query, audit, permissions, monitor, knowledge, ops, workflow, masking, dashboard, tablespace, lock, scheduler, ai, sensitive_data, backup, alert, aiops, chatops, changes, topology, slo, cases, triage, verifications, metric_catalog, alert_templates, schema_diff, sql_rules, switchover, approval, sso, maintenance, oncall, playbook, instance_audit, two_factor, slow_log_import

api_router = APIRouter(prefix="/api/v1", dependencies=[Depends(enforce_token_scope)])

api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(connections.router)  # 保留兼容
api_router.include_router(instances.router)     # 实例管理
api_router.include_router(query.router)
api_router.include_router(audit.router)
api_router.include_router(permissions.router)   # 权限管理
api_router.include_router(monitor.router)       # 数据库监控
api_router.include_router(knowledge.router)     # 知识库
api_router.include_router(ops.router)          # 运维管理
api_router.include_router(workflow.router)      # SQL工单审批
api_router.include_router(masking.router)       # 数据脱敏
api_router.include_router(dashboard.router)     # 监控大盘
api_router.include_router(tablespace.router)    # 表空间分析
api_router.include_router(lock.router)          # 锁分析
api_router.include_router(scheduler.router)     # 定时任务
api_router.include_router(ai.router)            # AI辅助SQL
api_router.include_router(sensitive_data.router) # 敏感数据发现
api_router.include_router(backup.router)      # 备份恢复
api_router.include_router(alert.router)       # 告警管理
api_router.include_router(aiops.router)       # AI 运维（诊断/根因/容量/处置/巡检）
api_router.include_router(chatops.router)     # ChatOps 机器人回调与绑定
api_router.include_router(changes.router)     # 变更时间轴（RCA 事实源）
api_router.include_router(topology.router)    # 实例拓扑（轻量 CMDB / 告警收敛）
api_router.include_router(slo.router)         # SLO 错误预算与燃烧率
api_router.include_router(cases.router)       # 诊断案例库（相似故障召回）
api_router.include_router(triage.router)      # 告警自动初诊（firing 后自动跑 RCA）
api_router.include_router(verifications.router)  # 处置后验证（执行后回采同一指标）
api_router.include_router(metric_catalog.router)  # 指标目录（分类/覆盖度/云厂商对齐）
api_router.include_router(alert_templates.router)  # 告警规则模板（按库类型默认规则集）
api_router.include_router(schema_diff.router)    # 表结构对比 / 数据字典
api_router.include_router(sql_rules.router)      # SQL 审核规则（可配的拦截口径）
api_router.include_router(switchover.router)     # 切换编排（主从切换 / MGR 主节点转移）
api_router.include_router(approval.router)       # 审批策略（多级审批模板与路由预览）
api_router.include_router(sso.router)            # SSO（LDAP / OIDC）
api_router.include_router(maintenance.router)    # 维护窗口（计划内静默）
api_router.include_router(oncall.router)         # 值班排班与升级
api_router.include_router(playbook.router)       # 剧本多步编排
api_router.include_router(instance_audit.router)  # 实例账号与参数只读巡检
api_router.include_router(two_factor.router)      # 本地账号 TOTP 二次验证（2FA）
api_router.include_router(slow_log_import.router)  # 云 RDS 慢日志文本导入（reuse digest 归因）


