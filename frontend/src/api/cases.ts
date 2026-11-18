import http from './http'

// 诊断案例库接口：http 拦截器已解包 response.data，调用方拿到的就是数据本身

export interface CaseSignature {
  metrics?: string[]
  alerts?: string[]
  roles?: string[]
  text?: string
}

export interface IncidentCase {
  id: number
  instance_id: number
  db_type?: string | null
  title: string
  symptom?: string | null
  root_cause?: string | null
  resolution?: string | null
  signature: CaseSignature
  tags: string[]
  /** manual / rca */
  source: string
  /** active / archived */
  status: string
  hit_count: number
  effective_count: number
  ineffective_count: number
  /** 贝叶斯平滑后的置信度 0~1，无反馈时为 0.5 */
  confidence: number
  window_minutes?: number | null
  created_by?: number | null
  created_at?: string | null
  last_hit_at?: string | null
  verified_at?: string | null
  /** 仅召回结果带：相似度 / 排序分 / 分项得分 / 是否同实例 */
  similarity?: number
  rank_score?: number
  parts?: Record<string, number>
  same_instance?: boolean
}

export interface CaseListResult {
  total: number
  page: number
  page_size: number
  items: IncidentCase[]
}

export interface CaseMatchResult {
  matched: boolean
  query: CaseSignature
  total_scanned: number
  min_score: number
  items: IncidentCase[]
  reason?: string
}

export interface CaseCreatePayload {
  instance_id: number
  title: string
  symptom?: string
  root_cause?: string
  resolution?: string
  signature?: CaseSignature
  tags?: string[]
}

export interface CaseFromRcaPayload {
  instance_id: number
  window_minutes?: number
  title: string
  symptom?: string
  root_cause?: string
  resolution?: string
  tags?: string[]
  signature?: CaseSignature
}

export const casesApi = {
  list(params: {
    instance_id?: number
    keyword?: string
    status?: string
    page?: number
    page_size?: number
  }): Promise<CaseListResult> {
    return http.get('/aiops/cases', { params }) as unknown as Promise<CaseListResult>
  },

  detail(id: number): Promise<IncidentCase> {
    return http.get(`/aiops/cases/${id}`) as unknown as Promise<IncidentCase>
  },

  create(data: CaseCreatePayload): Promise<{ created: boolean; case: IncidentCase }> {
    return http.post('/aiops/cases', data) as unknown as Promise<{ created: boolean; case: IncidentCase }>
  },

  update(id: number, data: Partial<CaseCreatePayload> & { status?: string }): Promise<IncidentCase> {
    return http.put(`/aiops/cases/${id}`, data) as unknown as Promise<IncidentCase>
  },

  remove(id: number): Promise<{ deleted: boolean }> {
    return http.delete(`/aiops/cases/${id}`) as unknown as Promise<{ deleted: boolean }>
  },

  feedback(id: number, effective: boolean): Promise<IncidentCase> {
    return http.post(`/aiops/cases/${id}/feedback`, { effective }) as unknown as Promise<IncidentCase>
  },

  /** 相似召回：不传 signature 时后端按 window_minutes 现跑一次 RCA 提特征 */
  match(data: {
    instance_id: number
    window_minutes?: number
    limit?: number
    min_score?: number
    signature?: CaseSignature
  }): Promise<CaseMatchResult> {
    return http.post('/aiops/cases/match', data) as unknown as Promise<CaseMatchResult>
  },

  fromRca(data: CaseFromRcaPayload): Promise<{ created: boolean; case: IncidentCase }> {
    return http.post('/aiops/cases/from-rca', data) as unknown as Promise<{ created: boolean; case: IncidentCase }>
  },
}
