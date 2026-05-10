<template>
  <div class="h-full overflow-y-auto" style="background: #111827">
    <div class="px-5 py-4 max-w-6xl mx-auto">

      <!-- Page Header -->
      <div class="flex items-center justify-between mb-5">
        <div class="flex items-center gap-2">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center"
            style="background: rgba(168,85,247,0.12); border: 1px solid rgba(168,85,247,0.25)">
            <EyeOff class="w-4 h-4 text-purple-400" />
          </div>
          <div>
            <h1 class="text-base font-bold text-white">数据脱敏规则</h1>
            <p class="text-[11px] text-gray-600">配置敏感字段的自动脱敏规则，保护数据安全</p>
          </div>
        </div>
        <button @click="openCreate"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium text-white transition-all"
          style="background: rgba(168,85,247,0.2); border: 1px solid rgba(168,85,247,0.4)">
          <Plus class="w-3.5 h-3.5" /> 新建规则
        </button>
      </div>

      <!-- Mask Type Info Cards -->
      <div class="grid grid-cols-5 gap-3 mb-5">
        <div v-for="t in maskTypes" :key="t.type"
          class="rounded-xl px-3 py-3"
          style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
          <p class="text-xs font-semibold text-gray-300 mb-1">{{ t.label }}</p>
          <p class="text-[11px] text-gray-500 font-mono">{{ t.example }}</p>
        </div>
      </div>

      <!-- Rules Table -->
      <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.08)">
        <table class="w-full text-xs">
          <thead>
            <tr style="background: rgba(255,255,255,0.04); border-bottom: 1px solid rgba(255,255,255,0.08)">
              <th class="px-4 py-3 text-left text-gray-400 font-medium">规则名称</th>
              <th class="px-4 py-3 text-left text-gray-400 font-medium w-32">表名.列名</th>
              <th class="px-4 py-3 text-left text-gray-400 font-medium w-20">脱敏类型</th>
              <th class="px-4 py-3 text-left text-gray-400 font-medium w-28">可见角色</th>
              <th class="px-4 py-3 text-left text-gray-400 font-medium w-20">状态</th>
              <th class="px-4 py-3 text-left text-gray-400 font-medium w-28">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="loading">
              <td colspan="6" class="px-4 py-12 text-center text-gray-500">
                <RefreshCw class="w-5 h-5 animate-spin mx-auto mb-2 text-gray-600" />
                加载中...
              </td>
            </tr>
            <tr v-else-if="rules.length === 0">
              <td colspan="6" class="px-4 py-12 text-center text-gray-500">
                <EyeOff class="w-8 h-8 mx-auto mb-2 text-gray-700" />
                暂无脱敏规则
              </td>
            </tr>
            <tr v-for="rule in rules" :key="rule.id"
              class="border-b border-white/5 hover:bg-white/3 transition-colors">
              <td class="px-4 py-3 text-gray-200 font-medium">{{ rule.name }}</td>
              <td class="px-4 py-3 font-mono text-purple-300 text-[11px]">
                {{ rule.table_name }}.{{ rule.column_name }}
              </td>
              <td class="px-4 py-3">
                <span class="px-2 py-0.5 rounded text-[11px] bg-purple-500/15 text-purple-400">
                  {{ rule.mask_type }}
                </span>
              </td>
              <td class="px-4 py-3 text-gray-400 text-[11px]">{{ rule.plaintext_roles || 'admin' }}</td>
              <td class="px-4 py-3">
                <button @click="toggleEnabled(rule)"
                  class="flex items-center gap-1 text-[11px] transition-colors"
                  :class="rule.enabled ? 'text-green-400' : 'text-gray-500'">
                  <div class="w-8 h-4 rounded-full relative transition-colors"
                    :style="rule.enabled ? 'background: rgba(34,197,94,0.3)' : 'background: rgba(255,255,255,0.1)'">
                    <div class="absolute top-0.5 w-3 h-3 rounded-full transition-all"
                      :style="rule.enabled ? 'left: 17px; background: #22c55e' : 'left: 2px; background: #6b7280'"></div>
                  </div>
                  {{ rule.enabled ? '启用' : '禁用' }}
                </button>
              </td>
              <td class="px-4 py-3">
                <div class="flex items-center gap-1">
                  <button @click="openPreview(rule)"
                    class="px-2 py-1 rounded text-[11px] text-blue-400 hover:bg-blue-500/10 transition-colors">
                    预览
                  </button>
                  <button @click="openEdit(rule)"
                    class="px-2 py-1 rounded text-[11px] text-gray-400 hover:text-white hover:bg-white/5 transition-colors">
                    编辑
                  </button>
                  <button @click="deleteRule(rule.id)"
                    class="px-2 py-1 rounded text-[11px] text-red-400 hover:bg-red-500/10 transition-colors">
                    删除
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- Create/Edit Modal -->
    <Transition name="modal">
      <div v-if="showModal" class="fixed inset-0 z-50 flex items-center justify-center p-4"
        style="background: rgba(0,0,0,0.6)" @click.self="showModal = false">
        <div class="w-full max-w-lg rounded-2xl overflow-hidden shadow-2xl"
          style="background: #1a2744; border: 1px solid rgba(255,255,255,0.1)">
          <div class="flex items-center justify-between px-5 py-4"
            style="border-bottom: 1px solid rgba(255,255,255,0.08)">
            <h3 class="text-sm font-bold text-white">{{ editingRule ? '编辑脱敏规则' : '新建脱敏规则' }}</h3>
            <button @click="showModal = false"><X class="w-4 h-4 text-gray-400" /></button>
          </div>
          <div class="p-5 space-y-4">
            <div class="grid grid-cols-2 gap-3">
              <div>
                <label class="text-xs text-gray-400 mb-1 block">规则名称 *</label>
                <input v-model="form.name"
                  class="w-full px-3 py-2 rounded-lg text-sm text-white bg-white/5 border border-white/10 focus:outline-none focus:border-purple-500/50"
                  placeholder="如：用户手机号脱敏">
              </div>
              <div>
                <label class="text-xs text-gray-400 mb-1 block">脱敏类型 *</label>
                <select v-model="form.mask_type"
                  class="w-full px-3 py-2 rounded-lg text-sm text-white bg-white/5 border border-white/10 focus:outline-none focus:border-purple-500/50 [&>option]:bg-gray-900">
                  <option v-for="t in maskTypes" :key="t.type" :value="t.type">{{ t.label }}</option>
                </select>
              </div>
            </div>
            <div class="grid grid-cols-2 gap-3">
              <div>
                <label class="text-xs text-gray-400 mb-1 block">表名 *</label>
                <input v-model="form.table_name"
                  class="w-full px-3 py-2 rounded-lg text-sm text-white bg-white/5 border border-white/10 focus:outline-none focus:border-purple-500/50"
                  placeholder="如：users">
              </div>
              <div>
                <label class="text-xs text-gray-400 mb-1 block">列名 *</label>
                <input v-model="form.column_name"
                  class="w-full px-3 py-2 rounded-lg text-sm text-white bg-white/5 border border-white/10 focus:outline-none focus:border-purple-500/50"
                  placeholder="如：phone">
              </div>
            </div>
            <div v-if="form.mask_type === 'CUSTOM'" class="grid grid-cols-2 gap-3">
              <div>
                <label class="text-xs text-gray-400 mb-1 block">正则表达式</label>
                <input v-model="form.custom_pattern"
                  class="w-full px-3 py-2 rounded-lg text-sm text-white bg-white/5 border border-white/10 focus:outline-none focus:border-purple-500/50 font-mono"
                  placeholder="\d{4,}">
              </div>
              <div>
                <label class="text-xs text-gray-400 mb-1 block">替换内容</label>
                <input v-model="form.custom_replacement"
                  class="w-full px-3 py-2 rounded-lg text-sm text-white bg-white/5 border border-white/10 focus:outline-none focus:border-purple-500/50"
                  placeholder="***">
              </div>
            </div>
            <div>
              <label class="text-xs text-gray-400 mb-1 block">可查看明文的角色（逗号分隔）</label>
              <input v-model="form.plaintext_roles"
                class="w-full px-3 py-2 rounded-lg text-sm text-white bg-white/5 border border-white/10 focus:outline-none focus:border-purple-500/50"
                placeholder="admin">
            </div>
          </div>
          <div class="flex items-center justify-end gap-2 px-5 py-4"
            style="border-top: 1px solid rgba(255,255,255,0.08)">
            <button @click="showModal = false"
              class="px-4 py-2 rounded-lg text-xs text-gray-400 hover:text-white hover:bg-white/5 transition-colors">
              取消
            </button>
            <button @click="saveRule" :disabled="saving"
              class="px-4 py-2 rounded-lg text-xs font-medium text-white transition-all disabled:opacity-50"
              style="background: rgba(168,85,247,0.2); border: 1px solid rgba(168,85,247,0.4)">
              {{ saving ? '保存中...' : '保存' }}
            </button>
          </div>
        </div>
      </div>
    </Transition>

    <!-- Preview Modal -->
    <Transition name="modal">
      <div v-if="showPreview" class="fixed inset-0 z-50 flex items-center justify-center p-4"
        style="background: rgba(0,0,0,0.6)" @click.self="showPreview = false">
        <div class="w-full max-w-md rounded-2xl overflow-hidden shadow-2xl"
          style="background: #1a2744; border: 1px solid rgba(255,255,255,0.1)">
          <div class="flex items-center justify-between px-5 py-4"
            style="border-bottom: 1px solid rgba(255,255,255,0.08)">
            <h3 class="text-sm font-bold text-white">脱敏效果预览</h3>
            <button @click="showPreview = false"><X class="w-4 h-4 text-gray-400" /></button>
          </div>
          <div class="p-5 space-y-4">
            <div>
              <label class="text-xs text-gray-400 mb-1 block">输入测试值</label>
              <input v-model="previewInput"
                class="w-full px-3 py-2 rounded-lg text-sm text-white bg-white/5 border border-white/10 focus:outline-none focus:border-purple-500/50"
                placeholder="输入原始值">
            </div>
            <button @click="runPreview"
              class="w-full py-2 rounded-lg text-xs font-medium text-white transition-all"
              style="background: rgba(168,85,247,0.2); border: 1px solid rgba(168,85,247,0.4)">
              预览脱敏效果
            </button>
            <div v-if="previewResult" class="rounded-lg p-4 space-y-2"
              style="background: rgba(0,0,0,0.3); border: 1px solid rgba(255,255,255,0.06)">
              <div class="flex justify-between text-xs">
                <span class="text-gray-500">原始值</span>
                <span class="text-green-300 font-mono">{{ previewResult.original }}</span>
              </div>
              <div class="flex justify-between text-xs">
                <span class="text-gray-500">脱敏后</span>
                <span class="text-purple-300 font-mono">{{ previewResult.masked }}</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </Transition>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { EyeOff, Plus, RefreshCw, X } from 'lucide-vue-next'
import { maskingApi } from '../../api/workflow'

const loading = ref(false)
const saving = ref(false)
const rules = ref<any[]>([])
const showModal = ref(false)
const showPreview = ref(false)
const editingRule = ref<any>(null)
const previewRule = ref<any>(null)
const previewInput = ref('')
const previewResult = ref<any>(null)

const form = ref({
  name: '',
  table_name: '',
  column_name: '',
  mask_type: 'PHONE',
  custom_pattern: '',
  custom_replacement: '***',
  plaintext_roles: 'admin',
})

const maskTypes = [
  { type: 'PHONE', label: '手机号', example: '138****5678' },
  { type: 'EMAIL', label: '邮箱', example: 'a***@mail.com' },
  { type: 'IDCARD', label: '身份证', example: '110101****1234' },
  { type: 'BANKCARD', label: '银行卡', example: '**** **** 1234' },
  { type: 'NAME', label: '姓名', example: '张*' },
  { type: 'CUSTOM', label: '自定义', example: '正则替换' },
]

async function loadRules() {
  loading.value = true
  try {
    const res: any = await maskingApi.list()
    rules.value = Array.isArray(res) ? res : []
  } finally {
    loading.value = false
  }
}

function openCreate() {
  editingRule.value = null
  form.value = { name: '', table_name: '', column_name: '', mask_type: 'PHONE', custom_pattern: '', custom_replacement: '***', plaintext_roles: 'admin' }
  showModal.value = true
}

function openEdit(rule: any) {
  editingRule.value = rule
  form.value = {
    name: rule.name,
    table_name: rule.table_name,
    column_name: rule.column_name,
    mask_type: rule.mask_type,
    custom_pattern: rule.custom_pattern || '',
    custom_replacement: rule.custom_replacement || '***',
    plaintext_roles: rule.plaintext_roles || 'admin',
  }
  showModal.value = true
}

function openPreview(rule: any) {
  previewRule.value = rule
  previewInput.value = ''
  previewResult.value = null
  showPreview.value = true
}

async function saveRule() {
  if (!form.value.name || !form.value.table_name || !form.value.column_name) {
    alert('请填写必填字段')
    return
  }
  saving.value = true
  try {
    if (editingRule.value) {
      await maskingApi.update(editingRule.value.id, form.value)
    } else {
      await maskingApi.create(form.value)
    }
    showModal.value = false
    await loadRules()
  } catch (e: any) {
    alert(e?.detail || '保存失败')
  } finally {
    saving.value = false
  }
}

async function toggleEnabled(rule: any) {
  try {
    await maskingApi.update(rule.id, { enabled: rule.enabled ? 0 : 1 })
    rule.enabled = rule.enabled ? 0 : 1
  } catch {}
}

async function deleteRule(id: number) {
  if (!confirm('确认删除此脱敏规则？')) return
  try {
    await maskingApi.delete(id)
    await loadRules()
  } catch (e: any) {
    alert(e?.detail || '删除失败')
  }
}

async function runPreview() {
  if (!previewInput.value || !previewRule.value) return
  try {
    const res: any = await maskingApi.preview({
      value: previewInput.value,
      mask_type: previewRule.value.mask_type,
      custom_pattern: previewRule.value.custom_pattern,
      custom_replacement: previewRule.value.custom_replacement,
    })
    previewResult.value = res
  } catch {}
}

onMounted(loadRules)
</script>
