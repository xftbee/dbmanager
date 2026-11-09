/**
 * 告警管理 API 封装
 *
 * 注意：http 的 response interceptor 已解包 response.data，
 * 此处**直接返回** http 调用结果，不要再 `.then(res => res.data)`（否则得到 undefined）。
 */
import http from './http'

// ======================== 类型定义 ========================

export interface AlertRule {
  id: number
  name: string
  instance_id: number
  /** 指标语义名，与后端 TREND_METRICS 一致 */
  metric: string
  operator: 'gt' | 'gte' | 'lt' | 'lte' | 'eq'
  threshold: number
  /** 持续满足 N 秒才触发，0 = 立即 */
  for_seconds: number
  level: 'critical' | 'warning' | 'info'
  enabled: boolean
  channel_ids: number[]
  cooldown_minutes: number
  created_at?: string
}

export interface AlertEvent {
  id: number
  rule_id: number | null
  rule_name: string | null
  instance_id: number
  instance_name: string | null
  metric: string
  metric_value: number | null
  threshold: number | null
  level: string
  message: string | null
  status: 'pending' | 'firing' | 'ack' | 'resolved'
  source: 'rule' | 'baseline'
  fired_at: string | null
  acked_at: string | null
  resolved_at: string | null
}

export interface AlertEventList {
  items: AlertEvent[]
  total: number
  page: number
  page_size: number
}

export interface AlertChannel {
  id: number
  name: string
  channel_type: 'feishu' | 'wecom' | 'dingtalk' | 'generic'
  /** 脱敏后的地址，后端不返回明文 */
  url_masked: string
  enabled: boolean
  created_at?: string
}

export interface AlertStats {
  pending: number
  firing: number
  ack: number
  resolved: number
  active_rules: number
}

/** 规则可选的指标（与后端 TREND_METRICS 一致） */
export const METRIC_OPTIONS = [
  { key: 'connection_usage_pct', label: '连接使用率', unit: '%' },
  { key: 'connections', label: '当前连接数', unit: '个' },
  { key: 'qps', label: 'QPS', unit: '次/秒' },
  { key: 'slow_queries_rate', label: '慢查询速率', unit: '次/秒' },
  { key: 'lock_waits', label: '行锁等待', unit: '个' },
  { key: 'buffer_pool_hit_ratio', label: '缓冲池命中率', unit: '%' },
  { key: 'disk_used', label: '磁盘占用', unit: 'MB' },
  { key: 'up', label: '实例连通性', unit: '' },
]

export const OPERATOR_OPTIONS = [
  { key: 'gt', label: '>' },
  { key: 'gte', label: '≥' },
  { key: 'lt', label: '<' },
  { key: 'lte', label: '≤' },
  { key: 'eq', label: '=' },
]

export const metricLabel = (key: string) =>
  METRIC_OPTIONS.find(m => m.key === key)?.label ?? key

// ======================== API ========================

export const alertApi = {
  // ---------- 规则 ----------
  listRules(instanceId?: number) {
    return http.get('/alerts/rules', { params: instanceId ? { instance_id: instanceId } : {} })
  },
  createRule(data: Partial<AlertRule>) {
    return http.post('/alerts/rules', data)
  },
  updateRule(ruleId: number, data: Partial<AlertRule>) {
    return http.put(`/alerts/rules/${ruleId}`, data)
  },
  deleteRule(ruleId: number) {
    return http.delete(`/alerts/rules/${ruleId}`)
  },

  // ---------- 事件 ----------
  listEvents(params: {
    status?: string
    level?: string
    instance_id?: number
    source?: string
    page?: number
    page_size?: number
  } = {}) {
    return http.get('/alerts/events', { params })
  },
  ackEvent(eventId: number) {
    return http.post(`/alerts/events/${eventId}/ack`)
  },
  resolveEvent(eventId: number) {
    return http.post(`/alerts/events/${eventId}/resolve`)
  },
  getStats() {
    return http.get('/alerts/stats')
  },

  // ---------- 渠道 ----------
  listChannels() {
    return http.get('/alerts/channels')
  },
  createChannel(data: { name: string; channel_type: string; url: string; headers?: Record<string, string> }) {
    return http.post('/alerts/channels', data)
  },
  updateChannel(channelId: number, data: Partial<AlertChannel> & { url?: string }) {
    return http.put(`/alerts/channels/${channelId}`, data)
  },
  deleteChannel(channelId: number) {
    return http.delete(`/alerts/channels/${channelId}`)
  },
  testChannel(channelId: number) {
    return http.post(`/alerts/channels/${channelId}/test`)
  },
}
