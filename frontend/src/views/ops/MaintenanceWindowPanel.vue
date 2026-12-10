<template>
  <div>
    <!-- 说明 + 操作 -->
    <div class="flex items-start gap-2 mb-3 flex-wrap">
      <p class="text-[11px] text-gray-500 leading-relaxed max-w-[560px]">
        窗口内不推送告警，<span class="text-gray-300">事件仍然落库</span>（事后可复盘）；
        <span class="text-amber-400">critical 默认不压</span>，要连它一起压必须在级别里显式勾选。
        窗口结束后仍在 firing 的告警会补发一次。
      </p>
      <div class="ml-auto flex items-center gap-2">
        <button @click="loadAll" :disabled="loading"
          class="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white"
          style="border: 1px solid rgba(255,255,255,0.08)">
          <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
        </button>
        <button v-if="canCreate" @click="openCreate"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-white"
          style="background: #1E90FF">
          <Plus class="w-3.5 h-3.5" /> 新建窗口
        </button>
      </div>
    </div>

    <div v-if="error" class="rounded-xl p-3 mb-3 text-xs"
      style="background: rgba(255,71,87,0.06); border: 1px solid rgba(255,71,87,0.2); color: #FF4757">
      {{ error }}
    </div>

    <div v-if="loading && !items.length" class="flex items-center justify-center h-40">
      <Loader2 class="w-5 h-5 text-primary animate-spin" />
    </div>

    <div v-else-if="!items.length" class="flex flex-col items-center justify-center py-14 text-gray-700 text-xs">
      <CalendarOff class="w-8 h-8 mb-2 opacity-20" />
      <p>还没有维护窗口</p>
      <p class="text-[11px] mt-1">计划内的升级 / 迁库 / 切换前先建一个，避免告警把值班人吵醒</p>
    </div>

    <!-- 窗口卡片 -->
    <div v-else class="space-y-2">
      <div v-for="w in items" :key="w.id" class="rounded-xl px-3 py-2.5"
        :style="cardStyle(w)">
        <div class="flex items-start gap-3">
          <span class="px-2 py-0.5 rounded text-[10px] font-bold shrink-0 mt-0.5"
            :style="stateStyle(w.state)">{{ stateText(w.state) }}</span>

          <div class="flex-1 min-w-0">
            <div class="flex items-center gap-2 flex-wrap">
              <p class="text-sm text-gray-200 truncate">{{ w.name }}</p>
              <span class="px-1.5 py-0.5 rounded text-[10px] text-gray-500"
                style="background: rgba(255,255,255,0.05)">{{ w.recurrence_label }}</span>
              <span v-if="!w.enabled" class="text-[10px] text-gray-600">已停用</span>
            </div>
            <p class="text-[11px] text-gray-500 mt-0.5">{{ w.scope_label }}</p>
            <p class="text-[11px] text-gray-600 font-mono mt-0.5">{{ timeText(w) }}</p>
            <p v-if="w.reason" class="text-[11px] text-gray-600 mt-0.5 truncate">理由：{{ w.reason }}</p>
          </div>

          <div class="flex items-center gap-1 shrink-0">
            <button v-if="w.state === 'active' && w.can_manage" @click="endWindow(w)"
              class="text-[11px] px-2 py-1 rounded text-amber-400 hover:bg-amber-400/10">提前结束</button>
            <button v-if="w.can_manage" @click="openEdit(w)"
              class="text-[11px] px-2 py-1 rounded text-gray-400 hover:bg-white/10">编辑</button>
            <button v-if="w.can_manage" @click="removeWindow(w)"
              class="text-[11px] px-2 py-1 rounded text-red-400 hover:bg-red-400/10">删除</button>
            <span v-if="!w.can_manage" class="text-[10px] text-gray-700">只读</span>
          </div>
        </div>
      </div>
    </div>

    <!-- 创建 / 编辑 -->
    <div v-if="modal.open" class="fixed inset-0 z-50 flex items-start justify-center pt-16 pb-8 overflow-y-auto"
      style="background: rgba(0,0,0,0.6)" @click.self="modal.open = false">
      <div class="w-[720px] max-w-[94vw] rounded-xl overflow-hidden"
        style="background: #0d1117; border: 1px solid rgba(255,255,255,0.1)">
        <div class="px-4 py-3 flex items-center justify-between"
          style="border-bottom: 1px solid rgba(255,255,255,0.07)">
          <p class="text-sm text-white">{{ modal.id ? '编辑维护窗口' : '新建维护窗口' }}</p>
          <button @click="modal.open = false" class="text-gray-500 hover:text-white text-xs">关闭</button>
        </div>

        <div class="px-4 py-3 space-y-3">
          <div class="grid grid-cols-2 gap-3">
            <div>
              <label class="block text-[11px] text-gray-500 mb-1">名称 *</label>
              <input v-model="form.name" placeholder="如：MySQL 8.0 升级"
                class="w-full px-2.5 py-1.5 text-xs rounded-lg text-gray-200 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
            </div>
            <div>
              <label class="block text-[11px] text-gray-500 mb-1">变更单 / 理由</label>
              <input v-model="form.reason" placeholder="如：CHG-20261210-01"
                class="w-full px-2.5 py-1.5 text-xs rounded-lg text-gray-200 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
            </div>
          </div>

          <!-- 实例范围 -->
          <div>
            <div class="flex items-center gap-3 mb-1">
              <label class="text-[11px] text-gray-500">作用实例</label>
              <label class="flex items-center gap-1 text-[11px] text-gray-400 cursor-pointer">
                <input type="checkbox" v-model="form.allInstances" class="accent-blue-500" />
                全部实例<span v-if="!isAdmin" class="text-gray-600">（需管理员）</span>
              </label>
            </div>
            <div v-if="!form.allInstances" class="flex flex-wrap gap-1.5 max-h-28 overflow-y-auto p-2 rounded-lg"
              style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
              <label v-for="i in instances" :key="i.id"
                class="flex items-center gap-1 px-2 py-0.5 rounded text-[11px] cursor-pointer"
                :style="form.instance_ids.includes(i.id)
                  ? 'background: rgba(30,144,255,0.18); color: #93c5fd'
                  : 'background: rgba(255,255,255,0.04); color: #9ca3af'">
                <input type="checkbox" :value="i.id" v-model="form.instance_ids" class="hidden" />
                {{ i.name }}
              </label>
              <span v-if="!instances.length" class="text-[11px] text-gray-600">没有可选的实例</span>
            </div>
          </div>

          <!-- 指标范围 -->
          <div>
            <div class="flex items-center gap-3 mb-1">
              <label class="text-[11px] text-gray-500">静默指标</label>
              <label class="flex items-center gap-1 text-[11px] text-gray-400 cursor-pointer">
                <input type="checkbox" v-model="form.allMetrics" class="accent-blue-500" /> 全部指标
              </label>
            </div>
            <div v-if="!form.allMetrics" class="flex flex-wrap gap-1.5">
              <label v-for="m in metricOptions" :key="m.key"
                class="px-2 py-0.5 rounded text-[11px] cursor-pointer"
                :style="form.metrics.includes(m.key)
                  ? 'background: rgba(30,144,255,0.18); color: #93c5fd'
                  : 'background: rgba(255,255,255,0.04); color: #9ca3af'">
                <input type="checkbox" :value="m.key" v-model="form.metrics" class="hidden" />
                {{ m.label }}
              </label>
            </div>
          </div>

          <!-- 级别 -->
          <div>
            <label class="block text-[11px] text-gray-500 mb-1">静默级别</label>
            <div class="flex items-center gap-2">
              <label v-for="lv in levelOptions" :key="lv.key"
                class="px-2 py-0.5 rounded text-[11px] cursor-pointer"
                :style="form.levels.includes(lv.key)
                  ? `background: ${lv.bg}; color: ${lv.color}`
                  : 'background: rgba(255,255,255,0.04); color: #6b7280'">
                <input type="checkbox" :value="lv.key" v-model="form.levels" class="hidden" />
                {{ lv.label }}
              </label>
            </div>
            <p v-if="form.levels.includes('critical')" class="text-[10px] text-red-400 mt-1">
              已勾选 critical：维护期间真出严重故障也不会通知任何人，确认这是你要的。
            </p>
          </div>

          <!-- 时间 -->
          <div class="grid grid-cols-2 gap-3">
            <div>
              <label class="block text-[11px] text-gray-500 mb-1">开始 *</label>
              <input type="datetime-local" v-model="form.start_at"
                class="w-full px-2.5 py-1.5 text-xs rounded-lg text-gray-200 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
            </div>
            <div>
              <label class="block text-[11px] text-gray-500 mb-1">结束 *</label>
              <input type="datetime-local" v-model="form.end_at"
                class="w-full px-2.5 py-1.5 text-xs rounded-lg text-gray-200 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
            </div>
          </div>

          <!-- 重复 -->
          <div class="grid grid-cols-3 gap-3">
            <div>
              <label class="block text-[11px] text-gray-500 mb-1">重复</label>
              <select v-model="form.recurrence"
                class="w-full px-2.5 py-1.5 text-xs rounded-lg text-gray-200 focus:outline-none appearance-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
                <option value="none" style="background: #1a2744">单次</option>
                <option value="daily" style="background: #1a2744">每天</option>
                <option value="weekly" style="background: #1a2744">每周</option>
              </select>
            </div>
            <div v-if="form.recurrence === 'weekly'">
              <label class="block text-[11px] text-gray-500 mb-1">星期</label>
              <select v-model.number="form.recur_weekday"
                class="w-full px-2.5 py-1.5 text-xs rounded-lg text-gray-200 focus:outline-none appearance-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
                <option v-for="d in weekdayOptions" :key="d.value" :value="d.value"
                  style="background: #1a2744">{{ d.label }}</option>
              </select>
            </div>
            <div v-if="form.recurrence !== 'none'">
              <label class="block text-[11px] text-gray-500 mb-1">截止日期（含）</label>
              <input type="date" v-model="form.recur_until"
                class="w-full px-2.5 py-1.5 text-xs rounded-lg text-gray-200 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
            </div>
          </div>
          <p v-if="form.recurrence !== 'none'" class="text-[10px] text-gray-600">
            重复窗口沿用上面的时刻与时长，<span class="text-amber-500">不允许跨零点</span>
            （跨零点的「每天 23:00-01:00」等于全天静默）。留空截止日期表示长期生效。
          </p>

          <div v-if="modal.error" class="text-[11px] text-red-400">{{ modal.error }}</div>
        </div>

        <div class="px-4 py-3 flex items-center justify-end gap-2"
          style="border-top: 1px solid rgba(255,255,255,0.07)">
          <button @click="modal.open = false" class="px-3 py-1.5 text-xs rounded-lg text-gray-400 hover:text-white"
            style="border: 1px solid rgba(255,255,255,0.08)">取消</button>
          <button @click="save" :disabled="saving"
            class="px-3 py-1.5 text-xs rounded-lg text-white disabled:opacity-50"
            style="background: #1E90FF">
            {{ saving ? '保存中…' : (modal.id ? '保存' : '创建') }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted } from 'vue'
import { Loader2, Plus, RefreshCw, CalendarOff } from 'lucide-vue-next'
import { METRIC_OPTIONS } from '../../api/alert'
import { instanceApi } from '../../api/instance'
import {
  maintenanceApi, WEEKDAY_OPTIONS,
  type MaintenanceWindow, type WindowState, type Recurrence,
} from '../../api/maintenance'

const emit = defineEmits<{ (e: 'changed'): void }>()

const items = ref<MaintenanceWindow[]>([])
const instances = ref<any[]>([])
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const isAdmin = ref(false)

const metricOptions = METRIC_OPTIONS

const levelOptions = [
  { key: 'critical', label: 'critical', color: '#FF4757', bg: 'rgba(255,71,87,0.18)' },
  { key: 'warning', label: 'warning', color: '#ffc107', bg: 'rgba(255,193,7,0.18)' },
  { key: 'info', label: 'info', color: '#60a5fa', bg: 'rgba(30,144,255,0.18)' },
]

const weekdayOptions = WEEKDAY_OPTIONS

const canCreate = computed(() => isAdmin.value || instances.value.length > 0)

// ── 展示 ──
const stateText = (s: WindowState) => ({
  active: '静默中', pending: '未开始', expired: '已结束', disabled: '已停用',
}[s] ?? s)

const stateStyle = (s: WindowState) => ({
  active: 'background: rgba(255,193,7,0.18); color: #ffc107',
  pending: 'background: rgba(30,144,255,0.16); color: #60a5fa',
  expired: 'background: rgba(255,255,255,0.06); color: #6b7280',
  disabled: 'background: rgba(255,255,255,0.04); color: #4b5563',
}[s] ?? 'background: rgba(255,255,255,0.06); color: #9ca3af')

const cardStyle = (w: MaintenanceWindow) => {
  const bar = { active: '#ffc107', pending: '#1E90FF', expired: 'rgba(255,255,255,0.1)', disabled: 'rgba(255,255,255,0.06)' }[w.state]
  return {
    background: w.state === 'active' ? 'rgba(255,193,7,0.05)' : '#0d1117',
    border: '1px solid rgba(255,255,255,0.07)',
    borderLeft: `3px solid ${bar}`,
    opacity: w.state === 'disabled' ? 0.6 : 1,
  }
}

const fmt = (s?: string | null) => {
  if (!s) return '—'
  return s.replace('T', ' ').slice(0, 16)
}

/**
 * 时间文案分三种情况写清楚：进行中给「到几点结束」，未开始给「什么时候开始」，
 * 重复窗口额外标明下一次 —— 只显示 start~end 会让人以为是单次。
 */
const timeText = (w: MaintenanceWindow) => {
  if (w.state === 'active') {
    return `进行中 · ${fmt(w.current_start)} → ${fmt(w.current_end)}`
  }
  if (w.state === 'pending' && w.next_start) {
    return `未开始 · 将于 ${fmt(w.next_start)} 生效`
  }
  if (w.state === 'expired') {
    return `已结束 · ${fmt(w.start_at)} → ${fmt(w.end_at)}`
  }
  if (w.recurrence !== 'none') {
    const until = w.recur_until ? `（截止 ${w.recur_until}）` : ''
    return `${fmt(w.start_at)} 起每${w.recurrence === 'daily' ? '天' : '周'} ${fmt(w.start_at).slice(11)}-${fmt(w.end_at).slice(11)}${until}`
  }
  return `${fmt(w.start_at)} → ${fmt(w.end_at)}`
}

// ── 表单 ──
const form = reactive({
  name: '',
  reason: '',
  allInstances: true,
  instance_ids: [] as number[],
  allMetrics: true,
  metrics: [] as string[],
  levels: ['warning', 'info'] as string[],
  start_at: '',
  end_at: '',
  recurrence: 'none' as Recurrence,
  recur_weekday: 0,
  recur_until: '',
  enabled: true,
})

const modal = reactive({ open: false, id: 0, error: '' })

/** datetime-local 需要的本地格式（不能用 toISOString：那是 UTC，会整体-8h） */
const toLocalInput = (d: Date) => {
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`
}

const resetForm = () => {
  const now = new Date()
  const start = new Date(now.getTime() + 5 * 60 * 1000)
  start.setSeconds(0, 0)
  const end = new Date(start.getTime() + 2 * 3600 * 1000)
  Object.assign(form, {
    name: '', reason: '', allInstances: true, instance_ids: [],
    allMetrics: true, metrics: [], levels: ['warning', 'info'],
    start_at: toLocalInput(start), end_at: toLocalInput(end),
    recurrence: 'none', recur_weekday: 0, recur_until: '', enabled: true,
  })
}

const openCreate = () => {
  resetForm()
  modal.id = 0
  modal.error = ''
  modal.open = true
}

const openEdit = (w: MaintenanceWindow) => {
  Object.assign(form, {
    name: w.name,
    reason: w.reason || '',
    allInstances: w.instance_ids.length === 0,
    instance_ids: [...w.instance_ids],
    allMetrics: w.metrics.length === 0,
    metrics: [...w.metrics],
    levels: [...w.levels],
    start_at: (w.start_at || '').slice(0, 16),
    end_at: (w.end_at || '').slice(0, 16),
    recurrence: w.recurrence,
    recur_weekday: w.recur_weekday ?? 0,
    recur_until: w.recur_until || '',
    enabled: w.enabled,
  })
  modal.id = w.id
  modal.error = ''
  modal.open = true
}

const validate = (): string => {
  if (!form.name.trim()) return '请填写窗口名称'
  if (!form.start_at || !form.end_at) return '请填写开始与结束时间'
  if (new Date(form.end_at) <= new Date(form.start_at)) return '结束时间必须晚于开始时间'
  if (form.recurrence !== 'none' && form.end_at.slice(11) <= form.start_at.slice(11)) {
    return '重复窗口不允许跨零点（结束时刻必须晚于开始时刻）'
  }
  if (form.recurrence === 'weekly' && form.recur_weekday === null) return '每周重复必须选择星期'
  if (!form.allInstances && !form.instance_ids.length) return '请至少选择一个实例，或勾选「全部实例」'
  if (!form.allMetrics && !form.metrics.length) return '请至少选择一个指标，或勾选「全部指标」'
  if (!form.levels.length) return '请至少选择一个静默级别'
  return ''
}

const save = async () => {
  const err = validate()
  if (err) { modal.error = err; return }
  modal.error = ''
  saving.value = true
  const payload = {
    name: form.name.trim(),
    reason: form.reason.trim() || null,
    instance_ids: form.allInstances ? [] : [...form.instance_ids],
    metrics: form.allMetrics ? [] : [...form.metrics],
    levels: [...form.levels],
    start_at: form.start_at,
    end_at: form.end_at,
    recurrence: form.recurrence,
    recur_weekday: form.recurrence === 'weekly' ? form.recur_weekday : null,
    recur_until: form.recurrence === 'none' ? null : (form.recur_until || null),
    enabled: form.enabled,
  }
  try {
    if (modal.id) await maintenanceApi.update(modal.id, payload)
    else await maintenanceApi.create(payload)
    modal.open = false
    await loadAll()
    emit('changed')
  } catch (e: any) {
    // 后端把「跨零点 / 时间反了」这类校验放在服务端，报错要原样显示，
    // 不要在前端吞成「保存失败」—— 用户看不出哪里不对
    modal.error = e?.detail || e?.message || '保存失败'
  } finally {
    saving.value = false
  }
}

const endWindow = async (w: MaintenanceWindow) => {
  const tip = w.recurrence === 'none'
    ? `提前结束「${w.name}」？窗口立即失效，之后的条件恢复不会再被静默。`
    : `「${w.name}」是重复窗口，提前结束会**停用**它（未来所有场次不再生效）。`
  if (!confirm(tip)) return
  try {
    const res: any = await maintenanceApi.end(w.id)
    await loadAll()
    emit('changed')
    if (res?.message) console.info(res.message)
  } catch (e: any) {
    error.value = '结束失败：' + (e?.detail || e?.message || e)
  }
}

const removeWindow = async (w: MaintenanceWindow) => {
  if (!confirm(`删除维护窗口「${w.name}」？已产生的历史告警保留当时的窗口名快照。`)) return
  try {
    await maintenanceApi.remove(w.id)
    await loadAll()
    emit('changed')
  } catch (e: any) {
    error.value = '删除失败：' + (e?.detail || e?.message || e)
  }
}

const loadAll = async () => {
  loading.value = true
  error.value = ''
  try {
    const res: any = await maintenanceApi.list()
    items.value = Array.isArray(res) ? res : (res?.data ?? [])
    isAdmin.value = items.value.some(w => w.can_manage) || isAdmin.value
    if (!instances.value.length) {
      const r: any = await instanceApi.list()
      instances.value = Array.isArray(r) ? r : (r?.data ?? [])
    }
  } catch (e: any) {
    error.value = '加载失败：' + (e?.detail || e?.message || e)
  } finally {
    loading.value = false
  }
}

onMounted(loadAll)
defineExpose({ loadAll })
</script>
