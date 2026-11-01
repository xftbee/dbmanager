<template>
  <div class="p-5 h-full overflow-y-auto">
    <!-- Header -->
    <div class="flex items-center justify-between mb-5">
      <h1 class="text-xl font-bold text-white flex items-center gap-2">
        <Gauge class="w-5 h-5 text-primary" /> 实例健康分
      </h1>
      <select v-model="selectedId" @change="load"
        class="px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
        style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
        <option v-for="inst in instances" :key="inst.id" :value="inst.id" style="background: #1a2744">
          {{ inst.name }} ({{ inst.host }})
        </option>
      </select>
    </div>

    <div v-if="loading" class="flex items-center justify-center h-64">
      <Loader2 class="w-6 h-6 text-primary animate-spin" />
    </div>

    <template v-else-if="health">
      <!-- 总分卡片 -->
      <div class="grid grid-cols-3 gap-4 mb-5">
        <div class="rounded-xl px-6 py-5 flex items-center gap-5"
          :style="levelStyle(health.level)">
          <div class="relative w-24 h-24 flex-shrink-0">
            <svg viewBox="0 0 100 100" class="w-full h-full -rotate-90">
              <circle cx="50" cy="50" r="42" fill="none" stroke="rgba(255,255,255,0.06)" stroke-width="10" />
              <circle cx="50" cy="50" r="42" fill="none" :stroke="levelColor(health.level)" stroke-width="10"
                stroke-linecap="round"
                :stroke-dasharray="`${(health.score ?? 0) / 100 * 264} 264`" />
            </svg>
            <div class="absolute inset-0 flex items-center justify-center">
              <span class="text-2xl font-bold font-mono" :style="{ color: levelColor(health.level) }">
                {{ health.score ?? '—' }}
              </span>
            </div>
          </div>
          <div>
            <p class="text-lg font-bold text-white">{{ levelText(health.level) }}</p>
            <p class="text-xs text-gray-500 mt-1">
              {{ health.available ? `更新于 ${fmtTime(health.computed_at)}` : '尚未采集到指标数据' }}
            </p>
            <p class="text-[11px] text-gray-600 mt-0.5">5 维加权 · 每 15s 自动更新</p>
          </div>
        </div>

        <!-- 雷达图 -->
        <div ref="radarEl" class="rounded-xl col-span-2"
          style="height: 180px; background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)" />
      </div>

      <!-- 维度明细 -->
      <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
        <table class="w-full border-collapse text-xs">
          <thead>
            <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
              <th class="px-4 py-2.5 text-left text-gray-500 font-semibold">维度</th>
              <th class="px-4 py-2.5 text-left text-gray-500 font-semibold">权重</th>
              <th class="px-4 py-2.5 text-left text-gray-500 font-semibold">得分</th>
              <th class="px-4 py-2.5 text-left text-gray-500 font-semibold">说明</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="d in health.dimensions" :key="d.name"
              style="border-bottom: 1px solid rgba(255,255,255,0.04)">
              <td class="px-4 py-2.5 text-gray-300 font-semibold">{{ d.name }}</td>
              <td class="px-4 py-2.5 text-gray-500 font-mono">{{ (d.weight * 100).toFixed(0) }}%</td>
              <td class="px-4 py-2.5">
                <span class="font-bold font-mono" :style="{ color: dimColor(d.score) }">{{ d.score }}</span>
              </td>
              <td class="px-4 py-2.5 text-gray-500">{{ d.reason }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>

    <div v-else class="flex flex-col items-center justify-center h-64 text-gray-600 text-sm">
      <Gauge class="w-10 h-10 mb-3 opacity-20" />
      <p>暂无健康数据</p>
      <p class="text-xs mt-1 text-gray-700">确认 VictoriaMetrics 采集服务已启动（scripts/start-vm.sh）</p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted, onUnmounted, nextTick } from 'vue'
import { useRoute } from 'vue-router'
import { Gauge, Loader2 } from 'lucide-vue-next'
import { instanceApi, type Instance, type InstanceHealth } from '../../api/instance'

const route = useRoute()
let echarts: any = null
const radarEl = ref<HTMLElement | null>(null)
let radarChart: any = null

const instances = ref<Instance[]>([])
const selectedId = ref<number | null>(null)
const health = ref<InstanceHealth | null>(null)
const loading = ref(false)

const levelColor = (level: string) =>
  ({ good: '#00D9A5', warn: '#ffc107', critical: '#FF4757', unknown: '#6b7280' }[level] ?? '#6b7280')
const levelText = (level: string) =>
  ({ good: '健康', warn: '预警', critical: '异常', unknown: '未采集' }[level] ?? '未知')
const levelStyle = (level: string) => {
  const c = levelColor(level)
  return { background: `${c}14`, border: `1px solid ${c}44` }
}
const dimColor = (score: number) => (score >= 85 ? '#00D9A5' : score >= 50 ? '#ffc107' : '#FF4757')

const fmtTime = (ts: number) => new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })

const load = async () => {
  if (!selectedId.value) return
  loading.value = true
  try {
    const res: any = await instanceApi.getHealth(selectedId.value)
    health.value = res as InstanceHealth
    await nextTick()
    await renderRadar()
  } catch (e: any) {
    console.error('加载健康分失败', e)
    health.value = null
  } finally {
    loading.value = false
  }
}

const renderRadar = async () => {
  if (!radarEl.value || !health.value?.dimensions.length) return
  if (!echarts) echarts = await import('echarts')
  if (!radarChart) radarChart = echarts.init(radarEl.value)

  const dims = health.value.dimensions
  radarChart.setOption({
    backgroundColor: 'transparent',
    radar: {
      indicator: dims.map(d => ({ name: d.name, max: 100 })),
      radius: '62%',
      splitNumber: 4,
      axisName: { color: '#9ca3af', fontSize: 11 },
      splitLine: { lineStyle: { color: 'rgba(255,255,255,0.08)' } },
      splitArea: { areaStyle: { color: ['rgba(255,255,255,0.015)', 'rgba(255,255,255,0.03)'] } },
      axisLine: { lineStyle: { color: 'rgba(255,255,255,0.1)' } },
    },
    series: [{
      type: 'radar',
      data: [{
        value: dims.map(d => d.score),
        name: '健康维度',
        areaStyle: { color: 'rgba(30,144,255,0.25)' },
        lineStyle: { color: '#1E90FF', width: 1.5 },
        itemStyle: { color: '#1E90FF' },
        symbolSize: 3,
      }],
    }],
  }, true)
}

onMounted(async () => {
  const data: any = await instanceApi.list()
  instances.value = Array.isArray(data) ? data : (data?.data ?? [])
  const routeId = Number(route.params.id)
  selectedId.value = routeId || instances.value[0]?.id || null
  if (selectedId.value) await load()
})

onUnmounted(() => {
  radarChart?.dispose?.()
  radarChart = null
})
</script>
