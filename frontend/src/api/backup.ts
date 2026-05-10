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

export const backupApi = {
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
}
