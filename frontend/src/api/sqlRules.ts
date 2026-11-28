import http from './http'

/**
 * SQL 审核规则 API。
 *
 * 约定：http 拦截器已经把 axios 的 `response` 解成 `response.data`，这里不再
 * 多解一层 —— 调用方拿到的是业务对象本身。少解或过解各错一次都会表现为
 * 「接口成功但页面空白」。
 */

export type RuleAction = 'pass' | 'warn' | 'require_approval' | 'block'
export type RuleSeverity = 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL'
export type RuleScope = 'global' | 'db_type' | 'instance'
export type RuleMatchType = 'regex' | 'keyword' | 'no_where' | 'any'

export interface SqlAuditRule {
  id: number
  name: string
  code: string | null
  enabled: number
  match_type: RuleMatchType
  pattern: string | null
  applies_to_type: string | null
  action: RuleAction
  severity: RuleSeverity
  statement_type: string | null
  scope_type: RuleScope
  scope_value: string | null
  description: string | null
  suggestion: string | null
  priority: number
  is_builtin: number
  hit_count: number
  last_hit_at: string | null
  created_at: string | null
  updated_at: string | null
}

export interface RuleHit {
  rule_id: number | null
  code: string
  name: string
  action: RuleAction
  severity: RuleSeverity
  statement_type: string | null
  scope_type: RuleScope
  scope_value: string | null
  description: string | null
  suggestion: string | null
  is_builtin: boolean
  statement_index: number
  matched_type: string
  is_draft?: boolean
}

export interface RuleEvaluation {
  sql_type: string
  risk_level: RuleSeverity
  action: RuleAction
  needs_approval: boolean
  blocked: boolean
  hits: RuleHit[]
  fallback_used: boolean
  normalized: string
  statement_count: number
}

export interface RulesMeta {
  actions: RuleAction[]
  severities: RuleSeverity[]
  statement_types: string[]
  scope_types: RuleScope[]
  match_types: RuleMatchType[]
  action_rank: Record<string, number>
  snapshot: {
    loaded: boolean
    loaded_at: number
    rule_count: number
    fallback_used: boolean
    total_rows: number
    compile_errors: string[]
    ttl_seconds: number
  }
  builtin_codes: string[]
}

export type RuleDraft = Partial<Omit<SqlAuditRule, 'id' | 'code' | 'is_builtin' | 'hit_count' | 'last_hit_at' | 'created_at' | 'updated_at'>> & { name: string }

export const sqlRulesApi = {
  list(): Promise<SqlAuditRule[]> {
    return http.get('/sql-rules') as unknown as Promise<SqlAuditRule[]>
  },
  meta(): Promise<RulesMeta> {
    return http.get('/sql-rules/meta') as unknown as Promise<RulesMeta>
  },
  create(payload: RuleDraft): Promise<SqlAuditRule> {
    return http.post('/sql-rules', payload) as unknown as Promise<SqlAuditRule>
  },
  update(id: number, payload: Partial<RuleDraft>): Promise<SqlAuditRule> {
    return http.put(`/sql-rules/${id}`, payload) as unknown as Promise<SqlAuditRule>
  },
  remove(id: number): Promise<{ success: boolean }> {
    return http.delete(`/sql-rules/${id}`) as unknown as Promise<{ success: boolean }>
  },
  test(payload: { sql: string; db_type?: string; instance_id?: number; draft?: RuleDraft }): Promise<RuleEvaluation> {
    return http.post('/sql-rules/test', payload) as unknown as Promise<RuleEvaluation>
  },
  reset(): Promise<{ success: boolean; restored: number }> {
    return http.post('/sql-rules/reset') as unknown as Promise<{ success: boolean; restored: number }>
  },
  reload(): Promise<RulesMeta['snapshot']> {
    return http.post('/sql-rules/reload') as unknown as Promise<RulesMeta['snapshot']>
  },
}
