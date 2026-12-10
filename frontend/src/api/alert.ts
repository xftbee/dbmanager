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
  /** 升级策略 id；null/undefined = 不升级 */
  escalation_policy_id?: number | null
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
  /** 三态：null/undefined 未判定 · true 误报 · false 真实告警 */
  false_positive?: boolean | null
  feedback_note?: string | null
  /** 发出时被维护窗口静默：事件仍然落库，只是没推送 */
  silenced?: boolean
  silence_window_id?: number | null
  silence_reason?: string | null
  /** 升级：policy 为空表示该事件不升级 */
  escalation_policy_id?: number | null
  escalation_step?: number
  escalation_state?: string | null
  escalation_due_at?: string | null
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

// ======================== 质量看板 ========================

/**
 * 时延统计块。字段可缺省：样本不足时后端**不返回**数字（而不是返回 0），
 * 前端必须显示「样本不足」而不是把 0 画成一个漂亮的指标。
 */
export interface LatencyBlock {
  samples: number
  /** 有值样本 / 总事件，反映这条指标建立在多少数据上 */
  coverage_pct?: number
  insufficient: boolean
  avg_seconds?: number
  p50_seconds?: number
  p90_seconds?: number
  max_seconds?: number
  note?: string
  /** 仅 detect_lag：for_seconds=0 的样本数（恒为 0 秒，不进均值分母） */
  immediate_triggers?: number
  /** 仅 ack_latency：在 resolved 之后才补点确认的样本数 */
  acked_after_resolved?: number
}

export interface FpSummary {
  total: number
  /** 已判定 = 误报 + 真实；未判定既不算分子也不算分母 */
  judged: number
  false_positive: number
  true_positive: number
  unjudged: number
  /** 未判定为 0 条时后端不返回该字段 */
  fp_rate_pct?: number
  judged_coverage_pct?: number
  note?: string
}

export interface QualityGroupRow {
  key: string | number
  label: string
  total: number
  judged: number
  false_positive: number
  unjudged: number
  fp_rate_pct?: number
  p50_recover_seconds?: number
  p50_ack_seconds?: number
}

export interface DailyRow {
  date: string
  total: number
  false_positive: number
  true_positive: number
}

export interface ThresholdSuggestion {
  rule_id: number
  rule_name: string
  instance_id: number
  metric: string
  operator: string
  level: string
  fp_in_window: number
  current_threshold: number
  suggested_threshold: number
  anchor_value: number
  samples: number
  interceptable_events: number
  reason: string
}

export interface AlertQuality {
  window_days: number
  window_start: string
  window_end: string
  total_events: number
  fp_summary: FpSummary
  detect_lag: LatencyBlock
  ack_latency: LatencyBlock
  recover_latency: LatencyBlock
  invalid_timestamp_samples: number
  by_level: QualityGroupRow[]
  by_source: QualityGroupRow[]
  by_rule: QualityGroupRow[]
  daily: DailyRow[]
  threshold_suggestions: ThresholdSuggestion[]
  min_fp_samples: number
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
  /** 误报判定三态：true 误报 / false 真实 / null 撤销判定 */
  feedbackEvent(eventId: number, data: { false_positive: boolean | null; note?: string }) {
    return http.post(`/alerts/events/${eventId}/feedback`, data)
  },

  // ---------- 质量看板 ----------
  getQuality(params: { window_days?: number; instance_id?: number } = {}) {
    return http.get('/alerts/quality', { params })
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
