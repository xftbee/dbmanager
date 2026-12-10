/**
 * 维护窗口 API 封装
 *
 * 注意：http 的 response interceptor 已解包 response.data，直接返回即可。
 *
 * 时间字段一律 `YYYY-MM-DDTHH:mm:ss`（后端本地朴素时间）。前端用 datetime-local
 * 给的是 `YYYY-MM-DDTHH:mm`，后端接受 —— 不要自己加时区后缀，
 * 加了会被拆成 UTC 再比较，窗口会整体偏移 8 小时。
 */
import http from './http'

export type WindowState = 'active' | 'pending' | 'expired' | 'disabled'
export type Recurrence = 'none' | 'daily' | 'weekly'

export interface MaintenanceWindow {
  id: number
  name: string
  reason: string | null
  /** 空数组 = 全部实例 */
  instance_ids: number[]
  /** 空数组 = 全部指标 */
  metrics: string[]
  /** 默认 ["warning","info"]，不含 critical */
  levels: string[]
  start_at: string
  end_at: string
  recurrence: Recurrence
  recur_weekday: number | null
  recur_until: string | null
  enabled: boolean

  state: WindowState
  current_start: string | null
  current_end: string | null
  next_start: string | null
  next_end: string | null
  scope_label: string
  recurrence_label: string
  duration_minutes: number
  can_manage: boolean
  created_by: number | null
  created_at: string | null
}

export interface ActiveWindow {
  id: number
  name: string
  reason: string | null
  start_at: string
  end_at: string
  levels: string[]
  instance_ids: number[]
  metrics: string[]
}

export interface WindowPayload {
  name: string
  reason?: string | null
  instance_ids: number[]
  metrics: string[]
  levels: string[]
  start_at: string
  end_at: string
  recurrence: Recurrence
  recur_weekday?: number | null
  recur_until?: string | null
  enabled?: boolean
}

export const WEEKDAY_OPTIONS = [
  { value: 0, label: '周一' },
  { value: 1, label: '周二' },
  { value: 2, label: '周三' },
  { value: 3, label: '周四' },
  { value: 4, label: '周五' },
  { value: 5, label: '周六' },
  { value: 6, label: '周日' },
]

export const maintenanceApi = {
  list(state?: WindowState) {
    return http.get('/alerts/maintenance-windows', { params: state ? { state } : {} })
  },
  /** 当前生效的窗口（横幅用） */
  active() {
    return http.get('/alerts/maintenance-windows/active')
  },
  create(data: WindowPayload) {
    return http.post('/alerts/maintenance-windows', data)
  },
  update(id: number, data: Partial<WindowPayload>) {
    return http.put(`/alerts/maintenance-windows/${id}`, data)
  },
  /** 提前结束：单次窗口收 end_at，重复窗口停用 */
  end(id: number) {
    return http.post(`/alerts/maintenance-windows/${id}/end`)
  },
  remove(id: number) {
    return http.delete(`/alerts/maintenance-windows/${id}`)
  },
}
