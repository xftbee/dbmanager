/**
 * 敏感数据发现 API 封装
 */
import http from './http'

// ======================== 类型定义 ========================

export interface SensitiveColumn {
  table_schema: string
  table_name: string
  column_name: string
  data_type: string
  sensitive_type: string       // 手机号 / 身份证 / 银行卡 / 邮箱 / 姓名 / 地址 / ...
  confidence: string          // high / medium / low
  sample_values: string[]    // 采样数据（已脱敏）
  has_rule: boolean           // 是否已有脱敏规则
}

export interface ScanSummary {
  手机号?: number
  身份证?: number
  银行卡?: number
  邮箱?: number
  姓名?: number
  地址?: number
  护照?: number
  出生日期?: number
  薪资?: number
  社保号?: number
  驾驶证?: number
  婚姻状况?: number
  密码?: number
  IP地址?: number
  CVV?: number
  交易流水号?: number
  [key: string]: number | undefined
}

export interface ScanResult {
  total_tables: number
  scanned_tables: number
  sensitive_columns: SensitiveColumn[]
  summary: ScanSummary
  scanned_at: string
}

export interface GenerateRulesRequest {
  columns: Array<{
    db_instance_id?: number
    database?: string
    table_schema?: string
    table_name: string
    column_name: string
    sensitive_type: string
    data_type: string
  }>
}

export interface GenerateRulesResponse {
  created_count: number
  skipped_count: number
  created: string[]
  skipped: string[]
}

// ======================== API 函数 ========================

export const sensitiveDataApi = {
  /**
   * 扫描指定数据库，识别敏感字段
   */
  discover(instanceId: number, database: string, tables?: string[]) {
    return http.post('/sensitive-data/discover', {
      instance_id: instanceId,
      database,
      tables
    }).then((res: any) => res.data)
  },

  /**
   * 将扫描发现的敏感字段一键生成脱敏规则
   */
  generateRules(columns: GenerateRulesRequest['columns']) {
    return http.post('/sensitive-data/generate-rules', {
      columns
    }).then((res: any) => res.data)
  }
}
