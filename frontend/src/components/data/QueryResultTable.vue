<template>
  <div class="flex flex-col h-full overflow-hidden" style="background: #111827">
    <!-- Result Toolbar -->
    <div class="flex items-center gap-2 px-3 py-1.5 flex-shrink-0"
      style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.06)">
      <!-- Info chips -->
      <div class="flex items-center gap-2">
        <span class="tag text-[10px]" style="background: rgba(30,144,255,0.1); border: 1px solid rgba(30,144,255,0.2); color: #60a5fa">
          {{ result.sql_type || 'QUERY' }}
        </span>
        <span class="text-xs text-gray-500 font-mono">
          <span :class="result.total_rows > 0 ? 'text-green-400' : 'text-gray-500'">{{ result.total_rows }}</span> 行
        </span>
        <span class="text-xs text-gray-500 font-mono">
          <span :class="result.execution_time_ms > 500 ? 'text-yellow-400' : 'text-gray-400'">
            {{ result.execution_time_ms.toFixed(1) }}
          </span>ms
        </span>
      </div>

      <!-- Filter -->
      <div class="flex-1 max-w-48">
        <div class="relative">
          <Search class="absolute left-2 top-1/2 -translate-y-1/2 w-3 h-3 text-gray-600" />
          <input v-model="filterText" type="text" placeholder="过滤结果..."
            class="w-full pl-6 pr-2 py-1 text-xs rounded text-gray-300 placeholder-gray-600
                   focus:outline-none transition-all"
            style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)" />
        </div>
      </div>

      <!-- Export -->
      <div class="ml-auto flex items-center gap-1.5">
        <button @click="exportData('csv')"
          class="flex items-center gap-1 px-2.5 py-1 rounded text-[11px] text-gray-400
                 hover:text-green-400 hover:bg-green-500/10 transition-all"
          style="border: 1px solid rgba(255,255,255,0.07)">
          <Download class="w-3 h-3" /> CSV
        </button>
        <button @click="exportData('json')"
          class="flex items-center gap-1 px-2.5 py-1 rounded text-[11px] text-gray-400
                 hover:text-blue-400 hover:bg-blue-500/10 transition-all"
          style="border: 1px solid rgba(255,255,255,0.07)">
          <Download class="w-3 h-3" /> JSON
        </button>
      </div>
    </div>

    <!-- Success Message (for non-SELECT) -->
    <div v-if="result.message"
      class="mx-4 mt-3 flex items-center gap-2.5 px-4 py-3 rounded-xl animate-fade-in"
      style="background: rgba(0,217,165,0.08); border: 1px solid rgba(0,217,165,0.2)">
      <CheckCircle class="w-4 h-4 text-success flex-shrink-0" />
      <span class="text-success text-sm">{{ result.message }}</span>
    </div>

    <!-- Data Table -->
    <div v-if="result.columns.length > 0" class="flex-1 overflow-auto">
      <table class="w-full border-collapse text-xs">
        <thead class="sticky top-0 z-10">
          <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.08)">
            <!-- Row Number -->
            <th class="w-10 px-2 py-2 text-gray-600 font-mono font-normal text-right"
              style="border-right: 1px solid rgba(255,255,255,0.05)">#</th>
            <!-- Column Headers -->
            <th v-for="col in result.columns" :key="col"
              class="px-3 py-2 text-left text-gray-400 font-semibold whitespace-nowrap cursor-pointer
                     hover:text-gray-200 hover:bg-white/5 transition-colors select-none"
              style="border-right: 1px solid rgba(255,255,255,0.05)"
              @click="sortBy(col)">
              <div class="flex items-center gap-1">
                <span>{{ col }}</span>
                <ArrowUpDown v-if="sortCol !== col" class="w-2.5 h-2.5 opacity-20" />
                <ArrowUp v-else-if="sortDir === 'asc'" class="w-2.5 h-2.5 text-primary" />
                <ArrowDown v-else class="w-2.5 h-2.5 text-primary" />
              </div>
            </th>
            <!-- Actions column header (only when enableEdit) -->
            <th v-if="enableEdit" class="px-2 py-2 text-center text-gray-500 font-semibold" style="border-right: 1px solid rgba(255,255,255,0.05); width: 60px">操作</th>
          </tr>
        </thead>
        <tbody>
        <tr v-for="(row, ri) in filteredRows" :key="ri"
            class="transition-colors cursor-default group"
            style="border-bottom: 1px solid rgba(255,255,255,0.04)"
            :class="ri % 2 === 0 ? '' : ''"
            @mouseenter="hoveredRow = ri" @mouseleave="hoveredRow = -1"
            :style="hoveredRow === ri ? 'background: rgba(30,144,255,0.05)' : ''">
            <!-- Row number -->
            <td class="px-2 py-1.5 text-right font-mono text-gray-700 select-none"
              style="border-right: 1px solid rgba(255,255,255,0.04)">{{ ri + 1 }}</td>
            <!-- Cells -->
            <td v-for="(cell, ci) in row" :key="ci"
              class="px-3 py-1.5 max-w-xs"
              style="border-right: 1px solid rgba(255,255,255,0.04)"
              :title="cell !== null ? String(cell) : 'NULL'">
              <span v-if="cell === null" class="text-gray-700 italic text-[11px]">NULL</span>
              <span v-else-if="isNumber(cell)" class="font-mono text-cyan-400">{{ cell }}</span>
              <span v-else-if="isBoolean(cell)" :class="cell === 'true' || cell === '1' ? 'text-green-400' : 'text-red-400'">{{ cell }}</span>
              <span v-else class="font-mono text-gray-300 truncate block">{{ formatCell(cell) }}</span>
            </td>
            <!-- Actions (edit/delete) -->
            <td v-if="enableEdit" class="px-1 py-1.5 text-center whitespace-nowrap">
              <button @click.stop="emit('edit-row', rowToObj(row))"
                class="p-0.5 rounded hover:bg-primary/20 text-gray-500 hover:text-primary transition-all mr-0.5"
                title="编辑行">
                <Pencil class="w-3 h-3" />
              </button>
              <button @click.stop="emit('delete-row', rowToObj(row))"
                class="p-0.5 rounded hover:bg-red-500/20 text-gray-500 hover:text-red-400 transition-all"
                title="删除行">
                <Trash class="w-3 h-3" />
              </button>
            </td>
          </tr>
        </tbody>
      </table>

      <!-- Empty Result -->
      <div v-if="filteredRows.length === 0 && filterText"
        class="flex items-center justify-center py-8 text-gray-600 text-xs">
        无匹配结果
      </div>
    </div>

    <!-- No columns (e.g., DML result) -->
    <div v-else-if="!result.message" class="flex items-center justify-center flex-1 text-gray-600 text-xs">
      无数据返回
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import { Download, CheckCircle, ArrowUpDown, ArrowUp, ArrowDown, Search, Pencil, Trash } from 'lucide-vue-next'
import type { QueryResult } from '../../types'
import { queryApi } from '../../api'

const props = defineProps<{
  result: QueryResult
  connectionId?: number
  database?: string
  sql?: string
  enableEdit?: boolean
}>()

const emit = defineEmits<{
  (e: 'edit-row', row: Record<string, any>): void
  (e: 'delete-row', row: Record<string, any>): void
}>()

const filterText = ref('')
const sortCol = ref('')
const sortDir = ref<'asc' | 'desc'>('asc')
const hoveredRow = ref(-1)

// Convert row array to object using column names
function rowToObj(row: any[]): Record<string, any> {
  const obj: Record<string, any> = {}
  props.result.columns.forEach((col, i) => { obj[col] = row[i] })
  return obj
}

const filteredRows = computed(() => {
  let rows = props.result.rows
  if (filterText.value) {
    const q = filterText.value.toLowerCase()
    rows = rows.filter(row => row.some(cell => cell?.toString().toLowerCase().includes(q)))
  }
  if (sortCol.value) {
    const colIdx = props.result.columns.indexOf(sortCol.value)
    if (colIdx >= 0) {
      rows = [...rows].sort((a, b) => {
        const av = a[colIdx] ?? ''
        const bv = b[colIdx] ?? ''
        const numA = parseFloat(av), numB = parseFloat(bv)
        if (!isNaN(numA) && !isNaN(numB)) {
          return sortDir.value === 'asc' ? numA - numB : numB - numA
        }
        return sortDir.value === 'asc'
          ? String(av).localeCompare(String(bv))
          : String(bv).localeCompare(String(av))
      })
    }
  }
  return rows
})

function sortBy(col: string) {
  if (sortCol.value === col) sortDir.value = sortDir.value === 'asc' ? 'desc' : 'asc'
  else { sortCol.value = col; sortDir.value = 'asc' }
}

function isNumber(v: any) {
  if (v === null || v === undefined) return false
  return !isNaN(parseFloat(String(v))) && isFinite(Number(v))
}

function isBoolean(v: any) {
  const s = String(v).toLowerCase()
  return s === 'true' || s === 'false' || s === '1' || s === '0'
}

function formatCell(v: any): string {
  if (v === null || v === undefined) return 'NULL'
  const s = String(v)
  return s.length > 200 ? s.slice(0, 200) + '...' : s
}

async function exportData(format: 'csv' | 'json') {
  if (!props.connectionId || !props.sql) {
    // Export from current data
    let content = ''
    if (format === 'csv') {
      const headers = props.result.columns.join(',')
      const rows = props.result.rows.map(row =>
        row.map(cell => cell === null ? '' : `"${String(cell).replace(/"/g, '""')}"`).join(',')
      )
      content = [headers, ...rows].join('\n')
    } else {
      const data = props.result.rows.map(row => {
        const obj: Record<string, any> = {}
        props.result.columns.forEach((col, i) => obj[col] = row[i])
        return obj
      })
      content = JSON.stringify(data, null, 2)
    }
    const blob = new Blob([content], { type: format === 'csv' ? 'text/csv;charset=utf-8' : 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a'); a.href = url
    a.download = `export_${Date.now()}.${format}`; a.click()
    URL.revokeObjectURL(url)
    return
  }
  const res: any = await queryApi.exportData({
    connection_id: props.connectionId,
    database: props.database,
    sql: props.sql,
  }, format).catch(e => console.error('导出失败', e))
  if (!res) return
  const blob = new Blob([res], { type: format === 'csv' ? 'text/csv' : 'application/json' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a'); a.href = url
  a.download = `export_${Date.now()}.${format}`; a.click()
  URL.revokeObjectURL(url)
}
</script>
