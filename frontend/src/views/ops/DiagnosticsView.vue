<template>
  <div class="h-full overflow-y-auto" style="background: #111827">
    <div class="px-5 py-4 max-w-6xl mx-auto">

      <!-- Header -->
      <div class="flex items-center justify-between mb-5">
        <div class="flex items-center gap-2">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center"
            style="background: rgba(168,85,247,0.12); border: 1px solid rgba(168,85,247,0.25)">
            <Lightbulb class="w-4 h-4 text-purple-400" />
          </div>
          <div>
            <h1 class="text-base font-bold text-white">MySQL 参数诊断</h1>
            <p class="text-[11px] text-gray-600">基于 SHOW GLOBAL VARIABLES 的智能诊断分析</p>
          </div>
        </div>
        <button @click="runDiagnostics" :disabled="!selectedInstanceId || loading"
          class="flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-medium text-white transition"
          :style="!selectedInstanceId || loading ? 'opacity:0.4; cursor:not-allowed' : 'background:#1E90FF'">
          <RefreshCw v-if="loading" class="w-3.5 h-3.5 animate-spin" />
          <Lightbulb v-else class="w-3.5 h-3.5" />
          {{ loading ? '诊断中...' : '重新诊断' }}
        </button>
      </div>

      <!-- Instance Selector -->
      <div class="flex items-center gap-3 mb-5">
        <select v-model="selectedInstanceId" @change="loadDatabases"
          class="px-3 py-2 rounded-lg text-xs text-gray-300 border"
          style="background:#1f2937; border-color:rgba(255,255,255,0.1); min-width:160px">
          <option value="">选择 MySQL 实例</option>
          <option v-for="inst in mysqlInstances" :key="inst.id" :value="inst.id">
            {{ inst.name }}
          </option>
        </select>
        <span class="text-xs text-gray-600">选择实例后自动开始诊断</span>
      </div>

      <!-- Score Card -->
      <div v-if="result" class="grid grid-cols-4 gap-3 mb-5">
        <div class="rounded-xl px-4 py-4 flex flex-col items-center"
          style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)">
          <span class="text-3xl font-bold" :class="scoreClass">{{ result.score }}</span>
          <span class="text-[11px] text-gray-500 mt-1">综合评分</span>
          <span class="text-[10px] mt-1" :class="scoreLabelClass">{{ scoreLabel }}</span>
        </div>
        <div class="rounded-xl px-4 py-4 flex flex-col items-center"
          style="background: rgba(239,68,68,0.06); border: 1px solid rgba(239,68,68,0.2)">
          <span class="text-3xl font-bold text-red-400">{{ result.critical }}</span>
          <span class="text-[11px] text-gray-500 mt-1">严重问题</span>
        </div>
        <div class="rounded-xl px-4 py-4 flex flex-col items-center"
          style="background: rgba(251,191,36,0.06); border: 1px solid rgba(251,191,36,0.2)">
          <span class="text-3xl font-bold text-yellow-400">{{ result.warning }}</span>
          <span class="text-[11px] text-gray-500 mt-1">警告项</span>
        </div>
        <div class="rounded-xl px-4 py-4 flex flex-col items-center"
          style="background: rgba(59,130,246,0.06); border: 1px solid rgba(59,130,246,0.2)">
          <span class="text-3xl font-bold text-blue-400">{{ result.info }}</span>
          <span class="text-[11px] text-gray-500 mt-1">提示项</span>
        </div>
      </div>

      <!-- Error -->
      <div v-if="error" class="mb-4 px-4 py-3 rounded-lg text-xs text-red-400"
        style="background: rgba(239,68,68,0.1); border: 1px solid rgba(239,68,68,0.2)">
        {{ error }}
      </div>

      <!-- Diagnostics List -->
      <div v-if="result && result.diagnostics.length > 0">
        <div class="flex mb-3" style="border-bottom: 1px solid rgba(255,255,255,0.07)">
          <button v-for="cat in categories" :key="cat"
            @click="activeCategory = cat"
            class="px-4 py-2 text-xs transition-all relative"
            :class="activeCategory === cat ? 'text-white' : 'text-gray-500 hover:text-gray-300'">
            <div v-if="activeCategory === cat"
              class="absolute bottom-0 left-0 right-0 h-[2px]" style="background: #1E90FF"></div>
            {{ cat === 'all' ? '全部' : cat }}
          </button>
        </div>
        <div class="space-y-3">
          <div v-for="d in filteredDiagnostics" :key="d.parameter"
            class="rounded-xl p-4" :class="severityCardClass(d.severity)"
            style="border: 1px solid rgba(255,255,255,0.06)">
            <div class="flex items-start justify-between mb-2">
              <div class="flex items-center gap-2">
                <span class="inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-bold"
                  :class="severityBadgeClass(d.severity)">
                  {{ severityLabel(d.severity) }}
                </span>
                <span class="text-xs font-mono font-semibold text-white">{{ d.parameter }}</span>
              </div>
              <span class="text-[10px] px-2 py-0.5 rounded"
                :class="categoryClass(d.category)">{{ d.category }}</span>
            </div>
            <div class="mb-2">
              <span class="text-[10px] text-gray-500">当前值：</span>
              <span class="text-xs text-gray-300 font-mono ml-1">{{ d.current_value }}</span>
              <span class="text-[10px] text-gray-500 ml-3">推荐：</span>
              <span class="text-xs text-green-400 ml-1">{{ d.recommended_value }}</span>
            </div>
            <p class="text-[11px] text-gray-400 leading-relaxed">{{ d.reason }}</p>
          </div>
        </div>
      </div>

      <div v-else-if="result && result.diagnostics.length === 0"
        class="rounded-xl flex flex-col items-center justify-center py-20"
        style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.06)">
        <ShieldCheck class="w-12 h-12 text-green-500 mb-3" />
        <p class="text-gray-400 text-sm font-medium">MySQL 参数配置良好</p>
        <p class="text-gray-600 text-xs mt-1">未发现严重问题，所有参数均在合理范围内</p>
      </div>

      <div v-if="!result && !loading && !error"
        class="rounded-xl flex flex-col items-center justify-center py-20"
        style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.06)">
        <Lightbulb class="w-12 h-12 text-gray-600 mb-3" />
        <p class="text-gray-400 text-sm font-medium">选择实例开始诊断</p>
        <p class="text-gray-600 text-xs mt-1">自动分析 InnoDB 缓冲池、连接数、日志文件等 16 项关键参数</p>
      </div>

    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, watch } from "vue"
import { RefreshCw, Lightbulb, ShieldCheck } from "lucide-vue-next"
import { instanceApi } from "@/api/instance"
import { monitorApi } from "@/api/monitor"

const instances = ref<any[]>([])
const selectedInstanceId = ref<number | "">("")
const loading = ref(false)
const error = ref("")
const result = ref<any>(null)
const activeCategory = ref("all")
const categories = ["all", "性能", "可靠性", "运维", "资源", "安全"]

onMounted(async () => {
  const res: any = await instanceApi.list()
  instances.value = res?.data?.instances ?? res?.data ?? []
})

watch(selectedInstanceId, (newId) => {
  if (newId) runDiagnostics()
})

async function loadDatabases() {}

async function runDiagnostics() {
  if (!selectedInstanceId.value) return
  loading.value = true; error.value = ""
  try {
    const res: any = await monitorApi.getDiagnostics(selectedInstanceId.value as number)
    result.value = res?.data ?? res
  } catch (e: any) {
    error.value = e?.detail || e?.message || "诊断失败"
  } finally { loading.value = false }
}

const mysqlInstances = computed(() => instances.value.filter((i: any) =>
  ["mysql", "tidb", "oceanbase", "starrocks", "doris"].includes(i.db_type)
))

const filteredDiagnostics = computed(() => {
  if (!result.value) return []
  if (activeCategory.value === "all") return result.value.diagnostics
  return result.value.diagnostics.filter((d: any) => d.category === activeCategory.value)
})

const scoreClass = computed(() => {
  const s = result.value?.score ?? 0
  if (s >= 80) return "text-green-400"
  if (s >= 60) return "text-yellow-400"
  return "text-red-400"
})

const scoreLabelClass = computed(() => {
  const s = result.value?.score ?? 0
  if (s >= 80) return "text-green-400"
  if (s >= 60) return "text-yellow-400"
  return "text-red-400"
})

const scoreLabel = computed(() => {
  const s = result.value?.score ?? 0
  if (s >= 80) return "配置良好"
  if (s >= 60) return "需要优化"
  return "严重不足"
})

function severityLabel(s: string) {
  return { critical: "严重", warning: "警告", info: "提示" }[s] || s
}

function severityBadgeClass(s: string) {
  return {
    critical: "bg-red-500/20 text-red-400",
    warning: "bg-yellow-500/20 text-yellow-400",
    info: "bg-blue-500/20 text-blue-400",
  }[s] || ""
}

function severityCardClass(s: string) {
  return {
    critical: "style",
    warning: "style",
    info: "style",
  }[s] || ""
}

function categoryClass(cat: string) {
  const m: Record<string, string> = {
    "性能": "bg-purple-500/15 text-purple-400",
    "可靠性": "bg-orange-500/15 text-orange-400",
    "运维": "bg-blue-500/15 text-blue-400",
    "资源": "bg-green-500/15 text-green-400",
    "安全": "bg-red-500/15 text-red-400",
  }
  return m[cat] || "bg-gray-500/15 text-gray-400"
}
</script>
