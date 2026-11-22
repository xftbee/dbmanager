<template>
  <div class="p-5 space-y-4" style="color:#c9d1d9">
    <!-- 头部 -->
    <div class="flex items-start justify-between gap-4 flex-wrap">
      <div>
        <h1 class="text-lg font-semibold text-white">处置后验证</h1>
        <p class="text-[11px] text-gray-500 mt-1 leading-relaxed max-w-3xl">
          动作执行成功只说明 SQL 没报错，<b class="text-gray-300">不等于问题解决了</b>。
          这里在处置后 N 分钟回采同一个指标、对比执行前基线，判定
          「有效 / 无效 / 恶化 / 无法归因」。无效或恶化会提示回滚，也可把结论回写到故障案例库。
        </p>
      </div>
      <div class="flex items-center gap-2">
        <button class="px-3 py-1.5 text-xs rounded-lg transition"
          style="background:rgba(255,255,255,0.05); color:#c9d1d9; border:1px solid rgba(255,255,255,0.1)"
          :disabled="loading" @click="refresh">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
        <button class="px-3 py-1.5 text-xs rounded-lg font-medium transition"
          style="background:rgba(30,144,255,0.16); color:#58a6ff; border:1px solid rgba(30,144,255,0.3)"
          @click="scheduleOpen = !scheduleOpen">
          补排验证
        </button>
      </div>
    </div>

    <!-- 补排期 -->
    <div v-if="scheduleOpen" class="rounded-xl overflow-hidden"
      style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
      <div class="px-4 py-2.5 flex items-center gap-2 flex-wrap"
        style="border-bottom:1px solid rgba(255,255,255,0.06)">
        <span class="text-xs font-medium text-gray-300">给已执行成功的动作补排一条验证</span>
        <input v-model.number="scheduleActionId" type="number" min="1" placeholder="动作 ID"
          class="w-28 text-[11px] px-2 py-1 rounded outline-none"
          style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
        <input v-model.number="scheduleDelay" type="number" min="0" placeholder="延后分钟"
          class="w-24 text-[11px] px-2 py-1 rounded outline-none"
          style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
        <button class="px-2.5 py-1 text-[11px] rounded font-medium"
          style="background:rgba(63,185,80,0.14); color:#3fb950; border:1px solid rgba(63,185,80,0.3)"
          :disabled="scheduling" @click="doSchedule">
          {{ scheduling ? '排期中…' : '排期' }}
        </button>
        <span class="text-[11px] text-gray-600">
          延后留空用系统默认（5 分钟）；已有验证的动作不会重复创建
        </span>
      </div>
      <p v-if="scheduleMsg" class="px-4 py-2 text-[11px]" :style="`color:${scheduleOk ? '#3fb950' : '#f85149'}`">
        {{ scheduleMsg }}
      </p>
    </div>

    <!-- KPI -->
    <div class="grid grid-cols-2 md:grid-cols-5 gap-3">
      <div v-for="k in kpis" :key="k.label" class="rounded-xl p-3"
        style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.06)">
        <div class="text-[10px] text-gray-500">{{ k.label }}</div>
        <div class="text-xl font-semibold mt-1" :style="`color:${k.color}`">{{ k.value }}</div>
        <div class="text-[10px] text-gray-600 mt-0.5">{{ k.hint }}</div>
      </div>
    </div>

    <!-- 筛选 -->
    <div class="flex items-center gap-2 flex-wrap">
      <select v-model="filter.instance_id" class="text-[11px] px-2 py-1.5 rounded-lg outline-none"
        style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9"
        @change="reload">
        <option :value="0">全部实例</option>
        <option v-for="i in instances" :key="i.id" :value="i.id">{{ i.name }}</option>
      </select>
      <select v-model="filter.status" class="text-[11px] px-2 py-1.5 rounded-lg outline-none"
        style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9"
        @change="reload">
        <option value="">全部状态</option>
        <option value="pending">待回采</option>
        <option value="done">已判定</option>
        <option value="skipped">已跳过</option>
        <option value="failed">失败</option>
      </select>
      <select v-model="filter.verdict" class="text-[11px] px-2 py-1.5 rounded-lg outline-none"
        style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9"
        @change="reload">
        <option value="">全部结论</option>
        <option value="effective">有效</option>
        <option value="ineffective">无效</option>
        <option value="worsened">恶化</option>
        <option value="inconclusive">无法归因</option>
      </select>
      <div class="flex-1"></div>
      <span class="text-[11px] text-gray-600">共 {{ total }} 条</span>
      <span v-if="err" class="text-[11px] text-red-400">{{ err }}</span>
    </div>

    <!-- 列表 -->
    <div class="space-y-2">
      <div v-for="r in items" :key="r.id" class="rounded-xl overflow-hidden"
        style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
        <div class="px-4 py-3">
          <div class="flex items-center gap-2 flex-wrap">
            <span class="text-[10px] px-1.5 py-0.5 rounded font-mono"
              :style="`color:${verdictColor(r)}; background:${verdictColor(r)}1a`">
              {{ verdictText(r) }}
            </span>
            <span class="text-[10px] px-1.5 py-0.5 rounded font-mono"
              :style="`color:${statusColor(r.status)}; background:${statusColor(r.status)}1a`">
              {{ statusText(r.status) }}
            </span>
            <span class="text-xs font-medium text-gray-200">
              {{ r.action_title || ('动作 #' + r.action_id) }}
            </span>
            <div class="flex-1"></div>
            <span class="text-[10px] text-gray-600">
              #{{ r.id }} · 动作 #{{ r.action_id }} · {{ r.instance_name || ('实例 #' + r.instance_id) }}
            </span>
          </div>

          <!-- 指标对比 -->
          <div class="flex items-center gap-3 mt-1.5 flex-wrap">
            <span class="text-[10px] text-gray-600">{{ r.metric_title || r.metric || '无指标' }}</span>
            <template v-if="r.baseline_value != null || r.after_value != null">
              <span class="text-[11px] font-mono text-gray-400">
                {{ fmtNum(r.baseline_value) }}
                <span class="text-gray-600 mx-1">→</span>
                <span :style="`color:${verdictColor(r)}`">{{ fmtNum(r.after_value) }}</span>
              </span>
              <span v-if="r.delta_pct != null" class="text-[10px] font-mono"
                :style="`color:${verdictColor(r)}`">{{ r.delta_pct > 0 ? '+' : '' }}{{ r.delta_pct }}%</span>
            </template>
            <span v-if="r.threshold != null" class="text-[10px] text-gray-600">阈值 {{ r.threshold }}</span>
            <span class="text-[10px] text-gray-600">
              {{ r.status === 'pending' ? `计划 ${fmtTime(r.due_at)} 回采` : `回采 ${fmtTime(r.sampled_at || r.after_to)}` }}
            </span>
            <span v-if="r.attempts > 1" class="text-[10px] text-gray-600">重试 {{ r.attempts }} 次</span>
          </div>

          <p v-if="r.note" class="text-[11px] mt-1" :style="`color:${noteColor(r)}`">{{ r.note }}</p>
          <p v-if="r.error" class="text-[11px] text-red-400/80 mt-1">✗ {{ r.error }}</p>

          <div class="flex items-center gap-2 mt-2 flex-wrap">
            <button v-if="r.status !== 'skipped'"
              class="px-2.5 py-1 text-[11px] rounded"
              style="background:rgba(30,144,255,0.14); color:#58a6ff; border:1px solid rgba(30,144,255,0.3)"
              :disabled="rechecking === r.id" @click="doRecheck(r)">
              {{ rechecking === r.id ? '回采中…' : '立即回采' }}
            </button>
            <template v-if="r.verdict === 'effective' || r.verdict === 'ineffective' || r.verdict === 'worsened'">
              <button v-if="!r.case_id && feedbackFor !== r.id"
                class="px-2.5 py-1 text-[11px] rounded"
                style="background:rgba(0,217,165,0.12); color:#00d9a5; border:1px solid rgba(0,217,165,0.25)"
                @click="openFeedback(r)">
                回写案例库
              </button>
              <template v-else-if="feedbackFor === r.id">
                <input v-model.number="feedbackCaseId" type="number" min="1" placeholder="案例 ID"
                  class="w-24 text-[11px] px-2 py-1 rounded outline-none"
                  style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
                <button class="px-2 py-1 text-[11px] rounded"
                  style="background:rgba(63,185,80,0.14); color:#3fb950; border:1px solid rgba(63,185,80,0.3)"
                  :disabled="feedbackIng" @click="doFeedback(r)">
                  {{ feedbackIng ? '提交中…' : '确认' }}
                </button>
                <span class="text-[10px] text-gray-600">
                  按结论记为{{ r.verdict === 'effective' ? '有效' : '无效' }}
                </span>
              </template>
              <span v-else class="text-[10px] text-gray-600">已回写案例 #{{ r.case_id }}</span>
            </template>
            <span v-if="r.rollback_suggested" class="text-[10px] px-1.5 py-0.5 rounded"
              style="color:#f85149; background:rgba(248,81,73,0.12)">
              建议回滚：处置后指标更差
            </span>
            <span class="text-[10px] text-gray-600">{{ fmtTime(r.created_at) }}</span>
          </div>
        </div>
      </div>

      <div v-if="!items.length && !loading" class="rounded-xl px-4 py-10 text-center"
        style="background:rgba(255,255,255,0.02); border:1px dashed rgba(255,255,255,0.08)">
        <p class="text-xs text-gray-500">暂无验证记录</p>
        <p class="text-[11px] text-gray-600 mt-1">
          处置动作执行成功后会自动排一条验证；历史动作可在上方「补排验证」里指定动作 ID
        </p>
      </div>
    </div>

    <!-- 分页 -->
    <div v-if="total > pageSize" class="flex items-center justify-center gap-2 pt-1">
      <button class="px-2.5 py-1 text-[11px] rounded disabled:opacity-40"
        style="background:rgba(255,255,255,0.05); color:#c9d1d9"
        :disabled="page <= 1" @click="go(page - 1)">上一页</button>
      <span class="text-[11px] text-gray-500">{{ page }} / {{ Math.ceil(total / pageSize) }}</span>
      <button class="px-2.5 py-1 text-[11px] rounded disabled:opacity-40"
        style="background:rgba(255,255,255,0.05); color:#c9d1d9"
        :disabled="page >= Math.ceil(total / pageSize)" @click="go(page + 1)">下一页</button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { instanceApi } from '../../api/instance'
import {
  verificationsApi, type Verification, type VerificationStats,
} from '../../api/verifications'

const instances = ref<any[]>([])
const items = ref<Verification[]>([])
const stats = ref<VerificationStats | null>(null)
const total = ref(0)
const page = ref(1)
const pageSize = 20
const loading = ref(false)
const err = ref('')

const filter = ref<{ instance_id: number; status: string; verdict: string }>({
  instance_id: 0, status: '', verdict: '',
})

const rechecking = ref(0)
const feedbackFor = ref(0)
const feedbackCaseId = ref<number | null>(null)
const feedbackIng = ref(false)

const scheduleOpen = ref(false)
const scheduleActionId = ref<number | null>(null)
const scheduleDelay = ref<number | null>(null)
const scheduling = ref(false)
const scheduleMsg = ref('')
const scheduleOk = ref(false)

const kpis = computed(() => {
  const s = stats.value
  const t = s?.today
  const v = s?.verdicts
  return [
    { label: '今日验证', value: t?.total ?? 0, color: '#c9d1d9', hint: '自动 + 补排' },
    { label: '已判定', value: t?.done ?? 0, color: '#58a6ff', hint: '有明确结论' },
    { label: '有效率', value: s?.effective_rate == null ? '—' : `${(s.effective_rate * 100).toFixed(0)}%`,
      color: (s?.effective_rate ?? 1) >= 0.7 ? '#3fb950' : '#d29922', hint: 'effective / 有结论' },
    { label: '待回采', value: t?.pending ?? 0, color: t?.pending ? '#d29922' : '#484f58', hint: '排队等时间窗' },
    { label: '建议回滚', value: s?.rollback_suggested ?? 0,
      color: (s?.rollback_suggested ?? 0) ? '#f85149' : '#484f58',
      hint: `恶化 ${v?.worsened ?? 0} / 无法归因 ${v?.inconclusive ?? 0}` },
  ]
})

const verdictColor = (r: Verification) =>
  r.verdict === 'effective' ? '#3fb950'
    : r.verdict === 'worsened' ? '#f85149'
    : r.verdict === 'ineffective' ? '#d29922'
    : '#8b949e'

const verdictText = (r: Verification) =>
  ({ effective: '有效', ineffective: '未达标', worsened: '恶化', inconclusive: '无法归因' } as Record<string, string>)[r.verdict || '']
  || (r.status === 'pending' ? '待回采' : '—')

const noteColor = (r: Verification) =>
  r.verdict === 'worsened' ? '#f85149' : r.verdict === 'effective' ? '#3fb950' : '#8b949e'

const statusColor = (s: string) =>
  s === 'done' ? '#3fb950' : s === 'failed' ? '#f85149' : s === 'skipped' ? '#8b949e' : '#d29922'

const statusText = (s: string) =>
  ({ done: '已判定', failed: '失败', skipped: '已跳过', pending: '待回采' } as Record<string, string>)[s] || s

const fmtNum = (v?: number | null) =>
  v == null ? '—' : (Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(2))

function fmtTime(v?: string | null) {
  if (!v) return '—'
  const d = new Date(v)
  return isNaN(d.getTime()) ? v : d.toLocaleString('zh-CN', { hour12: false })
}

async function load() {
  loading.value = true
  err.value = ''
  try {
    const params: any = { page: page.value, page_size: pageSize }
    if (filter.value.instance_id) params.instance_id = filter.value.instance_id
    if (filter.value.status) params.status = filter.value.status
    if (filter.value.verdict) params.verdict = filter.value.verdict
    const res = await verificationsApi.list(params)
    items.value = res.items || []
    total.value = res.total || 0
    stats.value = await verificationsApi.stats()
  } catch (e: any) {
    err.value = e?.response?.data?.detail || e?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

function reload() {
  page.value = 1
  load()
}

function go(p: number) {
  page.value = p
  load()
}

async function refresh() {
  await load()
}

async function doRecheck(r: Verification) {
  rechecking.value = r.id
  err.value = ''
  try {
    const updated = await verificationsApi.recheck(r.id)
    const idx = items.value.findIndex((x) => x.id === r.id)
    if (idx >= 0) items.value[idx] = { ...items.value[idx], ...updated }
    stats.value = await verificationsApi.stats()
  } catch (e: any) {
    err.value = e?.response?.data?.detail || e?.message || '回采失败'
  } finally {
    rechecking.value = 0
  }
}

function openFeedback(r: Verification) {
  feedbackFor.value = r.id
  feedbackCaseId.value = null
}

async function doFeedback(r: Verification) {
  if (!feedbackCaseId.value) {
    err.value = '请填写案例 ID'
    return
  }
  feedbackIng.value = true
  err.value = ''
  try {
    const res = await verificationsApi.feedbackCase(r.id, Number(feedbackCaseId.value))
    const idx = items.value.findIndex((x) => x.id === r.id)
    if (idx >= 0) items.value[idx] = { ...items.value[idx], ...(res?.verification || {}) }
    feedbackFor.value = 0
    feedbackCaseId.value = null
  } catch (e: any) {
    err.value = e?.response?.data?.detail || e?.message || '回写失败'
  } finally {
    feedbackIng.value = false
  }
}

async function doSchedule() {
  if (!scheduleActionId.value) {
    scheduleMsg.value = '请填写动作 ID'
    scheduleOk.value = false
    return
  }
  scheduling.value = true
  scheduleMsg.value = ''
  try {
    const r = await verificationsApi.schedule(
      Number(scheduleActionId.value),
      scheduleDelay.value == null ? undefined : Number(scheduleDelay.value),
    )
    scheduleOk.value = true
    scheduleMsg.value = r.created
      ? `已排期：验证 #${r.verification.id}，计划 ${fmtTime(r.verification.due_at)} 回采`
      : `该动作已有验证 #${r.verification.id}，未重复创建`
    await load()
  } catch (e: any) {
    scheduleOk.value = false
    scheduleMsg.value = e?.response?.data?.detail || e?.message || '排期失败'
  } finally {
    scheduling.value = false
  }
}

onMounted(async () => {
  try {
    const list = await instanceApi.list()
    instances.value = Array.isArray(list) ? list : ((list as any)?.data ?? [])
  } catch {
    instances.value = []
  }
  await load()
})
</script>
