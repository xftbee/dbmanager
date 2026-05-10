export interface User {
  id: number
  username: string
  email: string
  full_name?: string
  role: 'admin' | 'user' | 'readonly'
  is_active: boolean
  created_at: string
  last_login?: string
}

export interface DbConnection {
  id: number
  name: string
  db_type: 'mysql' | 'postgresql' | 'mongodb' | 'redis'
  host: string
  port: number
  database?: string
  username?: string
  description?: string
  color: string
  group_name?: string
  limit?: number
  is_favorite: boolean
  created_by: number
  created_at: string
}

export interface QueryResult {
  columns: string[]
  rows: (string | null)[][]
  total_rows: number
  execution_time_ms: number
  affected_rows?: number
  sql_type: string
  message?: string
}

export interface AuditLog {
  id: number
  user_id: number
  username: string
  connection_id?: number
  connection_name?: string
  db_type?: string
  database_name?: string
  sql_text: string
  sql_type?: string
  execution_time_ms?: number
  affected_rows?: number
  status: 'success' | 'error'
  error_message?: string
  client_ip?: string
  created_at: string
}

export interface QueryFavorite {
  id: number
  user_id: number
  connection_id?: number
  title: string
  description?: string
  sql_text: string
  db_type?: string
  database_name?: string
  tags?: string
  is_public: boolean
  created_at: string
  updated_at?: string
}

export interface SlowQuery {
  id: number
  connection_id?: number
  connection_name?: string
  username?: string
  sql_text: string
  execution_time_ms: number
  database_name?: string
  rows_examined?: number
  rows_returned?: number
  created_at: string
}

// Tab state persisted in localStorage
export interface QueryTab {
  id: string
  title: string
  connectionId?: number
  connectionName?: string
  dbType?: string
  database?: string
  sql: string
  result?: QueryResult
  isExecuting?: boolean
  error?: string
  savedAt?: number
}

export interface TreeNode {
  id: string
  label: string
  type: 'connection' | 'database' | 'table' | 'collection' | 'key' | 'group'
  icon?: string
  children?: TreeNode[]
  loading?: boolean
  expanded?: boolean
  meta?: Record<string, any>
}
