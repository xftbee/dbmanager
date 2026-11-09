<template>
  <div class="flex flex-col h-full overflow-hidden" style="background: #0D1117">

    <!-- Header -->
    <div class="flex items-center gap-3 px-4 py-2.5 flex-shrink-0"
      style="background:#111827;border-bottom:1px solid rgba(255,255,255,0.06)">
      <Lightbulb class="w-4 h-4 text-yellow-400" />
      <span class="text-sm font-medium text-gray-200">SQL 优化建议</span>
      <div class="flex-1"></div>
      <span class="text-xs text-gray-500">基于 EXPLAIN 执行计划，AI 自动推断索引与 SQL 改写建议</span>
    </div>

    <div class="flex-1 flex overflow-hidden">

      <!-- Left: Input Panel -->
      <div class="w-1/2 flex flex-col border-r" style="border-color:rgba(255,255,255,0.06)">
        <div class="px-4 py-3 text-xs text-gray-400 font-medium border-b"
          style="border-color:rgba(255,255,255,0.06)">
          输入 SQL
        </div>

        <!-- Instance / DB Selector -->
        <div class="flex gap-2 px-4 py-2 border-b flex-shrink-0"
          style="border-color:rgba(255,255,255,0.04)">
          <select v-model="selectedInstanceId"
            class="flex-1 px-2 py-1.5 rounded text-xs text-gray-300 border"
            style="background:#1f2937;border-color:rgba(255,255,255,0.1)">
            <option value="">选择实例</option>
            <option v-for="inst in instances" :key="inst.id" :value="inst.id">
              {{ inst.name }}（{{ inst.db_type }}）
            </option>
          </select>
          <select v-model="selectedDatabase"
            :disabled="!selectedInstanceId || loadingDatabases"
            class="w-36 px-2 py-1.5 rounded text-xs text-gray-300 border"
            style="background:#1f2937;border-color:rgba(255,255,255,0.1)">
            <option value="">{{ loadingDatabases ? '加载中...' : '选择数据库' }}</option>
            <option v-for="db in databases" :key="db" :value="db">{{ db }}</option>
          </select>
        </div>

        <!-- SQL Editor -->
        <div class="flex-1 relative">
          <textarea v-model="sqlInput"
            placeholder="在此输入 SQL 语句..."
            class="absolute inset-0 w-full h-full px-4 py-3 text-sm font-mono text-gray-200 resize-none focus:outline-none leading-relaxed"
            style="background:transparent;border:none;tab-size:2">
          </textarea>
        </div>

        <!-- Actions -->
        <div class="flex gap-2 px-4 py-3 flex-shrink-0 border-t"
          style="border-color:rgba(255,255,255,0.06)">
          <button @click="runExplain" :disabled="loading || !canAnalyze"
            class="flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-medium transition-all"
            :class="canAnalyze && !loading
              ? 'text-white hover:opacity-90'
              : 'text-gray-500 cursor-not-allowed'"
            :style="canAnalyze && !loading ? 'background:linear-gradient(135deg,#f59e0b,#ef4444)' : 'background:#2d3748'">
            <Loader2 v-if="loading" class="w-3.5 h-3.5 animate-spin" />
            <Zap v-else class="w-3.5 h-3.5" />
            分析并获取建议
          </button>
          <button @click="clearAll"
            class="flex items-center gap-1 px-3 py-2 rounded-lg text-xs text-gray-400 hover:text-gray-200 transition-colors"
            style="border:1px solid rgba(255,255,255,0.1)">
            <Trash2 class="w-3 h-3" /> 清空
          </button>
          <div class="flex-1"></div>
          <!-- AI Config Toggle -->
          <button @click="showAiConfig = !showAiConfig"
            class="flex items-center gap-1 px-3 py-2 rounded-lg text-xs text-gray-400 hover:text-gray-200 transition-colors"
            style="border:1px solid rgba(255,255,255,0.1)">
            <Sparkles class="w-3 h-3 text-purple-400" />
            AI 配置
          </button>
        </div>

        <!-- AI Config Panel -->
        <div v-if="showAiConfig" class="px-4 py-3 border-t space-y-2 flex-shrink-0"
          style="border-color:rgba(255,255,255,0.06);background:#0d1117">
          <div class="grid grid-cols-2 gap-2">
            <div>
              <label class="text-[10px] text-gray-500 block mb-1">提供商</label>
              <select v-model="aiConfig.provider"
                class="w-full px-2 py-1.5 rounded text-xs text-gray-200"
                style="background:#1f2937;border:1px solid rgba(255,255,255,0.1)">
                <option value="ollama">Ollama</option>
                <option value="openai">OpenAI</option>
                <option value="deepseek">DeepSeek</option>
                <option value="custom">自定义</option>
              </select>
            </div>
            <div>
              <label class="text-[10px] text-gray-500 block mb-1">模型</label>
              <input v-model="aiConfig.model" placeholder="llama3"
                class="w-full px-2 py-1.5 rounded text-xs text-gray-200"
                style="background:#1f2937;border:1px solid rgba(255,255,255,0.1)" />
            </div>
          </div>
          <div class="grid grid-cols-2 gap-2">
            <div>
              <label class="text-[10px] text-gray-500 block mb-1">Base URL</label>
              <input v-model="aiConfig.base_url" placeholder="http://localhost:11434"
                class="w-full px-2 py-1.5 rounded text-xs text-gray-200"
                style="background:#1f2937;border:1px solid rgba(255,255,255,0.1)" />
            </div>
            <div>
              <label class="text-[10px] text-gray-500 block mb-1">API Key（可选）</label>
              <input v-model="aiConfig.api_key" type="password" placeholder="sk-xxx"
                class="w-full px-2 py-1.5 rounded text-xs text-gray-200"
                style="background:#1f2937;border:1px solid rgba(255,255,255,0.1)" />
            </div>
          </div>
        </div>
      </div>

      <!-- Right: Results Panel -->
      <div class="w-1/2 flex flex-col overflow-hidden">

        <!-- Tabs -->
        <div class="flex flex-shrink-0"
          style="background:#111827;border-bottom:1px solid rgba(255,255,255,0.06)">
          <button v-for="t in resultTabs" :key="t.key"
            @click="activeResultTab = t.key"
            class="flex items-center gap-1.5 px-4 py-2.5 text-xs relative transition-colors"
            :class="activeResultTab === t.key ? 'text-white' : 'text-gray-500 hover:text-gray-300'">
            <div v-if="activeResultTab === t.key"
              class="absolute bottom-0 left-0 right-0 h-[2px]"
              style="background:linear-gradient(90deg,#f59e0b,#ef4444)"></div>
            <component :is="t.icon" class="w-3 h-3" />
            {{ t.label }}
            <span v-if="t.key === 'suggest' && aiSuggestion"
              class="w-1.5 h-1.5 rounded-full bg-yellow-400"></span>
          </button>
        </div>

        <!-- EXPLAIN Result -->
        <div v-if="activeResultTab === 'explain'" class="flex-1 overflow-y-auto p-4">
          <div v-if="!explainResult" class="text-center text-gray-600 text-xs mt-8">
            点击「分析并获取建议」查看执行计划
          </div>
          <div v-else class="space-y-3">
            <!-- 风险提示 -->
            <div v-if="explainResult.alerts?.length"
              class="px-3 py-2 rounded-lg text-xs"
              style="background:rgba(239,68,68,0.08);border:1px solid rgba(239,68,68,0.2)">
              <div class="text-red-400 font-medium mb-1.5 flex items-center gap-1">
                <AlertTriangle class="w-3.5 h-3.5" /> 风险警告
              </div>
              <ul class="space-y-1">
                <li v-for="a in explainResult.alerts" :key="a" class="text-red-300/80 flex items-start gap-1.5">
                  <span class="text-red-400 mt-0.5">•</span>{{ a }}
                </li>
              </ul>
            </div>
            <!-- 节点列表 -->
            <div class="space-y-2">
              <div v-for="(node, idx) in explainResult.nodes" :key="idx"
                class="rounded-lg overflow-hidden"
                style="border:1px solid rgba(255,255,255,0.08)">
                <div class="flex items-center gap-2 px-3 py-2"
                  :style="`background:${getRiskColor(node.access_type, true)}`">
                  <div class="w-5 h-5 rounded-full flex items-center justify-center text-[10px] font-bold text-white"
                    :style="`background:${getRiskColor(node.access_type)}`">
                    {{ idx + 1 }}
                  </div>
                  <span class="text-sm font-medium text-gray-200">{{ node.table || '?' }}</span>
                  <span class="px-1.5 py-0.5 rounded text-[10px] font-medium ml-auto"
                    :style="`background:${getRiskColor(node.access_type)};color:#fff`">
                    {{ node.access_type || 'ALL' }}
                  </span>
                </div>
                <div class="px-3 py-2 grid grid-cols-2 gap-x-4 gap-y-1">
                  <div class="text-[11px]">
                    <span class="text-gray-500">扫描行数：</span>
                    <span class="text-gray-300">{{ node.rows?.toLocaleString() || '-' }}</span>
                  </div>
                  <div class="text-[11px]">
                    <span class="text-gray-500">Key：</span>
                    <span class="text-gray-300">{{ node.key || '无索引' }}</span>
                  </div>
                  <div class="text-[11px] col-span-2">
                    <span class="text-gray-500">Extra：</span>
                    <span class="text-gray-300">{{ node.extra || '-' }}</span>
                  </div>
                </div>
              </div>
            </div>
            <!-- 建议 -->
            <div v-if="explainResult.suggestions?.length" class="space-y-1.5 mt-2">
              <div class="text-xs text-gray-500 font-medium">优化建议</div>
              <div v-for="s in explainResult.suggestions" :key="s"
                class="flex items-start gap-2 text-xs text-yellow-300/80 px-2 py-1.5 rounded"
                style="background:rgba(245,158,11,0.08);border:1px solid rgba(245,158,11,0.15)">
                <Lightbulb class="w-3.5 h-3.5 text-yellow-400 mt-0.5 flex-shrink-0" />
                {{ s }}
              </div>
            </div>
          </div>
        </div>

        <!-- AI Suggestion -->
        <div v-else-if="activeResultTab === 'suggest'" class="flex-1 overflow-y-auto p-4">
          <div v-if="!aiSuggestion && !aiLoading" class="text-center text-gray-600 text-xs mt-8">
            <Sparkles class="w-8 h-8 text-purple-400/30 mx-auto mb-2" />
            执行分析后，AI 将自动生成优化建议
          </div>
          <div v-else-if="aiLoading"
            class="flex items-center gap-2 text-xs text-purple-400 mt-8 justify-center">
            <Loader2 class="w-4 h-4 animate-spin" />
            AI 正在分析执行计划{{ aiElapsed > 60 ? ` (${aiElapsed}s)` : '' }}...
          </div>
          <div v-else class="space-y-3">
            <div class="flex items-center gap-2 mb-2">
              <Sparkles class="w-4 h-4 text-purple-400" />
              <span class="text-xs text-purple-300 font-medium">AI 优化建议</span>
              <button @click="copyText(aiSuggestion)"
                class="ml-auto text-xs text-gray-400 hover:text-gray-200 transition-colors flex items-center gap-1">
                <Copy class="w-3 h-3" /> 复制
              </button>
            </div>
            <!-- Parse blocks -->
            <template v-for="(block, bi) in parseBlocks(aiSuggestion)" :key="bi">
              <div v-if="block.type === 'sql'" class="relative rounded-lg overflow-hidden"
                style="background:#0d1117;border:1px solid rgba(255,255,255,0.1)">
                <div class="flex items-center justify-between px-3 py-1.5"
                  style="background:rgba(255,255,255,0.04);border-bottom:1px solid rgba(255,255,255,0.06)">
                  <span class="text-xs text-gray-500">SQL</span>
                  <button @click="copyText(block.content)"
                    class="text-xs text-gray-400 hover:text-gray-200 transition-colors">
                    <Copy class="w-3.5 h-3.5" />
                  </button>
                </div>
                <pre class="p-3 text-xs text-green-300 font-mono overflow-x-auto whitespace-pre-wrap leading-relaxed">{{ block.content }}</pre>
              </div>
              <div v-else class="text-sm text-gray-300 leading-relaxed whitespace-pre-wrap">{{ block.content }}</div>
            </template>
          </div>
        </div>

      </div>
    </div>

  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, watch } from 'vue'
import {
  Lightbulb, Zap, Loader2, Trash2, AlertTriangle, Copy, Sparkles, Settings
} from 'lucide-vue-next'
import http from '@/api/http'
import { instanceApi } from '@/api/instance'

// ── State ───────────────────────────────────────────────────────────
const sqlInput = ref('')
const loading = ref(false)
const instances = ref<any[]>([])
const selectedInstanceId = ref<number | ''>('')
const databases = ref<string[]>([])
const selectedDatabase = ref('')
const loadingDatabases = ref(false)
const showAiConfig = ref(false)

const explainResult = ref<any>(null)
const aiSuggestion = ref('')
const aiLoading = ref(false)
const aiElapsed = ref(0)
const activeResultTab = ref('explain')

const aiConfig = ref({
  provider: 'ollama',
  model: 'llama3',
  base_url: 'http://localhost:11434',
  api_key: '',
})

const resultTabs = [
  { key: 'explain', label: '执行计划', icon: Zap },
  { key: 'suggest', label: 'AI 建议', icon: Lightbulb },
]

const canAnalyze = computed(() => !!sqlInput.value.trim() && !!selectedInstanceId.value && !!selectedDatabase.value)

// ── 生命周期 ─────────────────────────────────────────────────────────
onMounted(async () => {
  const saved = localStorage.getItem('ai_config')
  if (saved) try { Object.assign(aiConfig.value, JSON.parse(saved)) } catch {}
  try { 
    const res: any = await instanceApi.list()
    instances.value = res || []
  } catch {}
})

// ── Methods ──────────────────────────────────────────────────────────
async function loadDatabases(instanceId: number) {
  if (!instanceId) { databases.value = []; return }
  loadingDatabases.value = true
  try {
    const res: any = await instanceApi.getDatabases(instanceId)
    databases.value = Array.isArray(res) ? res.map((db: any) => db.name) : []
  } catch { databases.value = [] }
  finally { loadingDatabases.value = false }
}

watch(selectedInstanceId, (newId) => {
  selectedDatabase.value = ''
  if (newId) loadDatabases(newId as number)
  else databases.value = []
})

async function runExplain() {
  if (!canAnalyze.value || loading.value) return
  loading.value = true
  explainResult.value = null
  aiSuggestion.value = ''

  try {
    const res: any = await http.post('/query/explain', {
      connection_id: selectedInstanceId.value,
      database: selectedDatabase.value,
      sql: sqlInput.value.trim(),
    })
    explainResult.value = res
    activeResultTab.value = 'explain'

    // 自动请求 AI 建议
    await fetchAiSuggestion(res)
  } catch (e: any) {
    const msg = e?.response?.data?.detail || e?.message || '分析失败'
    alert(`执行计划分析失败：${msg}`)
  } finally {
    loading.value = false
  }
}

async function fetchAiSuggestion(explain: any) {
  aiLoading.value = true
  aiElapsed.value = 0
  activeResultTab.value = 'suggest'
  const timer = setInterval(() => { aiElapsed.value++ }, 1000)
  try {
    const explainStr = JSON.stringify(explain, null, 2)
    const controller = new AbortController()
    const timeoutId = setTimeout(() => controller.abort(), 90000)

    const res: any = await http.post('/ai/optimize', {
      sql: sqlInput.value.trim(),
      explain_result: explainStr,
      db_type: getDbType(),
      config: {
        provider: aiConfig.value.provider,
        model: aiConfig.value.model,
        base_url: aiConfig.value.base_url,
        api_key: aiConfig.value.api_key,
      },
    }, { signal: controller.signal })

    clearTimeout(timeoutId)
    aiSuggestion.value = res.response || '（AI 未返回建议）'
  } catch (e: any) {
    const errMsg = e?.name === 'AbortError'
      ? '请求超时（90秒无响应），请稍后重试'
      : (e?.response?.data?.detail || e?.message)
    aiSuggestion.value = `AI 建议获取失败：${errMsg}\n\n请检查 AI 配置是否正确。`
  } finally {
    clearInterval(timer)
    aiLoading.value = false
    aiElapsed.value = 0
  }
}

function getDbType() {
  if (!selectedInstanceId.value) return 'MySQL'
  const inst = instances.value.find(i => i.id === selectedInstanceId.value)
  return inst?.db_type || 'MySQL'
}

function clearAll() {
  sqlInput.value = ''
  explainResult.value = null
  aiSuggestion.value = ''
}

function copyText(text: string) {
  navigator.clipboard.writeText(text).catch(() => {})
}

function getRiskColor(accessType: string, bg = false): string {
  const t = (accessType || 'ALL').toLowerCase()
  if (['system', 'const', 'eq_ref'].includes(t)) {
    return bg ? 'rgba(34,197,94,0.05)' : '#22c55e'
  }
  if (['ref', 'range'].includes(t)) {
    return bg ? 'rgba(234,179,8,0.05)' : '#eab308'
  }
  return bg ? 'rgba(239,68,68,0.05)' : '#ef4444'  // index/ALL
}

function parseBlocks(content: string): Array<{ type: 'text' | 'sql'; content: string }> {
  const blocks: Array<{ type: 'text' | 'sql'; content: string }> = []
  const reg = /```(?:sql|SQL)?\n?([\s\S]*?)```/g
  let lastIdx = 0, match
  while ((match = reg.exec(content)) !== null) {
    if (match.index > lastIdx) {
      const t = content.slice(lastIdx, match.index).trim()
      if (t) blocks.push({ type: 'text', content: t })
    }
    const s = match[1].trim()
    if (s) blocks.push({ type: 'sql', content: s })
    lastIdx = reg.lastIndex
  }
  if (lastIdx < content.length) {
    const t = content.slice(lastIdx).trim()
    if (t) blocks.push({ type: 'text', content: t })
  }
  if (blocks.length === 0) blocks.push({ type: 'text', content })
  return blocks
}
</script>
