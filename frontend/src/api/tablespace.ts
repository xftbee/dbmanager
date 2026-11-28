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
}
