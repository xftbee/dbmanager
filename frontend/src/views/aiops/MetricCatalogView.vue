<template>
  <div class="p-5 space-y-4" style="color:#c9d1d9">
    <!-- 头部 -->
    <div class="flex items-start justify-between gap-4 flex-wrap">
      <div>
        <h1 class="text-lg font-semibold text-white">指标目录</h1>
        <p class="text-[11px] text-gray-500 mt-1 leading-relaxed max-w-3xl">
          「已采集」和「能画图」是两件事。<b class="text-gray-300">这里以指标声明为准</b>：
          有哪些指标、属于哪一类、处于哪一层、对齐阿里云哪个监控项、当前有没有出数。
          灰显项是<b class="text-gray-300">语义适用但尚未采集</b>的指标，不是「健康」。
        </p>
      </div>
      <div class="flex items-center gap-2">
        <select v-model.number="instanceId" @change="loadLive"
          class="text-[11px] px-2 py-1.5 rounded-lg outline-none"
          style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9">
          <option :value="0">不显示实时值</option>
          <option v-for="i in instances" :key="i.id" :value="i.id">{{ i.name }}（{{ i.db_type }}）</option>
        </select>
        <button class="px-3 py-1.5 text-xs rounded-lg transition" :disabled="loading" @click="reload"
          style="background:rgba(255,255,255,0.05); color:#c9d1d9; border:1px solid rgba(255,255,255,0.1)">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
      </div>
    </div>

    <!-- 库类型 -->
    <div class="flex items-center gap-2 flex-wrap">
      <button v-for="t in dbTypes" :key="t.db_type" @click="dbType = t.db_type"
        class="px-2.5 py-1 text-[11px] rounded-lg transition"
        :style="dbType === t.db_type
          ? 'background:rgba(30,144,255,0.16); color:#58a6ff; border:1px solid rgba(30,144,255,0.35)'
          : 'background:rgba(255,255,255,0.03); color:' + (t.adapter ? '#8b949e' : '#6e7681') + '; border:1px solid rgba(255,255,255,0.07)'">
        {{ dbLabel(t.db_type) }}
        <span class="ml-1 font-mono" :style="`color:${t.adapter ? (t.collected > 0 ? '#3fb950' : '#d29922') : '#6e7681'}`">
          {{ t.adapter ? t.collected : '未接入' }}
        </span>
      </button>
    </div>

    <!-- KPI -->
    <div class="grid grid-cols-2 md:grid-cols-5 gap-3">
      <div v-for="k in kpis" :key="k.label" class="rounded-xl p-3"
        style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.06)">
        <div class="text-[10px] text-gray-500">{{ k.label }}</div>
        <div class="text-xl font-semibold mt-1 font-mono" :style="`color:${k.color}`">{{ k.value }}</div>
        <div class="text-[10px] text-gray-600 mt-0.5">{{ k.hint }}</div>
      </div>
    </div>

    <!-- 云厂商缺口 -->
    <div v-if="coverage?.cloud_missing.length" class="rounded-xl p-3"
      style="background:rgba(210,153,34,0.06); border:1px solid rgba(210,153,34,0.22)">
      <div class="text-[11px] font-medium" style="color:#d29922">
        与阿里云 RDS 尚差 {{ coverage.cloud_missing.length }} 个监控项
      </div>
      <div class="mt-1.5 flex flex-wrap gap-1.5">
        <span v-for="m in coverage.cloud_missing" :key="m" class="text-[10px] px-1.5 py-0.5 rounded"
          style="background:rgba(255,255,255,0.05); color:#8b949e" :title="coverage.cloud_gaps?.[m] || ''">
          {{ m }}<span v-if="coverage.cloud_gaps?.[m]" class="ml-1" style="color:#d29922">?</span>
        </span>
      </div>
      <p class="text-[10px] text-gray-600 mt-1.5">
        带 ? 的项有已知原因，悬停查看。缺口是<b>事实</b>不是待办清单 —— 有些是云产品自身组件指标，自建实例不存在。
      </p>
    </div>

    <!-- 本版未实现（adapter 缺口） -->
    <div v-if="coverage?.missing?.length" class="rounded-xl p-3"
      style="background:rgba(210,153,34,0.05); border:1px dashed rgba(210,153,34,0.3)">
      <div class="text-[11px] font-medium" style="color:#d29922">
        本版尚未实现 {{ coverage.missing.length }} 项（语义适用，但 adapter 无采集代码）
      </div>
      <div class="mt-1.5 flex flex-wrap gap-1.5">
        <span v-for="m in coverage.missing" :key="m" class="text-[10px] px-1.5 py-0.5 rounded font-mono"
          style="background:rgba(255,255,255,0.05); color:#8b949e" :title="helpOf(m)">
          {{ m }}
        </span>
      </div>
      <p class="text-[10px] text-gray-600 mt-1.5">
        与上面的「云厂商缺口」不同：这些是<b>我们该做还没做</b>的项，不是云产品自身组件指标。
        表格里它们的状态是「未采集」，可按状态筛选查看。
      </p>
    </div>

    <!-- 筛选 -->
    <div class="flex items-center gap-2 flex-wrap">
      <input v-model="keyword" placeholder="搜索指标名 / 说明 / 云监控项"
        class="text-[11px] px-2.5 py-1.5 rounded-lg outline-none w-56"
        style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
      <button v-for="c in categoryChips" :key="c.key" @click="categoryFilter = categoryFilter === c.key ? '' : c.key"
        class="px-2 py-1 text-[11px] rounded-lg transition"
        :style="categoryFilter === c.key
          ? 'background:rgba(30,144,255,0.16); color:#58a6ff; border:1px solid rgba(30,144,255,0.35)'
          : 'background:rgba(255,255,255,0.03); color:#8b949e; border:1px solid rgba(255,255,255,0.07)'">
        {{ c.label }}<span class="ml-1 font-mono text-gray-600">{{ c.count }}</span>
      </button>
      <span class="w-px h-4" style="background:rgba(255,255,255,0.1)"></span>
      <select v-model="layerFilter" class="text-[11px] px-2 py-1 rounded-lg outline-none"
        style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9">
        <option value="">全部层级</option>
        <option value="L0">L0 可用性探活</option>
        <option value="L1">L1 主机资源</option>
        <option value="L2">L2 服务层</option>
        <option value="L3">L3 存储引擎</option>
        <option value="meta">采集自身</option>
      </select>
      <select v-model="statusFilter" class="text-[11px] px-2 py-1 rounded-lg outline-none"
        style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9">
        <option value="all">全部状态</option>
        <option value="collected">仅已采集</option>
        <option value="pending">仅待接入</option>
      </select>
      <span class="text-[11px] text-gray-600">
        共 {{ filteredCount }} 项 · 已采集 {{ collectedCount }} 项
      </span>
    </div>

    <!-- 分组列表 -->
    <div v-if="loading && !groups.length" class="flex items-center justify-center py-16 text-xs text-gray-600">
      加载目录中…
    </div>

    <div v-for="g in visibleGroups" :key="g.category" class="rounded-xl overflow-hidden"
      style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
      <button class="w-full px-4 py-2.5 flex items-center gap-2 text-left"
        style="border-bottom:1px solid rgba(255,255,255,0.06)" @click="toggle(g.category)">
        <component :is="collapsed[g.category] ? ChevronRight : ChevronDown" class="w-3.5 h-3.5 text-gray-500" />
        <span class="text-xs font-medium text-white">{{ g.label }}</span>
        <span class="text-[10px] text-gray-600 font-mono">{{ g.metrics.length }}</span>
        <span class="text-[10px]" :style="`color:${groupCollected(g) === g.metrics.length ? '#3fb950' : '#d29922'}`">
          已采集 {{ groupCollected(g) }}/{{ g.metrics.length }}
        </span>
      </button>

      <table v-if="!collapsed[g.category]" class="w-full border-collapse text-[11px]">
        <thead>
          <tr style="background:rgba(255,255,255,0.02)">
            <th class="px-3 py-1.5 text-left font-medium text-gray-500">指标</th>
            <th class="px-3 py-1.5 text-left font-medium text-gray-500 w-16">层级</th>
            <th class="px-3 py-1.5 text-left font-medium text-gray-500 w-20">类型</th>
            <th class="px-3 py-1.5 text-left font-medium text-gray-500 w-16">单位</th>
            <th class="px-3 py-1.5 text-left font-medium text-gray-500 w-36">云监控项</th>
            <th class="px-3 py-1.5 text-right font-medium text-gray-500 w-24">最近值</th>
            <th class="px-3 py-1.5 text-center font-medium text-gray-500 w-16">状态</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="m in g.metrics" :key="m.name" style="border-top:1px solid rgba(255,255,255,0.035)"
            :style="m.collected ? '' : 'opacity:.45'">
            <td class="px-3 py-2 align-top">
              <div class="font-mono text-[11px]" style="color:#58a6ff">{{ m.name }}</div>
              <div class="text-[10px] text-gray-500 mt-0.5 leading-snug">{{ m.help }}</div>
              <div v-if="m.note" class="text-[10px] mt-0.5 leading-snug" style="color:#d29922">⚠ {{ m.note }}</div>
            </td>
            <td class="px-3 py-2 align-top">
              <span class="text-[10px] px-1 py-0.5 rounded font-mono"
                style="background:rgba(255,255,255,0.05); color:#8b949e">{{ m.layer }}</span>
            </td>
            <td class="px-3 py-2 align-top">
              <span class="text-[10px]" :style="`color:${m.native ? '#bc8cff' : m.derived ? '#8b949e' : '#3fb950'}`">
                {{ m.native ? '原生' : m.derived ? '派生' : '标准' }}
              </span>
              <span v-if="m.labels.length" class="text-[10px] text-gray-600 ml-1"
                :title="'标签：' + m.labels.join(', ')">×{{ m.labels.length }}</span>
            </td>
            <td class="px-3 py-2 align-top text-gray-500 font-mono text-[10px]">{{ m.unit }}</td>
            <td class="px-3 py-2 align-top text-[10px]">
              <span v-if="m.cloud_name" style="color:#3fb950">{{ m.cloud_name }}</span>
              <span v-else class="text-gray-700">—</span>
            </td>
            <td class="px-3 py-2 align-top text-right font-mono text-[11px]"
              :style="`color:${liveValue(m.name) === null ? '#484f58' : '#c9d1d9'}`">
              {{ liveValue(m.name) === null ? '—' : formatValue(liveValue(m.name), m.unit) }}
            </td>
            <td class="px-3 py-2 align-top text-center">
              <span class="text-[10px]" :style="`color:${m.collected ? '#3fb950' : '#6e7681'}`">
                {{ m.collected ? '●' : '○' }}
              </span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="!visibleGroups.length && !loading"
      class="text-center py-16 text-xs text-gray-600">没有匹配的指标</div>

    <p class="text-[10px] text-gray-700 leading-relaxed">
      口径说明：<b>覆盖率</b> = 已采集 / 语义适用，只统计 adapter 范围（平台指标 up / host_* 恒有，不参与分母）；
      <b>云对齐率</b> 分母是固定的阿里云 RDS 监控项清单，不是「我们声明过的云监控项」——
      后者删指标就能涨分，是自证。
      最近值回看 {{ live?.lookback || '10m' }}，{{ live?.degraded ? '采集链路当前不可用' : '来自 VictoriaMetrics' }}。
    </p>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ChevronDown, ChevronRight } from 'lucide-vue-next'
import { metricsApi, type CatalogGroup, type Coverage, type LiveResponse, type SummaryRow } from '../../api/metrics'
import { instanceApi, type Instance } from '../../api/instance'

const DB_LABEL: Record<string, string> = {
  mysql: 'MySQL', postgresql: 'PostgreSQL', oracle: 'Oracle', oceanbase: 'OceanBase',
  tidb: 'TiDB', starrocks: 'StarRocks', doris: 'Doris', greenplum: 'Greenplum',
  opengauss: 'openGauss', clickhouse: 'ClickHouse', mongodb: 'MongoDB', redis: 'Redis', dm8: '达梦 DM8',
}
const dbLabel = (t: string) => DB_LABEL[t] || t

const dbTypes = ref<SummaryRow[]>([])
const dbType = ref('mysql')
const groups = ref<CatalogGroup[]>([])
const coverage = ref<Coverage | null>(null)
//: 缺口指标的 HELP 悬浮提示：直接从已加载的分组里查，避免为一句说明再打一次接口
const helpOf = (name: string) =>
  groups.value.flatMap(g => g.metrics).find(m => m.name === name)?.help || name
const live = ref<LiveResponse | null>(null)
const instances = ref<Instance[]>([])
const instanceId = ref(0)
const loading = ref(false)
const liveLoading = ref(false)
const keyword = ref('')
const categoryFilter = ref('')
const layerFilter = ref('')
const statusFilter = ref<'all' | 'collected' | 'pending'>('all')
const collapsed = ref<Record<string, boolean>>({})
let timer: number | undefined

const kpis = computed(() => {
  const c = coverage.value
  if (!c) return []
  const pending = Math.max(c.applicable - c.collected - (c.collected_platform || 0), 0)
  return [
    { label: '语义适用', value: c.applicable, hint: `${dbLabel(dbType.value)} 应有的指标数`, color: '#c9d1d9' },
    { label: '已采集', value: c.collected, hint: `另有 ${c.collected_platform || 0} 项平台指标`, color: '#3fb950' },
    { label: '覆盖率', value: `${c.pct}%`, hint: '已采集 / 语义适用', color: c.pct >= 80 ? '#3fb950' : c.pct > 0 ? '#d29922' : '#6e7681' },
    {
      label: '云对齐率', value: c.cloud_pct === null ? '未建基准' : `${c.cloud_pct}%`,
      hint: c.cloud_total ? `阿里云 ${c.cloud_covered}/${c.cloud_total} 项` : '该库无对齐基准',
      color: c.cloud_pct === null ? '#6e7681' : c.cloud_pct >= 90 ? '#3fb950' : '#d29922',
    },
    { label: '待接入', value: pending, hint: '语义适用但尚无采集', color: pending ? '#d29922' : '#3fb950' },
  ]
})

const categoryChips = computed(() =>
  groups.value.map(g => ({ key: g.category, label: g.label, count: g.metrics.length }))
)

const filteredGroups = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return groups.value
    .filter(g => !categoryFilter.value || g.category === categoryFilter.value)
    .map(g => ({
      ...g,
      metrics: g.metrics.filter(m => {
        if (layerFilter.value && m.layer !== layerFilter.value) return false
        if (statusFilter.value === 'collected' && !m.collected) return false
        if (statusFilter.value === 'pending' && m.collected) return false
        if (!kw) return true
        return (
          m.name.toLowerCase().includes(kw) ||
          m.help.toLowerCase().includes(kw) ||
          (m.cloud_name || '').toLowerCase().includes(kw)
        )
      }),
    }))
    .filter(g => g.metrics.length > 0)
})

const visibleGroups = computed(() => filteredGroups.value)
const filteredCount = computed(() => filteredGroups.value.reduce((s, g) => s + g.metrics.length, 0))
const collectedCount = computed(() =>
  filteredGroups.value.reduce((s, g) => s + g.metrics.filter(m => m.collected).length, 0)
)

const groupCollected = (g: CatalogGroup) => g.metrics.filter(m => m.collected).length

const toggle = (key: string) => {
  collapsed.value[key] = !collapsed.value[key]
}

/** 实时值：按 base name 取；同名多 series 取第一条（完整列表后端仍返回） */
const liveValue = (name: string): number | null => {
  const hit = live.value?.by_name?.[name]
  return hit ? hit.value : null
}

const formatValue = (v: number | null, unit: string): string => {
  if (v === null || Number.isNaN(v)) return '—'
  if (unit === 'bytes') {
    if (v >= 1024 ** 3) return `${(v / 1024 ** 3).toFixed(2)}G`
    if (v >= 1024 ** 2) return `${(v / 1024 ** 2).toFixed(1)}M`
    if (v >= 1024) return `${(v / 1024).toFixed(0)}K`
    return `${v.toFixed(0)}B`
  }
  if (unit === 'bool') return v >= 1 ? '1' : v.toFixed(0)
  if (Math.abs(v) >= 100000) return v.toExponential(2)
  if (Math.abs(v) >= 100) return v.toFixed(0)
  if (Math.abs(v) >= 1) return v.toFixed(2)
  if (v === 0) return '0'
  return v.toFixed(4)
}

const loadSummary = async () => {
  const res: any = await metricsApi.summary()
  dbTypes.value = res?.db_types || []
}

const loadCatalog = async () => {
  loading.value = true
  try {
    const res: any = await metricsApi.catalog({ db_type: dbType.value })
    groups.value = res?.groups || []
    coverage.value = res?.coverage || null
  } finally {
    loading.value = false
  }
}

const loadLive = async () => {
  if (!instanceId.value) {
    live.value = null
    return
  }
  liveLoading.value = true
  try {
    const res: any = await metricsApi.live(instanceId.value)
    live.value = res as LiveResponse
  } catch {
    live.value = null
  } finally {
    liveLoading.value = false
  }
}

const reload = async () => {
  await Promise.all([loadSummary(), loadCatalog(), loadLive()])
}

watch(dbType, async (t) => {
  categoryFilter.value = ''
  collapsed.value = {}
  await loadCatalog()
  // 切实例：新库类型下自动挑一个同类实例，否则「最近值」全是 —，读者会以为是 bug
  const same = instances.value.find(i => (i.db_type || '').toLowerCase() === t)
  instanceId.value = same ? same.id : 0
  live.value = null
  if (same) await loadLive()
})

onMounted(async () => {
  const data: any = await instanceApi.list()
  instances.value = Array.isArray(data) ? data : data?.data ?? []
  const mysql = instances.value.find(i => (i.db_type || '').toLowerCase() === 'mysql')
  if (mysql) instanceId.value = mysql.id
  await reload()
  timer = window.setInterval(() => {
    loadLive()
  }, 30000)
})

onUnmounted(() => {
  if (timer) window.clearInterval(timer)
})
</script>
