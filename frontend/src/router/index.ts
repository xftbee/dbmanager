import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '../stores/auth'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/login',
      name: 'Login',
      component: () => import('../views/auth/LoginView.vue'),
      meta: { public: true }
    },
    {
      path: '/sso/callback',
      name: 'SsoCallback',
      component: () => import('../views/auth/SsoCallbackView.vue'),
      meta: { public: true }
    },
    {
      path: '/',
      component: () => import('../views/workspace/WorkspaceLayout.vue'),
      meta: { requiresAuth: true },
      children: [
        { path: '', redirect: '/query' },
        { path: 'query', name: 'Query', component: () => import('../views/query/QueryView.vue') },
        { path: 'instances', name: 'Instances', component: () => import('../views/connections/InstancesView.vue') },
        { path: 'connections', name: 'Connections', component: () => import('../views/connections/ConnectionsView.vue') }, // 兼容旧链接
        { path: 'data-browser', name: 'DataBrowser', component: () => import('../views/data-browser/DataBrowserView.vue') },
        { path: 'import-export', name: 'ImportExport', component: () => import('../views/import-export/ImportExportView.vue') }, // 兼容旧链接
        { path: 'export', name: 'Export', component: () => import('../views/import-export/ExportView.vue') },
        { path: 'import', name: 'Import', component: () => import('../views/import-export/ImportView.vue') },
        { path: 'audit', name: 'Audit', component: () => import('../views/audit/AuditView.vue') },
        { path: 'permissions', name: 'Permissions', component: () => import('../views/users/PermissionsView.vue') },
        { path: 'users', name: 'Users', component: () => import('../views/users/UsersView.vue') },
        { path: 'monitor', name: 'Monitor', component: () => import('../views/monitor/MonitorView.vue') },
        { path: 'health/:id', name: 'HealthScore', component: () => import('../views/monitor/HealthScoreView.vue') },
        { path: 'ops', name: 'Ops', component: () => import('../views/ops/OpsLayout.vue') },
        { path: 'backup', name: 'Backup', component: () => import('../views/ops/BackupView.vue') },
        { path: 'diagnostics', name: 'Diagnostics', component: () => import('../views/ops/DiagnosticsView.vue') },
        { path: 'knowledge', name: 'Knowledge', component: () => import('../views/knowledge/KnowledgeView.vue') },
        // 第一阶段：安全管控
        { path: 'workflow', name: 'Workflow', component: () => import('../views/workflow/WorkflowView.vue') },
        // 审批策略（多级审批模板与路由预览）
        { path: 'approval-policy', name: 'ApprovalPolicy', component: () => import('../views/approval/ApprovalPolicyView.vue') },
        // SSO 与 API Token
        { path: 'sso', name: 'Sso', component: () => import('../views/users/SsoView.vue') },
        { path: 'tokens', name: 'Tokens', component: () => import('../views/users/TokensView.vue') },
        { path: 'changes', name: 'Changes', component: () => import('../views/ops/ChangeTimelineView.vue') },
        { path: 'masking', name: 'Masking', component: () => import('../views/masking/MaskingRulesView.vue') },
        { path: 'sensitive-data', name: 'SensitiveData', component: () => import('../views/masking/SensitiveDataDiscoveryView.vue') },
        // 第二阶段：监控大盘 + 执行计划
        { path: 'monitor-dashboard', name: 'Dashboard', component: () => import('../views/monitor/DashboardView.vue') },
        { path: 'explain', name: 'Explain', component: () => import('../views/query/ExplainView.vue') },
        // 第四阶段：定时任务 + AI
        { path: 'scheduler', name: 'Scheduler', component: () => import('../views/scheduler/SchedulerView.vue') },
        { path: 'ai-assistant', name: 'AIAssistant', component: () => import('../views/ai/AIAssistantView.vue') },
        { path: 'sql-optimizer', name: 'SQLOptimizer', component: () => import('../views/ai/SQLOptimizerView.vue') },
        // P2/P3：AIOps 诊断与处置
        { path: 'aiops/diagnosis', name: 'AIOpsDiagnosis', component: () => import('../views/aiops/DiagnosisView.vue') },
        { path: 'aiops/actions', name: 'AIOpsActions', component: () => import('../views/aiops/RemediationView.vue') },
        { path: 'aiops/inspection', name: 'AIOpsInspection', component: () => import('../views/aiops/InspectionView.vue') },
        { path: 'aiops/slo', name: 'AIOpsSlo', component: () => import('../views/aiops/SloView.vue') },
        { path: 'aiops/cases', name: 'AIOpsCases', component: () => import('../views/aiops/CaseView.vue') },
        { path: 'aiops/triage', name: 'AIOpsTriage', component: () => import('../views/aiops/TriageView.vue') },
        { path: 'aiops/verifications', name: 'AIOpsVerifications', component: () => import('../views/aiops/VerificationView.vue') },
        { path: 'aiops/metric-catalog', name: 'MetricCatalog', component: () => import('../views/aiops/MetricCatalogView.vue') },
        // 表结构对比 / 数据字典
        { path: 'schema-diff', name: 'SchemaDiff', component: () => import('../views/schema/SchemaDiffView.vue') },
        { path: 'data-dictionary', name: 'DataDictionary', component: () => import('../views/schema/DataDictionaryView.vue') },
        // SQL 审核规则（可配的拦截口径）
        { path: 'sql-rules', name: 'SqlRules', component: () => import('../views/rules/SqlRuleView.vue') },
        // 切换编排（主从切换 / MGR 主节点转移）
        { path: 'switchover', name: 'Switchover', component: () => import('../views/ops/SwitchoverView.vue') },
      ]
    },
    { path: '/:pathMatch(.*)*', redirect: '/' }
  ]
})

router.beforeEach((to, from) => {
  const auth = useAuthStore()
  auth.loadFromStorage()
  if (to.meta.requiresAuth && !auth.isLoggedIn) {
    return '/login'
  } else if (to.path === '/login' && auth.isLoggedIn) {
    return '/'
  }
})

export default router
