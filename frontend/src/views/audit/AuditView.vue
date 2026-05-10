<template>
  <div class="h-full overflow-y-auto" style="background: #111827">
    <div class="px-5 py-4 max-w-7xl mx-auto">

      <!-- Page Header -->
      <div class="flex items-center justify-between mb-5">
        <div class="flex items-center gap-2">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center"
            style="background: rgba(30,144,255,0.12); border: 1px solid rgba(30,144,255,0.25)">
            <ClipboardList class="w-4 h-4 text-primary" />
          </div>
          <div>
            <h1 class="text-base font-bold text-white">审计日志</h1>
            <p class="text-[11px] text-gray-600">记录所有用户操作：登录、查询、导入、导出等</p>
          </div>
        </div>
        <button @click="loadLogs"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400
                 hover:text-gray-200 hover:bg-white/5 transition-all"
          style="border: 1px solid rgba(255,255,255,0.08)">
          <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
        </button>
      </div>

      <!-- Stats Cards -->
      <div v-if="stats" class="grid grid-cols-4 gap-3 mb-5">
        <div v-for="card in statCards" :key="card.label"
          class="rounded-xl px-4 py-3 flex items-center gap-3"
          :style="`background: ${card.bg}; border: 1px solid ${card.border}`">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center flex-shrink-0"
            :style="`background: ${card.iconBg}`">
            <component :is="card.icon" class="w-4 h-4" :style="`color: ${card.color}`" />
          </div>
          <div>
            <p class="text-lg font-bold text-white font-mono">{{ card.value }}</p>
            <p class="text-[11px] text-gray-500">{{ card.label }}</p>
          </div>
        </div>
      </div>

      <!-- Tabs -->
      <div class="flex mb-4" style="border-bottom: 1px solid rgba(255,255,255,0.07)">
        <button v-for="t in ['审计日志', '慢查询分析']" :key="t"
          @click="activeTab = t; pagination.page = 1; loadLogs()"
          class="flex items-center gap-1.5 px-4 py-2 text-sm transition-all relative"
          :class="activeTab === t ? 'text-white' : 'text-gray-500 hover:text-gray-300'">
          <div v-if="activeTab === t"
            class="absolute bottom-0 left-0 right-0 h-[2px]"
            style="background: #1E90FF"></div>
          {{ t }}
        </button>
      </div>

      <!-- Filters (仅审计日志Tab) -->
      <div v-if="activeTab === '审计日志'" class="flex flex-wrap items-center gap-2 mb-4">
        <div class="relative">
          <Search class="absolute left-2.5 top-1/2 -translate-y-1/2 w-3 h-3 text-gray-600" />
          <input v-model="filters.keyword" @input="debouncedLoad" type="text" placeholder="搜索 SQL / 用户..."
            class="pl-7 pr-3 py-1.5 text-xs rounded-lg text-gray-300 placeholder-gray-600
                   focus:outline-none w-44 transition-all"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
        </div>

        <!-- 操作类型 -->
        <select v-model="filters.action_type" @change="loadLogs"
          class="px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
          style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
          <option value="" style="background: #1a2744">所有操作</option>
          <option v-for="at in actionTypes" :key="at.v" :value="at.v" style="background: #1a2744">{{ at.l }}</option>
        </select>

        <!-- SQL 类型（仅 query 时有意义） -->
        <select v-model="filters.sql_type" @change="loadLogs"
          class="px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
          style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
          <option value="" style="background: #1a2744">SQL 类型</option>
          <option v-for="t in sqlTypes" :key="t" :value="t" style="background: #1a2744">{{ t }}</option>
        </select>

        <select v-model="filters.status" @change="loadLogs"
          class="px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
          style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
          <option value="" style="background: #1a2744">所有状态</option>
          <option value="success" style="background: #1a2744">✓ 成功</option>
          <option value="error" style="background: #1a2744">✗ 失败</option>
        </select>

        <span class="ml-auto text-xs text-gray-600 font-mono">共 {{ pagination.total }} 条</span>
      </div>

      <!-- Audit Logs Table -->
      <div v-if="activeTab === '审计日志'"
        class="rounded-xl overflow-hidden"
        style="border: 1px solid rgba(255,255,255,0.07)">

        <div v-if="loading" class="flex items-center justify-center h-24">
          <Loader2 class="w-5 h-5 text-primary animate-spin" />
        </div>

        <template v-else>
          <table class="w-full border-collapse text-xs">
            <thead>
              <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                <th v-for="h in auditHeaders" :key="h"
                  class="px-3 py-2.5 text-left text-gray-500 font-semibold whitespace-nowrap"
                  style="border-right: 1px solid rgba(255,255,255,0.05)">{{ h }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="log in logs" :key="log.id"
                class="transition-colors cursor-pointer"
                style="border-bottom: 1px solid rgba(255,255,255,0.04)"
                @click="expandedLog = expandedLog === log.id ? null : log.id"
                @mouseenter="(e) => (e.currentTarget as HTMLElement).style.background='rgba(255,255,255,0.025)'"
                @mouseleave="(e) => (e.currentTarget as HTMLElement).style.background=''">

                <!-- 时间 -->
                <td class="px-3 py-2 text-gray-500 whitespace-nowrap font-mono"
                  style="border-right: 1px solid rgba(255,255,255,0.04)">{{ formatTime(log.created_at) }}</td>

                <!-- 用户 -->
                <td class="px-3 py-2" style="border-right: 1px solid rgba(255,255,255,0.04)">
                  <div class="flex items-center gap-1.5">
                    <div class="w-4 h-4 rounded-full flex items-center justify-center text-[9px] font-bold"
                      style="background: rgba(30,144,255,0.2); color: #60a5fa">
                      {{ (log.username ?? 'U')[0].toUpperCase() }}
                    </div>
                    <span class="text-gray-300">{{ log.username }}</span>
                  </div>
                </td>

                <!-- 操作类型 -->
                <td class="px-3 py-2" style="border-right: 1px solid rgba(255,255,255,0.04)">
                  <span class="tag text-[10px] px-1.5 py-0.5 rounded"
                    :style="actionTypeStyle(log.action_type)">
                    {{ actionTypeLabel(log.action_type) }}
                  </span>
                </td>

                <!-- 连接/实例 -->
                <td class="px-3 py-2 text-gray-500" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ log.connection_name || '—' }}</td>

                <!-- 数据库 -->
                <td class="px-3 py-2 text-gray-600" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ log.database_name || '—' }}</td>

                <!-- SQL 类型（query时显示） -->
                <td class="px-3 py-2" style="border-right: 1px solid rgba(255,255,255,0.04)">
                  <span v-if="log.sql_type" class="tag text-[10px]"
                    :style="sqlTypeStyle(log.sql_type || '')">{{ log.sql_type }}</span>
                  <span v-else class="text-gray-700">—</span>
                </td>

                <!-- 耗时 -->
                <td class="px-3 py-2 font-mono"
                  :class="(log.execution_time_ms || 0) > 1000 ? 'text-yellow-400' : 'text-gray-500'"
                  style="border-right: 1px solid rgba(255,255,255,0.04)">
                  {{ log.execution_time_ms != null ? log.execution_time_ms.toFixed(1) + 'ms' : '—' }}
                </td>

                <!-- 状态 -->
                <td class="px-3 py-2" style="border-right: 1px solid rgba(255,255,255,0.04)">
                  <span class="tag text-[10px]"
                    :style="log.status === 'success'
                      ? 'background: rgba(0,217,165,0.1); border: 1px solid rgba(0,217,165,0.25); color: #00D9A5'
                      : 'background: rgba(255,71,87,0.1); border: 1px solid rgba(255,71,87,0.25); color: #FF4757'">
                    {{ log.status === 'success' ? '✓ 成功' : '✗ 失败' }}
                  </span>
                </td>

                <!-- 内容摘要 -->
                <td class="px-3 py-2 max-w-xs">
                  <code v-if="log.sql_text" class="text-gray-500 text-[11px] font-mono truncate block">{{ log.sql_text }}</code>
                  <span v-else-if="log.detail" class="text-gray-500 text-[11px] truncate block">{{ log.detail }}</span>
                  <span v-else class="text-gray-700">—</span>
                </td>
              </tr>
            </tbody>
          </table>

          <!-- 展开详情 -->
          <div v-if="expandedLog != null" class="px-4 py-3" style="background: rgba(0,0,0,0.3); border-top: 1px solid rgba(255,255,255,0.07)">
            <template v-for="log in logs" :key="'d-' + log.id">
              <div v-if="log.id === expandedLog">
                <div class="flex flex-wrap gap-4 text-xs text-gray-400 mb-2">
                  <span>客户端 IP：<span class="text-gray-300">{{ log.client_ip || '—' }}</span></span>
                  <span v-if="log.rows_exported != null">导出行数：<span class="text-gray-300">{{ log.rows_exported }}</span></span>
                  <span v-if="log.export_format">格式：<span class="text-gray-300">{{ log.export_format?.toUpperCase() }}</span></span>
                  <span v-if="log.affected_rows != null">影响行数：<span class="text-gray-300">{{ log.affected_rows }}</span></span>
                  <span v-if="log.error_message" class="text-red-400">错误：{{ log.error_message }}</span>
                </div>
                <pre v-if="log.sql_text" class="text-[11px] text-gray-400 font-mono whitespace-pre-wrap break-all p-3 rounded"
                  style="background: rgba(0,0,0,0.4)">{{ log.sql_text }}</pre>
                <p v-if="log.detail" class="text-xs text-gray-400 mt-1">{{ log.detail }}</p>
              </div>
            </template>
          </div>

          <!-- No Data -->
          <div v-if="!logs.length" class="flex items-center justify-center py-10 text-gray-700">
            <div class="text-center">
              <ClipboardList class="w-8 h-8 mx-auto mb-2 opacity-20" />
              <p class="text-xs">暂无审计日志</p>
            </div>
          </div>

          <!-- Pagination -->
          <div class="flex items-center justify-between px-4 py-2.5"
            style="border-top: 1px solid rgba(255,255,255,0.06); background: rgba(0,0,0,0.15)">
            <span class="text-xs text-gray-600">第 {{ pagination.page }} / {{ pagination.total_pages }} 页</span>
            <div class="flex items-center gap-1.5">
              <button :disabled="pagination.page === 1" @click="changePage(-1)"
                class="px-2.5 py-1 rounded text-xs text-gray-400 hover:text-gray-200 hover:bg-white/5 transition-all disabled:opacity-30"
                style="border: 1px solid rgba(255,255,255,0.08)">
                ← 上一页
              </button>
              <button :disabled="pagination.page >= pagination.total_pages" @click="changePage(1)"
                class="px-2.5 py-1 rounded text-xs text-gray-400 hover:text-gray-200 hover:bg-white/5 transition-all disabled:opacity-30"
                style="border: 1px solid rgba(255,255,255,0.08)">
                下一页 →
              </button>
            </div>
          </div>
        </template>
      </div>

      <!-- Slow Queries Table -->
      <div v-else
        class="rounded-xl overflow-hidden"
        style="border: 1px solid rgba(255,255,255,0.07)">
        <div v-if="loading" class="flex items-center justify-center h-24">
          <Loader2 class="w-5 h-5 text-primary animate-spin" />
        </div>
        <template v-else>
          <table class="w-full border-collapse text-xs">
            <thead>
              <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                <th v-for="h in ['时间', '用户', '连接', '耗时', '数据库', 'SQL']" :key="h"
                  class="px-3 py-2.5 text-left text-gray-500 font-semibold"
                  style="border-right: 1px solid rgba(255,255,255,0.05)">{{ h }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="sq in slowQueries" :key="sq.id"
                style="border-bottom: 1px solid rgba(255,255,255,0.04)"
                class="transition-colors"
                @mouseenter="(e) => (e.currentTarget as HTMLElement).style.background='rgba(255,255,255,0.025)'"
                @mouseleave="(e) => (e.currentTarget as HTMLElement).style.background=''">
                <td class="px-3 py-2 text-gray-500 whitespace-nowrap font-mono"
                  style="border-right: 1px solid rgba(255,255,255,0.04)">{{ formatTime(sq.created_at) }}</td>
                <td class="px-3 py-2 text-gray-300" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ sq.username }}</td>
                <td class="px-3 py-2 text-gray-500" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ sq.connection_name }}</td>
                <td class="px-3 py-2 font-mono font-bold text-yellow-400" style="border-right: 1px solid rgba(255,255,255,0.04)">
                  <div class="flex items-center gap-1.5">
                    <div class="h-1.5 rounded-full bg-yellow-500/60"
                      :style="{ width: Math.min(100, sq.execution_time_ms / 100) + 'px' }"></div>
                    {{ sq.execution_time_ms.toFixed(0) }}ms
                  </div>
                </td>
                <td class="px-3 py-2 text-gray-600" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ sq.database_name }}</td>
                <td class="px-3 py-2 max-w-xs">
                  <code class="text-gray-500 font-mono text-[11px] truncate block">{{ sq.sql_text }}</code>
                </td>
              </tr>
            </tbody>
          </table>

          <div v-if="!slowQueries.length" class="flex items-center justify-center py-10 text-gray-700 text-xs">
            <div class="text-center">
              <Loader2 class="w-8 h-8 mx-auto mb-2 opacity-20" />
              <p>暂无慢查询记录</p>
            </div>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted } from 'vue'
import { ClipboardList, RefreshCw, Loader2, Search, Activity, AlertCircle, TrendingDown, Database, LogIn, Upload } from 'lucide-vue-next'
import { auditApi } from '../../api'
import type { AuditLog, SlowQuery } from '../../types'

const activeTab = ref('审计日志')
const logs = ref<any[]>([])
const slowQueries = ref<any[]>([])
const stats = ref<any>(null)
const loading = ref(false)
const expandedLog = ref<number | null>(null)

const sqlTypes = ['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'CREATE', 'DROP', 'ALTER', 'SHOW']
const actionTypes = [
  { v: 'login',  l: '登录' },
  { v: 'logout', l: '登出' },
  { v: 'query',  l: 'SQL 查询' },
  { v: 'export', l: '数据导出' },
  { v: 'import', l: '数据导入' },
  { v: 'schema_view', l: '查看结构' },
]

const filters = reactive({ keyword: '', action_type: '', sql_type: '', status: '' })
const pagination = reactive({ page: 1, total: 0, total_pages: 1 })

const statCards = computed(() => [
  {
    label: '今日查询', value: stats.value?.today_queries ?? '—', icon: Activity,
    color: '#60a5fa', bg: 'rgba(59,130,246,0.08)', border: 'rgba(59,130,246,0.2)', iconBg: 'rgba(59,130,246,0.15)'
  },
  {
    label: '今日登录', value: stats.value?.today_logins ?? '—', icon: LogIn,
    color: '#34d399', bg: 'rgba(52,211,153,0.08)', border: 'rgba(52,211,153,0.2)', iconBg: 'rgba(52,211,153,0.15)'
  },
  {
    label: '错误操作', value: stats.value?.error_queries ?? '—', icon: AlertCircle,
    color: '#f87171', bg: 'rgba(248,113,113,0.08)', border: 'rgba(248,113,113,0.2)', iconBg: 'rgba(248,113,113,0.15)'
  },
  {
    label: '慢查询', value: stats.value?.slow_queries ?? '—', icon: TrendingDown,
    color: '#fbbf24', bg: 'rgba(251,191,36,0.08)', border: 'rgba(251,191,36,0.2)', iconBg: 'rgba(251,191,36,0.15)'
  },
])

const auditHeaders = ['执行时间', '用户', '操作类型', '连接', '数据库', 'SQL类型', '耗时', '状态', '内容']

function actionTypeLabel(t: string) {
  return actionTypes.find(a => a.v === t)?.l ?? t
}

function actionTypeStyle(t: string) {
  const map: Record<string, string> = {
    login:       'background: rgba(52,211,153,0.1); border: 1px solid rgba(52,211,153,0.25); color: #34d399',
    logout:      'background: rgba(156,163,175,0.1); border: 1px solid rgba(156,163,175,0.2); color: #9ca3af',
    query:       'background: rgba(59,130,246,0.1); border: 1px solid rgba(59,130,246,0.25); color: #60a5fa',
    export:      'background: rgba(167,139,250,0.1); border: 1px solid rgba(167,139,250,0.25); color: #a78bfa',
    import:      'background: rgba(251,191,36,0.1); border: 1px solid rgba(251,191,36,0.25); color: #fbbf24',
    schema_view: 'background: rgba(45,212,191,0.1); border: 1px solid rgba(45,212,191,0.2); color: #2dd4bf',
  }
  return map[t] || 'background: rgba(255,255,255,0.06); color: #9ca3af'
}

function sqlTypeStyle(type: string) {
  const map: Record<string, string> = {
    SELECT: 'background: rgba(59,130,246,0.1); border: 1px solid rgba(59,130,246,0.25); color: #60a5fa',
    INSERT: 'background: rgba(52,211,153,0.1); border: 1px solid rgba(52,211,153,0.25); color: #34d399',
    UPDATE: 'background: rgba(251,191,36,0.1); border: 1px solid rgba(251,191,36,0.25); color: #fbbf24',
    DELETE: 'background: rgba(248,113,113,0.1); border: 1px solid rgba(248,113,113,0.25); color: #f87171',
    CREATE: 'background: rgba(167,139,250,0.1); border: 1px solid rgba(167,139,250,0.25); color: #a78bfa',
  }
  return map[type] || 'background: rgba(255,255,255,0.06); color: #9ca3af'
}

let debounceTimer: ReturnType<typeof setTimeout>
function debouncedLoad() {
  clearTimeout(debounceTimer)
  debounceTimer = setTimeout(() => { pagination.page = 1; loadLogs() }, 400)
}

async function loadLogs() {
  loading.value = true
  if (activeTab.value === '审计日志') {
    const res: any = await auditApi.getLogs({
      ...filters, page: pagination.page, page_size: 25
    }).catch(() => ({ items: [], total: 0, total_pages: 1 }))
    logs.value = res?.items || []
    pagination.total = res?.total ?? 0
    pagination.total_pages = res?.total_pages ?? 1
  } else {
    const res: any = await auditApi.getSlowQueries({
      page: pagination.page, page_size: 25
    }).catch(() => ({ items: [] }))
    slowQueries.value = res?.items || []
  }
  loading.value = false
}

async function loadStats() {
  stats.value = await auditApi.getStats().catch(() => null)
}

function changePage(delta: number) {
  pagination.page += delta
  loadLogs()
}

function formatTime(t: string) {
  return new Date(t).toLocaleString('zh-CN', {
    month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit'
  })
}

onMounted(() => {
  loadLogs()
  loadStats()
})
</script>
