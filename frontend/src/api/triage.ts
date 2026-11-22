import http from './http'

// 告警自动初诊接口：http 拦截器已解包 response.data

export interface TriageSuggestion {
  action_type: string
  risk: 'low' | 'medium' | 'high' | 'critical' | string
  manual_only: boolean
  reason: string
}

export interface TriageSuspect {
  kind?: string | null
  title?: string | null
  detail?: string | null
  score?: number | null
}

export interface TriageSimilarCase {
  id: number
  title: string
  similarity?: number | null
  confidence?: number | null
  resolution?: string | null
}

export interface TriageEvidence {
  trigger_metric?: string
  trigger_matched?: boolean
  /** 触发指标出现在第 2/3 位可疑项里（不是首位）——「是症状但不是根因」 */
  trigger_secondary?: boolean
  anomalies?: number
  alerts?: number
  changes?: number
  topology?: number
  host_watermark?: number
  warnings?: number
}

export interface TriageReport {
  id: number
  event_id: number
  instance_id: number
  instance_name?: string | null
  rule_name?: string | null
  metric: string
  level: string
  /** rule / anomaly / slo / topology */
  event_source?: string | null
  /** auto / manual */
  trigger: string
  /** pending / running / done / failed / skipped */
  status: string
  headline?: string | null
  confidence: number
  elapsed_ms?: number | null
  window_minutes?: number | null
  error?: string | null
  created_at?: string | null
  finished_at?: string | null
  // 详情才有
  conclusion?: string | null
  suspects?: TriageSuspect[]
  evidence?: TriageEvidence
  similar_cases?: TriageSimilarCase[]
  suggestions?: TriageSuggestion[]
}

export interface TriageListResult {
  total: number
  page: number
  page_size: number
  items: TriageReport[]
}

export interface TriageStats {
  today: { total: number; done: number; failed: number; skipped: number; pending: number }
  avg_elapsed_ms: number
  success_rate: number | null
  top_metrics: { metric: string; count: number }[]
}

export const triageApi = {
  list(params: {
    instance_id?: number
    status?: string
    level?: string
    page?: number
    page_size?: number
  }): Promise<TriageListResult> {
    return http.get('/aiops/triage', { params }) as unknown as Promise<TriageListResult>
  },

  stats(): Promise<TriageStats> {
    return http.get('/aiops/triage/stats') as unknown as Promise<TriageStats>
  },

  detail(id: number): Promise<TriageReport> {
    return http.get(`/aiops/triage/${id}`) as unknown as Promise<TriageReport>
  },

  /** 对某条告警人工补一次初诊（自动没跑到时用） */
  trigger(eventId: number): Promise<TriageReport> {
    return http.post('/aiops/triage/trigger', { event_id: eventId }) as unknown as Promise<TriageReport>
  },

  rerun(id: number): Promise<TriageReport> {
    return http.post(`/aiops/triage/${id}/rerun`) as unknown as Promise<TriageReport>
  },
}
