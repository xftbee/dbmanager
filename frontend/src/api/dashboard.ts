import http from './http'

export interface MetricPoint {
  timestamp: string
  value: number
}

export interface MetricSeries {
  name: string
  unit: string
  points: MetricPoint[]
}

export interface DashboardMetrics {
  instance_id: number
  instance_name: string
  db_type: string
  mysql_version?: string
  uptime_seconds?: number
  collected_at: string
  system: {
    threads_running: number
    threads_connected: number
    threads_cached: number
    max_used_connections: number
    connections_aborted: number
    connection_errors: number
  }
  innodb: {
    buffer_pool_size: number
    buffer_pool_used: number
    buffer_pool_usage_pct: number
    buffer_pool_pages_total: number
    buffer_pool_pages_free: number
    data_read: number
    data_written: number
    log_written: number
    pending_log_writes: number
    innodb_row_lock_waits: number
    innodb_row_lock_time: number
    innodb_deadlocks: number
  }
  slow_stats: {
    total_count: number
    avg_query_time?: number
    avg_rows_examined?: number
  }
  qps_tps: {
    connections: MetricSeries
    queries: MetricSeries
    com_select: MetricSeries
    com_insert: MetricSeries
    com_update: MetricSeries
    com_delete: MetricSeries
  }
  alerts: string[]
}

export interface QpsTpsSeries {
  timestamps: string[]
  qps: number[]
  tps: number[]
  connections: number[]
  running: number[]
}

export const dashboardApi = {
  /** 获取监控大盘完整指标 */
  async getMetrics(instanceId: number): Promise<DashboardMetrics> {
    const res = await http.get('/dashboard/metrics', {
      params: { instance_id: instanceId },
    })
    return res.data || res
  },

  /** 获取 QPS/TPS 时间序列 */
  async getQpsTpsSeries(instanceId: number, points = 30): Promise<QpsTpsSeries> {
    const res = await http.get('/dashboard/qps-tps-series', {
      params: { instance_id: instanceId, points },
    })
    return res.data || res
  },

  /** 手动触发一次采集 */
  async collect(instanceId: number) {
    const res = await http.post('/dashboard/collect', null, {
      params: { instance_id: instanceId },
    })
    return res.data || res
  },
}
