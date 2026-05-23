import http from "./http"
import type { AxiosPromise } from "axios"

export interface BackupTask {
  id: number
  instance_id: number
  database_name: string
  backup_type: string
  file_path: string
  file_size: number
  status: string
  error_message: string
  executed_at: string
  completed_at: string
  created_at: string
}

export interface BackupFile {
  filename: string
  path: string
  size: number
  created_at: string
}

export interface ScheduledBackup {
  id: number
  instance_id: number
  database_name: string | null
  backup_type: string
  schedule_cron: string
  enabled: number
  retention_days: number
  created_by: number | null
  created_at: string | null
  updated_at: string | null
}

export const backupApi = {
  // ── 手动备份 ──────────────────────────────────────
  create: (data: { instance_id: number; database?: string; backup_type: string }): AxiosPromise<any> =>
    http.post("/backup/create", data),

  list: (params?: { instance_id?: number; page?: number; page_size?: number }): AxiosPromise<any> =>
    http.get("/backup/list", { params }),

  restore: (data: { instance_id: number; file_path: string; target_database?: string }): AxiosPromise<any> =>
    http.post("/backup/restore", data),

  files: (instance_id: number): AxiosPromise<any> =>
    http.get("/backup/files", { params: { instance_id } }),

  deleteFile: (file_path: string): AxiosPromise<any> =>
    http.delete("/backup/files", { params: { file_path } }),

  cleanup: (instance_id: number, retention_days: number): AxiosPromise<any> =>
    http.post("/backup/cleanup", null, { params: { instance_id, retention_days } }),

  // ── 定时备份 CRUD ─────────────────────────────────
  listSchedules: (): AxiosPromise<ScheduledBackup[]> =>
    http.get("/backup/schedules"),

  createSchedule: (data: {
    instance_id: number
    database_name?: string
    backup_type?: string
    schedule_cron: string
    enabled?: number
    retention_days?: number
  }): AxiosPromise<ScheduledBackup> =>
    http.post("/backup/schedules", data),

  updateSchedule: (id: number, data: Partial<ScheduledBackup>): AxiosPromise<ScheduledBackup> =>
    http.put(`/backup/schedules/${id}`, data),

  deleteSchedule: (id: number): AxiosPromise<any> =>
    http.delete(`/backup/schedules/${id}`),

  toggleSchedule: (id: number, enabled: boolean): AxiosPromise<ScheduledBackup> =>
    http.post(`/backup/schedules/${id}/toggle`, { enabled }),

  runScheduleNow: (id: number): AxiosPromise<any> =>
    http.post(`/backup/schedules/${id}/run`),
}
