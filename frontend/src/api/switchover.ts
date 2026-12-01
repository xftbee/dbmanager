import http from './http'

/**
 * 切换编排 API。
 *
 * 约定：http 拦截器已把 axios response 解成 `response.data`，这里直接标类型，
 * 不再多解一层（历史坑：多解一层会让视图拿到 undefined 并整块空白）。
 */

export type SwitchoverAction = 'mysql_switchover' | 'mgr_set_primary'
export type PrecheckLevel = 'ok' | 'info' | 'warn' | 'block'
export type TaskStatus =
  | 'pending'
  | 'running'
  | 'succeeded'
  | 'failed'
  | 'rolled_back'
  | 'manual_required'
  | 'precheck_failed'

export interface GroupMember {
  instance_id: number | null
  name: string | null
  host: string | null
  port: number | null
  role: string | null
  reachable?: boolean
  version?: string | null
  read_only?: number | null
  server_id?: number | null
  server_uuid?: string | null
  member_id?: string
  state?: string | null
  member_host?: string | null
  member_port?: number | null
  delay_sec?: number | null
  io_running?: string | null
  sql_running?: string | null
}

export interface SwitchoverGroup {
  key: string
  action: SwitchoverAction
  action_label: string
  title: string
  primary: GroupMember | null
  members: GroupMember[]
  switchable: boolean
  reason: string
  topology_registered: boolean
  gtid?: boolean
  group_health?: Record<string, unknown>
}

export interface CandidateResult {
  groups: SwitchoverGroup[]
  probed_at: string
  probed_instances: number
  warnings: string[]
}

export interface PrecheckItem {
  key: string
  level: PrecheckLevel
  title: string
  detail: string
  data?: Record<string, unknown>
}

export interface PlanStep {
  key: string
  title: string
  desc?: string
  irreversible?: boolean
}

export interface ReplicationEndpoint {
  host: string
  port: number
  source: 'manual' | 'observed' | 'registered'
  note: string
}

export interface PrecheckResult {
  action: SwitchoverAction
  action_label: string
  level: PrecheckLevel
  items: PrecheckItem[]
  plan: PlanStep[]
  source: GroupMember
  target: GroupMember
  replication_endpoint: ReplicationEndpoint | null
  notes: string[]
}

export interface SwitchoverStep {
  key: string
  title: string
  status: 'running' | 'done' | 'failed'
  detail?: string | null
  data?: unknown
  sql?: string[] | null
  started_at?: string
  elapsed_ms?: number
}

export interface SwitchoverTask {
  id: number
  task_no: string
  action: SwitchoverAction
  action_label: string
  source_instance_id: number | null
  source_instance_name: string | null
  target_instance_id: number | null
  target_instance_name: string | null
  status: TaskStatus
  phase: string | null
  precheck: PrecheckResult | null
  plan: PlanStep[] | null
  steps: SwitchoverStep[]
  verify: { ok: boolean; summary: string; data?: unknown } | null
  error: string | null
  operator_name: string | null
  rollback_allowed: boolean
  rollback_reason: string
  started_at: string | null
  finished_at: string | null
  created_at: string | null
}

export interface PrecheckPayload {
  source_instance_id: number
  target_instance_id: number
  action?: SwitchoverAction | null
  replication_host?: string | null
  replication_port?: number | null
}

export const switchoverApi = {
  candidates: (refresh = false) =>
    http.get('/switchover/candidates', { params: { refresh } }) as unknown as Promise<CandidateResult>,

  precheck: (payload: PrecheckPayload) =>
    http.post('/switchover/precheck', payload) as unknown as Promise<PrecheckResult>,

  createTask: (payload: PrecheckPayload & { confirm: string }) =>
    http.post('/switchover/tasks', payload) as unknown as Promise<{
      id: number
      task_no: string
      status: TaskStatus
      action: SwitchoverAction
    }>,

  tasks: (limit = 20) =>
    http.get('/switchover/tasks', { params: { limit } }) as unknown as Promise<{
      items: SwitchoverTask[]
    }>,

  task: (id: number) => http.get(`/switchover/tasks/${id}`) as unknown as Promise<SwitchoverTask>,

  rollback: (id: number, confirm: string) =>
    http.post(`/switchover/tasks/${id}/rollback`, { confirm }) as unknown as Promise<{
      ok: boolean
      detail: string
      status: TaskStatus
    }>,

  syncTopology: () =>
    http.post('/switchover/topology/sync') as unknown as Promise<{
      created: number
      updated: number
      removed: number
      unchanged: number
      groups: number
    }>,
}

/** 预检项配色：block 红 / warn 黄 / ok 绿 / info 灰蓝 */
export const LEVEL_STYLE: Record<PrecheckLevel, { fg: string; bg: string; border: string; label: string }> = {
  block: { fg: '#f85149', bg: 'rgba(248,81,73,0.10)', border: 'rgba(248,81,73,0.35)', label: '阻断' },
  warn: { fg: '#d29922', bg: 'rgba(210,153,34,0.10)', border: 'rgba(210,153,34,0.32)', label: '警告' },
  ok: { fg: '#3fb950', bg: 'rgba(63,185,80,0.10)', border: 'rgba(63,185,80,0.30)', label: '通过' },
  info: { fg: '#58a6ff', bg: 'rgba(88,166,255,0.10)', border: 'rgba(88,166,255,0.28)', label: '说明' },
}

export const STATUS_STYLE: Record<string, { fg: string; bg: string; border: string; label: string }> = {
  pending: { fg: '#8b949e', bg: 'rgba(139,148,158,0.10)', border: 'rgba(139,148,158,0.3)', label: '排队中' },
  running: { fg: '#58a6ff', bg: 'rgba(88,166,255,0.12)', border: 'rgba(88,166,255,0.3)', label: '执行中' },
  succeeded: { fg: '#3fb950', bg: 'rgba(63,185,80,0.12)', border: 'rgba(63,185,80,0.3)', label: '成功' },
  failed: { fg: '#f85149', bg: 'rgba(248,81,73,0.12)', border: 'rgba(248,81,73,0.3)', label: '失败' },
  rolled_back: { fg: '#d29922', bg: 'rgba(210,153,34,0.12)', border: 'rgba(210,153,34,0.3)', label: '已回滚' },
  manual_required: { fg: '#f85149', bg: 'rgba(248,81,73,0.16)', border: 'rgba(248,81,73,0.4)', label: '需人工' },
  precheck_failed: { fg: '#f85149', bg: 'rgba(248,81,73,0.12)', border: 'rgba(248,81,73,0.3)', label: '预检未过' },
}

export function statusStyle(status: string) {
  return STATUS_STYLE[status] || STATUS_STYLE.pending
}
