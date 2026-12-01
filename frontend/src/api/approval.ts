import http from './http'

/**
 * 审批策略 API（多级审批模板 + 路由预览）。
 *
 * 约定：http 拦截器已把 axios response 解成 `response.data`，这里直接标类型。
 */

export interface ApprovalLevelSpec {
  level: number
  mode: 'all' | 'any'
  roles: string[]
  user_ids: number[]
  synthesized?: boolean
  resolved?: number[]
  fallback?: boolean
  self_locked?: boolean
}

export interface ApprovalTemplate {
  id: number
  name: string
  env: string | null
  risk_level: string | null
  levels: ApprovalLevelSpec[]
  priority: number
  enabled: boolean
  description: string | null
  created_at: string | null
}

export interface PolicyEnv {
  value: string
  label: string
  weight: number
  min_levels: number
  require_workflow: boolean
}

export interface PolicyRisk {
  value: string
  levels: number
  weight: number
}

export interface PolicyResponse {
  envs: PolicyEnv[]
  risks: PolicyRisk[]
  readonly_types: string[]
  note: string
}

export interface PreviewResponse {
  env: string
  risk: string
  required_levels: number
  by_risk: number
  by_env: number
  template_id: number | null
  template_name: string | null
  plan: ApprovalLevelSpec[]
}

export interface TemplatePayload {
  name: string
  env?: string | null
  risk_level?: string | null
  levels: Omit<ApprovalLevelSpec, 'synthesized' | 'resolved' | 'fallback' | 'self_locked'>[]
  priority?: number
  enabled?: boolean
  description?: string | null
}

export const approvalApi = {
  policy: () => http.get<any, PolicyResponse>('/approval/policy') as unknown as Promise<PolicyResponse>,

  preview: (risk: string, env?: string) =>
    http.get<any, PreviewResponse>('/approval/preview', { params: { risk, env } }) as unknown as Promise<PreviewResponse>,

  list: () => http.get<any, ApprovalTemplate[]>('/approval/templates') as unknown as Promise<ApprovalTemplate[]>,

  create: (body: TemplatePayload) =>
    http.post<any, ApprovalTemplate>('/approval/templates', body) as unknown as Promise<ApprovalTemplate>,

  update: (id: number, body: Partial<TemplatePayload>) =>
    http.put<any, ApprovalTemplate>(`/approval/templates/${id}`, body) as unknown as Promise<ApprovalTemplate>,

  remove: (id: number) =>
    http.delete<any, { message: string }>(`/approval/templates/${id}`) as unknown as Promise<{ message: string }>,
}
