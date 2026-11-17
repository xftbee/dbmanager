<template>
  <div class="p-5 space-y-4" style="color:#c9d1d9">
    <!-- 头部 -->
    <div class="flex items-start justify-between gap-4 flex-wrap">
      <div>
        <h1 class="text-lg font-semibold text-white">SLO 错误预算</h1>
        <p class="text-[11px] text-gray-500 mt-1 leading-relaxed max-w-3xl">
          告警回答「现在有没有超阈值」，SLO 回答「这个月还剩多少可靠性预算」。
          燃烧率 = 当前错误率 ÷ 错误预算率，1x 表示按此速度正好在窗口末尾用完预算；
          长窗口与短窗口<b class="text-gray-300">同时</b>超阈值才告警，避免瞬时抖动叫人起床。
        </p>
      </div>
      <div class="flex items-center gap-2">
        <button
          class="px-3 py-1.5 text-xs rounded-lg transition"
          style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1)"
          @click="load" :disabled="loading">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
        <button v-if="isAdmin"
          class="px-3 py-1.5 text-xs rounded-lg font-medium transition"
          style="background:#1f6feb; color:#fff"
          @click="openCreate">
          + 新建目标
        </button>
      </div>
    </div>

    <!-- 概览 -->
    <div class="grid grid-cols-2 md:grid-cols-4 gap-3">
      <div v-for="k in kpis" :key="k.label" class="rounded-xl p-3"
        style="background:#0d1117; border:1px solid rgba(255,255,255,0.07)">
        <div class="text-[10px] text-gray-500">{{ k.label }}</div>
        <div class="text-xl font-semibold mt-1" :style="`color:${k.color}`">{{ k.value }}</div>
        <div class="text-[10px] text-gray-600 mt-0.5">{{ k.hint }}</div>
      </div>
    </div>

    <!-- 空态 -->
    <div v-if="!loading && !items.length" class="rounded-xl py-14 text-center"
      style="background:#0d1117; border:1px dashed rgba(255,255,255,0.12)">
      <p class="text-sm text-gray-400">还没有任何 SLO 目标</p>
      <p class="text-[11px] text-gray-600 mt-1">
        先给核心库定一条「可用性 99.9%」，之后每天的可靠性就有账可算了
      </p>
      <button v-if="isAdmin" class="mt-3 px-3 py-1.5 text-xs rounded-lg"
        style="background:#1f6feb; color:#fff" @click="openCreate">新建目标</button>
    </div>

    <!-- 目标卡片 -->
    <div class="grid grid-cols-1 xl:grid-cols-2 gap-3">
      <div v-for="s in items" :key="s.slo_id" class="rounded-xl overflow-hidden"
        style="background:#0d1117; border:1px solid rgba(255,255,255,0.07)">
        <div class="px-4 py-2.5 flex items-center justify-between gap-2"
          style="border-bottom:1px solid rgba(255,255,255,0.07)">
          <div class="flex items-center gap-2 min-w-0">
            <span class="text-[10px] px-1.5 py-0.5 rounded font-medium"
              :style="`color:${stateColor(s.state)}; background:${stateBg(s.state)}`">
              {{ stateText(s.state) }}
            </span>
            <span class="text-sm font-medium text-gray-200 truncate">
              {{ s.instance_name || ('实例 #' + s.instance_id) }}
            </span>
            <span class="text-[11px] text-gray-500">{{ s.sli_title }}</span>
          </div>
          <div class="flex items-center gap-2 shrink-0">
            <span class="text-[11px] text-gray-500">目标
              <b class="text-gray-300 font-mono">{{ s.target }}%</b>
            </span>
            <button v-if="isAdmin" class="text-[11px] text-gray-500 hover:text-blue-400"
              @click="openEdit(s)">改</button>
            <button v-if="isAdmin" class="text-[11px] text-gray-500 hover:text-red-400"
              @click="remove(s)">删</button>
          </div>
        </div>

        <div class="p-4 space-y-3">
          <!-- 核心数字 -->
          <div class="grid grid-cols-3 gap-3">
            <div>
              <div class="text-[10px] text-gray-500">当前 SLI</div>
              <div class="text-base font-mono font-semibold"
                :style="`color:${numColor(s)}`">
                {{ s.sli == null ? '—' : s.sli.toFixed(3) + '%' }}
              </div>
            </div>
            <div>
              <div class="text-[10px] text-gray-500">预算剩余</div>
              <div class="text-base font-mono font-semibold"
                :style="`color:${remainColor(s)}`">
                {{ s.budget_remaining_pct == null ? '—' : s.budget_remaining_pct.toFixed(1) + '%' }}
              </div>
            </div>
            <div>
              <div class="text-[10px] text-gray-500">1h 燃烧率</div>
              <div class="text-base font-mono font-semibold"
                :style="`color:${burnColor(s.burn_1h)}`">
                {{ s.burn_1h == null ? '—' : s.burn_1h.toFixed(1) + 'x' }}
              </div>
            </div>
          </div>

          <!-- 预算条 -->
          <div>
            <div class="h-1.5 rounded overflow-hidden" style="background:rgba(255,255,255,0.08)">
              <div class="h-full rounded transition-all duration-500"
                :style="`width:${remainWidth(s)}%; background:${remainColor(s)}`" />
            </div>
            <div class="text-[10px] text-gray-600 mt-1">{{ s.window_days }} 天窗口 ·
              {{ s.hours_to_exhaust ? ('按当前速度约 ' + s.hours_to_exhaust + ' 小时后耗尽') : '按当前速度不会耗尽' }}
            </div>
          </div>

          <!-- 多窗口 -->
          <table class="w-full text-[10px]">
            <thead>
              <tr class="text-gray-600">
                <th class="text-left font-normal pb-1">判定窗口</th>
                <th class="text-right font-normal pb-1">长窗口</th>
                <th class="text-right font-normal pb-1">短窗口</th>
                <th class="text-right font-normal pb-1">阈值</th>
                <th class="text-right font-normal pb-1">状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="t in s.tiers" :key="t.long + t.short" class="border-t"
                style="border-color:rgba(255,255,255,0.05)">
                <td class="py-1 text-gray-500">{{ t.long }} / {{ t.short }}</td>
                <td class="py-1 text-right font-mono"
                  :style="`color:${burnColor(t.burn_long)}`">
                  {{ t.burn_long == null ? '—' : t.burn_long.toFixed(1) + 'x' }}
                </td>
                <td class="py-1 text-right font-mono"
                  :style="`color:${burnColor(t.burn_short)}`">
                  {{ t.burn_short == null ? '—' : t.burn_short.toFixed(1) + 'x' }}
                </td>
                <td class="py-1 text-right font-mono text-gray-500">{{ t.threshold }}x</td>
                <td class="py-1 text-right">
                  <span :style="`color:${t.breached ? stateColor(t.level) : '#4b5563'}`">
                    {{ t.breached ? '已触发' : '正常' }}
                  </span>
                </td>
              </tr>
              <tr v-if="!s.tiers?.length">
                <td colspan="5" class="py-2 text-center text-gray-600">无时序数据</td>
              </tr>
            </tbody>
          </table>

          <p class="text-[11px] leading-relaxed"
            :style="`color:${s.state === 'healthy' ? '#6b7280' : stateColor(s.state)}`">
            {{ s.message }}
          </p>
        </div>
      </div>
    </div>

    <!-- 编辑弹窗 -->
    <div v-if="modal" class="fixed inset-0 z-50 flex items-center justify-center p-4"
      style="background:rgba(0,0,0,0.6)" @click.self="modal = false">
      <div class="w-full max-w-md rounded-xl overflow-hidden"
        style="background:#0d1117; border:1px solid rgba(255,255,255,0.1)">
        <div class="px-4 py-3 text-sm font-semibold text-gray-200"
          style="border-bottom:1px solid rgba(255,255,255,0.07)">
          {{ form.id ? '修改 SLO 目标' : '新建 SLO 目标' }}
        </div>
        <div class="p-4 space-y-3 text-xs">
          <label class="block">
            <span class="text-gray-500">实例</span>
            <select v-model.number="form.instance_id" :disabled="!!form.id"
              class="mt-1 w-full px-2.5 py-1.5 rounded-lg outline-none"
              style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9">
              <option v-for="i in instances" :key="i.id" :value="i.id">
                {{ i.name }}（{{ i.db_type }} · {{ i.host }}）
              </option>
            </select>
          </label>

          <label class="block">
            <span class="text-gray-500">SLI 类型</span>
            <select v-model="form.sli_type" :disabled="!!form.id"
              class="mt-1 w-full px-2.5 py-1.5 rounded-lg outline-none"
              style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9">
              <option v-for="t in sliTypes" :key="t.key" :value="t.key">{{ t.title }}</option>
            </select>
            <span class="block mt-1 text-[10px] text-gray-600 leading-relaxed">
              {{ sliTypes.find(t => t.key === form.sli_type)?.desc }}
            </span>
          </label>

          <div class="grid grid-cols-2 gap-3">
            <label class="block">
              <span class="text-gray-500">目标（%）</span>
              <input v-model.number="form.target" type="number" step="0.01" min="0.01" max="99.999"
                class="mt-1 w-full px-2.5 py-1.5 rounded-lg outline-none font-mono"
                style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9">
            </label>
            <label class="block">
              <span class="text-gray-500">统计窗口（天）</span>
              <input v-model.number="form.window_days" type="number" min="1" max="90"
                class="mt-1 w-full px-2.5 py-1.5 rounded-lg outline-none font-mono"
                style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9">
            </label>
          </div>

          <p v-if="err" class="text-[11px] text-red-400">{{ err }}</p>
        </div>
        <div class="px-4 py-3 flex justify-end gap-2"
          style="border-top:1px solid rgba(255,255,255,0.07)">
          <button class="px-3 py-1.5 text-xs rounded-lg"
            style="background:rgba(255,255,255,0.06)" @click="modal = false">取消</button>
          <button class="px-3 py-1.5 text-xs rounded-lg font-medium"
            style="background:#1f6feb; color:#fff" :disabled="saving" @click="save">
            {{ saving ? '保存中…' : '保存' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { sloApi, type SliType, type SloStatus } from '../../api/slo'
import { instanceApi } from '../../api/instance'
import { useAuthStore } from '../../stores/auth'

const auth = useAuthStore()
const isAdmin = computed(() => auth.isAdmin)

const items = ref<SloStatus[]>([])
const sliTypes = ref<SliType[]>([])
const instances = ref<any[]>([])
const loading = ref(false)
const saving = ref(false)
const modal = ref(false)
const err = ref('')

const form = ref<{ id?: number; instance_id: number; sli_type: string; target: number; window_days: number }>({
  instance_id: 0,
  sli_type: 'availability',
  target: 99.9,
  window_days: 30,
})

const kpis = computed(() => {
  const total = items.value.length
  const bad = items.value.filter(i => ['critical', 'exhausted', 'warning'].includes(i.state)).length
  const healthy = items.value.filter(i => i.state === 'healthy').length
  const others = items.value.filter(i => i.state === 'no_data' || i.state === 'error').length
  return [
    { label: '目标数', value: total, color: '#c9d1d9', hint: '每个实例 × SLI 一条' },
    { label: '预算受威胁', value: bad, color: bad ? '#ff4d4f' : '#3ddc84', hint: 'critical / exhausted / warning' },
    { label: '健康', value: healthy, color: healthy ? '#3ddc84' : '#6b7280', hint: '燃烧率全部正常' },
    { label: '无法判定', value: others, color: others ? '#f0b429' : '#6b7280', hint: '无采集数据 / 计算失败' },
  ]
})

function stateColor(s?: string) {
  return s === 'critical' || s === 'exhausted' || s === 'error' ? '#ff4d4f'
    : s === 'warning' ? '#f0b429'
    : s === 'info' ? '#7db8ff'
    : s === 'no_data' ? '#8b949e'
    : '#3ddc84'
}
function stateBg(s?: string) {
  return s === 'critical' || s === 'exhausted' || s === 'error' ? 'rgba(255,77,79,0.14)'
    : s === 'warning' ? 'rgba(240,180,41,0.14)'
    : s === 'info' ? 'rgba(125,184,255,0.14)'
    : s === 'no_data' ? 'rgba(139,148,158,0.14)'
    : 'rgba(61,220,132,0.14)'
}
function stateText(s?: string) {
  return ({ healthy: '健康', info: '关注', warning: '预警', critical: '告警',
            exhausted: '预算耗尽', no_data: '无数据', error: '计算失败' } as Record<string, string>)[s || ''] || s
}
function numColor(s: SloStatus) {
  if (s.sli == null) return '#8b949e'
  return s.sli >= s.target ? '#3ddc84' : '#ff4d4f'
}
function remainColor(s: SloStatus) {
  const r = s.budget_remaining_pct
  if (r == null) return '#8b949e'
  return r <= 0 ? '#ff4d4f' : r < 25 ? '#f0b429' : '#3ddc84'
}
function remainWidth(s: SloStatus) {
  const r = s.budget_remaining_pct
  if (r == null) return 0
  return Math.max(0, Math.min(100, r))
}
function burnColor(v?: number | null) {
  if (v == null) return '#8b949e'
  if (v >= 14.4) return '#ff4d4f'
  if (v >= 6) return '#f0b429'
  if (v >= 1) return '#7db8ff'
  return '#3ddc84'
}

async function load() {
  loading.value = true
  try {
    const res = await sloApi.list(true)
    items.value = res?.items || []
  } catch (e: any) {
    err.value = e?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

async function loadBasics() {
  try {
    const [t, i] = await Promise.all([sloApi.sliTypes(), instanceApi.list()])
    sliTypes.value = (t as any)?.items || []
    instances.value = Array.isArray(i) ? i : ((i as any)?.data ?? [])
  } catch { /* 基础数据失败不阻塞主列表 */ }
}

function openCreate() {
  err.value = ''
  form.value = {
    instance_id: instances.value[0]?.id ?? 0,
    sli_type: 'availability',
    target: 99.9,
    window_days: 30,
  }
  modal.value = true
}

function openEdit(s: SloStatus) {
  err.value = ''
  form.value = {
    id: s.slo_id,
    instance_id: s.instance_id,
    sli_type: s.sli_type,
    target: s.target,
    window_days: s.window_days,
  }
  modal.value = true
}

async function save() {
  err.value = ''
  if (!form.value.instance_id) { err.value = '请选择实例'; return }
  if (!(form.value.target > 0 && form.value.target < 100)) {
    err.value = '目标必须在 (0, 100) 之间，如 99.9'
    return
  }
  saving.value = true
  try {
    await sloApi.upsert({
      instance_id: form.value.instance_id,
      sli_type: form.value.sli_type,
      target: form.value.target,
      window_days: form.value.window_days,
    })
    modal.value = false
    await load()
  } catch (e: any) {
    err.value = e?.response?.data?.detail || e?.message || '保存失败'
  } finally {
    saving.value = false
  }
}

async function remove(s: SloStatus) {
  if (!confirm(`确认删除「${s.instance_name || s.instance_id} · ${s.sli_title}」这条 SLO 目标？`)) return
  try {
    await sloApi.remove(s.slo_id)
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || e?.message || '删除失败')
  }
}

onMounted(async () => {
  await loadBasics()
  await load()
})
</script>
