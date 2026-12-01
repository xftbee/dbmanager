import http from './http'
import type { AxiosPromise } from 'axios'

const axios = http

// ==================== 实例管理 ====================

export interface InstanceForm {
  name: string
  db_type: 'mysql' | 'postgresql' | 'mongodb' | 'redis' | 'tidb' | 'oceanbase' | 'opengauss'
    | 'clickhouse' | 'starrocks' | 'doris' | 'greenplum' | 'dm8' | 'oracle'
  host: string
  port: number
  database?: string
  username?: string
  password?: string
  description?: string
  color: string
  group_name?: string
  limit?: number
  /** 环境分级：决定审批级数与是否必须走工单 */
  env?: InstanceEnv
}

export type InstanceEnv = 'dev' | 'test' | 'staging' | 'prod'

export interface Instance {
  id: number
  name: string
  db_type: 'mysql' | 'postgresql' | 'mongodb' | 'redis' | 'tidb' | 'oceanbase' | 'opengauss'
    | 'clickhouse' | 'starrocks' | 'doris' | 'greenplum' | 'dm8' | 'oracle'
  host: string
  port: number
  database?: string
  username?: string
  description?: string
  color: string
  group_name?: string
  limit: number
  env: InstanceEnv
  is_favorite: boolean
  metadata_loaded: boolean
  metadata_loaded_at?: string
  created_by: number
  created_at: string
  updated_at?: string
}

export interface InstanceWithDatabases {
  id: number
  name: string
  db_type: string
  host?: string
  databases: string[]
}

export interface Database {
  id: number
  instance_id: number
  name: string
  charset?: string
  row_count?: number
  created_at: string
}

export const instanceApi = {
  list: (): AxiosPromise<Instance[]> => axios.get('/instances'),
  
  get: (id: number): AxiosPromise<Instance> => axios.get(`/instances/${id}`),
  
  create: (data: InstanceForm): AxiosPromise<Instance> => axios.post('/instances', data),
  
  update: (id: number, data: Partial<InstanceForm>): AxiosPromise<Instance> => 
    axios.put(`/instances/${id}`, data),
  
  delete: (id: number): AxiosPromise => axios.delete(`/instances/${id}`),
  
  test: (id: number): AxiosPromise<{success: boolean; message: string; latency_ms?: number}> => 
    axios.post(`/instances/${id}/test`),
  
  testNew: (data: InstanceForm): AxiosPromise<{success: boolean; message: string; latency_ms?: number}> => 
    axios.post('/instances/test-new', data),
  
  loadMetadata: (id: number): AxiosPromise<{success: boolean; message: string; databases?: string[]}> => 
    axios.post(`/instances/${id}/load-metadata`),
  
  getDatabases: (id: number): AxiosPromise<Database[]> => 
    axios.get(`/instances/${id}/databases`),
  
  getWithDatabases: (): AxiosPromise<InstanceWithDatabases[]> => 
    axios.get('/instances/with-databases'),

  // ==================== 健康分 ====================

  getHealthBatch: (): AxiosPromise<{items: Record<string, InstanceHealth>}> =>
    axios.get('/instances/health'),

  getHealth: (id: number): AxiosPromise<InstanceHealth> =>
    axios.get(`/instances/${id}/health`),
}

export interface HealthDimension {
  key: string
  name: string
  /** 原始权重（模板里配的），未覆盖维度也保留，便于解释「为什么这维是 0%」 */
  raw_weight: number
  /** 归一化后的权重：只按已覆盖维度的权重和折算，未覆盖维度为 0 */
  weight: number
  /** null = 未覆盖（无数据），不是 0 分 */
  score: number | null
  covered: boolean
  /** false = 该库类型根本没有这个概念（如 PG 无 InnoDB 行锁） */
  applicable: boolean
  reason: string
  note: string
}

export interface InstanceHealth {
  instance_id: number
  instance_name: string
  db_type?: string | null
  score: number | null
  level: 'good' | 'warn' | 'critical' | 'unknown'
  available: boolean
  dimensions: HealthDimension[]
  /** 已覆盖维度数 */
  covered_dimensions: number
  total_dimensions: number
  /** 覆盖度：已覆盖权重 / 总权重。60 分@1/5 与 60 分@5/5 不是同一个结论 */
  coverage_ratio: number
  uncovered: { key: string; name: string; reason: string; applicable: boolean }[]
  /** 「这个库没有这一维」的结论，不是待办。与 uncovered 分开，避免把结论说成缺口 */
  not_applicable?: { key: string; name: string; reason: string }[]
  reason?: string
  computed_at: number
}

// ==================== 权限管理 ====================

export interface PermissionApply {
  instance_id: number
  databases: string[]
  permission_type: 'read' | 'write' | 'admin'
  reason?: string
  /**
   * 表级/列级范围。不传 = 整库（全表全列）。
   *   { orders: '*' }                 仅 orders 全列
   *   { orders: ['id', 'amount'] }    仅这两列
   */
  table_scope?: Record<string, string | string[]> | null
  /**
   * 行级过滤。不传 = 不限行。
   *   { users: 'tenant_id = 7' }   仅 users 表
   *   { '*': 'tenant_id = 7' }     所有被授权表（租户隔离）
   */
  row_filter?: Record<string, string> | null
}

export interface Permission {
  id: number
  user_id: number
  instance_id: number
  databases: string
  permission_type: string
  /** 表级/列级范围（JSON 字符串，null = 整库） */
  table_scope?: string | null
  /** 行过滤（JSON 字符串，null = 不限行） */
  row_filter?: string | null
  reason?: string
  status: 'pending' | 'approved' | 'rejected'
  approved_by?: number
  approved_at?: string
  reject_reason?: string
  created_at: string
  updated_at?: string
  username?: string
  instance_name?: string
}

export interface UserAccess {
  id: number
  user_id: number
  instance_id: number
  databases: string
  permission_type: string
  /** 表级/列级范围（JSON 字符串，null = 整库） */
  table_scope?: string | null
  /** 行过滤（JSON 字符串，null = 不限行） */
  row_filter?: string | null
  granted_by: number
  granted_at: string
  expires_at?: string
  instance_name?: string
}

/**
 * 实际生效的访问策略（后端 `GET /permissions/effective` 返回）。
 *
 * 注意它和 `UserAccess` 的区别：`UserAccess` 是**一条授权**，
 * 这里是多条授权合并 + 脱敏规则之后**真正用于判定**的结果。
 * 界面上要展示「这个人能看到什么」，只能用它 —— 拿单条授权去推会算错。
 */
export interface EffectivePolicy {
  user_id: number
  username: string
  role: string
  instance_id: number
  instance_name?: string
  database: string | null
  level: 'admin' | 'granted' | 'none'
  level_label: string
  can_read: boolean
  can_write: boolean
  /** null = 整库（不判表列）；{} = 一张表都不许 */
  scope: Record<string, string | string[]> | null
  scope_text: string
  row_filters: Record<string, string>
  masked_columns: { table: string; column: string; mask_type: string }[]
  notes: string[]
  /** 一句话摘要，与审计日志同一套措辞 */
  describe: string
}

export const permissionApi = {
  apply: (data: PermissionApply): AxiosPromise<{message: string; id: number}> => 
    axios.post('/permissions/apply', data),
  
  getPending: (): AxiosPromise<Permission[]> => 
    axios.get('/permissions/pending'),
  
  getMy: (): AxiosPromise<Permission[]> => 
    axios.get('/permissions/my'),
  
  approve: (id: number, status: 'approved' | 'rejected', reject_reason?: string): AxiosPromise => 
    axios.post(`/permissions/${id}/approve`, { status, reject_reason }),
  
  getAccess: (): AxiosPromise<UserAccess[]> => 
    axios.get('/permissions/access'),
  
  revoke: (id: number): AxiosPromise => 
    axios.delete(`/permissions/access/${id}`),

  /**
   * 某用户在某实例某库上实际生效的策略。
   * `user_id` 省略 = 自己；查他人需要管理员。
   */
  getEffective: (instanceId: number, database?: string, userId?: number): AxiosPromise<EffectivePolicy> =>
    axios.get('/permissions/effective', {
      params: { instance_id: instanceId, database: database || '', user_id: userId || 0 },
    }),
}
