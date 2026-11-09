<template>
  <div class="h-full overflow-y-auto" style="background: #111827">
    <div class="px-5 py-4 max-w-8xl mx-auto">

      <!-- Header -->
      <div class="flex items-center justify-between mb-5">
        <div class="flex items-center gap-2">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center"
            style="background: rgba(30,144,255,0.12); border: 1px solid rgba(30,144,255,0.25)">
            <Activity class="w-4 h-4 text-primary" />
          </div>
          <div>
            <h1 class="text-base font-bold text-white">监控大盘</h1>
            <p class="text-[11px] text-gray-600">实时 QPS/TPS/连接数/InnoDB 指标</p>
          </div>
        </div>
        <div class="flex items-center gap-2">
          <select v-model="selectedInstanceId" @change="onInstanceChange"
            class="px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
            <option v-for="inst in instances" :key="inst.id" :value="inst.id" style="background: #1a2744">
              {{ inst.name }} ({{ inst.host }})
            </option>
          </select>
          <button @click="toggleAutoRefresh"
            class="flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs transition-all"
            :class="autoRefresh ? 'text-green-400 bg-green-400/10 border border-green-400/25' : 'text-gray-400 hover:text-gray-200 bg-white/5 border border-white/8'">
            <Play v-if="!autoRefresh" class="w-3 h-3" />
            <Pause v-else class="w-3 h-3" />
            {{ autoRefresh ? '刷新中...' : '自动刷新' }}
          </button>
          <button @click="refreshNow"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400
                   hover:text-gray-200 hover:bg-white/5 transition-all"
            style="border: 1px solid rgba(255,255,255,0.08)">
            <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
          </button>
        </div>
      </div>

      <!-- Alerts -->
      <div v-if="metrics?.alerts?.length" class="mb-4 space-y-2">
        <div v-for="(alert, idx) in metrics.alerts" :key="idx"
          class="px-4 py-2.5 rounded-xl flex items-start gap-2 text-xs"
          style="background: rgba(255,71,87,0.08); border: 1px solid rgba(255,71,87,0.2)">
          <AlertTriangle class="w-4 h-4 text-red-400 flex-shrink-0 mt-0.5" />
          <!-- 告警文案是纯文本，用插值即可；v-html 会放大后端数据里的 XSS 面 -->
          <span class="text-red-300">{{ alert }}</span>
        </div>
      </div>

      <!-- Stats Cards Row 1 -->
      <div v-if="metrics" class="grid grid-cols-5 gap-3 mb-4">
        <div v-for="card in statCards" :key="card.label"
          class="rounded-xl px-4 py-3 flex items-center gap-3"
          style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center flex-shrink-0"
            :style="`background: ${card.bg}; border: 1px solid ${card.border}`">
            <component :is="card.icon" class="w-4 h-4" :style="`color: ${card.color}`" />
          </div>
          <div>
            <p class="text-lg font-bold text-white font-mono">{{ card.value }}</p>
            <p class="text-[11px] text-gray-500">{{ card.label }}</p>
          </div>
        </div>
      </div>

      <!-- Charts Row 1: QPS/TPS -->
      <div class="grid grid-cols-2 gap-4 mb-4">
        <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
          <h3 class="text-xs font-semibold text-gray-400 mb-3">QPS / TPS 趋势</h3>
          <div ref="qpsChartRef" style="height: 220px"></div>
        </div>
        <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
          <h3 class="text-xs font-semibold text-gray-400 mb-3">连接数趋势</h3>
          <div ref="connChartRef" style="height: 220px"></div>
        </div>
      </div>

      <!-- InnoDB Buffer Pool -->
      <div class="grid grid-cols-2 gap-4 mb-4">
        <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
          <h3 class="text-xs font-semibold text-gray-400 mb-3">InnoDB 缓冲池使用率</h3>
          <div ref="bufferPoolRef" style="height: 200px"></div>
        </div>
        <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
          <h3 class="text-xs font-semibold text-gray-400 mb-3">InnoDB 行锁 / 死锁</h3>
          <div ref="lockChartRef" style="height: 200px"></div>
        </div>
      </div>

      <!-- Detail Stats Table -->
      <div v-if="metrics" class="rounded-xl overflow-hidden mb-4"
        style="border: 1px solid rgba(255,255,255,0.07)">
        <div class="px-4 py-3" style="background: rgba(255,255,255,0.03); border-bottom: 1px solid rgba(255,255,255,0.07)">
          <h3 class="text-xs font-semibold text-gray-400">详细指标</h3>
        </div>
        <table class="w-full border-collapse text-xs">
          <tbody>
            <tr v-for="(row, idx) in detailRows" :key="idx"
              style="border-bottom: 1px solid rgba(255,255,255,0.04)"
              class="hover:bg-white/[0.02]">
              <td class="px-4 py-2.5 text-gray-500 font-semibold w-48">{{ row.label }}</td>
              <td class="px-4 py-2.5 text-gray-300 font-mono">{{ row.value }}</td>
              <td class="px-4 py-2.5 text-[11px] text-gray-600">{{ row.hint }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="loading" class="flex items-center justify-center h-48">
        <Loader2 class="w-6 h-6 text-primary animate-spin" />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted, onUnmounted, nextTick, watch } from 'vue'
import {
  Activity, RefreshCw, Loader2, AlertTriangle, Play, Pause,
  Cpu, Users, Database, HardDrive, Lock, TrendingUp
} from 'lucide-vue-next'
import { dashboardApi } from '../../api/dashboard'
import { instanceApi } from '../../api/instance'

let echarts: any = null

const selectedInstanceId = ref<number | null>(null)
const instances = ref<any[]>([])
const loading = ref(false)
const metrics = ref<any>(null)
const autoRefresh = ref(true)
let refreshTimer: any = null

// Chart DOM refs
const qpsChartRef = ref<HTMLElement>()
const connChartRef = ref<HTMLElement>()
const bufferPoolRef = ref<HTMLElement>()
const lockChartRef = ref<HTMLElement>()
let charts: any[] = []

// ── Computed ───────────────────────────────────────────────
const statCards = computed(() => {
  if (!metrics.value) return []
  const s = metrics.value
  const sys = s.system || {}
  const innodb = s.innodb || {}
  return [
    {
      label: 'QPS', value: s._qps ?? '-',
      icon: TrendingUp, color: '#60a5fa',
      bg: 'rgba(96,165,250,0.1)', border: 'rgba(96,165,250,0.25)'
    },
    {
      label: '连接数', value: `${sys.threads_connected ?? 0}/${s._max_conn ?? '?'}`,
      icon: Users, color: '#00D9A5',
      bg: 'rgba(0,217,165,0.1)', border: 'rgba(0,217,165,0.25)'
    },
    {
      label: '运行线程', value: sys.threads_running ?? 0,
      icon: Cpu, color: '#f59e0b',
      bg: 'rgba(245,158,11,0.1)', border: 'rgba(245,158,11,0.25)'
    },
    {
      label: '缓冲池使用率', value: `${innodb.buffer_pool_usage_pct ?? 0}%`,
      icon: HardDrive, color: innodb.buffer_pool_usage_pct > 80 ? '#FF4757' : '#8b5cf6',
      bg: 'rgba(139,92,246,0.1)', border: 'rgba(139,92,246,0.25)'
    },
    {
      label: '死锁数', value: innodb.innodb_deadlocks ?? 0,
      icon: Lock,
      color: (innodb.innodb_deadlocks ?? 0) > 0 ? '#FF4757' : '#9ca3af',
      bg: (innodb.innodb_deadlocks ?? 0) > 0 ? 'rgba(255,71,87,0.08)' : 'rgba(255,255,255,0.05)',
      border: (innodb.innodb_deadlocks ?? 0) > 0 ? 'rgba(255,71,87,0.2)' : 'rgba(255,255,255,0.1)'
    },
  ]
})

const detailRows = computed(() => {
  if (!metrics.value) return []
  const s = metrics.value
  const sys = s.system || {}
  const innodb = s.innodb || {}
  const slow = s.slow_stats || {}
  return [
    { label: 'MySQL 版本', value: s.mysql_version || '-', hint: '' },
    { label: '在线时长', value: formatUptime(s.uptime_seconds), hint: '' },
    { label: '最大连接数', value: s._max_conn ?? '-', hint: '' },
    { label: '当前连接', value: sys.threads_connected ?? 0, hint: `使用率 ${s._conn_pct ?? 0}%` },
    { label: '运行线程', value: sys.threads_running ?? 0, hint: '' },
    { label: '缓冲池大小', value: formatBytes(innodb.buffer_pool_size), hint: '' },
    { label: '缓冲池使用', value: `${innodb.buffer_pool_usage_pct ?? 0}% (${formatBytes(innodb.buffer_pool_used)})`, hint: innodb.buffer_pool_usage_pct > 80 ? '⚠️ 使用率偏高' : '正常' },
    { label: 'InnoDB 数据读', value: formatBytes(innodb.data_read), hint: '' },
    { label: 'InnoDB 数据写', value: formatBytes(innodb.data_written), hint: '' },
    { label: 'InnoDB 日志写', value: formatBytes(innodb.log_written), hint: '' },
    { label: '行锁等待次数', value: innodb.innodb_row_lock_waits ?? 0, hint: '' },
    { label: '行锁等待时间(ms)', value: innodb.innodb_row_lock_time ?? 0, hint: '' },
    { label: '死锁次数', value: innodb.innodb_deadlocks ?? 0, hint: innodb.innodb_deadlocks > 0 ? '⚠️ 需关注' : '' },
    { label: '慢查询数', value: slow.total_count ?? 0, hint: '' },
  ]
})

// ── Methods ────────────────────────────────────────────────
const loadInstances = async () => {
  try {
    const res: any = await instanceApi.list()
    instances.value = Array.isArray(res) ? res : (res?.data ?? [])
    if (instances.value.length > 0 && !selectedInstanceId.value) {
      selectedInstanceId.value = instances.value[0].id
    }
  } catch (e) {
    console.error('加载实例失败', e)
  }
}

const onInstanceChange = () => {
  refreshNow()
}

const refreshNow = async () => {
  if (!selectedInstanceId.value) return
  loading.value = true
  try {
    const res: any = await dashboardApi.getMetrics(selectedInstanceId.value)
    // 计算衍生指标
    if (res) {
      res._qps = res.qps_tps?.queries?.points?.slice(-1)[0]?.value ?? '-'
      // 获取 max_connections
      try {
        const instRes: any = await instanceApi.list()
        const inst = (Array.isArray(instRes) ? instRes : (instRes?.data ?? [])).find(
          (i: any) => i.id === selectedInstanceId.value
        )
        res._max_conn = inst?.max_connections ?? res.system?.max_used_connections ?? '?'
      } catch { res._max_conn = '?' }
      res._conn_pct = res.system?.max_used_connections
        ? Math.round(res.system.threads_connected / res.system.max_used_connections * 100)
        : 0
    }
    metrics.value = res
    await nextTick()
    renderCharts()
  } catch (e: any) {
    console.error('加载监控指标失败', e)
  } finally {
    loading.value = false
  }
}

const toggleAutoRefresh = () => {
  autoRefresh.value = !autoRefresh.value
  if (autoRefresh.value) {
    startAutoRefresh()
  } else {
    stopAutoRefresh()
  }
}

const startAutoRefresh = () => {
  stopAutoRefresh()
  refreshTimer = setInterval(async () => {
    await refreshNow()
  }, 3000)
}

const stopAutoRefresh = () => {
  if (refreshTimer) {
    clearInterval(refreshTimer)
    refreshTimer = null
  }
}

// ── ECharts ────────────────────────────────────────────────
const renderCharts = async () => {
  if (!echarts) {
    echarts = await import('echarts')
  }
  renderQpsChart()
  renderConnChart()
  renderBufferPool()
  renderLockChart()
}

const renderQpsChart = () => {
  if (!qpsChartRef.value || !metrics.value) return
  let chart = echarts.getInstanceByDom(qpsChartRef.value)
  if (!chart) chart = echarts.init(qpsChartRef.value)

  const qpsTps = metrics.value.qps_tps
  const ts = qpsTps?.queries?.points?.map((p: any) => p.timestamp?.slice(11, 19)) || []
  const qpsData = qpsTps?.queries?.points?.map((p: any) => p.value) || []
  const tpsData = qpsTps?.queries?.points?.map((_: any, i: number) =>
    (qpsTps.com_select?.points?.[i]?.value || 0) +
    (qpsTps.com_insert?.points?.[i]?.value || 0)
  ) || []

  chart.setOption({
    tooltip: { trigger: 'axis', backgroundColor: '#1a2744', borderColor: '#333', textStyle: { color: '#ccc', fontSize: 11 } },
    legend: { data: ['QPS', 'TPS'], top: 0, textStyle: { color: '#999', fontSize: 11 } },
    grid: { left: 50, right: 16, top: 36, bottom: 32 },
    xAxis: { type: 'category', data: ts, axisLabel: { color: '#666', fontSize: 10 }, axisLine: { lineStyle: { color: '#333' } } },
    yAxis: { type: 'value', splitLine: { lineStyle: { color: 'rgba(255,255,255,0.05)' } }, axisLabel: { color: '#666', fontSize: 10 } },
    series: [
      { name: 'QPS', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 2, color: '#60a5fa' }, areaStyle: { color: 'rgba(96,165,250,0.08)' }, data: qpsData },
      { name: 'TPS', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 2, color: '#00D9A5' }, areaStyle: { color: 'rgba(0,217,165,0.08)' }, data: tpsData },
    ],
  })
  if (!charts.includes(chart)) charts.push(chart)
}

const renderConnChart = () => {
  if (!connChartRef.value || !metrics.value) return
  let chart = echarts.getInstanceByDom(connChartRef.value)
  if (!chart) chart = echarts.init(connChartRef.value)

  const qpsTps = metrics.value.qps_tps
  const ts = qpsTps?.connections?.points?.map((p: any) => p.timestamp?.slice(11, 19)) || []
  const connData = qpsTps?.connections?.points?.map((p: any) => p.value) || []

  chart.setOption({
    tooltip: { trigger: 'axis', backgroundColor: '#1a2744', borderColor: '#333', textStyle: { color: '#ccc', fontSize: 11 } },
    legend: { data: ['连接数'], top: 0, textStyle: { color: '#999', fontSize: 11 } },
    grid: { left: 50, right: 16, top: 36, bottom: 32 },
    xAxis: { type: 'category', data: ts, axisLabel: { color: '#666', fontSize: 10 }, axisLine: { lineStyle: { color: '#333' } } },
    yAxis: { type: 'value', splitLine: { lineStyle: { color: 'rgba(255,255,255,0.05)' } }, axisLabel: { color: '#666', fontSize: 10 } },
    series: [
      { name: '连接数', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 2, color: '#8b5cf6' }, areaStyle: { color: 'rgba(139,92,246,0.08)' }, data: connData },
    ],
  })
  if (!charts.includes(chart)) charts.push(chart)
}

const renderBufferPool = () => {
  if (!bufferPoolRef.value || !metrics.value) return
  let chart = echarts.getInstanceByDom(bufferPoolRef.value)
  if (!chart) chart = echarts.init(bufferPoolRef.value)

  const innodb = metrics.value.innodb || {}
  const used = innodb.buffer_pool_used || 0
  const total = innodb.buffer_pool_size || 1

  chart.setOption({
    tooltip: { formatter: `{b}: {c} bytes ({d}%)`, backgroundColor: '#1a2744', borderColor: '#333', textStyle: { color: '#ccc' } },
    legend: { bottom: 0, textStyle: { color: '#999', fontSize: 11 } },
    series: [{
      type: 'pie', radius: ['50%', '75%'],
      label: { formatter: `{b}\n{d}%`, color: '#ccc', fontSize: 11 },
      data: [
        { value: used, name: '已使用', itemStyle: { color: used / total > 0.8 ? '#FF4757' : '#00D9A5' } },
        { value: total - used, name: '空闲', itemStyle: { color: 'rgba(255,255,255,0.08)' } },
      ]
    }]
  })
  if (!charts.includes(chart)) charts.push(chart)
}

const renderLockChart = () => {
  if (!lockChartRef.value || !metrics.value) return
  let chart = echarts.getInstanceByDom(lockChartRef.value)
  if (!chart) chart = echarts.init(lockChartRef.value)

  const innodb = metrics.value.innodb || {}

  chart.setOption({
    tooltip: { backgroundColor: '#1a2744', borderColor: '#333', textStyle: { color: '#ccc' } },
    grid: { left: 60, right: 24, top: 16, bottom: 32 },
    xAxis: { type: 'category', data: ['行锁等待', '死锁', '等待时间(ms)'], axisLabel: { color: '#666', fontSize: 10 }, axisLine: { lineStyle: { color: '#333' } } },
    yAxis: { type: 'value', splitLine: { lineStyle: { color: 'rgba(255,255,255,0.05)' } }, axisLabel: { color: '#666', fontSize: 10 } },
    series: [{
      type: 'bar', barWidth: 40,
      itemStyle: {
        borderRadius: [4, 4, 0, 0],
        color: (params: any) => {
          const v = params.data
          if (v > 10) return '#FF4757'
          if (v > 0) return '#f59e0b'
          return '#00D9A5'
        }
      },
      label: { show: true, position: 'top', color: '#ccc', fontSize: 11 },
      data: [innodb.innodb_row_lock_waits || 0, innodb.innodb_deadlocks || 0, innodb.innodb_row_lock_time || 0],
    }]
  })
  if (!charts.includes(chart)) charts.push(chart)
}

// ── Utils ──────────────────────────────────────────────────
const formatBytes = (bytes: number): string => {
  if (!bytes) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let v = bytes
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++ }
  return `${v.toFixed(1)} ${units[i]}`
}

const formatUptime = (seconds: number): string => {
  if (!seconds) return '-'
  if (seconds < 60) return `${seconds}秒`
  if (seconds < 3600) return `${Math.floor(seconds / 60)}分`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}小时${Math.floor((seconds % 3600) / 60)}分`
  return `${Math.floor(seconds / 86400)}天${Math.floor((seconds % 86400) / 3600)}小时`
}

// ── Lifecycle ─────────────────────────────────────────────
onMounted(async () => {
  await loadInstances()
  if (selectedInstanceId.value) {
    await refreshNow()
    if (autoRefresh.value) startAutoRefresh()
  }
})

onUnmounted(() => {
  stopAutoRefresh()
  charts.forEach(c => c.dispose())
  charts = []
})
</script>
