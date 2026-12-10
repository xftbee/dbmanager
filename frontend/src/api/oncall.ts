/**
 * 值班排班与告警升级 API
 *
 * 同 alert.ts：http 的 interceptor 已解包 response.data，这里直接返回结果。
 */
import http from './http'

// ======================== 类型 ========================

export interface OncallMember {
  user_id: number
  username?: string | null
  full_name?: string | null
  active: boolean
}

export interface OncallSlot {
  user_id: number | null
  username?: string | null
  full_name?: string | null
  source: 'rotation' | 'override'
  start: string | null
  end: string | null
  state: 'past' | 'current' | 'future'
}

export interface OncallSchedule {
  id: number
  name: string
  description?: string | null
  instance_ids: number[]
  rotation: 'daily' | 'weekly'
  anchor_at: string
  members: number[]
  members_detail: OncallMember[]
  enabled: boolean
  current: OncallSlot | null
  /** 算不出值班人时的原因（未开始 / 已停用 / 成员为空） */
  current_note?: string | null
  next_handoff?: string | null
  preview: OncallSlot[]
  created_at?: string | null
}

export interface OncallOverride {
  id: number
  schedule_id: number
  user_id: number
  username?: string | null
  start_at: string
  end_at: string
  reason?: string | null
  active_now: boolean
}

export interface CurrentOncall {
  instance_id?: number | null
  schedule_id?: number | null
  schedule_name?: string | null
  user_id?: number | null
  username?: string | null
  full_name?: string | null
  source?: 'rotation' | 'override' | null
  slot_start?: string | null
  slot_end?: string | null
  next_handoff?: string | null
  note?: string | null
}

export interface EscalationStep {
  delay_minutes: number
  target_type: 'oncall' | 'users' | 'channel'
  schedule_id?: number | null
  user_ids: number[]
  channel_ids: number[]
  note?: string | null
}

export interface EscalationPolicy {
  id: number
  name: string
  description?: string | null
  steps: EscalationStep[]
  enabled: boolean
  rule_count: number
  created_at?: string | null
}

export type EscalationOutcome =
  | 'sent'
  | 'send_failed'
  | 'no_channel'
  | 'duplicate_target'
  | 'unresolved_target'
  | 'missed'

export interface EscalationLog {
  id: number
  step_index: number
  target_type?: string | null
  target_label?: string | null
  outcome: EscalationOutcome
  notified_channels: number
  note?: string | null
  created_at?: string | null
}

export interface EventEscalation {
  event_id: number
  policy_id?: number | null
  policy_name?: string | null
  state?: string | null
  step: number
  total_steps: number
  started_at?: string | null
  due_at?: string | null
  logs: EscalationLog[]
}

// ======================== 语义映射 ========================

export const ESCALATION_STATE_TEXT: Record<string, string> = {
  running: '升级中',
  exhausted: '已到最高级',
  stopped_ack: '已确认，停止升级',
  stopped_resolved: '已恢复，停止升级',
  stopped_silenced: '维护静默，不升级',
  policy_unavailable: '策略不可用',
}

export const ESCALATION_OUTCOME_TEXT: Record<string, string> = {
  sent: '已送达',
  send_failed: '渠道投递失败',
  no_channel: '无可用渠道',
  duplicate_target: '与上一级同人，跳过',
  unresolved_target: '解析不到目标',
  missed: '停机期间错过（未补发）',
}

export const TARGET_TYPE_TEXT: Record<string, string> = {
  oncall: '当前值班人',
  users: '指定人员',
  channel: '指定渠道',
}

// ======================== 接口 ========================

export const oncallApi = {
  // ---------- 排班 ----------
  listSchedules() {
    return http.get('/alerts/oncall/schedules')
  },
  createSchedule(data: {
    name: string
    description?: string | null
    instance_ids?: number[]
    rotation: 'daily' | 'weekly'
    anchor_at: string
    members: number[]
    enabled?: boolean
  }) {
    return http.post('/alerts/oncall/schedules', data)
  },
  updateSchedule(scheduleId: number, data: Partial<OncallSchedule> & { anchor_at?: string }) {
    return http.put(`/alerts/oncall/schedules/${scheduleId}`, data)
  },
  deleteSchedule(scheduleId: number) {
    return http.delete(`/alerts/oncall/schedules/${scheduleId}`)
  },
  current(instanceId?: number) {
    return http.get('/alerts/oncall/current', {
      params: instanceId ? { instance_id: instanceId } : {},
    })
  },

  // ---------- 顶班 ----------
  listOverrides(scheduleId: number) {
    return http.get(`/alerts/oncall/schedules/${scheduleId}/overrides`)
  },
  createOverride(scheduleId: number, data: {
    user_id: number
    start_at: string
    end_at: string
    reason?: string | null
  }) {
    return http.post(`/alerts/oncall/schedules/${scheduleId}/overrides`, data)
  },
  deleteOverride(scheduleId: number, overrideId: number) {
    return http.delete(`/alerts/oncall/schedules/${scheduleId}/overrides/${overrideId}`)
  },

  // ---------- 升级策略 ----------
  listPolicies() {
    return http.get('/alerts/escalation/policies')
  },
  createPolicy(data: {
    name: string
    description?: string | null
    steps: EscalationStep[]
    enabled?: boolean
  }) {
    return http.post('/alerts/escalation/policies', data)
  },
  updatePolicy(policyId: number, data: {
    name?: string
    description?: string | null
    steps?: EscalationStep[]
    enabled?: boolean
  }) {
    return http.put(`/alerts/escalation/policies/${policyId}`, data)
  },
  deletePolicy(policyId: number) {
    return http.delete(`/alerts/escalation/policies/${policyId}`)
  },

  // ---------- 事件升级 ----------
  eventTimeline(eventId: number) {
    return http.get(`/alerts/events/${eventId}/escalations`)
  },
  escalateNow(eventId: number) {
    return http.post(`/alerts/events/${eventId}/escalate`)
  },
}
