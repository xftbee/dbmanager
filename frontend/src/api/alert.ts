/**
 * 告警管理 API 封装
 */
import http from './http'

// ======================== 类型定义 ========================

export interface AlertRule {
  id: number
  name: string
  instance_id: number
  metric: string        // 连接数使用率 / 慢查询数 / 锁等待 / 磁盘使用率 / ...
  operator: string     // gt / lt / eq / gte / lte
  threshold: string     // 数值或百分比
  severity: string     // critical / warning / info
  enabled: number      // 0=禁用, 1=启用
  channels: string     // 逗号分隔: email,feishu,webhook
  cooldown_minutes: number
  created_by?: number
  created_at?: string
  updated_at?: string
  instance_name?: string
}

export interface AlertChannel {
  id: number
  name: string
  channel_type: string  // email / feishu / webhook
  config: string         // JSON配置
  enabled: number
  created_by?: number
  created_at?: string
}

export interface AlertHistory {
  id: number
  rule_id: number
  rule_name: string
  instance_id: number
  metric: string
  current_value: string
  threshold: string
  severity: string
  message?: string
  status: string         // firing / resolved
  fired_at: string
  resolved_at?: string
  instance_name?: string
}

export interface AlertMetrics {
  instance_id: number
  instance_name: string
  metrics: {
    threads_connected?: number
    threads_connected_rate?: number
    slow_queries?: number
    lock_waits?: number
    disk_usage?: number
    innodb_buffer_pool_hitrate?: number
  }
}

// ======================== API 函数 ========================

export const alertApi = {
  // ========== 指标 ==========

  /** 获取实例告警指标 */
  getMetrics(instanceId?: number) {
    const params = instanceId ? { instance_id: instanceId } : {}
    return http.get('/alert/metrics', { params }).then((res: any) => res.data)
  },

  // ========== 规则 ==========

  /** 列出告警规则 */
  listRules(instanceId?: number) {
    const params = instanceId ? { instance_id: instanceId } : {}
    return http.get('/alert/rules', { params }).then((res: any) => res.data)
  },

  /** 创建告警规则 */
  createRule(data: Partial<AlertRule>) {
    return http.post('/alert/rules', data).then((res: any) => res.data)
  },

  /** 更新告警规则 */
  updateRule(ruleId: number, data: Partial<AlertRule>) {
    return http.put(`/alert/rules/${ruleId}`, data).then((res: any) => res.data)
  },

  /** 删除告警规则 */
  deleteRule(ruleId: number) {
    return http.delete(`/alert/rules/${ruleId}`).then((res: any) => res.data)
  },

  // ========== 历史 ==========

  /** 列出告警历史 */
  listHistory(page: number = 1, pageSize: number = 50) {
    return http.get('/alert/history', {
      params: { page, page_size: pageSize }
    }).then((res: any) => res.data)
  },

  // ========== 渠道 ==========

  /** 列出告警渠道 */
  listChannels() {
    return http.get('/alert/channels').then((res: any) => res.data)
  },

  /** 创建告警渠道 */
  createChannel(data: Partial<AlertChannel>) {
    return http.post('/alert/channels', data).then((res: any) => res.data)
  },

  /** 删除告警渠道 */
  deleteChannel(channelId: number) {
    return http.delete(`/alert/channels/${channelId}`).then((res: any) => res.data)
  }
}
