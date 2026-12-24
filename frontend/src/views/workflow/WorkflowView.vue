<template>
  <div class="h-full overflow-y-auto" style="background: #111827">
    <div class="px-5 py-4 max-w-7xl mx-auto">

      <!-- Page Header -->
      <div class="flex items-center justify-between mb-5">
        <div class="flex items-center gap-2">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center"
            style="background: rgba(249,115,22,0.12); border: 1px solid rgba(249,115,22,0.25)">
            <ClipboardCheck class="w-4 h-4 text-orange-400" />
          </div>
          <div>
            <h1 class="text-base font-bold text-white">SQL 工单审批</h1>
            <p class="text-[11px] text-gray-600">高危 SQL 变更须经审批后方可执行</p>
          </div>
        </div>
        <div class="flex items-center gap-2">
          <button @click="loadWorkflows"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400
                   hover:text-gray-200 hover:bg-white/5 transition-all"
            style="border: 1px solid rgba(255,255,255,0.08)">
            <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
          </button>
          <button @click="showCreateModal = true"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium text-white transition-all"
            style="background: rgba(249,115,22,0.2); border: 1px solid rgba(249,115,22,0.4)">
            <Plus class="w-3.5 h-3.5" /> 提交工单
          </button>
        </div>
      </div>

      <!-- Status Filter Tabs -->
      <div class="flex gap-1 mb-4">
        <button v-for="tab in statusTabs" :key="tab.value"
          @click="activeStatus = tab.value; loadWorkflows()"
          class="px-3 py-1.5 rounded-lg text-xs font-medium transition-all"
          :class="activeStatus === tab.value
            ? 'text-white bg-orange-500/20 border-orange-500/40'
            : 'text-gray-400 hover:text-gray-200 hover:bg-white/5'"
          :style="activeStatus === tab.value ? 'border: 1px solid rgba(249,115,22,0.4)' : 'border: 1px solid transparent'">
          {{ tab.label }}
          <span v-if="tab.value === '' && total > 0" class="ml-1 text-gray-500">{{ total }}</span>
        </button>
      </div>

      <!-- Table -->
      <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.08)">
        <table class="w-full text-xs">
          <thead>
            <tr style="background: rgba(255,255,255,0.04); border-bottom: 1px solid rgba(255,255,255,0.08)">
              <th class="px-4 py-3 text-left text-gray-400 font-medium">工单标题</th>
              <th class="px-4 py-3 text-left text-gray-400 font-medium w-20">类型</th>
              <th class="px-4 py-3 text-left text-gray-400 font-medium w-20">风险</th>
              <th class="px-4 py-3 text-left text-gray-400 font-medium w-28">状态</th>
              <th class="px-4 py-3 text-left text-gray-400 font-medium w-24">申请人</th>
              <th class="px-4 py-3 text-left text-gray-400 font-medium w-36">创建时间</th>
              <th class="px-4 py-3 text-left text-gray-400 font-medium w-32">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="loading">
              <td colspan="7" class="px-4 py-12 text-center text-gray-500">
                <RefreshCw class="w-5 h-5 animate-spin mx-auto mb-2 text-gray-600" />
                加载中...
              </td>
            </tr>
            <tr v-else-if="workflows.length === 0">
              <td colspan="7" class="px-4 py-12 text-center text-gray-500">
                <ClipboardCheck class="w-8 h-8 mx-auto mb-2 text-gray-700" />
                暂无工单
              </td>
            </tr>
            <tr v-for="wf in workflows" :key="wf.id"
              class="border-b border-white/5 hover:bg-white/3 transition-colors cursor-pointer"
              @click="openDetail(wf)">
              <td class="px-4 py-3 text-gray-200 font-medium">
                <div class="flex items-center gap-2">
                  <span class="text-gray-500 font-mono">#{{ wf.id }}</span>
                  <span v-if="wf.kind === 'rollback'"
                    class="px-1.5 py-0.5 rounded text-[10px]"
                    style="color:#a371f7; background:rgba(163,113,247,0.15)"
                    :title="wf.parent_id ? '回滚原工单 #' + wf.parent_id : '回滚单'">回滚单</span>
                  {{ wf.title }}
                </div>
                <div class="text-[11px] text-gray-600 mt-0.5 font-mono truncate max-w-xs">{{ wf.sql_content }}</div>
              </td>
              <td class="px-4 py-3">
                <span class="px-2 py-0.5 rounded text-[11px] font-mono"
                  :class="sqlTypeClass(wf.sql_type)">{{ wf.sql_type }}</span>
              </td>
              <td class="px-4 py-3">
                <span class="px-2 py-0.5 rounded text-[11px] font-medium"
                  :class="riskClass(wf.risk_level)">{{ riskLabel(wf.risk_level) }}</span>
              </td>
              <td class="px-4 py-3">
                <span class="flex items-center gap-1.5 px-2 py-0.5 rounded-md w-fit text-[11px]"
                  :class="statusClass(wf.status)">
                  <component :is="statusIcon(wf.status)" class="w-3 h-3" />
                  {{ statusLabel(wf.status) }}
                </span>
              </td>
              <td class="px-4 py-3 text-gray-400">{{ wf.applicant_name || wf.applicant_id }}</td>
              <td class="px-4 py-3 text-gray-500 font-mono text-[11px]">
                {{ formatDate(wf.created_at) }}
              </td>
              <td class="px-4 py-3" @click.stop>
                <div class="flex items-center gap-1">
                  <button @click="openDetail(wf)"
                    class="px-2 py-1 rounded text-[11px] text-blue-400 hover:bg-blue-500/10 transition-colors">
                    详情
                  </button>
                  <!-- 审批按钮（管理员 + 待审批） -->
                  <template v-if="isAdmin && wf.status === 'PENDING'">
                    <button @click="quickApprove(wf.id, 'approve')"
                      class="px-2 py-1 rounded text-[11px] text-green-400 hover:bg-green-500/10 transition-colors">
                      通过
                    </button>
                    <button @click="quickApprove(wf.id, 'reject')"
                      class="px-2 py-1 rounded text-[11px] text-red-400 hover:bg-red-500/10 transition-colors">
                      驳回
                    </button>
                  </template>
                  <!-- 执行按钮（已审批） -->
                  <button v-if="wf.status === 'APPROVED'"
                    @click="executeWorkflow(wf.id)"
                    class="px-2 py-1 rounded text-[11px] text-orange-400 hover:bg-orange-500/10 transition-colors">
                    执行
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- Pagination -->
      <div v-if="total > pageSize" class="flex items-center justify-between mt-4">
        <p class="text-xs text-gray-500">共 {{ total }} 条记录</p>
        <div class="flex gap-1">
          <button v-for="p in totalPages" :key="p"
            @click="currentPage = p; loadWorkflows()"
            class="w-7 h-7 rounded text-xs transition-colors"
            :class="p === currentPage ? 'bg-orange-500/20 text-orange-400' : 'text-gray-400 hover:bg-white/5'">
            {{ p }}
          </button>
        </div>
      </div>
    </div>

    <!-- Create Workflow Modal -->
    <Transition name="modal">
      <div v-if="showCreateModal" class="fixed inset-0 z-50 flex items-center justify-center p-4"
        style="background: rgba(0,0,0,0.6)" @click.self="showCreateModal = false">
        <div class="w-full max-w-2xl rounded-2xl overflow-hidden shadow-2xl"
          style="background: #1a2744; border: 1px solid rgba(255,255,255,0.1)">
          <div class="flex items-center justify-between px-5 py-4"
            style="border-bottom: 1px solid rgba(255,255,255,0.08)">
            <h3 class="text-sm font-bold text-white">提交 SQL 工单</h3>
            <button @click="showCreateModal = false" class="text-gray-400 hover:text-white">
              <X class="w-4 h-4" />
            </button>
          </div>
          <div class="p-5 space-y-4">
            <!-- Risk Preview -->
            <div v-if="riskPreview" class="rounded-lg px-4 py-3 flex items-center gap-3"
              :class="riskPreview.risk_level === 'CRITICAL' ? 'bg-red-500/10 border border-red-500/30'
                    : riskPreview.risk_level === 'HIGH' ? 'bg-orange-500/10 border border-orange-500/30'
                    : 'bg-blue-500/10 border border-blue-500/30'">
              <AlertTriangle class="w-4 h-4 flex-shrink-0"
                :class="riskPreview.risk_level === 'CRITICAL' ? 'text-red-400'
                       : riskPreview.risk_level === 'HIGH' ? 'text-orange-400' : 'text-blue-400'" />
              <div>
                <p class="text-xs font-semibold"
                  :class="riskPreview.risk_level === 'CRITICAL' ? 'text-red-300'
                         : riskPreview.risk_level === 'HIGH' ? 'text-orange-300' : 'text-blue-300'">
                  {{ riskPreview.sql_type }} · {{ riskLabel(riskPreview.risk_level) }}
                </p>
                <p class="text-[11px] text-gray-400 mt-0.5">{{ riskPreview.message }}</p>
              </div>
            </div>

            <div>
              <label class="text-xs text-gray-400 mb-1 block">工单标题 *</label>
              <input v-model="createForm.title"
                class="w-full px-3 py-2 rounded-lg text-sm text-white bg-white/5 border border-white/10
                       focus:outline-none focus:border-orange-500/50"
                placeholder="简述此次变更目的">
            </div>
            <div class="grid grid-cols-2 gap-3">
              <div>
                <label class="text-xs text-gray-400 mb-1 block">目标实例 *</label>
                <select v-model="createForm.instance_id"
                  class="w-full px-3 py-2 rounded-lg text-sm text-white bg-white/5 border border-white/10
                         focus:outline-none focus:border-orange-500/50 [&>option]:bg-gray-900">
                  <option value="" disabled>请选择实例</option>
                  <option v-for="inst in instances" :key="inst.id" :value="inst.id">{{ inst.name }}</option>
                </select>
              </div>
              <div>
                <label class="text-xs text-gray-400 mb-1 block">数据库名 *</label>
                <input v-model="createForm.database_name"
                  class="w-full px-3 py-2 rounded-lg text-sm text-white bg-white/5 border border-white/10
                         focus:outline-none focus:border-orange-500/50"
                  placeholder="目标数据库">
              </div>
            </div>
            <div>
              <label class="text-xs text-gray-400 mb-1 block">SQL 内容 *</label>
              <textarea v-model="createForm.sql_content" @blur="analyzeSQL"
                rows="6"
                class="w-full px-3 py-2 rounded-lg text-sm text-white bg-white/5 border border-white/10
                       focus:outline-none focus:border-orange-500/50 font-mono resize-none"
                placeholder="输入需要执行的 SQL 语句"></textarea>
            </div>
          </div>
          <div class="flex items-center justify-end gap-2 px-5 py-4"
            style="border-top: 1px solid rgba(255,255,255,0.08)">
            <button @click="showCreateModal = false"
              class="px-4 py-2 rounded-lg text-xs text-gray-400 hover:text-white hover:bg-white/5 transition-colors">
              取消
            </button>
            <button @click="submitWorkflow" :disabled="creating"
              class="px-4 py-2 rounded-lg text-xs font-medium text-white transition-all disabled:opacity-50"
              style="background: rgba(249,115,22,0.2); border: 1px solid rgba(249,115,22,0.4)">
              {{ creating ? '提交中...' : '提交工单' }}
            </button>
          </div>
        </div>
      </div>
    </Transition>

    <!-- Detail Modal -->
    <WorkflowDetail v-if="selectedWorkflow" :workflow="selectedWorkflow"
      :is-admin="isAdmin"
      @close="selectedWorkflow = null"
      @refresh="loadWorkflows" />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import {
  ClipboardCheck, RefreshCw, Plus, X, AlertTriangle,
  Clock, CheckCircle, XCircle, PlayCircle, Loader2, FileText
} from 'lucide-vue-next'
import { workflowApi } from '../../api/workflow'
import { useAuthStore } from '../../stores/auth'
import WorkflowDetail from './WorkflowDetail.vue'

const auth = useAuthStore()
const isAdmin = computed(() => auth.user?.role === 'admin')

const loading = ref(false)
const creating = ref(false)
const workflows = ref<any[]>([])
const total = ref(0)
const currentPage = ref(1)
const pageSize = 20
const activeStatus = ref('')
const showCreateModal = ref(false)
const selectedWorkflow = ref<any>(null)
const instances = ref<any[]>([])
const riskPreview = ref<any>(null)

const createForm = ref({
  title: '',
  sql_content: '',
  instance_id: '',
  database_name: '',
})

const statusTabs = [
  { label: '全部', value: '' },
  { label: '待审批', value: 'PENDING' },
  { label: '已通过', value: 'APPROVED' },
  { label: '已驳回', value: 'REJECTED' },
  { label: '执行成功', value: 'SUCCESS' },
  { label: '执行失败', value: 'FAILED' },
  { label: '已回滚', value: 'ROLLED_BACK' },
  { label: '结果未知', value: 'RESULT_UNKNOWN' },
]

const totalPages = computed(() => Math.ceil(total.value / pageSize))

async function loadWorkflows() {
  loading.value = true
  try {
    const res: any = await workflowApi.list({
      status: activeStatus.value || undefined,
      page: currentPage.value,
      page_size: pageSize,
    })
    workflows.value = res.items || []
    total.value = res.total || 0
  } catch (e) {
    console.error('加载工单失败', e)
  } finally {
    loading.value = false
  }
}

async function loadInstances() {
  try {
    const { instanceApi } = await import('../../api/instance')
    const res: any = await instanceApi.list()
    instances.value = Array.isArray(res) ? res : (res.items || [])
  } catch {}
}

async function analyzeSQL() {
  if (!createForm.value.sql_content.trim()) return
  try {
    const res: any = await workflowApi.analyze(createForm.value.sql_content)
    riskPreview.value = res
  } catch {}
}

async function submitWorkflow() {
  if (!createForm.value.title || !createForm.value.sql_content ||
      !createForm.value.instance_id || !createForm.value.database_name) {
    alert('请填写所有必填字段')
    return
  }
  creating.value = true
  try {
    await workflowApi.create({
      ...createForm.value,
      instance_id: Number(createForm.value.instance_id),
    })
    showCreateModal.value = false
    createForm.value = { title: '', sql_content: '', instance_id: '', database_name: '' }
    riskPreview.value = null
    await loadWorkflows()
  } catch (e: any) {
    alert(e?.detail || '提交失败')
  } finally {
    creating.value = false
  }
}

async function quickApprove(id: number, action: 'approve' | 'reject') {
  const comment = action === 'reject' ? prompt('请输入驳回原因（可选）') || undefined : undefined
  try {
    await workflowApi.approve(id, { action, comment })
    await loadWorkflows()
  } catch (e: any) {
    alert(e?.detail || '操作失败')
  }
}

async function executeWorkflow(id: number) {
  if (!confirm('确认执行此工单的 SQL？此操作不可撤销')) return
  try {
    const res: any = await workflowApi.execute(id)
    alert(`执行结果：${res.result || res.status}`)
    await loadWorkflows()
  } catch (e: any) {
    alert(e?.detail || '执行失败')
  }
}

async function openDetail(wf: any) {
  selectedWorkflow.value = wf
  // 列表接口不返回 review_snapshot（命中明细可能很大），打开详情时补拉完整详情
  try {
    const full: any = await workflowApi.get(wf.id)
    if (full && selectedWorkflow.value?.id === wf.id) selectedWorkflow.value = full
  } catch {
    // 拉取失败时保留列表里的基础信息，详情页照常展示
  }
}

// ── 辅助样式函数 ──────────────────────────────────────────────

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
function sqlTypeClass(type: string) {
  return {
    SELECT: 'bg-blue-500/15 text-blue-400',
    INSERT: 'bg-green-500/15 text-green-400',
    UPDATE: 'bg-yellow-500/15 text-yellow-400',
    DELETE: 'bg-red-500/15 text-red-400',
    DROP: 'bg-red-600/15 text-red-500',
    TRUNCATE: 'bg-red-600/15 text-red-500',
    ALTER: 'bg-purple-500/15 text-purple-400',
  }[type] || 'bg-gray-500/15 text-gray-400'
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
function statusIcon(s: string) {
  return {
    DRAFT: FileText, PENDING: Clock, APPROVED: CheckCircle,
    REJECTED: XCircle, EXECUTING: Loader2, SUCCESS: CheckCircle, FAILED: XCircle,
    ROLLED_BACK: RefreshCw, RESULT_UNKNOWN: AlertTriangle,
  }[s] || Clock
}
function formatDate(d: string) {
  if (!d) return '-'
  return new Date(d).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}

onMounted(() => {
  loadWorkflows()
  loadInstances()
})
</script>
