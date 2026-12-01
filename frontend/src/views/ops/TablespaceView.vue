<template>
  <div class="h-full overflow-y-auto" style="background: #0d1117">
    <div class="p-5 max-w-7xl mx-auto">

      <!-- Header -->
      <div class="flex items-center justify-between mb-5">
        <div>
          <h2 class="text-base font-bold text-white">表空间分析</h2>
          <p class="text-[11px] text-gray-600">表大小 · 碎片率 · 索引分析</p>
        </div>
        <button @click="loadData" :disabled="loading"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-300
                 hover:bg-white/5 transition-all disabled:opacity-40"
          style="border: 1px solid rgba(255,255,255,0.08)">
          <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" />
          刷新
        </button>
      </div>

      <!-- Database Filter -->
      <div class="flex items-center gap-3 mb-4">
        <select v-model="selectedDb"
          class="px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
          style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
          <option value="">全部数据库</option>
          <option v-for="db in dbList" :key="db" :value="db">{{ db }}</option>
        </select>
        <select v-model="topN"
          class="px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
          style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
          <option :value="10">Top 10</option>
          <option :value="20">Top 20</option>
          <option :value="50">Top 50</option>
        </select>
        <button @click="loadData" :disabled="loading"
          class="px-3 py-1.5 rounded-lg text-xs text-white"
          style="background: linear-gradient(135deg, #1E90FF, #6366f1)">
          分析
        </button>
      </div>

      <!-- Tabs -->
      <div class="flex items-center gap-1 mb-4 p-1 rounded-lg w-fit"
        style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
        <button v-for="t in tabs" :key="t.key" @click="switchTab(t.key)"
          class="px-3 py-1 rounded-md text-xs transition-all"
          :class="tab === t.key ? 'text-white' : 'text-gray-500 hover:text-gray-300'"
          :style="tab === t.key ? 'background: rgba(30,144,255,0.18)' : ''">
          {{ t.label }}
        </button>
      </div>

      <!-- Suggestions -->
      <div v-if="tab === 'size' && result?.suggestions?.length" class="mb-4 space-y-2">
        <div v-for="(s, i) in result.suggestions" :key="i"
          class="p-3 rounded-lg text-xs"
          :style="s.includes('⚠') || s.includes('严重')
            ? 'background: rgba(255,71,87,0.1); border: 1px solid rgba(255,71,87,0.2); color: #ff4757'
            : s.includes('建议') || s.includes('可')
              ? 'background: rgba(255,165,0,0.1); border: 1px solid rgba(255,165,0,0.2); color: #ffa500'
              : 'background: rgba(0,200,83,0.1); border: 1px solid rgba(0,200,83,0.2); color: #00c853'">
          {{ s }}
        </div>
      </div>

      <!-- Summary Cards -->
      <div v-if="tab === 'size' && result" class="grid grid-cols-4 gap-3 mb-5">
        <div class="p-3 rounded-xl" style="background: rgba(30,144,255,0.08); border: 1px solid rgba(30,144,255,0.15)">
          <p class="text-[10px] text-gray-500 mb-1">总表数</p>
          <p class="text-lg font-bold text-white">{{ result.summary?.total_tables || 0 }}</p>
        </div>
        <div class="p-3 rounded-xl" style="background: rgba(0,200,83,0.08); border: 1px solid rgba(0,200,83,0.15)">
          <p class="text-[10px] text-gray-500 mb-1">总大小</p>
          <p class="text-lg font-bold text-white">{{ formatSize(result.summary?.total_size || 0) }}</p>
        </div>
        <div class="p-3 rounded-xl" style="background: rgba(255,165,0,0.08); border: 1px solid rgba(255,165,0,0.15)">
          <p class="text-[10px] text-gray-500 mb-1">碎片空间</p>
          <p class="text-lg font-bold" :class="result.summary?.total_free > 0 ? 'text-orange-400' : 'text-white'">
            {{ formatSize(result.summary?.total_free || 0) }}
          </p>
        </div>
        <div class="p-3 rounded-xl" style="background: rgba(255,71,87,0.08); border: 1px solid rgba(255,71,87,0.15)">
          <p class="text-[10px] text-gray-500 mb-1">整体碎片率</p>
          <p class="text-lg font-bold" :class="fragColor(result.summary?.overall_fragmentation_rate)">
            {{ (result.summary?.overall_fragmentation_rate || 0).toFixed(1) }}%
          </p>
        </div>
      </div>

      <!-- Tables Table -->
      <div v-if="tab === 'size' && result?.tables?.length" class="rounded-xl overflow-hidden mb-5"
        style="border: 1px solid rgba(255,255,255,0.07)">
        <div class="px-4 py-2" style="background: rgba(255,255,255,0.03); border-bottom: 1px solid rgba(255,255,255,0.07)">
          <span class="text-xs font-semibold text-gray-300">表大小排行</span>
        </div>
        <table class="w-full text-xs">
          <thead>
            <tr style="background: rgba(255,255,255,0.02)">
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">库名</th>
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">表名</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">行数</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">数据大小</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">索引大小</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">碎片</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">碎片率</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">总大小</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="t in result.tables" :key="t.schema+t.table"
              class="transition-colors hover:bg-white/[0.02]"
              style="border-bottom: 1px solid rgba(255,255,255,0.04)">
              <td class="px-3 py-2 text-gray-400 font-mono">{{ t.schema }}</td>
              <td class="px-3 py-2 text-gray-300 font-mono">{{ t.table }}</td>
              <td class="px-3 py-2 text-right text-gray-500">{{ t.rows?.toLocaleString() }}</td>
              <td class="px-3 py-2 text-right text-gray-300">{{ formatSize(t.data_length) }}</td>
              <td class="px-3 py-2 text-right text-blue-400">{{ formatSize(t.index_length) }}</td>
              <td class="px-3 py-2 text-right text-orange-400">{{ formatSize(t.data_free) }}</td>
              <td class="px-3 py-2 text-right">
                <span :class="fragColor(t.fragmentation_rate)">{{ t.fragmentation_rate?.toFixed(1) }}%</span>
              </td>
              <td class="px-3 py-2 text-right text-white font-semibold">{{ formatSize(t.total_size) }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- ── 增长预测 ─────────────────────────────────────────── -->
      <template v-if="tab === 'trend'">
        <div class="rounded-xl p-3 mb-4 text-[11px] leading-relaxed"
          style="background: rgba(30,144,255,0.06); border: 1px solid rgba(30,144,255,0.15)">
          <div class="flex items-start justify-between gap-3">
            <div class="text-gray-400">
              <p>
                按历史快照算日增速；<b class="text-gray-300">写满天数的分母是实例磁盘余量</b>，不是表配额 ——
                表没有上限，写满的是盘。
              </p>
              <p class="mt-1 text-gray-500">
                余量来源：{{ trend?.free_source || '—' }}
                <span v-if="trend">
                  · 策略：至少 {{ trend.policy.min_samples }} 个采样日期且跨
                  {{ trend.policy.min_span_days }} 天，采样缺失不插值
                </span>
              </p>
            </div>
            <button @click="captureSnapshot" :disabled="capturing || !instanceId"
              class="shrink-0 px-3 py-1.5 rounded-lg text-xs text-white disabled:opacity-40"
              style="background: linear-gradient(135deg, #1E90FF, #6366f1)">
              {{ capturing ? '采集中…' : '立即采集一次' }}
            </button>
          </div>
          <p v-if="captureMsg" class="mt-2 text-green-400">{{ captureMsg }}</p>
          <p v-if="trendError" class="mt-2 text-red-400">{{ trendError }}</p>
        </div>

        <div v-if="trend" class="grid grid-cols-4 gap-3 mb-5">
          <div class="p-3 rounded-xl" style="background: rgba(255,71,87,0.08); border: 1px solid rgba(255,71,87,0.15)">
            <p class="text-[10px] text-gray-500 mb-1">7 天内写满</p>
            <p class="text-lg font-bold" :class="trend.summary.critical ? 'text-red-400' : 'text-white'">
              {{ trend.summary.critical }}
            </p>
          </div>
          <div class="p-3 rounded-xl" style="background: rgba(255,165,0,0.08); border: 1px solid rgba(255,165,0,0.15)">
            <p class="text-[10px] text-gray-500 mb-1">30 天内写满</p>
            <p class="text-lg font-bold" :class="trend.summary.warning ? 'text-orange-400' : 'text-white'">
              {{ trend.summary.warning }}
            </p>
          </div>
          <div class="p-3 rounded-xl" style="background: rgba(0,200,83,0.08); border: 1px solid rgba(0,200,83,0.15)">
            <p class="text-[10px] text-gray-500 mb-1">磁盘余量</p>
            <p class="text-lg font-bold text-white">
              {{ trend.free_bytes === null ? '未知' : formatSize(trend.free_bytes) }}
            </p>
          </div>
          <div class="p-3 rounded-xl" style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)">
            <p class="text-[10px] text-gray-500 mb-1">无法预测</p>
            <p class="text-lg font-bold text-gray-300">{{ trend.summary.unknown }}</p>
          </div>
        </div>

        <div v-if="trend?.items?.length" class="rounded-xl overflow-hidden mb-5"
          style="border: 1px solid rgba(255,255,255,0.07)">
          <div class="px-4 py-2 flex items-center justify-between"
            style="background: rgba(255,255,255,0.03); border-bottom: 1px solid rgba(255,255,255,0.07)">
            <span class="text-xs font-semibold text-gray-300">增长排行（按写满时间升序）</span>
            <span class="text-[10px] text-gray-600">共 {{ trend.items_total }} 张表有快照</span>
          </div>
          <table class="w-full text-xs">
            <thead>
              <tr style="background: rgba(255,255,255,0.02)">
                <th class="px-3 py-2 text-left text-gray-500 font-semibold">库名</th>
                <th class="px-3 py-2 text-left text-gray-500 font-semibold">表名</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">当前大小</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">日增速</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">预计写满</th>
                <th class="px-3 py-2 text-left text-gray-500 font-semibold">判定</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="t in trend.items" :key="t.schema + t.table"
                class="transition-colors hover:bg-white/[0.02]"
                style="border-bottom: 1px solid rgba(255,255,255,0.04)">
                <td class="px-3 py-2 text-gray-400 font-mono">{{ t.schema }}</td>
                <td class="px-3 py-2 text-gray-300 font-mono">{{ t.table }}</td>
                <td class="px-3 py-2 text-right text-white font-semibold">{{ formatSize(t.current_bytes) }}</td>
                <td class="px-3 py-2 text-right"
                  :class="t.growth_bytes_per_day && t.growth_bytes_per_day > 0 ? 'text-orange-400' : 'text-gray-500'">
                  {{ t.growth_bytes_per_day === null ? '—'
                    : (t.growth_bytes_per_day > 0 ? '+' : '') + formatSize(t.growth_bytes_per_day) + '/天' }}
                </td>
                <td class="px-3 py-2 text-right" :class="levelColor(t.level)">
                  {{ t.days_to_full === null ? '—' : t.days_to_full + ' 天' }}
                </td>
                <td class="px-3 py-2">
                  <span class="px-1.5 py-0.5 rounded text-[10px]" :style="levelStyle(t.level)"
                    :title="t.note || t.level_label">{{ t.level_label }}</span>
                  <span v-if="t.note" class="ml-1.5 text-[10px] text-gray-600">
                    {{ t.samples }} 点/{{ t.span_days }} 天
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-else-if="!loadingTrend" class="flex flex-col items-center justify-center h-40 text-gray-700">
          <TrendingUp class="w-8 h-8 mb-2 text-gray-800" />
          <p class="text-xs">还没有任何快照，点「立即采集一次」开始积累历史</p>
        </div>
      </template>

      <!-- Empty -->
      <div v-if="tab === 'size' && !loading && !result" class="flex flex-col items-center justify-center h-40 text-gray-700">
        <Database class="w-8 h-8 mb-2 text-gray-800" />
        <p class="text-xs">选择数据库并点击"分析"</p>
      </div>

    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, inject, onMounted } from 'vue'
import { RefreshCw, Database, TrendingUp } from 'lucide-vue-next'
import { tablespaceApi, type TrendResult } from '@/api/tablespace'

const instanceId = ref<number>(0)
const selectedDb = ref('')
const topN = ref(20)
const loading = ref(false)
const result = ref<any>(null)
const dbList = ref<string[]>([])

const tabs = [
  { key: 'size', label: '表大小 / 碎片' },
  { key: 'trend', label: '增长预测' },
] as const
const tab = ref<'size' | 'trend'>('size')

const trend = ref<TrendResult | null>(null)
const loadingTrend = ref(false)
const trendError = ref('')
const capturing = ref(false)
const captureMsg = ref('')

const selectedInstanceId = inject<() => number>('selectedInstanceId')
if (selectedInstanceId) {
  instanceId.value = selectedInstanceId()
}

function formatSize(bytes: number): string {
  if (!bytes || bytes === 0) return '0 B'
  const sign = bytes < 0 ? '-' : ''
  const abs = Math.abs(bytes)
  if (abs >= 1024 ** 3) return sign + (abs / 1024 ** 3).toFixed(1) + ' GB'
  if (abs >= 1024 ** 2) return sign + (abs / 1024 ** 2).toFixed(1) + ' MB'
  if (abs >= 1024) return sign + (abs / 1024).toFixed(1) + ' KB'
  return sign + abs + ' B'
}

function fragColor(rate?: number): string {
  if (!rate) return 'text-gray-400'
  if (rate > 30) return 'text-red-400 font-semibold'
  if (rate > 10) return 'text-orange-400'
  return 'text-green-400'
}

function levelColor(level: string): string {
  if (level === 'critical') return 'text-red-400 font-semibold'
  if (level === 'warning') return 'text-orange-400'
  if (level === 'notice') return 'text-blue-400'
  if (level === 'ok') return 'text-green-400'
  return 'text-gray-500'
}

function levelStyle(level: string): string {
  if (level === 'critical') return 'background: rgba(255,71,87,0.15); color: #ff4757'
  if (level === 'warning') return 'background: rgba(255,165,0,0.15); color: #ffa500'
  if (level === 'notice') return 'background: rgba(30,144,255,0.15); color: #4da3ff'
  if (level === 'ok') return 'background: rgba(0,200,83,0.15); color: #00c853'
  return 'background: rgba(255,255,255,0.06); color: #9aa4b2'
}

async function loadData() {
  if (!instanceId.value) return
  loading.value = true
  try {
    const res: any = await tablespaceApi.analyze(instanceId.value, selectedDb.value || undefined, topN.value)
    result.value = res
    // extract db list from summary
    if (result.value?.summary?.db_summary) {
      dbList.value = Object.keys(result.value.summary.db_summary)
    }
  } catch (e: any) {
    console.error('表空间分析失败', e)
  } finally {
    loading.value = false
  }
}

async function loadTrend() {
  if (!instanceId.value) return
  loadingTrend.value = true
  trendError.value = ''
  try {
    trend.value = await tablespaceApi.trend(
      instanceId.value, selectedDb.value || undefined, 30, 20,
    )
  } catch (e: any) {
    // 权限不足（普通用户必须指定库）与后端异常都走这里，把原文给出来而不是吞掉
    trendError.value = e?.response?.data?.detail || e?.message || '加载增长预测失败'
  } finally {
    loadingTrend.value = false
  }
}

async function captureSnapshot() {
  if (!instanceId.value) return
  capturing.value = true
  captureMsg.value = ''
  trendError.value = ''
  try {
    const r = await tablespaceApi.snapshot(instanceId.value, selectedDb.value || undefined, 500)
    captureMsg.value = r?.saved
      ? `已记录 ${r.saved} 张表的当日快照（${r.captured_on}），同日重复采集会覆盖`
      : (r?.note || '未取到任何表')
    await loadTrend()
  } catch (e: any) {
    trendError.value = e?.response?.data?.detail || e?.message || '采集失败'
  } finally {
    capturing.value = false
  }
}

function switchTab(key: 'size' | 'trend') {
  tab.value = key
  if (key === 'trend' && !trend.value) loadTrend()
}

onMounted(() => {
  if (instanceId.value) loadData()
})
</script>
