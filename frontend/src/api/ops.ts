/**
 * 运维管理 API 封装
 */
import http from './http'

// ========================
// 1. Binlog 解析
// ========================

export interface BinlogFileInfo {
  Log_name?: string
  File_size?: number
  Encrypted?: string
  Status?: string
}

export interface BinlogEventInfo {
  log_name?: string
  event_pos?: number
  event_type?: string
  server_id?: number
  event_size?: number
  timestamp?: string
  database?: string
  table?: string
  primary_key?: string
  sql_statement?: string
  row_data?: any
  rollback_sql?: string
}

export interface BinlogParseRequest {
  instance_id: number
  start_file?: string
  start_pos?: number
  end_file?: string
  end_pos?: number
  database?: string
  table?: string
  keyword?: string
  start_time?: string
  end_time?: string
  limit?: number
}

export const opsApi = {
  // ========== Binlog ==========

  /** 列出 binlog 文件 */
  listBinlogFiles(instanceId: number) {
    return http.get(`/ops/${instanceId}/binlog/files`).then((res: any) => res.data)
  },

  /** 检查 binlog 状态 */
  checkBinlog(instanceId: number) {
    return http.get(`/ops/${instanceId}/binlog/check`).then((res: any) => res.data)
  },

  /** 解析 binlog events */
  parseBinlogEvents(req: BinlogParseRequest) {
    return http.post(`/ops/${req.instance_id}/binlog/events`, req).then((res: any) => res.data)
  },

  /** 生成回滚 SQL */
  generateRollbackSql(req: BinlogParseRequest) {
    return http.post(`/ops/${req.instance_id}/binlog/rollback`, req).then((res: any) => res.data)
  },

  /** 上传本地 binlog 文件解析 */
  uploadBinlogFile(file: File, params: {
    database?: string
    table?: string
    keyword?: string
    limit?: number
  }) {
    const formData = new FormData()
    formData.append('file', file)
    if (params.database) formData.append('database', params.database)
    if (params.table) formData.append('table', params.table)
    if (params.keyword) formData.append('keyword', params.keyword)
    if (params.limit) formData.append('limit', String(params.limit))
    return http.post('/ops/binlog/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' }
    }).then((res: any) => res.data)
  },

  // ========== 数据归档 ==========

  /** 获取可归档的表列表 */
  listArchiveTables(instanceId: number, database: string) {
    return http.get(`/ops/${instanceId}/archive/tables`, { params: { database } }).then((res: any) => res.data)
  },

  /** 预览归档 */
  previewArchive(req: ArchivePreviewRequest) {
    return http.post(`/ops/${req.instance_id}/archive/preview`, req).then((res: any) => res.data)
  },

  /** 执行归档 */
  runArchive(req: ArchiveTaskRequest) {
    return http.post(`/ops/${req.instance_id}/archive/run`, req).then((res: any) => res.data)
  },

  /** 查询归档任务状态 */
  getArchiveStatus(instanceId: number, taskId: string) {
    return http.get(`/ops/${instanceId}/archive/status/${taskId}`).then((res: any) => res.data)
  },

  /** 取消归档 */
  cancelArchive(instanceId: number, taskId: string) {
    return http.post(`/ops/${instanceId}/archive/cancel/${taskId}`).then((res: any) => res.data)
  },

  // ========== 无锁 DDL ==========

  /** 检查 DDL 前置条件 */
  checkDDLPrerequisites(instanceId: number) {
    return http.get(`/ops/${instanceId}/ddl/check`).then((res: any) => res.data)
  },

  /** 获取表信息 */
  getDDLTableInfo(instanceId: number, database: string, table: string) {
    return http.get(`/ops/${instanceId}/ddl/table-info`, { params: { database, table } }).then((res: any) => res.data)
  },

  /** 启动无锁 DDL */
  startOnlineDDL(req: OnlineDDLRequest) {
    return http.post(`/ops/${req.instance_id}/ddl/start`, req).then((res: any) => res.data)
  },

  /** 查询 DDL 任务状态 */
  getDDLStatus(instanceId: number, taskId: string) {
    return http.get(`/ops/${instanceId}/ddl/status/${taskId}`).then((res: any) => res.data)
  },

  /** 列出所有 DDL 任务 */
  listDDLTasks(instanceId: number) {
    return http.get(`/ops/${instanceId}/ddl/tasks`).then((res: any) => res.data)
  },

  /** 取消 DDL */
  cancelDDL(instanceId: number, taskId: string) {
    return http.post(`/ops/${instanceId}/ddl/cancel/${taskId}`).then((res: any) => res.data)
  },

  // ========== 复制关系 ==========

  /** 获取复制状态 */
  getReplicationStatus(instanceId: number) {
    return http.get(`/ops/${instanceId}/replication/status`).then((res: any) => res.data)
  },

  /** 获取复制拓扑 */
  getReplicationTopology(instanceId: number) {
    return http.get(`/ops/${instanceId}/replication/topology`).then((res: any) => res.data)
  },

  /** 获取服务器信息 */
  getServerInfo(instanceId: number) {
    return http.get(`/ops/${instanceId}/replication/server-info`).then((res: any) => res.data)
  }
}

// ========================
// 类型定义
// ========================

export interface ArchivePreviewRequest {
  instance_id: number
  source_database: string
  source_table: string
  dest_database?: string
  dest_table?: string
  time_column: string
  condition?: string
  max_rows?: number
  batch_size?: number
}

export interface ArchiveTaskRequest {
  instance_id: number
  source_database: string
  source_table: string
  dest_database?: string
  dest_table?: string
  time_column: string
  condition?: string
  max_rows?: number
  batch_size?: number
  delete_after?: boolean
}

export interface OnlineDDLRequest {
  instance_id: number
  database: string
  table: string
  alter_statement: string
  gh_ost_path?: string
  batch_size?: number
  max_load?: string
  critical_load?: string
  timeout?: number
}

export interface ArchiveTaskStatus {
  task_id: string
  status: string
  source_table: string
  dest_table: string
  total_rows: number
  archived_rows: number
  deleted_rows: number
  current_batch: number
  total_batches: number
  progress_pct: number
  started_at?: string
  completed_at?: string
  error_message?: string
}

export interface OnlineDDLTask {
  task_id: string
  database: string
  table: string
  alter_statement: string
  status: string
  phase: string
  progress_pct: number
  copied_rows: number
  total_rows: number
  gh_ost_pid?: number
  started_at?: string
  completed_at?: string
  error_message?: string
  last_log?: string
}
