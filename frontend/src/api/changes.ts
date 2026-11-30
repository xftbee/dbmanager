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
}

export interface ChangeList {
  total: number
  page: number
  page_size: number
  items: ChangeEvent[]
}

export interface ChangeListParams {
  instance_id?: number
  source?: string
  hours?: number
  page?: number
  page_size?: number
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
