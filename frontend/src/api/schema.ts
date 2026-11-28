import http from './http'

/**
 * 表结构对比 / 数据字典 API。
 *
 * 约定：后端统一返回 `{ success, data }`，http 拦截器已经把 axios 的
 * `response` 解成 `response.data`，所以这里再 `.then(res => res.data)`
 * 就得到业务对象本身。调用方（视图）直接用，不要再 `.data` 一次 ——
 * 多解一层拿到的是 undefined，页面上会表现为「接口成功但一片空白」。
 */

// ==================== 类型 ====================

export interface ColumnSnap {
  name: string
  position: number
  data_type: string
  nullable: boolean
  default: string | null
  extra: string
  charset: string | null
  collation: string | null
  comment: string
  generated: string | null
  auto_increment: boolean
}

export interface IndexColumnSnap {
  name: string
  position: number
  prefix_length: number | null
  descending: boolean
  expression: string | null
}

export interface IndexSnap {
  name: string
  unique: boolean
  columns: IndexColumnSnap[]
  column_names: string[]
  index_type: string
  comment: string
  visible: boolean
  primary: boolean
}

export interface TableSnap {
  database: string
  table: string
  engine: string | null
  charset: string | null
  collation: string | null
  comment: string
  table_type: string
  partition_key: string | null
  est_rows: number | null
  raw_ddl: string | null
  column_count: number
  index_count: number
  columns: ColumnSnap[]
  indexes: IndexSnap[]
}

export interface SchemaSnapshot {
  database: string
  db_type: string
  instance_id: number
  instance_name: string
  host: string
  supported: boolean
  table_count: number
  errors: string[]
  tables: TableSnap[]
}

export type Severity = 'danger' | 'warning' | 'info'

export interface DiffItem {
  kind: string
  object: string
  severity: Severity
  left: string | null
  right: string | null
  detail: string
  ddl: string | null
  manual_reason: string | null
}

export interface TableDiff {
  table: string
  status: 'only_source' | 'only_target' | 'changed' | 'same'
  items: DiffItem[]
  change_count: number
  danger_count: number
  warning_count: number
  info_count: number
}

export interface SchemaDiffResult {
  source: {
    instance_id: number
    instance_name: string
    db_type: string
    database: string
    table_count: number
    errors: string[]
  }
  target: {
    instance_id: number
    instance_name: string
    db_type: string
    database: string
    table_count: number
    errors: string[]
  }
  cross_family: boolean
  summary: {
    total_tables: number
    same: number
    changed: number
    only_source: number
    only_target: number
    total_changes: number
    danger: number
    warning: number
    info: number
  }
  ddl: string
  warnings: string[]
  tables: TableDiff[]
}

export interface CompareSide {
  instance_id: number
  database: string
  tables?: string[]
}

export interface ComparePayload {
  source: CompareSide
  target: CompareSide
  include_same?: boolean
  include_ddl?: boolean
}

// ==================== API ====================

export const schemaApi = {
  /** 各数据库类型是否支持结构对比 */
  capabilities() {
    return http.get('/schema/capabilities').then((res: any) => res.data)
  },

  /** 实例下的库列表 */
  databases(instanceId: number) {
    return http.get('/schema/databases', { params: { instance_id: instanceId } })
      .then((res: any) => res.data)
  },

  /** 单库结构快照 */
  snapshot(instanceId: number, database: string, tables?: string[], includeDdl = false) {
    return http.post('/schema/snapshot', {
      instance_id: instanceId,
      database,
      tables,
      include_ddl: includeDdl,
    }).then((res: any) => res.data as SchemaSnapshot)
  },

  /** 双库结构对比（source = 基准，target = 待改） */
  compare(payload: ComparePayload) {
    return http.post('/schema/compare', payload).then((res: any) => res.data as SchemaDiffResult)
  },

  /**
   * 数据字典下载。
   *
   * 走 blob 而不是拼 URL：接口要带 Authorization 头，直接用
   * `window.open('/api/v1/...')` 会 401。
   */
  async downloadDictionary(
    instanceId: number,
    database: string,
    format: 'html' | 'csv' | 'markdown',
    tables?: string[],
    title?: string,
  ): Promise<{ blob: Blob; filename: string }> {
    const blob: any = await http.post(
      '/schema/dictionary',
      { instance_id: instanceId, database, tables, format, title },
      { responseType: 'blob' },
    )
    const stamp = new Date()
      .toISOString().slice(0, 16).replace(/[-:T]/g, '')
    const ext = format === 'markdown' ? 'md' : format
    return {
      blob: blob as Blob,
      filename: `dict-${database}-${stamp}.${ext}`,
    }
  },
}
