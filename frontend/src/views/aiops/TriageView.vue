<template>
  <div class="p-5 space-y-4" style="color:#c9d1d9">
    <!-- 头部 -->
    <div class="flex items-start justify-between gap-4 flex-wrap">
      <div>
        <h1 class="text-lg font-semibold text-white">告警自动初诊</h1>
        <p class="text-[11px] text-gray-500 mt-1 leading-relaxed max-w-3xl">
          告警进入 firing 后，后台在 30 秒内自动跑一次 RCA，把「最可疑项 + 证据计数 + 历史相似案例 + 建议动作」
          压成一份初诊。<b class="text-gray-300">这是 Data Agent 和聊天机器人的分水岭</b>：
          值班人打开告警时，证据已经收好了，而不是等人来问。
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
          @click="triggerOpen = !triggerOpen">
          手动补诊
        </button>
      </div>
    </div>

    <!-- 手动触发 -->
    <div v-if="triggerOpen" class="rounded-xl overflow-hidden"
      style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
      <div class="px-4 py-2.5 flex items-center gap-2 flex-wrap"
        style="border-bottom:1px solid rgba(255,255,255,0.06)">
        <span class="text-xs font-medium text-gray-300">对指定告警补一次初诊</span>
        <input v-model.number="triggerEventId" type="number" min="1" placeholder="告警事件 ID"
          class="w-32 text-[11px] px-2 py-1 rounded outline-none"
          style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
        <button class="px-2.5 py-1 text-[11px] rounded font-medium"
          style="background:rgba(63,185,80,0.14); color:#3fb950; border:1px solid rgba(63,185,80,0.3)"
          :disabled="triggering" @click="doTrigger">
          {{ triggering ? '推理中…' : '开始' }}
        </button>
        <span class="text-[11px] text-gray-600">自动没跑到的告警（例如扫描前就 ack 了）用这个补</span>
      </div>
      <p v-if="triggerMsg" class="px-4 py-2 text-[11px]" :style="`color:${triggerOk ? '#3fb950' : '#f85149'}`">
        {{ triggerMsg }}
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
        <option value="done">已完成</option>
        <option value="failed">失败</option>
        <option value="skipped">已跳过</option>
        <option value="pending">待处理</option>
      </select>
      <select v-model="filter.level" class="text-[11px] px-2 py-1.5 rounded-lg outline-none"
        style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9"
        @change="reload">
        <option value="">全部级别</option>
        <option value="critical">critical</option>
        <option value="warning">warning</option>
        <option value="info">info</option>
      </select>
      <div class="flex-1"></div>
      <span class="text-[11px] text-gray-600">共 {{ total }} 条</span>
      <span v-if="err" class="text-[11px] text-red-400">{{ err }}</span>
    </div>

    <!-- 列表 -->
    <div class="space-y-2">
      <div v-for="r in items" :key="r.id" class="rounded-xl overflow-hidden"
        style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
        <div class="px-4 py-3 cursor-pointer" @click="toggle(r)">
          <div class="flex items-center gap-2 flex-wrap">
            <span class="text-[10px] px-1.5 py-0.5 rounded font-mono"
              :style="`color:${levelColor(r.level)}; background:${levelColor(r.level)}1a`">
              {{ r.level }}
            </span>
            <span class="text-[10px] px-1.5 py-0.5 rounded font-mono"
              :style="`color:${statusColor(r.status)}; background:${statusColor(r.status)}1a`">
              {{ statusText(r.status) }}
            </span>
            <span class="text-xs font-medium text-gray-200">{{ r.headline || r.metric }}</span>
            <div class="flex-1"></div>
            <span class="text-[10px] text-gray-600">
              #{{ r.id }} · 事件 #{{ r.event_id }} · {{ r.instance_name || ('实例 #' + r.instance_id) }}
            </span>
            <span class="text-[10px] text-gray-600">
              置信 {{ ((r.confidence || 0) * 100).toFixed(0) }}%
              <template v-if="r.elapsed_ms != null"> · {{ r.elapsed_ms }}ms</template>
            </span>
            <span class="text-[10px]" :style="`color:${expanded === r.id ? '#58a6ff' : '#484f58'}`">
              {{ expanded === r.id ? '收起' : '展开' }}
            </span>
          </div>
          <div class="flex items-center gap-3 mt-1 flex-wrap">
            <span class="text-[10px] text-gray-600">{{ fmtTime(r.created_at) }}</span>
            <span class="text-[10px] text-gray-600">窗口 {{ r.window_minutes }} 分钟</span>
            <span v-if="r.trigger === 'manual'" class="text-[10px] px-1.5 py-0.5 rounded"
              style="color:#d29922; background:rgba(210,153,34,0.12)">人工</span>
            <span class="text-[10px] text-gray-600">来源 {{ sourceText(r.event_source) }}</span>
          </div>
          <p v-if="r.error" class="text-[11px] text-red-400/80 mt-1">✗ {{ r.error }}</p>
        </div>

        <!-- 详情 -->
        <div v-if="expanded === r.id" class="px-4 pb-3 space-y-2"
          style="border-top:1px solid rgba(255,255,255,0.06)">
          <div v-if="detailLoading === r.id" class="text-[11px] text-gray-500 pt-2">加载中…</div>
          <template v-else-if="detail && detail.id === r.id">
            <p v-if="detail.conclusion" class="text-[11px] text-gray-300 pt-2 leading-relaxed">
              {{ detail.conclusion }}
            </p>

            <div class="grid grid-cols-3 md:grid-cols-6 gap-2 pt-1">
              <div v-for="e in evidenceCards" :key="e.label" class="rounded-lg px-2 py-1.5"
                style="background:rgba(255,255,255,0.03)">
                <div class="text-[10px] text-gray-600">{{ e.label }}</div>
                <div class="text-xs font-medium" :style="`color:${e.value ? '#c9d1d9' : '#484f58'}`">
                  {{ e.value }}
                </div>
              </div>
            </div>

            <div v-if="detail.evidence?.trigger_matched === false" class="text-[11px] px-2 py-1.5 rounded-lg"
              style="color:#d29922; background:rgba(210,153,34,0.1)">
              ⚠ 初诊最可疑项与触发指标「{{ detail.evidence?.trigger_metric }}」不一致 ——
              <template v-if="detail.evidence?.trigger_secondary">
                该指标已在嫌疑列表中但不是首位，说明它更像症状而非根因，建议先看最可疑项指向的位置。
              </template>
              <template v-else>
                说明本次告警可能是上游症状，建议先看最可疑项指向的位置。
              </template>
            </div>

            <div v-if="detail.suspects?.length" class="space-y-1.5">
              <p class="text-[10px] text-gray-500 pt-1">最可疑项</p>
              <div v-for="(s, i) in detail.suspects" :key="i" class="rounded-lg px-2.5 py-2"
                style="background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.05)">
                <div class="flex items-center gap-2">
                  <span class="text-[10px] font-mono" :style="`color:${scoreColor(s.score || 0)}`">
                    {{ ((s.score || 0) * 100).toFixed(0) }}
                  </span>
                  <span class="text-xs text-gray-200">{{ s.title }}</span>
                </div>
                <p v-if="s.detail" class="text-[11px] text-gray-500 mt-0.5">{{ s.detail }}</p>
              </div>
            </div>

            <div v-if="detail.similar_cases?.length" class="space-y-1.5">
              <p class="text-[10px] text-gray-500 pt-1">历史相似案例</p>
              <div v-for="c in detail.similar_cases" :key="c.id" class="rounded-lg px-2.5 py-2"
                style="background:rgba(0,217,165,0.05); border:1px solid rgba(0,217,165,0.15)">
                <div class="flex items-center gap-2 flex-wrap">
                  <span class="text-[10px] font-mono" style="color:#00d9a5">
                    {{ (((c.similarity || 0) * 100)).toFixed(0) }}%
                  </span>
                  <span class="text-xs text-gray-200">{{ c.title }}</span>
                </div>
                <p v-if="c.resolution" class="text-[11px] text-green-400/80 mt-0.5">
                  <span class="text-gray-600">上次处置 </span>{{ c.resolution }}
                </p>
              </div>
            </div>

            <div v-if="detail.suggestions?.length" class="space-y-1.5">
              <p class="text-[10px] text-gray-500 pt-1">建议动作（只给建议，不自动执行）</p>
              <div v-for="(a, i) in detail.suggestions" :key="i"
                class="flex items-center gap-2 rounded-lg px-2.5 py-1.5"
                style="background:rgba(255,255,255,0.03)">
                <span class="text-[10px] px-1.5 py-0.5 rounded font-mono"
                  :style="`color:${riskColor(a.risk)}; background:${riskColor(a.risk)}1a`">
                  {{ a.action_type }}
                </span>
                <span class="text-[10px] text-gray-600">{{ a.risk }}</span>
                <span v-if="a.manual_only" class="text-[10px] px-1.5 py-0.5 rounded"
                  style="color:#d29922; background:rgba(210,153,34,0.12)">需人工</span>
                <span class="text-[11px] text-gray-400">{{ a.reason }}</span>
              </div>
            </div>

            <div class="flex items-center gap-2 pt-1">
              <button class="px-2.5 py-1 text-[11px] rounded"
                style="background:rgba(30,144,255,0.14); color:#58a6ff; border:1px solid rgba(30,144,255,0.3)"
                :disabled="rerunning === r.id" @click="doRerun(r)">
                {{ rerunning === r.id ? '重跑中…' : '重跑初诊' }}
              </button>
              <span class="text-[10px] text-gray-600">
                重跑会重新采集当前窗口的证据；历史报告会被覆盖
              </span>
            </div>
          </template>
        </div>
      </div>

      <div v-if="!items.length && !loading" class="rounded-xl px-4 py-10 text-center"
        style="background:rgba(255,255,255,0.02); border:1px dashed rgba(255,255,255,0.08)">
        <p class="text-xs text-gray-500">暂无初诊记录</p>
        <p class="text-[11px] text-gray-600 mt-1">
          告警触发后约 30 秒内会自动生成；也可以在上方「手动补诊」里指定告警事件 ID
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
import { triageApi, type TriageReport, type TriageStats } from '../../api/triage'

const instances = ref<any[]>([])
const items = ref<TriageReport[]>([])
const stats = ref<TriageStats | null>(null)
const total = ref(0)
const page = ref(1)
const pageSize = 20
const loading = ref(false)
const err = ref('')

const filter = ref<{ instance_id: number; status: string; level: string }>({
  instance_id: 0,
  status: '',
  level: '',
})

const expanded = ref(0)
const detail = ref<TriageReport | null>(null)
const detailLoading = ref(0)
const rerunning = ref(0)

const triggerOpen = ref(false)
const triggerEventId = ref<number | null>(null)
const triggering = ref(false)
const triggerMsg = ref('')
const triggerOk = ref(false)

const kpis = computed(() => {
  const s = stats.value
  const t = s?.today
  return [
    { label: '今日初诊', value: t?.total ?? 0, color: '#c9d1d9', hint: '自动 + 人工' },
    { label: '已完成', value: t?.done ?? 0, color: '#3fb950', hint: '有结论可用' },
    { label: '失败', value: t?.failed ?? 0, color: t?.failed ? '#f85149' : '#484f58', hint: '需人工看 error' },
    { label: '成功率', value: s?.success_rate == null ? '—' : `${(s.success_rate * 100).toFixed(0)}%`,
      color: (s?.success_rate ?? 1) >= 0.9 ? '#3fb950' : '#d29922', hint: 'done / (done+failed)' },
    { label: '平均耗时', value: s?.avg_elapsed_ms ? `${s.avg_elapsed_ms}ms` : '—',
      color: '#58a6ff', hint: '单次 RCA' },
  ]
})

const evidenceCards = computed(() => {
  const e = detail.value?.evidence || {}
  return [
    { label: '异常指标', value: e.anomalies ?? 0 },
    { label: '窗口告警', value: e.alerts ?? 0 },
    { label: '期间变更', value: e.changes ?? 0 },
    { label: '拓扑邻居', value: e.topology ? '有' : '无' },
    { label: '宿主机水位', value: e.host_watermark ? '有' : '无' },
    { label: '证据告警项', value: e.warnings ?? 0 },
  ]
})

const levelColor = (l: string) =>
  l === 'critical' ? '#f85149' : l === 'warning' ? '#d29922' : '#58a6ff'
const statusColor = (s: string) =>
  s === 'done' ? '#3fb950'
    : s === 'failed' ? '#f85149'
    : s === 'skipped' ? '#8b949e'
    : '#d29922'
const statusText = (s: string) =>
  ({ done: '已完成', failed: '失败', skipped: '已跳过', pending: '待处理', running: '执行中' } as Record<string, string>)[s] || s
const riskColor = (r: string) =>
  r === 'critical' ? '#f85149' : r === 'high' ? '#f0883e' : r === 'medium' ? '#d29922' : '#3fb950'
const scoreColor = (v: number) => (v >= 0.8 ? '#f85149' : v >= 0.6 ? '#d29922' : '#8b949e')
const sourceText = (s?: string | null) =>
  ({ rule: '规则', anomaly: '基线', slo: 'SLO', topology: '拓扑' } as Record<string, string>)[s || ''] || (s || '—')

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
    if (filter.value.level) params.level = filter.value.level
    const res = await triageApi.list(params)
    items.value = res.items || []
    total.value = res.total || 0
    stats.value = await triageApi.stats()
  } catch (e: any) {
    err.value = e?.response?.data?.detail || e?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

function reload() {
  page.value = 1
  expanded.value = 0
  detail.value = null
  load()
}

function go(p: number) {
  page.value = p
  load()
}

async function refresh() {
  await load()
  if (expanded.value) await toggle({ id: expanded.value } as TriageReport)
}

async function toggle(r: TriageReport) {
  if (expanded.value === r.id) {
    expanded.value = 0
    detail.value = null
    return
  }
  expanded.value = r.id
  detailLoading.value = r.id
  try {
    detail.value = await triageApi.detail(r.id)
  } catch (e: any) {
    err.value = e?.response?.data?.detail || e?.message || '详情加载失败'
  } finally {
    detailLoading.value = 0
  }
}

async function doRerun(r: TriageReport) {
  rerunning.value = r.id
  err.value = ''
  try {
    const updated = await triageApi.rerun(r.id)
    detail.value = updated
    const idx = items.value.findIndex((x) => x.id === r.id)
    if (idx >= 0) items.value[idx] = { ...items.value[idx], ...updated }
    stats.value = await triageApi.stats()
  } catch (e: any) {
    err.value = e?.response?.data?.detail || e?.message || '重跑失败'
  } finally {
    rerunning.value = 0
  }
}

async function doTrigger() {
  if (!triggerEventId.value) {
    triggerMsg.value = '请填写告警事件 ID'
    triggerOk.value = false
    return
  }
  triggering.value = true
  triggerMsg.value = ''
  try {
    const r = await triageApi.trigger(Number(triggerEventId.value))
    triggerOk.value = r.status === 'done'
    triggerMsg.value = triggerOk.value
      ? `初诊完成：#${r.id} · ${r.headline || ''}`
      : `初诊结束但状态为 ${r.status}：${r.error || ''}`
    await load()
  } catch (e: any) {
    triggerOk.value = false
    triggerMsg.value = e?.response?.data?.detail || e?.message || '触发失败'
  } finally {
    triggering.value = false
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
