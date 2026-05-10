import http from './http'

export interface ExplainRow {
  id?: number
  select_type?: string
  table?: string
  type?: string
  possible_keys?: string
  key?: string
  key_len?: string
  ref?: string
  rows?: number
  filtered?: number
  extra?: string
  type_color?: string
  type_score?: number
  extra_info?: {
    using_index: boolean
    using_where: boolean
    using_filesort: boolean
    using_temporary: boolean
    using_join_cache: boolean
    full_scan: boolean
  }
}

export interface ExplainResult {
  sql: string
  database: string
  analyzed_sql: string
  explain_format: string
  rows: ExplainRow[]
  summary: {
    total_tables?: number
    full_scan_count?: number
    index_used_count?: number
    total_estimated_rows?: number
    has_filesort?: boolean
    has_temporary?: boolean
  }
  warnings: string[]
  suggestions: string[]
}

export const explainApi = {
  /** 获取 SQL 执行计划 */
  async getExplain(params: {
    connection_id: number
    database: string
    sql: string
  }): Promise<ExplainResult> {
    const res = await http.post('/query/explain', params)
    return res.data || res
  },
}
