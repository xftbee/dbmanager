import http from './http'
import type { DbConnection, QueryResult, QueryFavorite } from '../types'
import { monitorApi } from './monitor'

export { monitorApi }

export const connectionApi = {
  list: () => http.get<DbConnection[]>('/connections'),
  get: (id: number) => http.get<DbConnection>(`/connections/${id}`),
  create: (data: any) => http.post<DbConnection>('/connections', data),
  update: (id: number, data: any) => http.put<DbConnection>(`/connections/${id}`, data),
  delete: (id: number) => http.delete(`/connections/${id}`),
  test: (id: number) => http.post(`/connections/${id}/test`),
  testNew: (data: any) => http.post('/connections/test', data),
  getDatabases: (id: number) => http.get<{ databases: string[] }>(`/connections/${id}/databases`),
  getTables: (id: number, database: string) => http.get<{ tables: any[] }>(`/connections/${id}/databases/${database}/tables`),
  getTableSchema: (id: number, database: string, table: string) => http.get(`/connections/${id}/databases/${database}/tables/${table}/schema`),
}

export const queryApi = {
  execute: (data: { connection_id: number; database?: string; sql: string; limit?: number }) =>
    http.post<QueryResult>('/query/execute', data),
  exportData: (data: any, format: string) =>
    http.post('/query/export', data, { params: { format }, responseType: 'blob' as any }),
  importData: (formData: FormData) =>
    http.post('/query/import', formData, { headers: { 'Content-Type': 'multipart/form-data' } }),
  getFavorites: (keyword?: string) => http.get<{ items: QueryFavorite[]; total: number }>('/query/favorites', { params: { keyword } }),
  createFavorite: (data: any) => http.post<QueryFavorite>('/query/favorites', data),
  updateFavorite: (id: number, data: any) => http.put<QueryFavorite>(`/query/favorites/${id}`, data),
  deleteFavorite: (id: number) => http.delete(`/query/favorites/${id}`),
}

export const auditApi = {
  getLogs: (params: any) => http.get('/audit/logs', { params }),
  getSlowQueries: (params: any) => http.get('/audit/slow-queries', { params }),
  getStats: () => http.get('/audit/stats'),
}

export const userApi = {
  me: () => http.get('/users/me'),
  updateMe: (data: any) => http.put('/users/me', data),
  changePassword: (data: any) => http.put('/users/me/password', data),
  list: () => http.get('/users'),
  create: (data: any) => http.post('/users', data),
  update: (id: number, data: any) => http.put(`/users/${id}`, data),
  delete: (id: number) => http.delete(`/users/${id}`),
}

export const authApi = {
  login: (data: { username: string; password: string; totp_code?: string; backup_code?: string }) =>
    http.post('/auth/login', data),
  logout: () => http.post('/auth/logout'),
  refresh: (data: { refresh_token: string }) => http.post('/auth/refresh', data),
}

// 本地账号 TOTP 二次验证（2FA）
export const twoFactorApi = {
  status: () => http.get('/auth/2fa/status'),
  setup: () => http.post('/auth/2fa/setup', {}),
  bind: (code: string) => http.post('/auth/2fa/bind', { code }),
  disable: (code: string) => http.post('/auth/2fa/disable', { code }),
  regenerateBackupCodes: (code: string) => http.post('/auth/2fa/backup-codes/regenerate', { code }),
  reset: (userId: number) => http.post(`/auth/2fa/reset/${userId}`),
}
