<template>
  <Teleport to="body">
    <div v-if="visible" class="fixed inset-0 z-50 flex items-center justify-center"
      style="background: rgba(0,0,0,0.55); backdrop-filter: blur(4px)">
      <div class="w-[700px] max-h-[80vh] overflow-hidden rounded-2xl flex flex-col"
        style="background: #0d1117; border: 1px solid rgba(255,255,255,0.1)">

        <!-- Header -->
        <div class="px-4 py-3 flex items-center justify-between flex-shrink-0"
          style="border-bottom: 1px solid rgba(255,255,255,0.07)">
          <div class="flex items-center gap-2">
            <Pencil class="w-4 h-4 text-primary" />
            <span class="text-sm font-semibold text-white">{{ title }}</span>
            <span class="text-[10px] text-gray-600 font-mono">{{ operationLabel }}</span>
          </div>
          <button @click="close" class="w-6 h-6 flex items-center justify-center rounded-md
                 hover:bg-white/10 text-gray-500 hover:text-gray-300 transition-all">
            <X class="w-3.5 h-3.5" />
          </button>
        </div>

        <!-- Body -->
        <div class="flex-1 overflow-y-auto p-4 space-y-3">

          <!-- Preview SQL -->
          <div v-if="previewSql" class="rounded-lg p-3" style="background: rgba(30,144,255,0.06); border: 1px solid rgba(30,144,255,0.15)">
            <p class="text-[10px] text-gray-500 mb-1">预览 SQL</p>
            <code class="text-[11px] text-blue-300 font-mono break-all whitespace-pre-wrap">{{ previewSql }}</code>
          </div>
          <div v-if="errorMsg" class="rounded-lg p-3" style="background: rgba(255,71,87,0.08); border: 1px solid rgba(255,71,87,0.2)">
            <p class="text-xs text-red-400">{{ errorMsg }}</p>
          </div>

          <!-- Rows -->
          <div v-for="(row, rIdx) in editRows" :key="rIdx" class="rounded-lg p-3 space-y-2"
            style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.05)">
            <p class="text-[10px] text-gray-500">行 {{ rIdx + 1 }}</p>
            <div v-for="col in columns" :key="col" class="flex items-center gap-2">
              <span class="w-36 text-[11px] text-gray-500 font-mono flex-shrink-0">{{ col }}</span>
              <input v-model="editRows[rIdx][col]"
                :placeholder="operation === 'delete' ? '(无需填值)' : '输入值...'"
                :disabled="operation === 'delete'"
                class="flex-1 px-2.5 py-1.5 text-xs rounded-md text-gray-300
                       placeholder-gray-700 focus:outline-none font-mono"
                style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)" />
            </div>
            <button v-if="editRows.length > 1" @click="removeRow(rIdx)"
              class="text-[10px] text-red-400 hover:text-red-300">删除此行</button>
          </div>

          <button @click="addRow" v-if="operation !== 'delete'"
            class="text-[11px] text-primary hover:text-blue-300 transition-all">+ 添加行</button>
        </div>

        <!-- Footer -->
        <div class="px-4 py-3 flex items-center justify-between flex-shrink-0"
          style="border-top: 1px solid rgba(255,255,255,0.07)">
          <span class="text-[10px] text-gray-600">主键: {{ primaryKey || '未检测' }}</span>
          <div class="flex gap-2">
            <button @click="close"
              class="px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-gray-200 transition-all"
              style="border: 1px solid rgba(255,255,255,0.08)">取消</button>
            <button @click="submit" :disabled="submitting"
              class="px-4 py-1.5 rounded-lg text-xs font-semibold text-white
                     disabled:opacity-40 transition-all"
              style="background: linear-gradient(135deg, #1E90FF, #6366f1)">
              <Loader2 v-if="submitting" class="w-3.5 h-3.5 inline mr-1 animate-spin" />
              {{ operation === 'insert' ? '插入' : operation === 'update' ? '更新' : '删除' }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { Pencil, X, Loader2 } from 'lucide-vue-next'
import { queryApi } from '../../api'

const props = defineProps<{
  visible: boolean
  instanceId: number
  database: string
  tableName: string
  primaryKey: string
  operation: 'insert' | 'update' | 'delete'   // 操作类型
  initialData?: Record<string, any>                // UPDATE/DELETE 的 WHERE 条件
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'success', result: any): void
}>()

const columns = ref<string[]>([])
const editRows = ref<Record<string, any>[]>([])
const previewSql = ref('')
const errorMsg = ref('')
const submitting = ref(false)

const title = computed(() => {
  const map = { insert: '插入行', update: '编辑行', delete: '删除行' }
  return map[props.operation] || '编辑'
})

const operationLabel = computed(() => {
  return `${props.database}.${props.tableName}`
})

watch(() => props.visible, (v) => {
  if (v) initForm()
})

const initForm = async () => {
  errorMsg.value = ''
  previewSql.value = ''
  // 获取表结构（列名）
  try {
    const res: any = await queryApi.execute({
      connection_id: props.instanceId,
      database: props.database,
      sql: `SELECT * FROM \`${props.tableName}\` LIMIT 1`,
      limit: 1,
    })
    if (res?.columns) {
      columns.value = res.columns
    } else {
      columns.value = []
    }
  } catch {
    columns.value = []
  }

  if (props.operation === 'insert') {
    editRows.value = [Object.fromEntries(columns.value.map(c => [c, '']))]
  } else if (props.initialData) {
    editRows.value = [{ ...props.initialData }]
  } else {
    editRows.value = [Object.fromEntries(columns.value.map(c => [c, '']))]
  }
  generatePreview()
}

const addRow = () => {
  editRows.value.push(Object.fromEntries(columns.value.map(c => [c, ''])))
  generatePreview()
}

const removeRow = (idx: number) => {
  editRows.value.splice(idx, 1)
  generatePreview()
}

const generatePreview = () => {
  const rows = editRows.value
  if (!rows.length || !columns.value.length) { previewSql.value = ''; return }
  try {
    if (props.operation === 'insert') {
      const cols = columns.value.join(', ')
      const vals = rows.map(r => columns.value.map(c => `'${String(r[c] ?? '').replace(/'/g, "''")}'`).join(', ')).join('), (')
      previewSql.value = `INSERT INTO \`${props.tableName}\` (${cols}) VALUES (${vals})`
    } else if (props.operation === 'update') {
      const sets = columns.value.map(c => `${c}='${String(rows[0][c] ?? '').replace(/'/g, "''")}'`).join(', ')
      const where = props.primaryKey ? `${props.primaryKey}='${String(rows[0][props.primaryKey] ?? '').replace(/'/g, "''")}'` : '1=1'
      previewSql.value = `UPDATE \`${props.tableName}\` SET ${sets} WHERE ${where}`
    } else {
      const where = props.primaryKey ? `${props.primaryKey}='${String(rows[0][props.primaryKey] ?? '').replace(/'/g, "''")}'` : '1=1'
      previewSql.value = `DELETE FROM \`${props.tableName}\` WHERE ${where}`
    }
  } catch (e: any) {
    previewSql.value = `预览生成失败: ${e.message}`
  }
}

watch(editRows, () => generatePreview(), { deep: true })

const submit = async () => {
  if (!previewSql.value) return
  submitting.value = true
  errorMsg.value = ''
  try {
    // 实际执行（这里先只生成 SQL，后续接入后端编辑 API）
    const res: any = await queryApi.execute({
      connection_id: props.instanceId,
      database: props.database,
      sql: previewSql.value,
      limit: 1,
    })
    emit('success', res)
    emit('close')
  } catch (e: any) {
    errorMsg.value = e?.response?.data?.detail || e?.message || '执行失败'
  } finally {
    submitting.value = false
  }
}

const close = () => emit('close')
</script>
