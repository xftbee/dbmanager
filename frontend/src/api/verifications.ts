import http from './http'

// 处置后验证接口：http 拦截器已解包 response.data

export interface Verification {
  id: number
  action_id: number
  instance_id: number
  instance_name?: string | null
  action_type?: string | null
  action_title?: string | null
  metric?: string | null
  metric_title?: string | null
  /** lower_better / higher_better */
  direction?: string | null
  threshold?: number | null
  baseline_value?: number | null
  baseline_from?: string | null
  baseline_to?: string | null
  after_value?: number | null
  after_from?: string | null
  after_to?: string | null
  delta_pct?: number | null
  /** pending / done / failed / skipped */
  status: string
  /** effective / ineffective / worsened / inconclusive */
  verdict?: string | null
  rollback_suggested: boolean
  note?: string | null
  check_after_minutes?: number | null
  due_at?: string | null
  attempts: number
  sampled_at?: string | null
  case_id?: number | null
  case_feedback_at?: string | null
  error?: string | null
  created_at?: string | null
  finished_at?: string | null
}

export interface VerificationListResult {
  total: number
  page: number
  page_size: number
  items: Verification[]
}

export interface VerificationStats {
  today: { total: number; done: number; pending: number; failed: number; skipped: number }
  verdicts: { effective: number; ineffective: number; worsened: number; inconclusive: number }
  effective_rate: number | null
  rollback_suggested: number
}

export const verificationsApi = {
  list(params: {
    instance_id?: number
    status?: string
    verdict?: string
    page?: number
    page_size?: number
  }): Promise<VerificationListResult> {
    return http.get('/aiops/verifications', { params }) as unknown as Promise<VerificationListResult>
  },

  stats(): Promise<VerificationStats> {
    return http.get('/aiops/verifications/stats') as unknown as Promise<VerificationStats>
  },

  detail(id: number): Promise<Verification> {
    return http.get(`/aiops/verifications/${id}`) as unknown as Promise<Verification>
  },

  /** 给已执行成功的动作补排一条验证（历史动作补课） */
  schedule(actionId: number, delayMinutes?: number): Promise<{ created: boolean; verification: Verification }> {
    const body: any = { action_id: actionId }
    if (delayMinutes != null) body.delay_minutes = delayMinutes
    return http.post('/aiops/verifications/schedule', body) as unknown as Promise<{ created: boolean; verification: Verification }>
  },

  /** 立即回采重判 */
  recheck(id: number): Promise<Verification> {
    return http.post(`/aiops/verifications/${id}/recheck`) as unknown as Promise<Verification>
  },

  /** 把结论回写到案例库（人工确认触发） */
  feedbackCase(id: number, caseId: number, effective?: boolean): Promise<any> {
    const body: any = { case_id: caseId }
    if (effective != null) body.effective = effective
    return http.post(`/aiops/verifications/${id}/feedback-case`, body) as unknown as Promise<any>
  },
}
