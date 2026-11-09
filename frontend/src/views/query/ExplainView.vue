<template>
  <div class="h-full overflow-y-auto" style="background: #111827">
    <div class="px-5 py-4 max-w-7xl mx-auto">
      <div class="flex items-center justify-between mb-5">
        <div class="flex items-center gap-2">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center"
            style="background: rgba(168,85,247,0.12); border: 1px solid rgba(168,85,247,0.25)">
            <GitFork class="w-4 h-4" style="color: #a855f7" />
          </div>
          <div>
            <h1 class="text-base font-bold text-white">执行计划分析</h1>
            <p class="text-[11px] text-gray-600">EXPLAIN 可视化 + 优化建议</p>
          </div>
        </div>
        <button @click="$router.push('/query')"
          class="flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs text-gray-400
                 hover:text-gray-200 hover:bg-white/5 transition-all"
          style="border: 1px solid rgba(255,255,255,0.08)">
          <ArrowLeft class="w-3.5 h-3.5" /> 返回查询
        </button>
      </div>

      <!-- SQL Input -->
      <div class="mb-4 rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
        <div class="flex items-center gap-2 mb-2">
          <select v-model="selectedConnId"
            class="px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
            <option :value="null" style="background: #1a2744">选择实例</option>
            <option v-for="c in connections" :key="c.id" :value="c.id" style="background: #1a2744">
              {{ c.name }}
            </option>
          </select>
          <input v-model="database" placeholder="数据库名"
            class="px-3 py-1.5 text-xs rounded-lg text-gray-300 placeholder-gray-600 focus:outline-none w-44"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
        </div>
        <div class="flex gap-2">
          <textarea v-model="sql" rows="3" placeholder="输入 SQL（SELECT 语句）..."
            class="flex-1 px-3 py-2 text-xs rounded-lg text-gray-300 placeholder-gray-600 focus:outline-none font-mono resize-none"
            style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)"></textarea>
          <button @click="runExplain" :disabled="!selectedConnId || !sql.trim() || loading"
            class="px-4 py-2 rounded-lg text-xs font-semibold text-white disabled:opacity-40 transition-all"
            style="background: linear-gradient(135deg, #a855f7, #6366f1)">
            <Loader2 v-if="loading" class="w-3.5 h-3.5 inline mr-1 animate-spin" />
            {{ loading ? '分析中...' : '分析' }}
          </button>
        </div>
      </div>

      <!-- Loading -->
      <div v-if="loading" class="flex items-center justify-center h-48">
        <Loader2 class="w-6 h-6 text-primary animate-spin" />
      </div>

      <!-- Error -->
      <div v-else-if="error" class="rounded-xl p-4 mb-4"
        style="background: rgba(255,71,87,0.08); border: 1px solid rgba(255,71,87,0.25)">
        <p class="text-xs text-red-400">{{ error }}</p>
      </div>

      <!-- Results -->
      <div v-else-if="explainResult">
        <!-- Suggestions -->
        <div v-if="explainResult.suggestions?.length" class="mb-4 rounded-xl p-4"
          style="background: rgba(255,193,7,0.05); border: 1px solid rgba(255,193,7,0.2)">
          <h3 class="text-xs font-semibold text-yellow-400 mb-2">优化建议</h3>
          <ul class="space-y-1">
            <li v-for="(s, idx) in explainResult.suggestions" :key="idx"
              class="text-xs text-gray-300 flex items-start gap-1.5">
              <span class="text-yellow-400 mt-0.5">•</span>
              <!-- 建议文案是服务端生成的纯文本，用插值避免 v-html 注入 -->
              <span>{{ s }}</span>
            </li>
          </ul>
        </div>

        <!-- Summary Cards -->
        <div class="grid grid-cols-5 gap-3 mb-4">
          <div v-for="card in summaryCards" :key="card.label"
            class="rounded-xl px-3 py-2.5 text-center"
            style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
            <p class="text-lg font-bold font-mono" :style="`color: ${card.color}`">{{ card.value }}</p>
            <p class="text-[10px] text-gray-500">{{ card.label }}</p>
          </div>
        </div>

        <!-- Explain Table -->
        <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
          <table class="w-full border-collapse text-xs">
            <thead>
              <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                <th v-for="h in ['id','select_type','table','type','key','rows','filtered','extra']"
                  :key="h" class="px-3 py-2.5 text-left text-gray-500 font-semibold">
                  {{ h }}
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, idx) in explainResult.rows" :key="idx"
                style="border-bottom: 1px solid rgba(255,255,255,0.04)"
                class="hover:bg-white/[0.02]">
                <td class="px-3 py-2 font-mono text-gray-500">{{ row.id }}</td>
                <td class="px-3 py-2 text-gray-400">{{ row.select_type }}</td>
                <td class="px-3 py-2 text-gray-300 font-semibold">{{ row.table }}</td>
                <td class="px-3 py-2">
                  <span class="px-1.5 py-0.5 rounded text-[10px] font-bold"
                    :style="`background: ${row.type_color}20; color: ${row.type_color}; border: 1px solid ${row.type_color}40`">
                    {{ row.type }}
                  </span>
                </td>
                <td class="px-3 py-2 text-gray-400 font-mono text-[11px]">{{ row.key || 'NULL' }}</td>
                <td class="px-3 py-2 text-gray-500 font-mono">{{ row.rows?.toLocaleString() }}</td>
                <td class="px-3 py-2 text-gray-500">{{ row.filtered }}%</td>
                <td class="px-3 py-2 text-[11px]" :class="row.extra_info?.full_scan ? 'text-red-400' : 'text-gray-500'">
                  {{ row.extra || '-' }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Empty State -->
      <div v-else class="flex flex-col items-center justify-center h-48 text-gray-700 select-none">
        <GitFork class="w-10 h-10 mb-3 opacity-20" style="color: #a855f7" />
        <p class="text-sm font-semibold">输入 SQL 进行分析</p>
        <p class="text-[11px] mt-1">执行计划将在此展示</p>
      </div>

    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { GitFork, ArrowLeft, Loader2 } from 'lucide-vue-next'
import { explainApi } from '../../api/explain'
import { instanceApi } from '../../api/instance'

const selectedConnId = ref<number | null>(null)
const connections = ref<any[]>([])
const database = ref('')
const sql = ref('')
const loading = ref(false)
const explainResult = ref<any>(null)
const error = ref('')

const summaryCards = computed(() => {
  if (!explainResult.value) return []
  const s = explainResult.value.summary || {}
  return [
    { label: '涉及表', value: s.total_tables ?? '-', color: '#60a5fa' },
    { label: '全表扫描', value: s.full_scan_count ?? 0, color: s.full_scan_count > 0 ? '#FF4757' : '#00D9A5' },
    { label: '使用索引', value: s.index_used_count ?? 0, color: '#00D9A5' },
    { label: '估算行数', value: (s.total_estimated_rows ?? 0).toLocaleString(), color: '#f59e0b' },
    { label: 'format', value: explainResult.value.explain_format ?? '-', color: '#a855f7' },
  ]
})

const runExplain = async () => {
  if (!selectedConnId.value || !sql.value.trim()) return
  loading.value = true
  error.value = ''
  try {
    const res: any = await explainApi.getExplain({
      connection_id: selectedConnId.value,
      database: database.value,
      sql: sql.value.trim(),
    })
    explainResult.value = res
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || 'EXPLAIN 执行失败'
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  try {
    const res: any = await instanceApi.list()
    connections.value = Array.isArray(res) ? res : (res?.data ?? [])
    if (connections.value.length > 0) {
      selectedConnId.value = connections.value[0].id
    }
  } catch (e) {
    console.error('加载实例失败', e)
  }
})
</script>
