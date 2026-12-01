import http from './http'

export interface TablespaceTable {
  schema: string
  table: string
  engine: string
  rows: number
  data_length: number
  index_length: number
  data_free: number
  total_size: number
  fragmentation_rate: number
}

export interface TablespaceSummary {
  total_tables: number
  total_size: number
  total_free: number
  overall_fragmentation_rate: number
  db_summary: Record<string, { table_count: number; total_size: number; data_free: number }>
}

export interface TablespaceResult {
  tables: TablespaceTable[]
  summary: TablespaceSummary
  fragmentation: TablespaceTable[]
  indexes: TablespaceTable[]
  suggestions: string[]
}

// 后端这两个接口直接返回业务对象（没有 `{success, data}` 包裹），
// http 拦截器已经把 axios 的 response 解成 response.data。
// 早先这里又 `.then(res => res.data)`，多解一层拿到 undefined，
// 表空间页面因此永远是空白 —— 页面自己拿到的 result 是 undefined。
export interface TrendItem {
  schema: string
  table: string
  current_bytes: number
  current_rows: number
  growth_bytes_per_day: number | null
  growth_pct_per_day: number | null
  days_to_full: number | null
  level: 'critical' | 'warning' | 'notice' | 'ok' | 'unknown'
  level_label: string
  samples: number
  span_days: number
  last_captured_on: string | null
  note: string
}

export interface TrendResult {
  instance_id: number
  days: number
  free_bytes: number | null
  free_source: string
  summary: {
    tables: number
    critical: number
    warning: number
    notice: number
    unknown: number
  }
  items: TrendItem[]
  items_total: number
  policy: {
    min_samples: number
    min_span_days: number
    keep_days: number
    note: string
  }
}

export const tablespaceApi = {
  analyze(instance_id: number, database?: string, top_n = 20) {
    return http.get('/tablespace/analyze', {
      params: { instance_id, database, top_n },
    }) as Promise<any>
  },

  analyzeTable(instance_id: number, database: string, table: string) {
    return http.get('/tablespace/table-analyze', {
      params: { instance_id, database, table },
    }) as Promise<any>
  },

  /** 采集一次快照（同日重复采集覆盖当天记录） */
  snapshot(instance_id: number, database?: string, top_n = 500) {
    return http.post('/tablespace/snapshot', null, {
      params: { instance_id, database, top_n },
    }) as Promise<{ saved: number; captured_on: string | null; note: string }>
  },

  /** 增长预测：按历史快照算日增速与写满天数 */
  trend(instance_id: number, database?: string, days = 30, top_n = 20) {
    return http.get('/tablespace/trend', {
      params: { instance_id, database, days, top_n },
    }) as Promise<TrendResult>
  },

  /** 单表历史曲线（只含真实采样点） */
  history(instance_id: number, database: string, table: string, days = 90) {
    return http.get('/tablespace/history', {
      params: { instance_id, database, table, days },
    }) as Promise<any>
  },
}
