/**
 * AIOps（P2 诊断 / P3 处置）API 封装
 *
 * 注意：http 的 response interceptor 已解包 response.data，
 * 此处直接返回 http 调用结果，不要再 `.then(res => res.data)`。
 */
import http from './http'

// ======================== 类型 ========================

export interface ToolCallTrace {
  tool: string
  args: Record<string, any>
  ms: number
  error: boolean
}

export interface RootCause {
  cause: string
  confidence: number
  evidence: string[]
}

export interface SuggestedAction {
  title: string
  action_type: string
  risk_level: 'low' | 'medium' | 'high' | 'critical'
  command: string
  rationale: string
}

export interface DiagnoseResult {
  report_id?: number
  instance_id?: number | null
  question: string
  summary: string
  level: 'critical' | 'warning' | 'info'
  confidence: number
  root_causes: RootCause[]
  evidence: { source: string; detail: string }[]
  actions: SuggestedAction[]
  timeline: { ts: string; event: string }[]
  tool_calls: ToolCallTrace[]
  steps: number
  duration_ms: number
  status: string
  error?: string | null
  model?: string
}

export interface DiagnosisReportBrief {
  id: number
  instance_id: number | null
  question: string
  summary: string
  level: string
  confidence: number
  status: string
  steps: number
  tool_calls_count: number
  duration_ms: number
  created_at: string
}

export interface RcaSuspect {
  kind: 'metric' | 'alert' | 'change' | 'topology' | 'host'
  title: string
  detail: string
  score: number
  evidence: string[]
}

export interface RcaHostMetric {
  title: string
  last: number | null
  avg: number | null
  max: number | null
  baseline: number | null
  unit: string
}

export interface RcaHostInfo {
  supported: boolean
  reason?: string | null
  metrics: Record<string, RcaHostMetric>
}

export interface RcaResult {
  instance_id: number
  instance_name: string
  db_type: string
  window: { start: string; end: string; minutes: number }
  metrics: Record<string, any>
  anomalies: any[]
  alerts: any[]
  changes: any[]
  topology?: any
  host?: RcaHostInfo
  suspects: RcaSuspect[]
  timeline: { ts: string; type: string; event: string }[]
  conclusion: string
  warnings: string[]
  /** 相似历史案例（案例库召回，Step 26） */
  similar_cases?: SimilarCases
}

export interface SimilarCase {
  id: number
  instance_id: number
  title: string
  symptom?: string | null
  root_cause?: string | null
  resolution?: string | null
  confidence: number
  effective_count: number
  ineffective_count: number
  hit_count: number
  /** 相似度 0~1（四维加权 Jaccard） */
  similarity?: number
  rank_score?: number
  same_instance?: boolean
  parts?: Record<string, number>
  signature?: Record<string, any>
}

export interface SimilarCases {
  matched: boolean
  query: Record<string, any>
  items: SimilarCase[]
  count: number
  error?: string
}

export interface CapacitySeries {
  label: string
  unit: string
  insufficient: boolean
  count?: number
  current?: number
  slope_per_day?: number
  r2?: number
  trend?: string
  stable?: boolean
  points: { date: string; value: number }[]
  forecast: { days: number; date: string; value: number }[]
  eta?: { to: string; threshold: number; days: number } | null
  limit?: number | null
}

export interface CapacityResult {
  instance_id: number
  instance_name?: string
  available: boolean
  message?: string
  history_days?: number
  generated_at?: string
  disk: CapacitySeries | null
  connections: CapacitySeries | null
  verdict?: string
  warnings?: string[]
  thresholds?: { warn_mb: number; crit_mb: number }
}

export interface SlowSqlItem {
  fingerprint: string
  sql_preview: string
  database: string | null
  calls: number
  total_ms: number
  avg_ms: number
  rows_examined: number | null
  rows_sent: number | null
  scan_amplification: number | null
  no_index_used: boolean
  tmp_disk_tables: number
  tables: string[]
  suggestions: string[]
}

export interface SlowSqlResult {
  instance_id: number
  instance_name: string
  db_type: string
  source: string
  generated_at: string
  total_sql_fingerprints: number
  total_exec_ms: number
  items: SlowSqlItem[]
  tables: { table: string; sql_count: number; total_ms: number }[]
  peak: { at: string; value: number; avg: number; hours: number } | null
  warnings: string[]
  conclusion: string
}

export interface ChangeRiskResult {
  instance_id: number
  instance_name: string
  db_type: string
  sql: string
  table: string | null
  database: string | null
  rule: { type: string; algorithm: string; online: boolean; note: string }
  table_stats: Record<string, any>
  estimate: {
    table_mb: number
    rows: number | null
    lock_seconds_estimate: number
    blocks_writes: boolean
    replica_lag_estimate_seconds: number
    algorithm: string
  }
  risk_level: string
  reasons: string[]
  long_transactions: any[]
  recommendations: string[]
  warnings: string[]
  disclaimer: string
}

export interface RemediationAction {
  id: number
  report_id: number | null
  instance_id: number
  title: string
  action_type: string
  risk_level: string
  command: string | null
  params: Record<string, any>
  rationale: string | null
  status: string
  workflow_id: number | null
  approved_by: number | null
  approved_at: string | null
  executed_at: string | null
  result: string | null
  error: string | null
  created_at: string | null
  manual_only: boolean
}

export interface InspectionBrief {
  id: number
  title: string
  level: string
  score: number | null
  trigger_type: string
  scope: string
  stats: Record<string, any>
  created_at: string
}

export interface AiOpsStatus {
  llm: {
    provider: string
    model: string
    base_url: string
    available: boolean
    models: string[]
    error?: string
    embedding: { model: string; available: boolean }
  }
  rag: { model: string; total_articles: number; indexed_articles: number; chunks: number; dim: number; coverage: number; ready: boolean }
  metrics_store: { available: boolean; base_url: string }
  features: Record<string, boolean>
}

// ======================== API ========================

export const aiopsApi = {
  status: () => http.get<any, AiOpsStatus>('/aiops/status'),
  tools: () => http.get<any, { tools: any[] }>('/aiops/tools'),

  diagnose: (payload: { question: string; instance_id?: number | null; conversation_id?: number | null; persist?: boolean }) =>
    http.post<any, DiagnoseResult>('/aiops/diagnose', payload, { timeout: 300000 }),

  reports: (params: { instance_id?: number; level?: string; page?: number; page_size?: number }) =>
    http.get<any, { total: number; page: number; page_size: number; items: DiagnosisReportBrief[] }>('/aiops/reports', { params }),

  report: (id: number) => http.get<any, any>(`/aiops/reports/${id}`),
  deleteReport: (id: number) => http.delete<any, any>(`/aiops/reports/${id}`),

  rca: (params: { instance_id: number; window_minutes?: number }) =>
    http.get<any, RcaResult>('/aiops/rca', { params }),

  capacity: (instanceId: number, days = 7) =>
    http.get<any, CapacityResult>(`/aiops/capacity/${instanceId}`, { params: { days } }),

  slowSql: (params: { instance_id: number; limit?: number; hours?: number }) =>
    http.get<any, SlowSqlResult>('/aiops/slow-sql', { params }),

  changeRisk: (payload: { instance_id: number; sql: string; database?: string }) =>
    http.post<any, ChangeRiskResult>('/aiops/change-risk', payload),

  createActions: (reportId: number) =>
    http.post<any, { created: number; items: RemediationAction[] }>(`/aiops/reports/${reportId}/actions`),

  actions: (params: { instance_id?: number; status?: string; page?: number; page_size?: number }) =>
    http.get<any, { total: number; items: RemediationAction[] }>('/aiops/actions', { params }),

  submitAction: (id: number) => http.post<any, RemediationAction>(`/aiops/actions/${id}/submit`),
  approveAction: (id: number, comment = '') => http.post<any, RemediationAction>(`/aiops/actions/${id}/approve`, { comment }),
  rejectAction: (id: number, comment = '') => http.post<any, RemediationAction>(`/aiops/actions/${id}/reject`, { comment }),
  executeAction: (id: number) => http.post<any, any>(`/aiops/actions/${id}/execute`, {}, { timeout: 120000 }),

  generateInspection: (payload: { instance_id?: number | null; use_ai?: boolean; push?: boolean }) =>
    http.post<any, any>('/aiops/inspection/generate', payload, { timeout: 180000 }),
  inspections: (params: { page?: number; page_size?: number }) =>
    http.get<any, { total: number; items: InspectionBrief[] }>('/aiops/inspection', { params }),
  inspection: (id: number) => http.get<any, any>(`/aiops/inspection/${id}`),

  ragStatus: () => http.get<any, any>('/ai/rag/status'),
  ragReindex: (force = false) => http.post<any, any>('/ai/rag/reindex', { force }, { timeout: 300000 }),
  ragSearch: (q: string, db_type?: string) =>
    http.get<any, any>('/ai/rag/search', { params: { q, db_type } }),
}

export const ACTION_TYPE_LABEL: Record<string, string> = {
  kill_session: '终止会话',
  create_index: '创建索引',
  analyze_table: '收集统计信息',
  collect_stats: '收集统计信息',
  update_param: '调整参数',
  archive_data: '数据归档',
  custom_sql: '自定义 SQL',
}

export const ACTION_STATUS_LABEL: Record<string, string> = {
  suggested: '待提交',
  pending_approval: '待审批',
  approved: '已审批',
  executing: '执行中',
  succeeded: '已完成',
  failed: '失败',
  rejected: '已拒绝',
  skipped: '已跳过',
}

export const RISK_COLOR: Record<string, string> = {
  low: '#00d9a5',
  medium: '#f0b429',
  high: '#ff8c42',
  critical: '#ff4d4f',
}
