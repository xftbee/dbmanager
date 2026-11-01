import http from './http'
import type { AxiosPromise } from 'axios'

const axios = http

// ==================== 实例管理 ====================

export interface InstanceForm {
  name: string
  db_type: 'mysql' | 'postgresql' | 'mongodb' | 'redis' | 'tidb' | 'oceanbase' | 'opengauss'
    | 'clickhouse' | 'starrocks' | 'doris' | 'greenplum' | 'dm8'
  host: string
  port: number
  database?: string
  username?: string
  password?: string
  description?: string
  color: string
  group_name?: string
  limit?: number
}

export interface Instance {
  id: number
  name: string
  db_type: 'mysql' | 'postgresql' | 'mongodb' | 'redis' | 'tidb' | 'oceanbase' | 'opengauss'
    | 'clickhouse' | 'starrocks' | 'doris' | 'greenplum' | 'dm8'
  host: string
  port: number
  database?: string
  username?: string
  description?: string
  color: string
  group_name?: string
  limit: number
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
  name: string
  weight: number
  score: number
  reason: string
}

export interface InstanceHealth {
  instance_id: number
  instance_name: string
  score: number | null
  level: 'good' | 'warn' | 'critical' | 'unknown'
  available: boolean
  dimensions: HealthDimension[]
  computed_at: number
}

// ==================== 权限管理 ====================

export interface PermissionApply {
  instance_id: number
  databases: string[]
  permission_type: 'read' | 'write' | 'admin'
  reason?: string
}

export interface Permission {
  id: number
  user_id: number
  instance_id: number
  databases: string
  permission_type: string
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
  granted_by: number
  granted_at: string
  expires_at?: string
  instance_name?: string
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
}
