<template>
  <div>
    <!-- 工具栏 -->
    <div class="flex items-center gap-2 mb-3 flex-wrap">
      <div class="flex rounded-lg overflow-hidden" style="border: 1px solid rgba(255,255,255,0.08)">
        <button v-for="w in windows" :key="w.days" @click="setWindow(w.days)"
          class="px-2.5 py-1.5 text-xs transition"
          :class="windowDays === w.days ? 'text-white' : 'text-gray-500 hover:text-gray-300'"
          :style="windowDays === w.days ? 'background: rgba(30,144,255,0.22)' : 'background: transparent'">
          {{ w.label }}
        </button>
      </div>
      <select v-model.number="instanceId" @change="load"
        class="px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none max-w-[200px]"
        style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
        <option :value="0" style="background: #1a2744">全部实例</option>
        <option v-for="i in instances" :key="i.id" :value="i.id" style="background: #1a2744">
          {{ i.name }}
        </option>
      </select>
      <span class="text-[11px] text-gray-600 font-mono">
        {{ q?.window_start }} ~ {{ q?.window_end }}
      </span>
      <button @click="load" class="ml-auto flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white"
        style="border: 1px solid rgba(255,255,255,0.08)">
        <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
      </button>
    </div>

    <div v-if="loading && !q" class="flex items-center justify-center h-40">
      <Loader2 class="w-5 h-5 text-primary animate-spin" />
    </div>

    <div v-else-if="error" class="rounded-xl p-4 text-xs"
      style="background: rgba(255,71,87,0.06); border: 1px solid rgba(255,71,87,0.2); color: #FF4757">
      {{ error }}
    </div>

    <template v-else-if="q">
      <!-- KPI -->
      <div class="grid grid-cols-4 gap-3 mb-3">
        <div v-for="k in kpis" :key="k.label" class="rounded-xl px-4 py-3"
          :style="`background: ${k.bg}; border: 1px solid ${k.border}`">
          <div class="flex items-baseline gap-1.5">
            <span class="font-bold font-mono"
              :class="k.value.length > 5 ? 'text-sm' : 'text-lg'"
              :style="`color: ${k.color}`">{{ k.value }}</span>
            <span class="text-[10px] text-gray-600">{{ k.unit }}</span>
          </div>
          <p class="text-[11px] text-gray-500 mt-0.5">{{ k.label }}</p>
          <p class="text-[10px] text-gray-700 font-mono mt-0.5">{{ k.sub }}</p>
        </div>
      </div>

      <!-- 口径说明：这些数字怎么来的，比数字本身重要 -->
      <div class="rounded-xl mb-3 overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
        <button @click="showNotes = !showNotes"
          class="w-full flex items-center gap-1.5 px-3 py-2 text-[11px] text-gray-500 hover:text-gray-300"
          style="background: rgba(255,255,255,0.02)">
          <Info class="w-3 h-3" />
          口径说明（哪些是覆盖的、哪些不是）
          <ChevronDown class="w-3 h-3 ml-auto transition-transform" :class="showNotes ? 'rotate-180' : ''" />
        </button>
        <div v-if="showNotes" class="px-3 py-2.5 space-y-1.5 text-[11px] text-gray-500 leading-relaxed"
          style="background: #0d1117">
          <p><span class="text-gray-300">检出时延</span>：{{ q.detect_lag.note }}</p>
          <p><span class="text-gray-300">确认时延</span>：{{ q.ack_latency.note }}</p>
          <p><span class="text-gray-300">恢复时延</span>：{{ q.recover_latency.note }}</p>
          <p><span class="text-gray-300">误报率</span>：{{ q.fp_summary.note }}</p>
          <p v-if="q.invalid_timestamp_samples > 0" class="text-amber-500">
            <span class="text-amber-400">注意</span>：{{ q.invalid_timestamp_samples }}
            条事件时间戳缺失或为负（触发早于首次越界），已从时延统计中剔除 —— 这是写入侧的问题，不是「没有延迟」。
          </p>
        </div>
      </div>

      <!-- 每日趋势 -->
      <div class="rounded-xl p-3 mb-3" style="border: 1px solid rgba(255,255,255,0.07); background: #0d1117">
        <div class="flex items-center justify-between mb-2">
          <p class="text-xs text-gray-400">每日事件量</p>
          <div class="flex items-center gap-3 text-[10px] text-gray-600">
            <span class="flex items-center gap-1">
              <i class="w-2 h-2 rounded-sm inline-block" style="background: rgba(30,144,255,0.55)" />总事件
            </span>
            <span class="flex items-center gap-1">
              <i class="w-2 h-2 rounded-sm inline-block" style="background: #FF4757" />其中误报
            </span>
          </div>
        </div>
        <div class="flex items-end gap-[2px] h-24">
          <div v-for="(d, idx) in q.daily" :key="d.date" class="flex-1 h-full flex items-end relative group">
            <div class="w-full relative rounded-t transition-all"
              :style="{ height: barHeight(d) + '%', background: d.total ? 'rgba(30,144,255,0.35)' : 'rgba(255,255,255,0.04)' }">
              <div v-if="d.false_positive" class="absolute inset-x-0 bottom-0 rounded-t"
                :style="{ height: fpRatio(d) + '%', background: '#FF4757' }" />
            </div>
            <div class="absolute bottom-full left-1/2 -translate-x-1/2 mb-1 px-1.5 py-1 rounded text-[10px]
              whitespace-nowrap opacity-0 group-hover:opacity-100 pointer-events-none z-10"
              style="background: #1a2744; border: 1px solid rgba(255,255,255,0.12); color: #e5e7eb">
              {{ d.date }} · {{ d.total }} 条<span v-if="d.false_positive"> · 误报 {{ d.false_positive }}</span>
            </div>
            <span v-if="showAxisLabel(idx)" class="absolute top-full left-1/2 -translate-x-1/2 mt-1 text-[9px] text-gray-700 whitespace-nowrap">
              {{ d.date.slice(5) }}
            </span>
          </div>
        </div>
        <div class="h-3" />
      </div>

      <!-- 阈值建议 -->
      <div v-if="q.threshold_suggestions.length" class="rounded-xl mb-3 overflow-hidden"
        style="border: 1px solid rgba(255,193,7,0.22)">
        <div class="px-3 py-2 flex items-center gap-1.5 text-[11px] text-amber-400"
          style="background: rgba(255,193,7,0.06)">
          <SlidersHorizontal class="w-3.5 h-3.5" />
          阈值建议 {{ q.threshold_suggestions.length }} 条 —— 基于误报样本的实际值反推，应用前请自行确认
        </div>
        <table class="w-full border-collapse text-xs">
          <thead>
            <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
              <th v-for="h in ['规则', '指标', '当前 → 建议', '误报样本', '可拦下', '']" :key="h"
                class="px-3 py-2 text-left text-gray-500 font-semibold whitespace-nowrap">{{ h }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="s in q.threshold_suggestions" :key="s.rule_id"
              style="border-bottom: 1px solid rgba(255,255,255,0.04)">
              <td class="px-3 py-2 text-gray-300">
                {{ s.rule_name }}
                <span class="block text-[10px] text-gray-600">{{ s.reason }}</span>
              </td>
              <td class="px-3 py-2 text-gray-500">{{ metricLabel(s.metric) }}</td>
              <td class="px-3 py-2 font-mono whitespace-nowrap">
                <span class="text-gray-600">{{ fmtNum(s.current_threshold) }}</span>
                <span class="text-gray-700 mx-1">→</span>
                <span class="text-amber-400">{{ fmtNum(s.suggested_threshold) }}</span>
              </td>
              <td class="px-3 py-2 font-mono text-gray-400">{{ s.samples }}</td>
              <td class="px-3 py-2 font-mono text-emerald-400">{{ s.interceptable_events }}</td>
              <td class="px-3 py-2 text-right">
                <button @click="applyThreshold(s)" :disabled="applying === s.rule_id"
                  class="px-2 py-0.5 rounded text-[11px] text-amber-400 hover:bg-amber-400/10 disabled:opacity-40">
                  {{ applying === s.rule_id ? '应用中…' : '应用' }}
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 规则维度 -->
      <div class="mb-3">
        <p class="text-xs text-gray-400 mb-2">按规则（按误报数排序）</p>
        <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
          <table class="w-full border-collapse text-xs">
            <thead>
              <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                <th v-for="h in ['规则 / 维度', '事件数', '已判定', '未判定', '误报', '误报率', 'P50 恢复']" :key="h"
                  class="px-3 py-2 text-left text-gray-500 font-semibold whitespace-nowrap">{{ h }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in q.by_rule" :key="r.key" style="border-bottom: 1px solid rgba(255,255,255,0.04)">
                <td class="px-3 py-2 text-gray-300">{{ r.label }}</td>
                <td class="px-3 py-2 font-mono text-gray-400">{{ r.total }}</td>
                <td class="px-3 py-2 font-mono text-gray-500">{{ r.judged }}</td>
                <td class="px-3 py-2 font-mono" :class="r.unjudged ? 'text-gray-600' : 'text-gray-800'">{{ r.unjudged }}</td>
                <td class="px-3 py-2 font-mono" :class="r.false_positive ? 'text-red-400' : 'text-gray-600'">{{ r.false_positive }}</td>
                <td class="px-3 py-2 font-mono">
                  <span v-if="r.fp_rate_pct !== undefined" :style="`color: ${fpColor(r.fp_rate_pct)}`">{{ r.fp_rate_pct }}%</span>
                  <span v-else class="text-gray-700 text-[10px]">未判定</span>
                </td>
                <td class="px-3 py-2 font-mono text-gray-500">{{ fmtDur(r.p50_recover_seconds) }}</td>
              </tr>
            </tbody>
          </table>
          <div v-if="!q.by_rule.length" class="flex flex-col items-center justify-center py-10 text-gray-700 text-xs">
            <p>窗口内没有规则类事件</p>
          </div>
        </div>
      </div>

      <!-- 级别 / 来源 -->
      <div class="grid grid-cols-2 gap-3">
        <div>
          <p class="text-xs text-gray-400 mb-2">按级别</p>
          <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
            <table class="w-full border-collapse text-xs">
              <tbody>
                <tr v-for="r in q.by_level" :key="r.key" style="border-bottom: 1px solid rgba(255,255,255,0.04)">
                  <td class="px-3 py-2">
                    <span class="px-2 py-0.5 rounded text-[10px] font-bold" :style="levelStyle(String(r.key))">{{ levelText(String(r.key)) }}</span>
                  </td>
                  <td class="px-3 py-2 font-mono text-gray-400">{{ r.total }} 条</td>
                  <td class="px-3 py-2 font-mono text-[11px]" :style="`color: ${fpColor(r.fp_rate_pct)}`">
                    {{ r.fp_rate_pct !== undefined ? r.fp_rate_pct + '%' : '未判定' }}
                  </td>
                </tr>
              </tbody>
            </table>
            <div v-if="!q.by_level.length" class="py-6 text-center text-gray-700 text-xs">无数据</div>
          </div>
        </div>
        <div>
          <p class="text-xs text-gray-400 mb-2">按来源</p>
          <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
            <table class="w-full border-collapse text-xs">
              <tbody>
                <tr v-for="r in q.by_source" :key="r.key" style="border-bottom: 1px solid rgba(255,255,255,0.04)">
                  <td class="px-3 py-2 text-gray-400">{{ sourceText(String(r.key)) }}</td>
                  <td class="px-3 py-2 font-mono text-gray-400">{{ r.total }} 条</td>
                  <td class="px-3 py-2 font-mono text-[11px]" :style="`color: ${fpColor(r.fp_rate_pct)}`">
                    {{ r.fp_rate_pct !== undefined ? r.fp_rate_pct + '%' : '未判定' }}
                  </td>
                </tr>
              </tbody>
            </table>
            <div v-if="!q.by_source.length" class="py-6 text-center text-gray-700 text-xs">无数据</div>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { RefreshCw, Loader2, Info, ChevronDown, SlidersHorizontal } from 'lucide-vue-next'
import {
  alertApi, metricLabel, type AlertQuality, type ThresholdSuggestion,
} from '../../api/alert'
import { instanceApi } from '../../api/instance'

const windows = [
  { days: 7, label: '7 天' },
  { days: 30, label: '30 天' },
  { days: 90, label: '90 天' },
]

const windowDays = ref(30)
const instanceId = ref(0)
const instances = ref<any[]>([])
const q = ref<AlertQuality | null>(null)
const loading = ref(false)
const error = ref('')
const showNotes = ref(false)
const applying = ref<number | null>(null)

// ── 格式化 ──
const fmtNum = (v?: number | null) => {
  if (v === null || v === undefined) return '—'
  if (Math.abs(v) >= 1000) return v.toFixed(0)
  if (Math.abs(v) >= 10) return v.toFixed(1)
  return v.toFixed(2)
}

/** 秒 → 人类可读。None 一律返回「—」，绝不把缺样本画成 0s。 */
const fmtDur = (s?: number | null) => {
  if (s === null || s === undefined) return '—'
  if (s < 60) return `${Math.round(s)}s`
  if (s < 3600) {
    const m = Math.floor(s / 60)
    const r = Math.round(s % 60)
    return r ? `${m}m${r}s` : `${m}m`
  }
  const h = Math.floor(s / 3600)
  const m = Math.round((s % 3600) / 60)
  return m ? `${h}h${m}m` : `${h}h`
}

const fpColor = (pct?: number) => {
  if (pct === undefined || pct === null) return '#4b5563'
  if (pct >= 50) return '#FF4757'
  if (pct >= 20) return '#ffc107'
  return '#00D9A5'
}

const levelStyle = (lv: string) => ({
  critical: 'background: rgba(255,71,87,0.15); color: #FF4757',
  warning: 'background: rgba(255,193,7,0.15); color: #ffc107',
  info: 'background: rgba(30,144,255,0.15); color: #60a5fa',
}[lv] ?? 'background: rgba(255,255,255,0.06); color: #9ca3af')

const levelText = (lv: string) => ({ critical: '严重', warning: '警告', info: '提示' }[lv] ?? lv)
const sourceText = (s: string) => ({ rule: '阈值规则', baseline: '动态基线', topology: '集群合并' }[s] ?? s)

// ── KPI ──
const kpiCard = (label: string, block: any, color: string, bg: string, border: string) => {
  if (!block) return { label, value: '—', unit: '', sub: '无数据', color: '#4b5563', bg, border }
  if (block.insufficient && !block.samples) {
    return { label, value: '样本不足', unit: '', sub: `0 / ${q.value?.total_events ?? 0} 条可计算`, color: '#4b5563', bg, border }
  }
  return {
    label,
    value: block.p50_seconds !== undefined ? fmtDur(block.p50_seconds) : '—',
    unit: '',
    sub: `${block.samples} 条样本 · 覆盖 ${block.coverage_pct ?? 0}%`
      + (block.insufficient ? ' · 样本不足' : ''),
    color, bg, border,
  }
}

const kpis = computed(() => {
  const v = q.value
  if (!v) return []
  return [
    kpiCard('检出时延 P50', v.detect_lag, '#60a5fa', 'rgba(30,144,255,0.08)', 'rgba(30,144,255,0.2)'),
    kpiCard('确认时延 P50', v.ack_latency, '#ffc107', 'rgba(255,193,7,0.08)', 'rgba(255,193,7,0.2)'),
    kpiCard('恢复时延 P50', v.recover_latency, '#00D9A5', 'rgba(0,217,165,0.08)', 'rgba(0,217,165,0.2)'),
    {
      label: '误报率',
      value: v.fp_summary.fp_rate_pct !== undefined ? `${v.fp_summary.fp_rate_pct}%` : '未判定',
      unit: '',
      sub: `${v.fp_summary.false_positive} 误报 / ${v.fp_summary.judged} 已判定 · 未判 ${v.fp_summary.unjudged}`,
      color: fpColor(v.fp_summary.fp_rate_pct),
      bg: 'rgba(255,71,87,0.08)',
      border: 'rgba(255,71,87,0.2)',
    },
  ]
})

// ── 趋势图 ──
const maxDaily = computed(() => Math.max(1, ...(q.value?.daily.map(d => d.total) ?? [1])))
const barHeight = (d: { total: number }) => (d.total ? Math.max(4, (d.total / maxDaily.value) * 100) : 1)
const fpRatio = (d: { total: number; false_positive: number }) =>
  d.total ? (d.false_positive / d.total) * 100 : 0

/** 柱子多时只在首/中/尾打日期，避免 x 轴糊成一条线 */
const showAxisLabel = (idx: number) => {
  const n = q.value?.daily.length ?? 0
  if (n <= 10) return true
  return idx === 0 || idx === Math.floor(n / 2) || idx === n - 1
}

// ── 交互 ──
const load = async () => {
  loading.value = true
  error.value = ''
  try {
    const params: { window_days: number; instance_id?: number } = { window_days: windowDays.value }
    if (instanceId.value) params.instance_id = instanceId.value
    // interceptor 已解包 response.data，这里拿到的就是 AlertQuality 本身
    const res: any = await alertApi.getQuality(params)
    q.value = res as AlertQuality
  } catch (e: any) {
    error.value = '加载质量看板失败：' + (e?.detail || e?.message || e)
  } finally {
    loading.value = false
  }
}

const setWindow = (days: number) => {
  if (windowDays.value === days) return
  windowDays.value = days
  load()
}

const applyThreshold = async (s: ThresholdSuggestion) => {
  applying.value = s.rule_id
  try {
    await alertApi.updateRule(s.rule_id, { threshold: s.suggested_threshold })
    await load()
  } catch (e: any) {
    error.value = '应用阈值失败：' + (e?.detail || e?.message || e)
  } finally {
    applying.value = null
  }
}

onMounted(async () => {
  try {
    const res: any = await instanceApi.list()
    instances.value = Array.isArray(res) ? res : (res?.data ?? [])
  } catch (e) { console.error('加载实例失败', e) }
  await load()
})
</script>
