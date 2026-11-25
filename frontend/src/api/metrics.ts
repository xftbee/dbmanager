/**
 * 指标目录 / 覆盖度 API（M2）
 *
 * 目录是「平台元信息」：有哪些指标、属于哪类、对齐哪个云监控项。
 * 只有 `/live` 返回实例真实数值，需要实例访问权限。
 */
import http from './http'

export interface CatalogMetric {
  name: string
  category: string
  category_label: string
  layer: string
  layer_label: string
  unit: string
  kind: 'gauge' | 'counter'
  help: string
  db_types: string[]
  native: boolean
  derived: boolean
  cloud_name: string | null
  note: string
  labels: string[]
  collected: boolean
}

export interface CatalogGroup {
  category: string
  label: string
  metrics: CatalogMetric[]
}

export interface CoverageCategory {
  applicable: number
  collected: number
}

export interface Coverage {
  db_type: string
  applicable: number
  collected: number
  collected_platform: number
  pct: number
  /** 语义适用但本版 adapter 尚无采集代码的指标名（roadmap，不是「不存在」） */
  missing: string[]
  cloud_total: number
  cloud_covered: number
  cloud_pct: number | null
  cloud_missing: string[]
  cloud_gaps: Record<string, string>
  by_category: Record<string, CoverageCategory>
  by_layer: Record<string, CoverageCategory>
}

export interface CatalogResponse {
  db_type: string
  groups: CatalogGroup[]
  coverage: Coverage
}

export interface SummaryRow {
  db_type: string
  applicable: number
  collected: number
  collected_platform: number
  pct: number
  cloud_total: number
  cloud_covered: number
  cloud_pct: number | null
  adapter: boolean
}

export interface LiveSeries {
  name: string
  labels: Record<string, string>
  value: number
}

export interface LiveResponse {
  instance_id: number
  instance_name: string
  db_type: string
  lookback: string
  degraded: boolean
  count: number
  by_name: Record<string, { value: number; labels: Record<string, string> }>
  series: LiveSeries[]
}

export interface TemplateItem {
  id: number
  db_type: string
  name: string
  metric: string
  metric_title: string
  unit: string
  operator: string
  threshold: number
  for_seconds: number
  level: string
  description: string
  enabled: boolean
  sort_order: number
  available: boolean
  unavailable_reason: string
}

export interface TemplateStatusItem extends TemplateItem {
  installed: boolean
  rule_id: number | null
  rule_enabled: boolean | null
  threshold_changed: boolean
}

export interface TemplateStatus {
  instance_id: number
  instance_name: string
  db_type: string
  template_total: number
  installed: number
  installable: number
  blocked: number
  items: TemplateStatusItem[]
}

export const metricsApi = {
  catalog(params: { db_type?: string; category?: string; layer?: string; native?: boolean } = {}) {
    return http.get('/metrics/catalog', { params })
  },
  coverage(dbType?: string) {
    return http.get('/metrics/coverage', { params: dbType ? { db_type: dbType } : {} })
  },
  summary() {
    return http.get('/metrics/catalog/summary')
  },
  categories() {
    return http.get('/metrics/categories')
  },
  unsupported(dbType: string) {
    return http.get('/metrics/unsupported', { params: { db_type: dbType } })
  },
  live(instanceId: number, lookback = '10m') {
    return http.get('/metrics/live', { params: { instance_id: instanceId, lookback } })
  },
}

export const alertTemplateApi = {
  list(dbType?: string) {
    return http.get('/alerts/templates', { params: dbType ? { db_type: dbType } : {} })
  },
  status(instanceId: number) {
    return http.get('/alerts/templates/status', { params: { instance_id: instanceId } })
  },
  seed(dbType?: string) {
    return http.post('/alerts/templates/seed', null, { params: dbType ? { db_type: dbType } : {} })
  },
  apply(payload: { instance_id: number; overwrite?: boolean; channel_ids?: string }) {
    return http.post('/alerts/templates/apply', payload)
  },
}
