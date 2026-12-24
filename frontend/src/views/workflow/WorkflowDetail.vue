<template>
  <Transition name="modal">
    <div class="fixed inset-0 z-50 flex items-center justify-center p-4"
      style="background: rgba(0,0,0,0.65)" @click.self="$emit('close')">
      <div class="w-full max-w-3xl rounded-2xl overflow-hidden shadow-2xl max-h-[90vh] flex flex-col"
        style="background: #1a2744; border: 1px solid rgba(255,255,255,0.1)">
        
        <!-- Header -->
        <div class="flex items-center justify-between px-5 py-4 flex-shrink-0"
          style="border-bottom: 1px solid rgba(255,255,255,0.08)">
          <div class="flex items-center gap-3">
            <span class="text-gray-500 font-mono text-sm">#{{ workflow.id }}</span>
            <h3 class="text-sm font-bold text-white">{{ workflow.title }}</h3>
            <span class="px-2 py-0.5 rounded text-[11px] font-medium" :class="riskClass(workflow.risk_level)">
              {{ riskLabel(workflow.risk_level) }}
            </span>
            <span class="flex items-center gap-1 px-2 py-0.5 rounded text-[11px]"
              :class="statusClass(workflow.status)">
              {{ statusLabel(workflow.status) }}
            </span>
            <span v-if="workflow.kind === 'rollback'"
              class="px-2 py-0.5 rounded text-[11px]"
              style="color:#a371f7; background:rgba(163,113,247,0.15); border:1px solid rgba(163,113,247,0.3)">
              回滚单{{ workflow.parent_id ? ' · 原单 #' + workflow.parent_id : '' }}
            </span>
          </div>
          <button @click="$emit('close')" class="text-gray-400 hover:text-white transition-colors">
            <X class="w-4 h-4" />
          </button>
        </div>

        <!-- Body -->
        <div class="overflow-y-auto flex-1 p-5 space-y-4">
          <!-- Meta Info -->
          <div class="grid grid-cols-4 gap-3">
            <div v-for="item in metaItems" :key="item.label"
              class="rounded-lg px-3 py-2.5"
              style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.06)">
              <p class="text-[11px] text-gray-500 mb-1">{{ item.label }}</p>
              <p class="text-xs text-gray-200 font-medium">{{ item.value }}</p>
            </div>
          </div>

          <!-- 审批链（多级审批） -->
          <div v-if="chain && chain.levels && chain.levels.length">
            <div class="flex items-center gap-2 mb-2">
              <p class="text-xs text-gray-400 font-medium">审批链</p>
              <span class="text-[10px] px-1.5 rounded"
                style="color:#39c5cf; background:rgba(57,197,207,0.12); border:1px solid rgba(57,197,207,0.25)">
                第 {{ chain.current_level }} / {{ chain.total_levels }} 级
              </span>
              <span v-if="chain.env" class="text-[10px] px-1.5 rounded" :style="envBadge(chain.env)">
                {{ envLabel(chain.env) }}
              </span>
              <span v-if="!chain.template_id" class="text-[10px] text-yellow-600">未匹配模板，按管理员兜底</span>
            </div>
            <div class="space-y-1.5">
              <div v-for="lv in chain.levels" :key="lv.level"
                class="rounded-lg px-3 py-2"
                style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.06)">
                <div class="flex items-center gap-2 flex-wrap">
                  <span class="text-[11px] font-medium" :style="levelColor(lv)">第 {{ lv.level }} 级</span>
                  <span class="text-[10px] px-1.5 rounded"
                    :style="lv.mode === 'all'
                      ? 'color:#a371f7; background:rgba(163,113,247,0.12)'
                      : 'color:#39c5cf; background:rgba(57,197,207,0.12)'">
                    {{ lv.mode === 'all' ? '会签（全员）' : '或签（任一）' }}
                  </span>
                  <span class="flex-1"></span>
                  <span class="text-[10px]" :style="levelColor(lv)">
                    {{ lv.status === 'approved' ? '已通过' : lv.status === 'rejected' ? '已驳回' : '待审批' }}
                  </span>
                </div>
                <div class="mt-1 flex flex-wrap gap-x-3 gap-y-1">
                  <span v-for="a in lv.approvers" :key="a.id" class="text-[11px] flex items-center gap-1">
                    <span :style="approverDot(a.status)">●</span>
                    <span class="text-gray-400">{{ a.approver_name }}</span>
                    <span class="text-[10px] text-gray-600">{{ statusWord(a.status) }}</span>
                    <span v-if="a.comment" class="text-[10px] text-gray-500">「{{ a.comment }}」</span>
                  </span>
                </div>
              </div>
            </div>
          </div>

          <!-- SQL Content -->
          <div>
            <p class="text-xs text-gray-400 mb-2 font-medium">SQL 内容</p>
            <div class="rounded-lg p-4 font-mono text-xs text-green-300 overflow-x-auto"
              style="background: rgba(0,0,0,0.4); border: 1px solid rgba(255,255,255,0.07)">
              <pre class="whitespace-pre-wrap">{{ workflow.sql_content }}</pre>
            </div>
          </div>

          <!-- 风险判定依据（4.3 审核证据快照） -->
          <div>
            <div class="flex items-center gap-2 mb-2 flex-wrap">
              <p class="text-xs text-gray-400 font-medium">风险判定依据</p>
              <template v-if="reviewSnapshot">
                <span class="text-[10px] px-1.5 rounded" :class="riskClass(reviewSnapshot.risk_level)">
                  风险 {{ riskLabel(reviewSnapshot.risk_level) }}
                </span>
                <span class="text-[10px] px-1.5 rounded" :style="actionBadge(reviewSnapshot.action)">
                  动作 {{ actionLabel(reviewSnapshot.action) }}
                </span>
                <span class="text-[10px] text-gray-500">
                  {{ reviewSnapshot.statement_count ?? '-' }} 条语句 · 命中 {{ reviewSnapshot.hit_total ?? 0 }} 条
                  <template v-if="reviewSnapshot.rules_count != null"> · 规则 {{ reviewSnapshot.rules_count }} 条</template>
                </span>
                <span v-if="reviewSnapshot.fallback_used" class="text-[10px] text-yellow-500">
                  内置兜底规则
                </span>
              </template>
            </div>
            <div v-if="reviewSnapshot" class="rounded-lg px-3 py-2 text-[11px] text-gray-500 space-y-2"
              style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
              <div class="flex flex-wrap gap-x-3 gap-y-1">
                <span>判定时间：{{ formatDate(reviewSnapshot.evaluated_at) }}</span>
                <span v-if="reviewSnapshot.db_type">库类型：{{ reviewSnapshot.db_type }}</span>
                <span class="font-mono" :title="reviewSnapshot.ruleset_digest || ''">
                  规则集：{{ (reviewSnapshot.ruleset_digest || '无摘要').slice(0, 19) }}…
                </span>
              </div>

              <div v-if="reviewSnapshot.hits && reviewSnapshot.hits.length" class="space-y-1">
                <div v-for="(h, i) in reviewSnapshot.hits" :key="i"
                  class="rounded px-2 py-1.5" style="background: rgba(0,0,0,0.25)">
                  <div class="flex items-center gap-1.5 flex-wrap">
                    <span class="font-mono text-[10px] text-gray-400">{{ h.code }}</span>
                    <span class="text-gray-300">{{ h.name }}</span>
                    <span class="text-[10px] px-1 rounded" :style="actionBadge(h.action)">
                      {{ actionLabel(h.action) }}
                    </span>
                    <span class="text-[10px] text-gray-500">
                      {{ h.severity }} · 第 {{ (h.statement_index ?? 0) + 1 }} 条语句（{{ h.matched_type }}）
                    </span>
                  </div>
                  <p v-if="h.description" class="text-gray-400 mt-0.5">{{ h.description }}</p>
                  <p v-if="h.suggestion" class="text-emerald-400/80 mt-0.5">建议：{{ h.suggestion }}</p>
                </div>
              </div>
              <p v-else class="text-gray-500">未命中任何规则（按语句类型基线定级）</p>

              <p v-if="reviewSnapshot.hits_truncated" class="text-yellow-500/90">
                命中过多，仅保存前 {{ reviewSnapshot.hits.length }} 条（共 {{ reviewSnapshot.hit_total }} 条）；
                风险级与处置动作按完整评估结果记录。
              </p>
            </div>
            <div v-else class="rounded-lg px-3 py-2 text-[11px] text-gray-600"
              style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
              {{ noSnapshotText }}
            </div>
          </div>

          <!-- 回滚特例提示（4.2） -->
          <div v-if="workflow.rollback_override" class="rounded-lg px-3 py-2 text-[11px] text-orange-300"
            style="background: rgba(249,115,22,0.08); border: 1px solid rgba(249,115,22,0.25)">
            回滚特例：回滚语句被 SQL 规则判定为阻断（block），已按事故恢复优先放行提交；
            风险等级至少按 HIGH 起算，须审批通过后方可执行。
          </div>

          <!-- 回滚预案（4.2） -->
          <div v-if="rollbackPlan">
            <div class="flex items-center gap-2 mb-2 flex-wrap">
              <p class="text-xs text-gray-400 font-medium">回滚预案</p>
              <span class="text-[10px] px-1.5 rounded" :style="planBadge(rollbackPlan.state)">
                {{ planStateLabel(rollbackPlan.state) }}
              </span>
              <span v-if="rollbackPlan.evidence && rollbackPlan.evidence.mode"
                class="text-[10px] text-gray-600">
                证据：{{ rollbackPlan.evidence.mode === 'ddl' ? '结构快照对比' : 'binlog 行事件' }}
              </span>
              <span class="flex-1"></span>
              <button v-if="canRequestRollback" @click="requestRollback" :disabled="rollingBack"
                class="px-2.5 py-1 rounded text-[11px] font-medium text-white transition-all disabled:opacity-50"
                style="background: rgba(239,68,68,0.18); border: 1px solid rgba(239,68,68,0.4)">
                {{ rollingBack ? '提交中...' : '申请回滚（需审批）' }}
              </button>
            </div>

            <div v-if="rollbackPlan.state === 'available'" class="rounded-lg p-3 space-y-2"
              style="background: rgba(0,0,0,0.3); border: 1px solid rgba(255,255,255,0.07)">
              <pre class="font-mono text-[11px] text-amber-200 whitespace-pre-wrap overflow-x-auto">{{ rollbackPlan.sql_content }}</pre>
              <p v-if="workflow.rollback_workflow_id" class="text-[11px] text-gray-400">
                已关联回滚工单 #{{ workflow.rollback_workflow_id }}
              </p>
            </div>
            <div v-else class="rounded-lg px-3 py-2 text-[11px]"
              :class="rollbackPlan.state === 'consumed'
                ? 'text-emerald-300 bg-emerald-500/10 border border-emerald-500/20'
                : 'text-gray-400 bg-white/5 border border-white/10'">
              {{ rollbackPlan.state === 'consumed'
                  ? `已被回滚工单 #${rollbackPlan.consumed_by_workflow_id ?? '?'} 执行完成`
                  : (rollbackPlan.reason || '没有可用的回滚预案') }}
            </div>

            <div v-if="rollbackPlan.evidence && rollbackPlan.evidence.warnings && rollbackPlan.evidence.warnings.length"
              class="mt-2 space-y-1">
              <p v-for="(w, i) in rollbackPlan.evidence.warnings" :key="i"
                class="text-[11px] text-yellow-500/90">⚠ {{ w }}</p>
            </div>
          </div>

          <!-- Approve Comment -->
          <div v-if="workflow.approve_comment">
            <p class="text-xs text-gray-400 mb-2 font-medium">审批意见</p>
            <div class="rounded-lg px-4 py-3 text-xs"
              :class="workflow.status === 'REJECTED' ? 'bg-red-500/10 border border-red-500/20 text-red-300'
                                                     : 'bg-green-500/10 border border-green-500/20 text-green-300'">
              {{ workflow.approve_comment }}
            </div>
          </div>

          <!-- Execution Result -->
          <div v-if="workflow.execution_result">
            <p class="text-xs text-gray-400 mb-2 font-medium">执行结果</p>
            <div class="rounded-lg px-4 py-3 text-xs font-mono"
              :class="workflow.status === 'FAILED' ? 'bg-red-500/10 border border-red-500/20 text-red-300'
                                                   : 'bg-emerald-500/10 border border-emerald-500/20 text-emerald-300'">
              {{ workflow.execution_result }}
            </div>
          </div>

          <!-- Approval Form -->
          <div v-if="isAdmin && workflow.status === 'PENDING'" class="rounded-xl p-4"
            style="background: rgba(249,115,22,0.06); border: 1px solid rgba(249,115,22,0.2)">
            <p class="text-xs font-semibold text-orange-300 mb-3">审批操作</p>
            <textarea v-model="approveComment" rows="2"
              class="w-full px-3 py-2 rounded-lg text-xs text-white bg-white/5 border border-white/10
                     focus:outline-none focus:border-orange-500/50 resize-none mb-3"
              placeholder="审批意见（可选）"></textarea>
            <div class="flex gap-2">
              <button @click="approve('approve')" :disabled="approving"
                class="flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-medium text-white transition-all disabled:opacity-50"
                style="background: rgba(34,197,94,0.2); border: 1px solid rgba(34,197,94,0.4)">
                <CheckCircle class="w-3.5 h-3.5 text-green-400" />
                审批通过
              </button>
              <button @click="approve('reject')" :disabled="approving"
                class="flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-medium text-white transition-all disabled:opacity-50"
                style="background: rgba(239,68,68,0.2); border: 1px solid rgba(239,68,68,0.4)">
                <XCircle class="w-3.5 h-3.5 text-red-400" />
                驳回
              </button>
            </div>
          </div>
        </div>

        <!-- Footer -->
        <div class="flex items-center justify-between px-5 py-4 flex-shrink-0"
          style="border-top: 1px solid rgba(255,255,255,0.08)">
          <p class="text-[11px] text-gray-500">
            申请时间：{{ formatDate(workflow.created_at) }}
          </p>
          <div class="flex gap-2">
            <button v-if="workflow.status === 'APPROVED'" @click="execute" :disabled="executing"
              class="flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-medium text-white transition-all disabled:opacity-50"
              style="background: rgba(249,115,22,0.2); border: 1px solid rgba(249,115,22,0.4)">
              <PlayCircle class="w-3.5 h-3.5 text-orange-400" />
              {{ executing ? '执行中...' : '立即执行' }}
            </button>
            <button @click="$emit('close')"
              class="px-4 py-2 rounded-lg text-xs text-gray-400 hover:text-white hover:bg-white/5 transition-colors">
              关闭
            </button>
          </div>
        </div>
      </div>
    </div>
  </Transition>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import { X, CheckCircle, XCircle, PlayCircle } from 'lucide-vue-next'
import { workflowApi } from '../../api/workflow'

const props = defineProps<{
  workflow: any
  isAdmin: boolean
}>()
const emit = defineEmits(['close', 'refresh'])

const approveComment = ref('')
const approving = ref(false)
const executing = ref(false)
const rollingBack = ref(false)

const rollbackPlan = computed(() => props.workflow?.rollback_plan || null)
const reviewSnapshot = computed(() => props.workflow?.review_snapshot || null)
const noSnapshotText = computed(() => {
  const createdAt = props.workflow?.created_at ? new Date(props.workflow.created_at) : null
  if (createdAt && createdAt < new Date('2026-12-18T00:00:00+08:00')) {
    return '无留痕（2026-12-18 前创建）'
  }
  return '无留痕（该工单未经规则引擎评估，或快照生成失败）'
})
const canRequestRollback = computed(() =>
  !!rollbackPlan.value && rollbackPlan.value.state === 'available' &&
  props.workflow.status === 'SUCCESS')

const chain = ref<any>(null)

/**
 * 审批链按需加载：没有多级计划的工单（2026-12-01 之前建的）不会返回级别，
 * 此时整块不渲染，保持原有单级展示。
 */
async function loadChain() {
  if (!props.workflow?.total_levels) return
  try {
    chain.value = await workflowApi.chain(props.workflow.id) as any
  } catch {
    chain.value = null
  }
}
loadChain()

const ENV_META: Record<string, { label: string; color: string; bg: string }> = {
  dev:     { label: '开发', color: '#8b949e', bg: 'rgba(139,148,158,0.15)' },
  test:    { label: '测试', color: '#39c5cf', bg: 'rgba(57,197,207,0.15)' },
  staging: { label: '预发', color: '#d29922', bg: 'rgba(210,153,34,0.15)' },
  prod:    { label: '生产', color: '#f85149', bg: 'rgba(248,81,73,0.15)' },
}

function envLabel(env: string) { return ENV_META[env]?.label || env }
function envBadge(env: string) {
  const m = ENV_META[env] || ENV_META.dev
  return `color:${m.color}; background:${m.bg}; border:1px solid ${m.color}55`
}

function levelColor(lv: any) {
  if (lv.status === 'rejected') return 'color:#f85149'
  if (lv.status === 'approved') return 'color:#3fb950'
  return 'color:#d29922'
}

function approverDot(status: string) {
  const c = status === 'approved' ? '#3fb950'
    : status === 'rejected' ? '#f85149'
    : status === 'skipped' ? '#484f58' : '#d29922'
  return `color:${c}`
}

function statusWord(status: string) {
  return { approved: '已同意', rejected: '已驳回', skipped: '已跳过', pending: '待处理' }[status] || status
}

const metaItems = computed(() => [
  { label: 'SQL 类型', value: props.workflow.sql_type || '-' },
  { label: '工单类型',
    value: props.workflow.kind === 'rollback'
      ? `回滚单${props.workflow.parent_id ? ' · 原单 #' + props.workflow.parent_id : ''}`
      : '变更单' },
  { label: '目标实例', value: `实例 #${props.workflow.instance_id}` },
  { label: '目标数据库', value: props.workflow.database_name },
  { label: '预估影响行', value: props.workflow.estimated_affected_rows ?? '-' },
  { label: '申请人', value: props.workflow.applicant_name || props.workflow.applicant_id },
  { label: '审批人', value: props.workflow.approver_name || '-' },
  { label: '环境', value: props.workflow.env ? envLabel(props.workflow.env) : '—' },
  { label: '审批级次',
    value: props.workflow.total_levels
      ? `${props.workflow.current_level ?? 1} / ${props.workflow.total_levels}` : '单级' },
])

async function approve(action: 'approve' | 'reject') {
  approving.value = true
  try {
    await workflowApi.approve(props.workflow.id, { action, comment: approveComment.value || undefined })
    emit('refresh')
    emit('close')
  } catch (e: any) {
    alert(e?.detail || '操作失败')
  } finally {
    approving.value = false
  }
}

async function execute() {
  if (!confirm('确认执行此工单的 SQL？此操作不可撤销！')) return
  executing.value = true
  try {
    const res: any = await workflowApi.execute(props.workflow.id)
    alert(`执行结果：${res.result || res.status}`)
    emit('refresh')
    emit('close')
  } catch (e: any) {
    alert(e?.detail || '执行失败')
  } finally {
    executing.value = false
  }
}

function planStateLabel(s: string) {
  return { available: '可回滚', unavailable: '不可用', consumed: '已消费' }[s] || s
}
function planBadge(s: string) {
  return {
    available: 'color:#39c5cf; background:rgba(57,197,207,0.12)',
    unavailable: 'color:#8b949e; background:rgba(139,148,158,0.12)',
    consumed: 'color:#3fb950; background:rgba(63,185,80,0.12)',
  }[s] || 'color:#8b949e'
}

async function requestRollback() {
  if (!confirm('将基于回滚预案创建回滚工单（需重新走审批，不会立即执行），确认继续？')) return
  rollingBack.value = true
  try {
    const res: any = await workflowApi.rollback(props.workflow.id)
    alert(`已创建回滚工单 #${res?.id ?? ''}，请等待审批`)
    emit('refresh')
    emit('close')
  } catch (e: any) {
    alert(e?.detail || '创建回滚工单失败')
  } finally {
    rollingBack.value = false
  }
}

function riskLabel(level: string) {
  return { LOW: '低', MEDIUM: '中', HIGH: '高', CRITICAL: '极高' }[level] || level
}
function actionLabel(a: string) {
  return { pass: '放行', warn: '告警', require_approval: '需审批', block: '阻断' }[a] || a
}
function actionBadge(a: string) {
  return {
    pass: 'color:#3fb950; background:rgba(63,185,80,0.12)',
    warn: 'color:#d29922; background:rgba(210,153,34,0.12)',
    require_approval: 'color:#58a6ff; background:rgba(88,166,255,0.12)',
    block: 'color:#f85149; background:rgba(248,81,73,0.12)',
  }[a] || 'color:#8b949e; background:rgba(139,148,158,0.12)'
}
function riskClass(level: string) {
  return {
    LOW: 'bg-green-500/15 text-green-400',
    MEDIUM: 'bg-yellow-500/15 text-yellow-400',
    HIGH: 'bg-orange-500/15 text-orange-400',
    CRITICAL: 'bg-red-500/15 text-red-400',
  }[level] || 'text-gray-400'
}
function statusLabel(s: string) {
  return {
    DRAFT: '草稿', PENDING: '待审批', APPROVED: '已通过',
    REJECTED: '已驳回', EXECUTING: '执行中', SUCCESS: '执行成功', FAILED: '执行失败',
    ROLLED_BACK: '已回滚', RESULT_UNKNOWN: '结果未知',
  }[s] || s
}
function statusClass(s: string) {
  return {
    DRAFT: 'bg-gray-500/15 text-gray-400',
    PENDING: 'bg-yellow-500/15 text-yellow-400',
    APPROVED: 'bg-green-500/15 text-green-400',
    REJECTED: 'bg-red-500/15 text-red-400',
    EXECUTING: 'bg-blue-500/15 text-blue-400',
    SUCCESS: 'bg-emerald-500/15 text-emerald-400',
    FAILED: 'bg-red-600/15 text-red-500',
    ROLLED_BACK: 'bg-purple-500/15 text-purple-300',
    RESULT_UNKNOWN: 'bg-amber-500/15 text-amber-300',
  }[s] || 'text-gray-400'
}
function formatDate(d: string) {
  if (!d) return '-'
  return new Date(d).toLocaleString('zh-CN')
}
</script>
