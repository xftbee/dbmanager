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

      <!-- Suggestions -->
      <div v-if="result?.suggestions?.length" class="mb-4 space-y-2">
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
      <div v-if="result" class="grid grid-cols-4 gap-3 mb-5">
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
      <div v-if="result?.tables?.length" class="rounded-xl overflow-hidden mb-5"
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

      <!-- Empty -->
      <div v-if="!loading && !result" class="flex flex-col items-center justify-center h-40 text-gray-700">
        <Database class="w-8 h-8 mb-2 text-gray-800" />
        <p class="text-xs">选择数据库并点击"分析"</p>
      </div>

    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, inject, onMounted } from 'vue'
import { RefreshCw, Database } from 'lucide-vue-next'
import { tablespaceApi } from '@/api/tablespace'

const instanceId = ref<number>(0)
const selectedDb = ref('')
const topN = ref(20)
const loading = ref(false)
const result = ref<any>(null)
const dbList = ref<string[]>([])

const selectedInstanceId = inject<() => number>('selectedInstanceId')
if (selectedInstanceId) {
  instanceId.value = selectedInstanceId()
}

function formatSize(bytes: number): string {
  if (!bytes || bytes === 0) return '0 B'
  if (bytes >= 1024 ** 3) return (bytes / 1024 ** 3).toFixed(1) + ' GB'
  if (bytes >= 1024 ** 2) return (bytes / 1024 ** 2).toFixed(1) + ' MB'
  if (bytes >= 1024) return (bytes / 1024).toFixed(1) + ' KB'
  return bytes + ' B'
}

function fragColor(rate?: number): string {
  if (!rate) return 'text-gray-400'
  if (rate > 30) return 'text-red-400 font-semibold'
  if (rate > 10) return 'text-orange-400'
  return 'text-green-400'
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

onMounted(() => {
  if (instanceId.value) loadData()
})
</script>
