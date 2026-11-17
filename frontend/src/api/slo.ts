import http from './http'

// SLO 错误预算相关接口：http 拦截器已解包 response.data，调用方拿到的就是数据本身

export interface SloTier {
  long: string
  short: string
  threshold: number
  level: string
  burn_long: number | null
  burn_short: number | null
  breached: boolean
}

export interface SloStatus {
  slo_id: number
  instance_id: number
  instance_name?: string | null
  sli_type: string
  sli_title: string
  name?: string | null
  target: number
  window_days: number
  enabled: boolean
  /** healthy / info / warning / critical / exhausted / no_data / error */
  state: string
  sli?: number | null
  error_rate_pct?: number
  budget_pct?: number
  burn?: Record<string, number | null>
  burn_1h?: number | null
  budget_remaining_pct?: number | null
  hours_to_exhaust?: number | null
  tiers: SloTier[]
  message: string
  checked_at?: string
}

export interface SliType {
  key: string
  title: string
  unit: string
  default_target: number
  desc: string
}

export const sloApi = {
  /** 目标列表 + 实时状态（最严重的排前面） */
  list: (withStatus = true) =>
    http.get<any, { items: SloStatus[]; total: number }>('/aiops/slo', {
      params: { with_status: withStatus },
    }),

  /** SLI 类型枚举（含默认目标与口径说明） */
  sliTypes: () => http.get<any, { items: SliType[] }>('/aiops/slo/sli-types'),

  /** 新建/更新目标（仅 admin，按 instance_id + sli_type 幂等） */
  upsert: (body: {
    instance_id: number
    sli_type: string
    target?: number
    window_days?: number
    name?: string
    enabled?: boolean
  }) => http.put<any, SloStatus>('/aiops/slo', body),

  /** 删除目标（仅 admin） */
  remove: (sloId: number) => http.delete<any, { message: string }>(`/aiops/slo/${sloId}`),

  /** 单条实时状态 */
  status: (sloId: number) => http.get<any, SloStatus>(`/aiops/slo/${sloId}/status`),
}
