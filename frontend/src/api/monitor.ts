/**
 * 数据库监控 API 封装
 */
import http from './http'

export interface ProcessInfo {
  id?: number
  user?: string
  host?: string
  database?: string
  command?: string
  state?: string
  time?: number
  info?: string
  rows_sent?: number
  rows_examined?: number
}

export interface SessionInfo {
  id?: number
  user?: string
  host?: string
  database?: string
  command?: string
  state?: string
  time?: number
  current_sql?: string
  rows_sent?: number
  rows_examined?: number
  thread_id?: number
}

export interface TransactionInfo {
  trx_id?: number
  trx_state?: string
  trx_started?: string
  trx_rows_locked?: number
  trx_rows_modified?: number
  trx_mysql_thread_id?: number
  thread_id?: number
  duration_sec?: number
}

export interface LockInfo {
  lock_id?: string
  lock_trx_id?: number
  lock_mode?: string
  lock_type?: string
  lock_table?: string
  lock_index?: string
  lock_data?: string
  object_schema?: string
  object_name?: string
  index_name?: string
  thread_id?: number
}

export interface LockWaitInfo {
  requesting_trx_id?: number
  blocking_trx_id?: number
  requesting_lock_id?: string
  blocking_lock_id?: string
  requesting_thread_id?: number
  blocking_thread_id?: number
  lock_mode?: string
}

export interface DeadlockInfo {
  detected_time?: string
  transaction_1?: string
  transaction_2?: string
  victim_thread?: number
  victim_transaction?: string
  wait_graph?: string
  raw_status?: string
}

export interface SlowQueryInfo {
  id?: number
  sql_text?: string
  db_name?: string
  last_seen?: string
  query_time_sec?: number
  lock_time_sec?: number
  rows_sent?: number
  rows_examined?: number
  user?: string
  hostname?: string
  count?: number
  sample_sql?: string
}

export interface MonitorStats {
  instance_id: number
  instance_name: string
  db_type: string
  mysql_version?: string
  uptime_seconds?: number
  total_connections: number
  active_connections: number
  max_connections: number
  connection_usage_pct: number
  threads_connected: number
  threads_running: number
  threads_cached: number
  open_tables: number
  slow_query_count: number
  long_transaction_count: number
  lock_count: number
  deadlock_count: number
}

export interface MonitorOverviewResponse {
  stats: MonitorStats
  recent_deadlocks: DeadlockInfo[]
  long_transactions: TransactionInfo[]
}

const BASE = '/monitor'

export const monitorApi = {
  // 监控概览（http interceptor 已解包 response.data，直接返回即可）
  getOverview(instanceId: number) {
    return http.get(`${BASE}/overview`, { params: { instance_id: instanceId } })
  },

  // 进程列表
  getProcesses(instanceId: number, keyword?: string) {
    return http.get(`${BASE}/processes`, { params: { instance_id: instanceId, keyword } })
  },

  // 活跃会话
  getSessions(instanceId: number, keyword?: string, stateFilter?: string) {
    return http.get(`${BASE}/sessions`, { params: { instance_id: instanceId, keyword, state_filter: stateFilter } })
  },

  // 慢查询
  getSlowQueries(instanceId: number, minTimeSec: number = 1.0, limit: number = 100) {
    return http.get(`${BASE}/slow-queries`, { params: { instance_id: instanceId, min_time_sec: minTimeSec, limit } })
  },

  // 长事务
  getTransactions(instanceId: number, minDurationSec: number = 10) {
    return http.get(`${BASE}/transactions`, { params: { instance_id: instanceId, min_duration_sec: minDurationSec } })
  },

  // 锁信息
  getLocks(instanceId: number) {
    return http.get(`${BASE}/locks`, { params: { instance_id: instanceId } })
  },

  // 死锁
  getDeadlocks(instanceId: number, limit: number = 5) {
    return http.get(`${BASE}/deadlocks`, { params: { instance_id: instanceId, limit } })
  },

  // MySQL 参数诊断
  getDiagnostics(instanceId: number) {
    return http.get(`${BASE}/diagnostics`, { params: { instance_id: instanceId } })
  },

  // 指标历史趋势（数据来自 VictoriaMetrics 采集链路）
  getTrend(instanceId: number, metric: string, range: string) {
    return http.get(`${BASE}/trend`, { params: { instance_id: instanceId, metric, range } })
  },

  /**
   * 趋势图可选的指标清单（后端按库类型过滤并按语义类别分组）。
   * 加指标时只改后端 TREND_METRICS，前端不必再硬编码一份。
   */
  getTrendMetrics(dbType?: string) {
    return http.get('/metrics/trends', { params: dbType ? { db_type: dbType } : {} })
  },

  // VM 采集链路健康状态
  getVMStatus() {
    return http.get(`${BASE}/vm-status`)
  },
}

export interface TrendPoint {
  timestamp: number
  value: number
}

export interface TrendResponse {
  instance_id: number
  metric: string
  range: string
  title: string
  unit: string
  points: TrendPoint[]
  degraded: boolean
}
