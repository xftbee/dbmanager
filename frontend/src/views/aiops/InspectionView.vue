<template>
  <div class="p-5 h-full overflow-hidden flex flex-col" style="background: #111827">
    <div class="flex items-center justify-between mb-4 flex-shrink-0">
      <div class="flex items-center gap-2">
        <FileText class="w-5 h-5 text-primary" />
        <h1 class="text-xl font-bold text-white">AI 巡检报告</h1>
        <span class="text-[10px] text-gray-500">每日 {{ hour }}:00 自动生成 · 支持导出 Markdown</span>
      </div>
      <div class="flex items-center gap-2">
        <label class="flex items-center gap-1.5 text-[11px] text-gray-400 cursor-pointer">
          <input type="checkbox" v-model="useAi" class="accent-blue-500" /> 使用 AI 总结
        </label>
        <button @click="generate" :disabled="generating"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold text-white disabled:opacity-40"
          style="background: linear-gradient(135deg,#1e90ff,#0b6fd4)">
          <Loader2 v-if="generating" class="w-3.5 h-3.5 animate-spin" />
          <Sparkles v-else class="w-3.5 h-3.5" />
          {{ generating ? '生成中…' : '立即巡检' }}
        </button>
      </div>
    </div>

    <div class="flex gap-4 flex-1 overflow-hidden">
      <!-- 报告列表 -->
      <div class="w-72 flex-shrink-0 rounded-xl overflow-hidden flex flex-col" style="border: 1px solid rgba(255,255,255,0.07)">
        <div class="px-3 py-2.5 text-xs font-semibold text-gray-300 flex-shrink-0"
          style="background:#0d1117; border-bottom:1px solid rgba(255,255,255,0.07)">
          历史报告（{{ total }}）
        </div>
        <div class="flex-1 overflow-y-auto divide-y" style="border-color: rgba(255,255,255,0.05)">
          <button v-for="r in list" :key="r.id" @click="open(r.id)"
            class="w-full text-left px-3 py-2.5 hover:bg-white/5 transition-colors"
            :style="current?.id === r.id ? 'background: rgba(30,144,255,0.08)' : ''">
            <div class="flex items-center gap-1.5">
              <span class="w-1.5 h-1.5 rounded-full flex-shrink-0" :style="{ background: levelColor(r.level) }" />
              <span class="text-[11px] text-gray-300 truncate flex-1">{{ r.title }}</span>
            </div>
            <p class="text-[10px] text-gray-600 mt-0.5">
              {{ r.trigger_type === 'daily' ? '定时' : '手动' }} · {{ r.score ?? '—' }} 分 · {{ r.created_at }}
            </p>
          </button>
          <p v-if="!list.length" class="px-3 py-8 text-center text-[11px] text-gray-600">暂无报告</p>
        </div>
      </div>

      <!-- 报告正文 -->
      <div class="flex-1 rounded-xl overflow-hidden flex flex-col" style="border: 1px solid rgba(255,255,255,0.07)">
        <div class="px-4 py-2.5 flex items-center justify-between flex-shrink-0" style="background:#0d1117; border-bottom:1px solid rgba(255,255,255,0.07)">
          <span class="text-xs font-semibold text-gray-300">{{ current?.title || '选择左侧报告查看' }}</span>
          <button v-if="current" @click="download(current.id)"
            class="text-[11px] text-primary hover:underline">下载 Markdown</button>
        </div>
        <div class="flex-1 overflow-y-auto p-5">
          <div v-if="loading" class="flex items-center justify-center h-full">
            <Loader2 class="w-5 h-5 text-primary animate-spin" />
          </div>
          <article v-else-if="current" class="kb-article text-sm text-gray-300 leading-relaxed" v-html="rendered" />
          <div v-else class="flex items-center justify-center h-full text-center">
            <div>
              <FileText class="w-10 h-10 text-gray-700 mx-auto mb-2" />
              <p class="text-xs text-gray-600">点「立即巡检」生成首份报告</p>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { FileText, Sparkles, Loader2 } from 'lucide-vue-next'
import { marked } from 'marked'
import { sanitizeHtml } from '../../utils/sanitize'
import { aiopsApi, type InspectionBrief } from '../../api/aiops'
import http from '../../api/http'

const list = ref<InspectionBrief[]>([])
const total = ref(0)
const current = ref<any>(null)
const loading = ref(false)
const generating = ref(false)
const useAi = ref(true)
const hour = 9

// 报告正文含实例名、慢 SQL、告警 message 等用户可控数据，且 marked 不再转义
// 原始 HTML —— 必须消毒后再交给 v-html，否则是存储型 XSS。
const rendered = computed(() =>
  current.value?.content ? sanitizeHtml(marked.parse(current.value.content) as string) : ''
)

function levelColor(l: string) {
  return l === 'critical' ? '#ff4d4f' : l === 'warn' ? '#f0b429' : l === 'good' ? '#00d9a5' : '#6b7280'
}

async function download(id: number) {
  try {
    // 附件接口需要携带 JWT，直接 <a href> 不会带 Authorization，改为 fetch + blob
    const blob: any = await http.get(`/aiops/inspection/${id}/download`, { responseType: 'blob' })
    const url = URL.createObjectURL(new Blob([blob], { type: 'text/markdown;charset=utf-8' }))
    const a = document.createElement('a')
    a.href = url
    a.download = `inspection-${id}.md`
    a.click()
    URL.revokeObjectURL(url)
  } catch {
    alert('下载失败')
  }
}

async function loadList() {
  try {
    const res = await aiopsApi.inspections({ page: 1, page_size: 30 })
    list.value = res.items
    total.value = res.total
    if (!current.value && res.items.length) await open(res.items[0].id)
  } catch { list.value = [] }
}

async function open(id: number) {
  loading.value = true
  try {
    current.value = await aiopsApi.inspection(id)
  } catch (e: any) {
    alert(e?.detail || '加载失败')
  } finally {
    loading.value = false
  }
}

async function generate() {
  generating.value = true
  try {
    const res: any = await aiopsApi.generateInspection({ use_ai: useAi.value })
    await loadList()
    await open(res.id)
  } catch (e: any) {
    alert(e?.detail || '生成失败')
  } finally {
    generating.value = false
  }
}

onMounted(loadList)
</script>
