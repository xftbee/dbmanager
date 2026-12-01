<template>
  <div class="p-5 space-y-4" style="color:#c9d1d9">
    <!-- 头部 -->
    <div class="flex items-start justify-between gap-4 flex-wrap">
      <div>
        <h1 class="text-lg font-semibold text-white">审批策略</h1>
        <p class="text-[11px] text-gray-500 mt-1 leading-relaxed max-w-3xl">
          审批级数<b class="text-gray-400">取风险等级与环境两者的较大值</b>，不是相加 ——
          相加会让生产上的 SELECT 也要两级，审批人很快变成橡皮章。
          模板只决定「每级谁签、会签还是或签」；工单提交时会把计划<b class="text-gray-400">快照</b>下来，
          之后改模板不影响在途工单。
        </p>
      </div>
      <button class="px-3 py-1.5 text-xs rounded-lg transition"
        style="background:rgba(255,255,255,0.05); color:#c9d1d9; border:1px solid rgba(255,255,255,0.1)"
        @click="openCreate">
        + 新建模板
      </button>
    </div>

    <p v-if="error" class="text-[11px] rounded-lg px-3 py-2"
      style="background:rgba(248,81,73,0.08); border:1px solid rgba(248,81,73,0.25); color:#f85149">
      {{ error }}
    </p>
    <p v-if="notice" class="text-[11px] rounded-lg px-3 py-2"
      style="background:rgba(63,185,80,0.08); border:1px solid rgba(63,185,80,0.25); color:#3fb950">
      {{ notice }}
    </p>

    <!-- 级数矩阵 -->
    <div class="rounded-xl px-4 py-3" style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
      <div class="text-xs font-medium text-gray-200 mb-2">级数矩阵（风险 × 环境）</div>
      <div class="overflow-x-auto">
        <table class="text-[11px] w-full" style="border-collapse:separate; border-spacing:0">
          <thead>
            <tr class="text-gray-500">
              <th class="text-left font-normal py-1 pr-3">风险 \ 环境</th>
              <th v-for="e in policy?.envs || []" :key="e.value" class="text-center font-normal py-1 px-2">
                {{ e.label }}
                <div class="text-[10px] text-gray-600">{{ e.value }}</div>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in policy?.risks || []" :key="r.value">
              <td class="py-1 pr-3" :style="`color:${riskColor(r.value)}`">{{ r.value }}</td>
              <td v-for="e in policy?.envs || []" :key="e.value" class="text-center py-1 px-2">
                <button class="px-1.5 py-0.5 rounded transition"
                  :style="cellStyle(levelOf(r.value, e.value))"
                  @click="preview(r.value, e.value)">
                  {{ levelOf(r.value, e.value) }} 级
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="text-[10px] text-gray-600 mt-2">
        点任一格预览该组合的审批链。生产 / 预发上一切写操作都必须走工单，不接受直接执行。
      </p>
    </div>

    <!-- 预览 -->
    <div v-if="previewData" class="rounded-xl px-4 py-3"
      style="background:rgba(57,197,207,0.04); border:1px solid rgba(57,197,207,0.2)">
      <div class="flex items-center gap-2 flex-wrap text-xs">
        <span class="text-gray-200">预览</span>
        <span class="text-[10px] px-1.5 py-0.5 rounded"
          style="color:#39c5cf; background:rgba(57,197,207,0.12); border:1px solid rgba(57,197,207,0.3)">
          {{ previewData.env }} × {{ previewData.risk }}
        </span>
        <span class="text-gray-400">共 {{ previewData.required_levels }} 级</span>
        <span class="text-[10px] text-gray-600">
          （风险要 {{ previewData.by_risk }} 级 / 环境要 {{ previewData.by_env }} 级，取大）
        </span>
        <span class="flex-1"></span>
        <span class="text-[10px]" :style="previewData.template_id ? 'color:#3fb950' : 'color:#d29922'">
          {{ previewData.template_id ? `模板：${previewData.template_name}` : '无匹配模板，按管理员兜底' }}
        </span>
        <button class="text-[10px] text-gray-500 hover:text-gray-300" @click="previewData = null">关闭</button>
      </div>
      <div class="mt-2 space-y-1">
        <div v-for="lv in previewData.plan" :key="lv.level" class="flex items-center gap-2 text-[11px] flex-wrap">
          <span class="text-gray-500 w-8">第{{ lv.level }}级</span>
          <span class="text-[10px] px-1.5 rounded"
            :style="lv.mode === 'all'
              ? 'color:#a371f7; background:rgba(163,113,247,0.12)'
              : 'color:#39c5cf; background:rgba(57,197,207,0.12)'">
            {{ lv.mode === 'all' ? '会签（全员）' : '或签（任一）' }}
          </span>
          <span class="text-gray-400">
            {{ (lv.resolved && lv.resolved.length) ? `${lv.resolved.length} 人` : '无人可签' }}
          </span>
          <span v-if="lv.synthesized" class="text-[10px] text-yellow-600">系统兜底</span>
          <span v-if="lv.self_locked" class="text-[10px] text-red-500">仅申请人在名单，工单会卡住</span>
        </div>
      </div>
    </div>

    <!-- 模板列表 -->
    <div class="space-y-2">
      <div class="text-xs font-medium text-gray-200">模板（{{ templates.length }}）</div>
      <p v-if="!templates.length" class="text-[11px] text-gray-600 rounded-lg px-3 py-3"
        style="background:rgba(255,255,255,0.02); border:1px dashed rgba(255,255,255,0.1)">
        还没有模板。没有模板时按「管理员或签 1~3 级」兜底，
        同时系统会在工单里把兜底的级标记为「系统兜底」，避免误以为模板生效了。
      </p>
      <div v-for="t in templates" :key="t.id" class="rounded-xl px-4 py-3"
        style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
        <div class="flex items-start gap-2 flex-wrap">
          <span class="text-xs font-medium text-gray-200">{{ t.name }}</span>
          <span v-if="t.env" class="text-[10px] px-1.5 rounded" :style="envStyle(t.env)">{{ t.env }}</span>
          <span v-if="t.risk_level" class="text-[10px] px-1.5 rounded" :style="`color:${riskColor(t.risk_level)}; background:rgba(255,255,255,0.05)`">
            {{ t.risk_level }}
          </span>
          <span v-if="!t.env && !t.risk_level" class="text-[10px] text-gray-600">兜底（不限环境与风险）</span>
          <span v-if="!t.enabled" class="text-[10px] text-gray-600">已停用</span>
          <span class="flex-1"></span>
          <span class="text-[10px] text-gray-600">priority {{ t.priority }}</span>
          <button class="text-[10px] text-gray-500 hover:text-gray-300" @click="openEdit(t)">编辑</button>
          <button class="text-[10px] text-red-500/70 hover:text-red-400" @click="remove(t)">删除</button>
        </div>
        <div v-if="t.description" class="text-[10px] text-gray-600 mt-1">{{ t.description }}</div>
        <div class="mt-1.5 flex items-center gap-2 flex-wrap text-[11px]">
          <span v-for="lv in t.levels" :key="lv.level" class="flex items-center gap-1">
            <span class="text-gray-500">L{{ lv.level }}</span>
            <span class="text-[10px] px-1 rounded"
              :style="lv.mode === 'all'
                ? 'color:#a371f7; background:rgba(163,113,247,0.12)'
                : 'color:#39c5cf; background:rgba(57,197,207,0.12)'">
              {{ lv.mode === 'all' ? '会签' : '或签' }}
            </span>
            <span class="text-gray-400">
              {{ [...(lv.roles || []), ...(lv.user_ids || []).map(i => '#' + i)].join(' / ') || '未指定' }}
            </span>
          </span>
        </div>
      </div>
    </div>

    <!-- 编辑弹窗 -->
    <div v-if="editing" class="fixed inset-0 z-50 flex items-center justify-center p-4"
      style="background:rgba(0,0,0,0.6)" @click.self="editing = null">
      <div class="w-full max-w-2xl rounded-xl p-4 space-y-3 max-h-[85vh] overflow-y-auto"
        style="background:#161b22; border:1px solid rgba(255,255,255,0.12)">
        <div class="text-sm font-medium text-white">{{ editing.id ? '编辑模板' : '新建模板' }}</div>

        <div class="grid grid-cols-2 gap-3">
          <label class="text-[11px] text-gray-400">
            名称
            <input v-model="form.name" class="mt-1 w-full px-2 py-1.5 rounded text-xs"
              style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
          </label>
          <label class="text-[11px] text-gray-400">
            优先级（大的先命中）
            <input v-model.number="form.priority" type="number" class="mt-1 w-full px-2 py-1.5 rounded text-xs"
              style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
          </label>
          <label class="text-[11px] text-gray-400">
            环境（留空=不限）
            <select v-model="form.env" class="mt-1 w-full px-2 py-1.5 rounded text-xs"
              style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9">
              <option value="">不限</option>
              <option v-for="e in policy?.envs || []" :key="e.value" :value="e.value">{{ e.label }}</option>
            </select>
          </label>
          <label class="text-[11px] text-gray-400">
            风险（留空=不限）
            <select v-model="form.risk_level" class="mt-1 w-full px-2 py-1.5 rounded text-xs"
              style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9">
              <option value="">不限</option>
              <option v-for="r in policy?.risks || []" :key="r.value" :value="r.value">{{ r.value }}</option>
            </select>
          </label>
        </div>

        <label class="text-[11px] text-gray-400 block">
          说明
          <input v-model="form.description" class="mt-1 w-full px-2 py-1.5 rounded text-xs"
            style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
        </label>

        <div class="space-y-2">
          <div class="flex items-center justify-between">
            <span class="text-[11px] text-gray-400">审批级</span>
            <button class="text-[10px] text-gray-500 hover:text-gray-300"
              :disabled="form.levels.length >= 5" @click="addLevel">+ 加一级</button>
          </div>
          <div v-for="(lv, i) in form.levels" :key="i" class="rounded-lg px-2.5 py-2 space-y-1.5"
            style="background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.07)">
            <div class="flex items-center gap-2 text-[11px]">
              <span class="text-gray-500">第 {{ lv.level }} 级</span>
              <select v-model="lv.mode" class="px-1.5 py-1 rounded text-[11px]"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9">
                <option value="any">或签（任一）</option>
                <option value="all">会签（全员）</option>
              </select>
              <span class="flex-1"></span>
              <button class="text-[10px] text-red-500/70" @click="form.levels.splice(i, 1)">移除</button>
            </div>
            <div class="grid grid-cols-2 gap-2">
              <label class="text-[10px] text-gray-500">
                角色（逗号分隔）
                <input :value="(lv.roles || []).join(',')"
                  @input="lv.roles = splitCsv(($event.target as HTMLInputElement).value)"
                  placeholder="admin"
                  class="mt-0.5 w-full px-2 py-1 rounded text-[11px]"
                  style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
              </label>
              <label class="text-[10px] text-gray-500">
                指定用户 ID（逗号分隔）
                <input :value="(lv.user_ids || []).join(',')"
                  @input="lv.user_ids = splitCsv(($event.target as HTMLInputElement).value).map(Number).filter(n => n > 0)"
                  placeholder="3,7"
                  class="mt-0.5 w-full px-2 py-1 rounded text-[11px]"
                  style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
              </label>
            </div>
          </div>
        </div>

        <div class="flex items-center gap-2 justify-end pt-1">
          <label class="text-[11px] text-gray-400 mr-auto flex items-center gap-1.5">
            <input v-model="form.enabled" type="checkbox" /> 启用
          </label>
          <button class="px-3 py-1.5 text-xs rounded-lg"
            style="background:rgba(255,255,255,0.05); color:#8b949e; border:1px solid rgba(255,255,255,0.1)"
            @click="editing = null">取消</button>
          <button class="px-3 py-1.5 text-xs rounded-lg"
            style="background:rgba(63,185,80,0.15); color:#3fb950; border:1px solid rgba(63,185,80,0.3)"
            :disabled="saving" @click="save">{{ saving ? '保存中…' : '保存' }}</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { approvalApi } from '../../api/approval'
import type { ApprovalLevelSpec, ApprovalTemplate, PolicyResponse, PreviewResponse } from '../../api/approval'

const policy = ref<PolicyResponse | null>(null)
const templates = ref<ApprovalTemplate[]>([])
const previewData = ref<PreviewResponse | null>(null)
const error = ref('')
const notice = ref('')
const saving = ref(false)

interface LevelForm { level: number; mode: 'all' | 'any'; roles: string[]; user_ids: number[] }
interface EditState { id?: number }
const editing = ref<EditState | null>(null)
const form = ref({
  name: '', env: '', risk_level: '', priority: 0, enabled: true,
  description: '', levels: [] as LevelForm[],
})

const ENV_COLORS: Record<string, string> = {
  dev: 'color:#8b949e; background:rgba(139,148,158,0.12)',
  test: 'color:#39c5cf; background:rgba(57,197,207,0.12)',
  staging: 'color:#d29922; background:rgba(210,153,34,0.12)',
  prod: 'color:#f85149; background:rgba(248,81,73,0.12)',
}

function envStyle(env: string) {
  return ENV_COLORS[env] || ENV_COLORS.dev
}

function riskColor(risk: string) {
  return { LOW: '#8b949e', MEDIUM: '#d29922', HIGH: '#f0883e', CRITICAL: '#f85149' }[risk] || '#8b949e'
}

function cellStyle(level: number) {
  const color = level >= 3 ? '#f85149' : level === 2 ? '#d29922' : '#3fb950'
  return `color:${color}; background:rgba(255,255,255,0.04); border:1px solid rgba(255,255,255,0.08)`
}

/**
 * 级数在纯函数里算（policy 只给维度），避免前端硬编码一份矩阵跟后端对不上。
 * 与后端 access_policy.required_levels 同口径：取两者较大值。
 */
function levelOf(risk: string, env: string) {
  const r = policy.value?.risks.find(x => x.value === risk)?.levels ?? 3
  const e = policy.value?.envs.find(x => x.value === env)?.min_levels ?? 2
  return Math.max(r, e)
}

function splitCsv(v: string) {
  return v.split(',').map(s => s.trim()).filter(Boolean)
}

async function load() {
  error.value = ''
  try {
    policy.value = await approvalApi.policy()
    templates.value = await approvalApi.list()
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '加载失败'
  }
}

async function preview(risk: string, env: string) {
  error.value = ''
  try {
    previewData.value = await approvalApi.preview(risk, env)
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '预览失败'
  }
}

function openCreate() {
  form.value = { name: '', env: '', risk_level: '', priority: 0, enabled: true, description: '',
    levels: [{ level: 1, mode: 'any', roles: ['admin'], user_ids: [] }] }
  editing.value = {}
}

function openEdit(t: ApprovalTemplate) {
  form.value = {
    name: t.name,
    env: t.env || '',
    risk_level: t.risk_level || '',
    priority: t.priority,
    enabled: t.enabled,
    description: t.description || '',
    levels: t.levels.map((l: ApprovalLevelSpec) => ({
      level: l.level, mode: l.mode, roles: [...(l.roles || [])], user_ids: [...(l.user_ids || [])],
    })),
  }
  editing.value = { id: t.id }
}

function addLevel() {
  form.value.levels.push({
    level: form.value.levels.length + 1, mode: 'any', roles: ['admin'], user_ids: [],
  })
}

async function save() {
  error.value = ''
  if (!form.value.name.trim()) { error.value = '请填写名称'; return }
  saving.value = true
  try {
    const payload = {
      name: form.value.name.trim(),
      env: form.value.env || null,
      risk_level: form.value.risk_level || null,
      levels: form.value.levels.map((l, i) => ({ ...l, level: i + 1 })),
      priority: form.value.priority,
      enabled: form.value.enabled,
      description: form.value.description || null,
    }
    if (editing.value?.id) {
      await approvalApi.update(editing.value.id, payload)
      notice.value = '模板已更新（在途工单仍按各自快照执行）'
    } else {
      await approvalApi.create(payload)
      notice.value = '模板已创建'
    }
    editing.value = null
    await load()
    setTimeout(() => (notice.value = ''), 3000)
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '保存失败'
  } finally {
    saving.value = false
  }
}

async function remove(t: ApprovalTemplate) {
  if (!confirm(`删除模板「${t.name}」？已提交的工单仍按各自快照执行，不受影响。`)) return
  try {
    await approvalApi.remove(t.id)
    notice.value = '已删除'
    await load()
    setTimeout(() => (notice.value = ''), 3000)
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '删除失败'
  }
}

onMounted(load)
</script>
