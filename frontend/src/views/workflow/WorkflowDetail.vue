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

          <!-- SQL Content -->
          <div>
            <p class="text-xs text-gray-400 mb-2 font-medium">SQL 内容</p>
            <div class="rounded-lg p-4 font-mono text-xs text-green-300 overflow-x-auto"
              style="background: rgba(0,0,0,0.4); border: 1px solid rgba(255,255,255,0.07)">
              <pre class="whitespace-pre-wrap">{{ workflow.sql_content }}</pre>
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

const metaItems = computed(() => [
  { label: 'SQL 类型', value: props.workflow.sql_type || '-' },
  { label: '目标实例', value: `实例 #${props.workflow.instance_id}` },
  { label: '目标数据库', value: props.workflow.database_name },
  { label: '预估影响行', value: props.workflow.estimated_affected_rows ?? '-' },
  { label: '申请人', value: props.workflow.applicant_name || props.workflow.applicant_id },
  { label: '审批人', value: props.workflow.approver_name || '-' },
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

function riskLabel(level: string) {
  return { LOW: '低', MEDIUM: '中', HIGH: '高', CRITICAL: '极高' }[level] || level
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
  }[s] || 'text-gray-400'
}
function formatDate(d: string) {
  if (!d) return '-'
  return new Date(d).toLocaleString('zh-CN')
}
</script>
