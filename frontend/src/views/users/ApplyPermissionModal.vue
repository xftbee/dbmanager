<template>
  <!-- Overlay -->
  <Teleport to="body">
    <div class="fixed inset-0 z-50 flex items-center justify-center"
      style="background: rgba(0,0,0,0.7); backdrop-filter: blur(6px)"
      @click.self="$emit('close')">

      <div class="w-full max-w-2xl mx-4 rounded-2xl overflow-hidden animate-scale-in"
        style="background: #141e2f;
               border: 1px solid rgba(255,255,255,0.1);
               box-shadow: 0 24px 80px rgba(0,0,0,0.6)">

        <!-- Header -->
        <div class="flex items-center justify-between px-5 py-4"
          style="border-bottom: 1px solid rgba(255,255,255,0.08)">
          <div class="flex items-center gap-2">
            <Shield class="w-5 h-5 text-primary" />
            <h2 class="text-sm font-semibold text-white">申请实例权限</h2>
          </div>
          <button @click="$emit('close')"
            class="w-6 h-6 flex items-center justify-center rounded text-gray-500 hover:text-white hover:bg-white/10 transition-all">
            <X class="w-4 h-4" />
          </button>
        </div>

        <!-- Form Body -->
        <div class="px-5 py-4 space-y-4 max-h-[70vh] overflow-y-auto">

          <!-- 选择实例 -->
          <div>
            <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-2">选择实例</label>
            <div class="grid grid-cols-2 gap-2">
              <button v-for="inst in instances" :key="inst.id" type="button"
                @click="selectInstance(inst)"
                class="flex items-center gap-3 px-4 py-3 rounded-xl transition-all"
                :style="form.instance_id === inst.id
                  ? 'background: rgba(30,144,255,0.15); border: 1px solid rgba(30,144,255,0.5)'
                  : 'background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)'">
                <Database class="w-5 h-5 text-gray-400" />
                <div class="text-left">
                  <div class="text-sm text-white font-medium">{{ inst.name }}</div>
                  <div class="text-xs text-gray-500">{{ inst.db_type }} · {{ inst.host }}</div>
                </div>
              </button>
            </div>
            <p v-if="!instances.length" class="text-gray-500 text-sm text-center py-4">
              暂无可用实例，请先添加实例
            </p>
          </div>

          <!-- 选择数据库 -->
          <div v-if="form.instance_id && selectedInstance?.databases?.length">
            <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-2">
              选择数据库 <span class="text-gray-600 font-normal">(可多选)</span>
            </label>
            <div class="flex flex-wrap gap-2 mb-2">
              <button @click="form.databases = selectedInstance.databases"
                class="text-xs px-2 py-1 rounded bg-primary/20 text-primary">
                全选
              </button>
              <button @click="form.databases = []"
                class="text-xs px-2 py-1 rounded bg-gray-700 text-gray-400">
                清空
              </button>
            </div>
            <div class="grid grid-cols-4 gap-2 max-h-40 overflow-y-auto p-2 rounded-lg" style="background: rgba(0,0,0,0.2)">
              <label v-for="db in selectedInstance.databases" :key="db"
                class="flex items-center gap-2 px-3 py-2 rounded-lg cursor-pointer transition-colors"
                :class="form.databases.includes(db) ? 'bg-primary/20 text-primary' : 'hover:bg-white/5 text-gray-400'">
                <input type="checkbox" :value="db" v-model="form.databases" class="sr-only" />
                <span class="text-sm">{{ db }}</span>
              </label>
            </div>
            <p class="text-xs text-gray-500 mt-2">已选择: {{ form.databases.length }} 个数据库</p>
          </div>
          <div v-else-if="form.instance_id && !selectedInstance?.databases?.length"
            class="text-yellow-500 text-sm text-center py-4">
            该实例暂未加载元数据，请先在实例管理中加载元数据
          </div>

          <!-- 权限类型 -->
          <div>
            <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-2">权限类型</label>
            <div class="grid grid-cols-3 gap-2">
              <button v-for="t in permissionTypes" :key="t.value" type="button"
                @click="form.permission_type = t.value as 'read' | 'write' | 'admin'"
                class="flex flex-col items-center gap-1 py-3 rounded-xl transition-all"
                :style="form.permission_type === t.value
                  ? `background: ${t.color}18; border: 1px solid ${t.color}50; color: ${t.color}`
                  : 'background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08); color: #888'">
                <component :is="t.icon" class="w-5 h-5" />
                <span class="text-xs font-medium">{{ t.label }}</span>
              </button>
            </div>
          </div>

          <!-- 表级/列级范围 -->
          <div>
            <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-2">
              数据范围
              <span class="text-gray-600 font-normal normal-case">默认整库；可收窄到表或列</span>
            </label>
            <div class="flex gap-2 mb-2">
              <button type="button" @click="scopeMode = 'db'"
                class="text-xs px-3 py-1.5 rounded-lg transition-colors"
                :style="scopeMode === 'db'
                  ? 'background: rgba(30,144,255,0.15); border:1px solid rgba(30,144,255,0.5); color:#4da3ff'
                  : 'background: rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.08); color:#888'">
                整库（全表全列）
              </button>
              <button type="button" @click="scopeMode = 'table'"
                class="text-xs px-3 py-1.5 rounded-lg transition-colors"
                :style="scopeMode === 'table'
                  ? 'background: rgba(210,153,34,0.15); border:1px solid rgba(210,153,34,0.5); color:#d29922'
                  : 'background: rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.08); color:#888'">
                指定表 / 列
              </button>
            </div>

            <div v-if="scopeMode === 'table'">
              <textarea v-model="scopeText" rows="4"
                class="input-field text-sm font-mono resize-none"
                placeholder="每行一张表：&#10;orders&#10;users: id, name, email"></textarea>
              <p class="text-[10px] text-gray-500 mt-1.5 leading-relaxed">
                只写表名 = 该表全列；冒号后写列名 = 只授权这些列。
                <b class="text-gray-400">收窄后 `SELECT *` 会被拒绝</b>（无法证明不涉及受限列），
                必须显式列出列名。<br>
                <b class="text-gray-400">WHERE / ORDER BY / GROUP BY 里用到的列同样要授权</b> ——
                这些列不返回，但能靠筛选结果和排序反推出取值。
              </p>
              <p v-if="scopeError" class="text-[10px] text-red-400 mt-1">{{ scopeError }}</p>
              <p v-else-if="scopePreview" class="text-[10px] text-gray-500 mt-1">
                将申请：{{ scopePreview }}
              </p>
            </div>
          </div>

          <!-- 行级过滤 -->
          <div>
            <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-2">
              行过滤条件
              <span class="text-gray-600 font-normal normal-case">可选；留空 = 不限行</span>
            </label>
            <textarea v-model="rowFilterText" rows="3"
              class="input-field text-sm font-mono resize-none"
              placeholder="每行一张表：&#10;orders: tenant_id = 7&#10;*: tenant_id = 7"></textarea>
            <p class="text-[10px] text-gray-500 mt-1.5 leading-relaxed">
              格式 <code class="text-gray-400">表: 条件</code>，条件是 SQL 的 WHERE 片段；
              写 <code class="text-gray-400">*</code> 表示对所有被授权的表生效（租户隔离常用）。
              <b class="text-gray-400">平台会把它拼进你的查询</b>，所以只看得到满足条件的行。
            </p>
            <p v-if="rowFilterError" class="text-[10px] text-red-400 mt-1">{{ rowFilterError }}</p>
            <p v-else-if="rowFilterPreview" class="text-[10px] text-gray-500 mt-1">
              将限制：{{ rowFilterPreview }}
            </p>
          </div>

          <!-- 申请理由 -->
          <div>
            <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">申请理由</label>
            <textarea v-model="form.reason" placeholder="请说明申请该权限的用途..."
              class="input-field text-sm h-20 resize-none"></textarea>
          </div>

        </div>

        <!-- Footer -->
        <div class="flex items-center justify-end gap-2 px-5 py-3.5"
          style="border-top: 1px solid rgba(255,255,255,0.07); background: rgba(0,0,0,0.2)">
          <button @click="$emit('close')"
            class="px-3.5 py-1.5 rounded-lg text-xs text-gray-400 hover:text-gray-200 transition-all"
            style="border: 1px solid rgba(255,255,255,0.1)">
            取消
          </button>
          <button @click="submit" :disabled="!canSubmit || submitting"
            class="px-4 py-1.5 rounded-lg text-xs text-white font-semibold transition-all active:scale-95 disabled:opacity-50"
            style="background: linear-gradient(135deg, #1E90FF, #0066CC); box-shadow: 0 2px 8px rgba(30,144,255,0.3)">
            <Loader2 v-if="submitting" class="w-3.5 h-3.5 animate-spin inline mr-1" />
            {{ submitting ? '提交中...' : '提交申请' }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, shallowRef } from 'vue'
import { X, Shield, Database, Eye, Edit, Crown, Loader2 } from 'lucide-vue-next'
import { instanceApi, permissionApi, type InstanceWithDatabases } from '../../api/instance'

const emit = defineEmits<{ close: []; applied: [] }>()

const instances = ref<InstanceWithDatabases[]>([])
const submitting = ref(false)

const form = ref({
  instance_id: 0,
  databases: [] as string[],
  permission_type: 'read' as 'read' | 'write' | 'admin',
  reason: ''
})

/** 数据范围：整库（不下发 table_scope）或指定表/列 */
const scopeMode = ref<'db' | 'table'>('db')
const scopeText = ref('')
const scopeError = ref('')

/**
 * 把「每行一张表」的文本解析成后端要的 scope 对象。
 * 空行忽略；`表` → 全列，`表: 列1, 列2` → 指定列。
 * 解析失败返回 error 而不是硬塞一个默认值 —— 权限配置写错不能静默
 * 变成"整库授权"。
 */
function parseScope(text: string): { scope: Record<string, string | string[]> | null; error: string } {
  const out: Record<string, string | string[]> = {}
  for (const raw of text.split('\n')) {
    const line = raw.trim()
    if (!line) continue
    const [tablePart, colsPart] = line.split(/[:：]/)
    const table = tablePart.trim()
    if (!table) return { scope: null, error: `无法识别的行：${line}` }
    if (colsPart === undefined) {
      out[table] = '*'
      continue
    }
    const cols = colsPart.split(/[,，]/).map(c => c.trim()).filter(Boolean)
    if (!cols.length) return { scope: null, error: `表 ${table} 冒号后没有列名` }
    out[table] = cols
  }
  if (!Object.keys(out).length) return { scope: null, error: '至少填一张表' }
  return { scope: out, error: '' }
}

const scopePreview = computed(() => {
  if (scopeMode.value !== 'table') return ''
  const { scope, error } = parseScope(scopeText.value)
  if (error || !scope) return ''
  return Object.entries(scope)
    .map(([t, c]) => (Array.isArray(c) ? `${t}(${c.join('/')})` : `${t}(全列)`))
    .join('、')
})

/** 行过滤：`表: 条件` 每行一条，`*` 表示所有被授权表 */
const rowFilterText = ref('')
const rowFilterError = ref('')

function validateFilter(expr: string): string {
  if (!expr.trim()) return '条件是空的'
  if (expr.length > 500) return '条件过长（上限 500 字符）'
  for (const bad of [';', '--', '/*', '*/', '#']) {
    if (expr.includes(bad)) return `不能包含 ${bad}（会把语句拆坏）`
  }
  let depth = 0
  let quote = ''
  for (let i = 0; i < expr.length; i++) {
    const ch = expr[i]
    if (quote) {
      if (ch === '\\') { i++; continue }
      if (ch === quote) quote = ''
      continue
    }
    if (ch === "'" || ch === '"') { quote = ch; continue }
    if (ch === '(') depth++
    if (ch === ')') { depth--; if (depth < 0) return '括号不配平' }
  }
  if (quote) return '引号没有闭合'
  if (depth !== 0) return '括号不配平'
  return ''
}

/** 解析失败返回 error 而不是丢弃：少了过滤条件等于多拿了行 */
function parseRowFilter(text: string): { filter: Record<string, string> | null; error: string } {
  const out: Record<string, string> = {}
  for (const raw of text.split('\n')) {
    const line = raw.trim()
    if (!line) continue
    const idx = line.search(/[:：]/)
    if (idx < 0) return { filter: null, error: `缺少冒号：${line}` }
    const table = line.slice(0, idx).trim()
    const expr = line.slice(idx + 1).trim()
    if (!table) return { filter: null, error: `表名为空：${line}` }
    const err = validateFilter(expr)
    if (err) return { filter: null, error: `${table}：${err}` }
    out[table] = expr
  }
  if (!Object.keys(out).length) return { filter: null, error: '' }
  return { filter: out, error: '' }
}

const rowFilterPreview = computed(() => {
  const { filter, error } = parseRowFilter(rowFilterText.value)
  if (error || !filter) return ''
  return Object.entries(filter).map(([t, e]) => `${t}: ${e}`).join('；')
})

const selectedInstance = computed(() => 
  instances.value.find(i => i.id === form.value.instance_id)
)

const canSubmit = computed(() => {
  if (form.value.instance_id <= 0 || !form.value.databases.length) return false
  if (parseRowFilter(rowFilterText.value).error) return false
  if (scopeMode.value === 'table') {
    return parseScope(scopeText.value).error === ''
  }
  return true
})

const permissionTypes = [
  { value: 'read', label: '只读', color: '#3B82F6', icon: Eye },
  { value: 'write', label: '读写', color: '#F59E0B', icon: Edit },
  { value: 'admin', label: '管理', color: '#EF4444', icon: Crown },
]

function selectInstance(inst: InstanceWithDatabases) {
  form.value.instance_id = inst.id
  form.value.databases = []
}

async function fetchInstances() {
  const data: any = await instanceApi.getWithDatabases()
  instances.value = Array.isArray(data) ? data : (data?.data ?? [])
}

async function submit() {
  if (!canSubmit.value) return
  submitting.value = true
  try {
    let table_scope: any = null
    if (scopeMode.value === 'table') {
      const { scope, error } = parseScope(scopeText.value)
      if (error || !scope) {
        scopeError.value = error || '范围解析失败'
        submitting.value = false
        return
      }
      scopeError.value = ''
      table_scope = scope
    }

    const { filter, error: filterErr } = parseRowFilter(rowFilterText.value)
    if (filterErr) {
      rowFilterError.value = filterErr
      submitting.value = false
      return
    }
    rowFilterError.value = ''
    const row_filter = filter && Object.keys(filter).length ? filter : null

    await permissionApi.apply({ ...form.value, table_scope, row_filter } as any)
    emit('applied')
  } catch (e: any) {
    alert(e?.detail || '申请提交失败')
  } finally {
    submitting.value = false
  }
}

onMounted(() => fetchInstances())
</script>
