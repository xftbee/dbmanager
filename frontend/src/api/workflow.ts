import http from './http'

export const workflowApi = {
  // SQL分析（预检）
  analyze: (sql: string) => http.post('/workflow/analyze', { sql }),

  // 工单列表
  list: (params?: { status?: string; page?: number; page_size?: number }) =>
    http.get('/workflow', { params }),

  // 获取工单详情
  get: (id: number) => http.get(`/workflow/${id}`),

  // 创建工单
  create: (data: {
    title: string
    sql_content: string
    instance_id: number
    database_name: string
    description?: string
  }) => http.post('/workflow', data),

  // 审批工单（管理员）
  approve: (id: number, data: { action: 'approve' | 'reject'; comment?: string }) =>
    http.post(`/workflow/${id}/approve`, data),

  // 执行工单
  execute: (id: number) => http.post(`/workflow/${id}/execute`),

  /** 为已成功的变更单申请回滚（生成回滚工单，仍需走审批） */
  rollback: (id: number) => http.post(`/workflow/${id}/rollback`),

  /** 人工核对 RESULT_UNKNOWN 工单 */
  reconcile: (id: number, data: { outcome: 'succeeded' | 'failed'; note: string }) =>
    http.post(`/workflow/${id}/reconcile`, data),

  /** 审批链（按级聚合的审批人与结论） */
  chain: (id: number) => http.get(`/workflow/${id}/chain`),

  /** 我的待办 */
  pending: (params?: { page?: number; page_size?: number }) =>
    http.get('/workflow/pending', { params }),
}

export const maskingApi = {
  // 获取所有脱敏规则
  list: () => http.get('/masking'),

  // 创建脱敏规则
  create: (data: {
    name: string
    table_name: string
    column_name: string
    mask_type: string
    instance_id?: number
    database_name?: string
    custom_pattern?: string
    custom_replacement?: string
    plaintext_roles?: string
  }) => http.post('/masking', data),

  // 更新脱敏规则
  update: (id: number, data: any) => http.put(`/masking/${id}`, data),

  // 删除脱敏规则
  delete: (id: number) => http.delete(`/masking/${id}`),

  // 预览脱敏效果
  preview: (data: { value: string; mask_type: string; custom_pattern?: string; custom_replacement?: string }) =>
    http.post('/masking/preview', data),
}
