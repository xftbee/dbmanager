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

export const tablespaceApi = {
  analyze(instance_id: number, database?: string, top_n = 20) {
    return http.get('/tablespace/analyze', {
      params: { instance_id, database, top_n },
    }).then((res: any) => res.data)
  },

  analyzeTable(instance_id: number, database: string, table: string) {
    return http.get('/tablespace/table-analyze', {
      params: { instance_id, database, table },
    }).then((res: any) => res.data)
  },
}
