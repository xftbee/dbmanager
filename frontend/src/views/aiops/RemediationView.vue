<template>
  <div class="p-5 h-full overflow-y-auto" style="background: #111827">
    <div class="flex items-center justify-between mb-4">
      <div class="flex items-center gap-2">
        <ShieldCheck class="w-5 h-5 text-primary" />
        <h1 class="text-xl font-bold text-white">处置中心</h1>
        <span class="text-[10px] text-gray-500">AI 只给建议 · 人工审批后才执行 · 全程审计</span>
      </div>
      <button @click="loadActions" class="text-[11px] text-gray-500 hover:text-gray-300 flex items-center gap-1">
        <RefreshCw class="w-3 h-3" /> 刷新
      </button>
    </div>

    <!-- 变更风险预判 -->
    <div class="rounded-xl mb-4 overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
      <button @click="showRisk = !showRisk"
        class="w-full px-4 py-2.5 flex items-center justify-between text-xs font-semibold text-gray-300"
        style="background:#0d1117">
        <span class="flex items-center gap-1.5">
          <GitFork class="w-3.5 h-3.5 text-primary" /> 变更风险预判（DDL 上线前演练）
        </span>
        <ChevronDown class="w-3.5 h-3.5 transition-transform" :class="showRisk ? 'rotate-180' : ''" />
      </button>
      <div v-if="showRisk" class="p-4 space-y-3">
        <div class="grid grid-cols-4 gap-2">
          <select v-model="riskInstance" class="col-span-1 px-2.5 py-1.5 text-xs rounded-lg text-gray-300 appearance-none focus:outline-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
            <option v-for="ins in instances" :key="ins.id" :value="ins.id" style="background:#1a2744">{{ ins.name }}</option>
          </select>
          <input v-model="riskDatabase" placeholder="数据库名（可选）"
            class="col-span-1 px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
          <textarea v-model="riskSql" rows="2" placeholder="ALTER TABLE orders ADD COLUMN remark varchar(64) DEFAULT NULL"
            class="col-span-2 px-2.5 py-1.5 text-xs rounded-lg text-gray-300 font-mono resize-none focus:outline-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
        </div>
        <button @click="assessRisk" :disabled="riskLoading || !riskSql.trim()"
          class="px-3 py-1.5 rounded-lg text-xs font-semibold text-white disabled:opacity-40"
          style="background: linear-gradient(135deg,#1e90ff,#0b6fd4)">
          {{ riskLoading ? '评估中…' : '评估风险' }}
        </button>

        <div v-if="risk" class="rounded-lg p-3.5 space-y-2" style="background: rgba(255,255,255,0.03)">
          <div class="flex items-center gap-2">
            <span class="text-[10px] px-2 py-0.5 rounded font-bold"
              :style="`background:${riskColor(risk.risk_level)}22; color:${riskColor(risk.risk_level)}`">
              {{ risk.risk_level.toUpperCase() }}
            </span>
            <span class="text-xs text-gray-300">{{ risk.rule.type }} · {{ risk.rule.algorithm }} 算法</span>
            <span class="text-[10px] text-gray-500">
              预估锁表 {{ risk.estimate.lock_seconds_estimate }}s · 表 {{ risk.estimate.table_mb }}MB
              · 从库延迟 ≈ {{ risk.estimate.replica_lag_estimate_seconds }}s
              · {{ risk.estimate.blocks_writes ? '阻塞写入' : '不阻塞写入' }}
            </span>
          </div>
          <ul class="space-y-0.5">
            <li v-for="(r, i) in risk.reasons" :key="i" class="text-[11px] text-gray-400">· {{ r }}</li>
          </ul>
          <div v-if="risk.long_transactions.length" class="text-[11px]" style="color:#ff8c42">
            ⚠ 当前有 {{ risk.long_transactions.length }} 个长事务，执行 DDL 会阻塞在元数据锁上
          </div>
          <ul class="space-y-0.5 pt-1" style="border-top:1px solid rgba(255,255,255,0.05)">
            <li v-for="(r, i) in risk.recommendations" :key="i" class="text-[11px] text-gray-500">→ {{ r }}</li>
          </ul>
          <p class="text-[10px] text-gray-600">{{ risk.disclaimer }}</p>
        </div>
      </div>
    </div>

    <!-- 状态筛选 -->
    <div class="flex items-center gap-1.5 mb-3">
      <button v-for="s in statusFilters" :key="s.value" @click="statusFilter = s.value; loadActions()"
        class="px-2.5 py-1 text-[11px] rounded transition-colors"
        :style="statusFilter === s.value ? 'background:rgba(30,144,255,0.15);color:#7db8ff' : 'background:rgba(255,255,255,0.04);color:#9ca3af'">
        {{ s.label }}
      </button>
      <span class="ml-auto text-[11px] text-gray-600">共 {{ total }} 条</span>
    </div>

    <!-- 动作列表 -->
    <div class="space-y-2">
      <div v-for="a in actions" :key="a.id" class="rounded-xl p-3.5"
        style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-2 mb-1">
              <span class="text-[10px] px-1.5 py-0.5 rounded font-mono" style="background:rgba(255,255,255,0.05);color:#9ca3af">
                #{{ a.id }}
              </span>
              <span class="text-[10px] px-1.5 py-0.5 rounded"
                :style="`background:${riskColor(a.risk_level)}1a; color:${riskColor(a.risk_level)}`">
                {{ a.risk_level }}
              </span>
              <span class="text-xs font-semibold text-gray-200">{{ a.title }}</span>
              <span class="text-[10px] px-1.5 py-0.5 rounded"
                :style="`background:${statusColor(a.status)}1a; color:${statusColor(a.status)}`">
                {{ statusLabel(a.status) }}
              </span>
              <span v-if="a.manual_only" class="text-[10px] text-gray-500">需人工执行</span>
            </div>
            <p class="text-[11px] text-gray-500">{{ a.rationale || '—' }}</p>
            <pre v-if="a.command" class="mt-1 text-[10px] text-gray-400 whitespace-pre-wrap break-all rounded px-2 py-1"
              style="background: rgba(0,0,0,0.25)">{{ a.command }}</pre>
            <p class="text-[10px] text-gray-600 mt-1">
              实例 {{ a.instance_id }} · {{ ACTION_TYPE_LABEL[a.action_type] || a.action_type }}
              <span v-if="a.workflow_id"> · 工单 #{{ a.workflow_id }}</span>
              <span v-if="a.executed_at"> · 执行于 {{ a.executed_at }}</span>
            </p>
            <p v-if="a.result" class="text-[10px] text-gray-500 mt-1 break-all">{{ a.result }}</p>
            <p v-if="a.error" class="text-[10px] mt-1" style="color:#ff8c8c">{{ a.error }}</p>
          </div>

          <div class="flex flex-col gap-1 flex-shrink-0">
            <button v-if="['suggested','rejected'].includes(a.status)" @click="doSubmit(a)"
              class="px-2.5 py-1 rounded text-[11px] text-primary hover:bg-white/5"
              style="border:1px solid rgba(30,144,255,0.35)">提交审批</button>
            <template v-if="isAdmin && a.status === 'pending_approval'">
              <button @click="doApprove(a)" class="px-2.5 py-1 rounded text-[11px]"
                style="border:1px solid rgba(0,217,165,0.35); color:#00d9a5">通过</button>
              <button @click="doReject(a)" class="px-2.5 py-1 rounded text-[11px]"
                style="border:1px solid rgba(255,77,79,0.35); color:#ff8c8c">拒绝</button>
            </template>
            <button v-if="isAdmin && a.status === 'approved' && !a.manual_only" @click="doExecute(a)"
              :disabled="executing === a.id"
              class="px-2.5 py-1 rounded text-[11px] text-white disabled:opacity-40"
              style="background: linear-gradient(135deg,#ff8c42,#e05a1f)">
              {{ executing === a.id ? '执行中…' : '执行' }}
            </button>
          </div>
        </div>
      </div>

      <div v-if="!actions.length" class="text-center py-14 text-xs text-gray-600">
        暂无处置动作。在「AI 运维诊断」中生成诊断报告后，点「生成处置动作」即可进入此流程。
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { ShieldCheck, RefreshCw, GitFork, ChevronDown } from 'lucide-vue-next'
import {
  aiopsApi, ACTION_STATUS_LABEL, ACTION_TYPE_LABEL, RISK_COLOR,
  type RemediationAction, type ChangeRiskResult,
} from '../../api/aiops'
import { useAuthStore } from '../../stores/auth'
import http from '../../api/http'

const auth = useAuthStore()
const isAdmin = ref(auth.user?.role === 'admin')

const instances = ref<any[]>([])
const actions = ref<RemediationAction[]>([])
const total = ref(0)
const statusFilter = ref('')
const executing = ref<number | null>(null)

const showRisk = ref(false)
const riskInstance = ref<number>(0)
const riskDatabase = ref('')
const riskSql = ref('')
const risk = ref<ChangeRiskResult | null>(null)
const riskLoading = ref(false)

const statusFilters = [
  { value: '', label: '全部' },
  { value: 'suggested', label: '待提交' },
  { value: 'pending_approval', label: '待审批' },
  { value: 'approved', label: '已审批' },
  { value: 'succeeded', label: '已完成' },
  { value: 'failed', label: '失败' },
]

function riskColor(r: string) { return RISK_COLOR[r] || '#9ca3af' }
function statusColor(s: string) {
  return ({ suggested: '#9ca3af', pending_approval: '#f0b429', approved: '#7db8ff',
    executing: '#1e90ff', succeeded: '#00d9a5', failed: '#ff4d4f', rejected: '#6b7280' } as any)[s] || '#9ca3af'
}
function statusLabel(s: string) { return ACTION_STATUS_LABEL[s] || s }

async function loadInstances() {
  try {
    const res: any = await http.get('/instances', { params: { page: 1, page_size: 100 } })
    instances.value = res.items || res || []
    if (instances.value.length) riskInstance.value = instances.value[0].id
  } catch { instances.value = [] }
}

async function loadActions() {
  try {
    const res = await aiopsApi.actions({ status: statusFilter.value || undefined, page: 1, page_size: 50 })
    actions.value = res.items
    total.value = res.total
  } catch { actions.value = []; total.value = 0 }
}

async function assessRisk() {
  if (!riskSql.value.trim() || !riskInstance.value) return
  riskLoading.value = true
  try {
    risk.value = await aiopsApi.changeRisk({
      instance_id: riskInstance.value,
      sql: riskSql.value.trim(),
      database: riskDatabase.value.trim() || undefined,
    })
  } catch (e: any) {
    alert(e?.detail || '评估失败')
  } finally {
    riskLoading.value = false
  }
}

async function doSubmit(a: RemediationAction) {
  try {
    await aiopsApi.submitAction(a.id)
    await loadActions()
  } catch (e: any) { alert(e?.detail || '提交失败') }
}

async function doApprove(a: RemediationAction) {
  if (!confirm(`确认通过动作 #${a.id}「${a.title}」？`)) return
  try {
    await aiopsApi.approveAction(a.id, '处置中心审批')
    await loadActions()
  } catch (e: any) { alert(e?.detail || '审批失败') }
}

async function doReject(a: RemediationAction) {
  const comment = prompt(`拒绝原因（动作 #${a.id}）`, '风险不可控')
  if (comment === null) return
  try {
    await aiopsApi.rejectAction(a.id, comment)
    await loadActions()
  } catch (e: any) { alert(e?.detail || '操作失败') }
}

async function doExecute(a: RemediationAction) {
  if (!confirm(`确认执行动作 #${a.id}「${a.title}」？\n\n${a.command || ''}\n\n执行后不可撤销。`)) return
  executing.value = a.id
  try {
    const res: any = await aiopsApi.executeAction(a.id)
    if (res.executed) alert('执行成功')
    else alert(res.message || res.error || '未执行')
    await loadActions()
  } catch (e: any) {
    alert(e?.detail || '执行失败')
  } finally {
    executing.value = null
  }
}

onMounted(async () => {
  await loadInstances()
  await loadActions()
})
</script>
