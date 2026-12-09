import http from './http'

/**
 * 变更时间轴 API。
 *
 * 约定：http 拦截器已把 axios 的 response 解成 `response.data`，这里直接用
 * `as unknown as Promise<T>` 标注返回类型，不再多解一层。
 */

export type ChangeSource =
  | 'workflow'
  | 'remediation'
  | 'backup'
  | 'config'
  | 'scale'
  | 'replication'
  | 'manual'

export interface ChangeAlert {
  id: number
  instance_id: number | null
  instance_name: string | null
  level: string
  metric: string
  message: string | null
  status: string
  source: string
  fired_at: string | null
}

export interface ChangeEvent {
  id: number
  instance_id: number | null
  instance_name: string | null
  source: ChangeSource
  source_label: string
  title: string
  detail: unknown
  trace_id: string | null
  operator_id: number | null
  operator_name: string | null
  occurred_at: string | null
  created_at: string | null
  /** 变更之后 alert_window_minutes 内、同实例的告警数（因果提示，不是断言） */
  related_alert_count: number
  related_alerts: ChangeAlert[]
}

export interface ChangeList {
  total: number
  page: number
  page_size: number
  items: ChangeEvent[]
  /** 同窗口告警，与变更叠在同一条时间轴上 */
  alerts: ChangeAlert[]
  alert_window_minutes: number
  /** 告警超过上限被截断：此时关联计数可能偏小，界面要如实提示 */
  alerts_truncated: boolean
}

export interface ChangeListParams {
  instance_id?: number
  source?: string
  hours?: number
  page?: number
  page_size?: number
  /** 拉同窗口告警并计算因果关联 */
  include_alerts?: boolean
  alert_window_minutes?: number
}

export interface ChangeCreatePayload {
  title: string
  instance_id?: number | null
  source?: ChangeSource
  detail?: Record<string, unknown> | null
  occurred_at?: string | null
}

export interface ChangeSourceOption {
  value: ChangeSource
  label: string
}

export const changesApi = {
  /** 时间轴查询。`hours` 是滑动窗口（近 N 小时），不是自然日 */
  list: (params: ChangeListParams) =>
    http.get('/changes', { params }) as unknown as Promise<ChangeList>,

  /** 来源枚举。不从后端写死一份 —— 新增来源时前端零改动 */
  sources: () => http.get('/changes/sources') as unknown as Promise<ChangeSourceOption[]>,

  /** 人工登记平台外变更（发版、扩容、手工切换等） */
  create: (payload: ChangeCreatePayload) =>
    http.post('/changes', payload) as unknown as Promise<ChangeEvent>,
}

/**
 * 来源配色。
 *
 * 只给「会进时间轴的人工/自动事件」配色，未知来源回落灰色 —— 后端加了新来源
 * 时页面不会整块变白，只是暂时没有专属颜色。
 */
export const SOURCE_COLORS: Record<string, { fg: string; bg: string; border: string }> = {
  workflow: { fg: '#58a6ff', bg: 'rgba(88,166,255,0.12)', border: 'rgba(88,166,255,0.3)' },
  remediation: { fg: '#a371f7', bg: 'rgba(163,113,247,0.12)', border: 'rgba(163,113,247,0.3)' },
  backup: { fg: '#3fb950', bg: 'rgba(63,185,80,0.12)', border: 'rgba(63,185,80,0.3)' },
  config: { fg: '#d29922', bg: 'rgba(210,153,34,0.12)', border: 'rgba(210,153,34,0.3)' },
  scale: { fg: '#39c5cf', bg: 'rgba(57,197,207,0.12)', border: 'rgba(57,197,207,0.3)' },
  replication: { fg: '#f0883e', bg: 'rgba(240,136,62,0.12)', border: 'rgba(240,136,62,0.3)' },
  manual: { fg: '#8b949e', bg: 'rgba(139,148,158,0.12)', border: 'rgba(139,148,158,0.3)' },
}

export function sourceColor(source: string) {
  return SOURCE_COLORS[source] || SOURCE_COLORS.manual
}

/**
 * 告警级别配色。与项目其它页面（Monitor / Triage）保持同一套语义：
 * critical 红、warning 琥珀、其余灰。未知级别按 warning 处理 ——
 * 把未知级别的告警画成灰色，等于劝值班人忽略它。
 */
export const ALERT_LEVEL_COLORS: Record<string, string> = {
  critical: '#f85149',
  warning: '#d29922',
  info: '#8b949e',
}

export function alertLevelColor(level: string) {
  return ALERT_LEVEL_COLORS[level] || ALERT_LEVEL_COLORS.warning
}

export const ALERT_LEVEL_LABELS: Record<string, string> = {
  critical: '严重',
  warning: '警告',
  info: '提示',
}
