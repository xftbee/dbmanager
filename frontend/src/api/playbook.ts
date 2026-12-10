/**
 * Playbook 多步编排 API
 *
 * 同 alert.ts：http 的 interceptor 已解包 response.data，这里直接返回结果。
 */
import http from './http'

// ======================== 类型 ========================

export type PlaybookStepType = 'diagnose' | 'remediate' | 'wait' | 'verify' | 'notify'

export interface PlaybookStep {
  type: PlaybookStepType
  title?: string | null
  on_fail?: 'stop' | 'continue' | 'abort'
  /** wait：等待秒数 */
  seconds?: number | null
  /** remediate：取第几条诊断建议（0~2） */
  action_index?: number | null
  /** remediate：是否自动提交审批（永远不会自动执行） */
  auto_submit?: boolean | null
  /** verify：动作未执行时是否轮询等待 */
  wait_for_execution?: boolean | null
  max_wait_minutes?: number | null
  after_minutes?: number | null
  /** notify：通知渠道 */
  channel_ids?: number[] | null
  note?: string | null
}

export interface Playbook {
  id: number
  name: string
  description?: string | null
  steps: PlaybookStep[]
  instance_ids: number[]
  enabled: boolean
  created_at?: string | null
  updated_at?: string | null
}

export interface StepPreview {
  index: number
  type: string
  type_label: string
  title: string
  on_fail: string
  note: string
  needs_event: boolean
}

export interface DryRunResult {
  playbook_id: number
  name: string
  total_steps: number
  needs_event: boolean
  steps: StepPreview[]
}

export interface StepRun {
  id: number
  step_index: number
  step_type: string
  title?: string | null
  status: string
  started_at?: string | null
  finished_at?: string | null
  detail: Record<string, any>
  error?: string | null
}

export interface PlaybookRun {
  id: number
  playbook_id?: number | null
  playbook_name?: string | null
  event_id?: number | null
  instance_id?: number | null
  status: string
  current_step: number
  total_steps: number
  next_due_at?: string | null
  started_at?: string | null
  finished_at?: string | null
  triggered_by?: number | null
  error?: string | null
  context: Record<string, any>
  steps?: StepRun[] | null
}

export interface PlaybookRunList {
  total: number
  items: PlaybookRun[]
}

// ======================== 文案 ========================

export const STEP_TYPE_TEXT: Record<string, string> = {
  diagnose: '诊断',
  remediate: '处置',
  wait: '等待',
  verify: '验证',
  notify: '通知',
}

export const STEP_TYPE_HINT: Record<string, string> = {
  diagnose: '对关联告警跑一次自动初诊（RCA），产出报告供后续步骤使用',
  remediate: '从诊断报告取一条建议生成处置动作并提交审批；不会自动执行',
  wait: '等待若干秒，不占用服务进程；到期由执行器继续',
  verify: '为处置动作排期回采验证；动作未执行时可轮询等待',
  notify: '把执行结果发到指定渠道',
}

export const ON_FAIL_TEXT: Record<string, string> = {
  stop: '失败即停',
  continue: '记失败继续',
  abort: '终止并跳过后续',
}

export const RUN_STATUS_TEXT: Record<string, string> = {
  pending: '待执行',
  running: '执行中',
  waiting: '等待中',
  succeeded: '已完成',
  failed: '失败',
  aborted: '已终止',
  cancelled: '已取消',
}

export const STEP_STATUS_TEXT: Record<string, string> = {
  pending: '待执行',
  running: '执行中',
  waiting: '等待中',
  done: '完成',
  failed: '失败',
  skipped: '已跳过',
}

/** 状态 → 颜色（深色主题下的可读配色） */
export const RUN_STATUS_COLOR: Record<string, string> = {
  pending: '#6b7280',
  running: '#1E90FF',
  waiting: '#FFA502',
  succeeded: '#2ED573',
  failed: '#FF4757',
  aborted: '#FF4757',
  cancelled: '#6b7280',
}

// ======================== 接口 ========================

export const playbookApi = {
  list(params?: { keyword?: string; enabled?: boolean }) {
    return http.get('/playbooks', { params: params || {} })
  },
  stepTypes() {
    return http.get('/playbooks/step-types')
  },
  validate(steps: PlaybookStep[]) {
    return http.post('/playbooks/validate', { steps })
  },
  get(id: number) {
    return http.get(`/playbooks/${id}`)
  },
  create(data: { name: string; description?: string | null; steps: PlaybookStep[]; instance_ids?: number[]; enabled?: boolean }) {
    return http.post('/playbooks', data)
  },
  update(id: number, data: { name?: string; description?: string | null; steps?: PlaybookStep[]; instance_ids?: number[]; enabled?: boolean }) {
    return http.put(`/playbooks/${id}`, data)
  },
  remove(id: number) {
    return http.delete(`/playbooks/${id}`)
  },
  dryRun(id: number, eventId?: number) {
    return http.post(`/playbooks/${id}/dry-run`, null, {
      params: eventId ? { event_id: eventId } : {},
    })
  },

  // ---------- 运行 ----------
  start(playbookId: number, eventId?: number | null) {
    return http.post(`/playbooks/${playbookId}/runs`, { event_id: eventId || null })
  },
  listRuns(params?: { playbook_id?: number; event_id?: number; status?: string; page?: number; page_size?: number }) {
    return http.get('/playbooks/runs', { params: params || {} })
  },
  getRun(runId: number) {
    return http.get(`/playbooks/runs/${runId}`)
  },
  resume(runId: number) {
    return http.post(`/playbooks/runs/${runId}/resume`)
  },
  cancel(runId: number) {
    return http.post(`/playbooks/runs/${runId}/cancel`)
  },
  runsOfEvent(eventId: number) {
    return http.get(`/playbooks/by-event/${eventId}/runs`)
  },
}
