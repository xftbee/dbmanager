<template>
  <div class="p-6 h-full overflow-y-auto">
    <div class="max-w-3xl mx-auto">
      <h1 class="text-xl font-bold text-white mb-6 flex items-center gap-2">
        <UploadCloud class="w-5 h-5 text-primary" /> 数据导入导出
      </h1>

      <div class="grid grid-cols-2 gap-5">
        <!-- Export -->
        <div class="card p-5">
          <h2 class="text-base font-semibold text-white mb-4 flex items-center gap-2">
            <Download class="w-4 h-4 text-success" /> 数据导出
          </h2>
          <div class="space-y-3">
            <div>
              <label class="text-text-secondary text-sm block mb-1.5">实例</label>
              <select v-model="exportForm.connId" @change="loadExportDbs"
                class="input-field text-sm">
                <option :value="null">选择实例</option>
                <option v-for="c in instances" :key="c.id" :value="c.id">{{ c.name }} ({{ c.host }})</option>
              </select>
            </div>
            <div>
              <label class="text-text-secondary text-sm block mb-1.5">数据库</label>
              <select v-model="exportForm.database" class="input-field text-sm">
                <option value="">选择数据库</option>
                <option v-for="db in exportDbs" :key="db" :value="db">{{ db }}</option>
              </select>
            </div>
            <div>
              <label class="text-text-secondary text-sm block mb-1.5">查询 SQL</label>
              <textarea v-model="exportForm.sql" placeholder="SELECT * FROM table_name LIMIT 1000"
                class="input-field font-mono text-xs h-24 resize-none"></textarea>
            </div>
            <div>
              <label class="text-text-secondary text-sm block mb-1.5">导出格式</label>
              <div class="flex gap-2">
                <button v-for="fmt in ['csv', 'json']" :key="fmt" @click="exportForm.format = fmt"
                  class="flex-1 py-1.5 text-xs rounded-lg border transition-all"
                  :class="exportForm.format === fmt ? 'border-primary bg-primary/15 text-primary' : 'border-border text-text-secondary hover:border-border-light'">
                  {{ fmt.toUpperCase() }}
                </button>
              </div>
            </div>
            <div v-if="exportMsg" class="text-xs rounded-lg px-3 py-2"
              :class="exportMsg.success ? 'bg-success/10 text-success' : 'bg-error/10 text-error'">
              {{ exportMsg.text }}
            </div>
            <button @click="doExport" :disabled="exporting || !exportForm.connId || !exportForm.sql"
              class="btn-primary w-full flex items-center justify-center gap-2 text-sm disabled:opacity-40">
              <Loader2 v-if="exporting" class="w-4 h-4 animate-spin" />
              <Download v-else class="w-4 h-4" />
              {{ exporting ? '导出中...' : '开始导出' }}
            </button>
          </div>
        </div>

        <!-- Import -->
        <div class="card p-5">
          <h2 class="text-base font-semibold text-white mb-4 flex items-center gap-2">
            <Upload class="w-4 h-4 text-warning" /> 数据导入
          </h2>
          <div class="space-y-3">
            <div>
              <label class="text-text-secondary text-sm block mb-1.5">实例</label>
              <select v-model="importForm.connId" class="input-field text-sm">
                <option :value="null">选择实例</option>
                <option v-for="c in instances.filter(c => ['mysql','postgresql'].includes(c.db_type))" :key="c.id" :value="c.id">
                  {{ c.name }} ({{ c.db_type }})
                </option>
              </select>
            </div>
            <div>
              <label class="text-text-secondary text-sm block mb-1.5">目标数据库</label>
              <input v-model="importForm.database" type="text" placeholder="database_name" class="input-field text-sm" />
            </div>
            <div>
              <label class="text-text-secondary text-sm block mb-1.5">目标表名</label>
              <input v-model="importForm.table" type="text" placeholder="table_name" class="input-field text-sm" />
            </div>
            <div>
              <label class="text-text-secondary text-sm block mb-1.5">导入模式</label>
              <div class="flex gap-2">
                <button v-for="m in [{ v: 'append', l: '追加' }, { v: 'replace', l: '替换' }]" :key="m.v"
                  @click="importForm.mode = m.v"
                  class="flex-1 py-1.5 text-xs rounded-lg border transition-all"
                  :class="importForm.mode === m.v ? 'border-warning bg-warning/10 text-warning' : 'border-border text-text-secondary hover:border-border-light'">
                  {{ m.l }}
                </button>
              </div>
            </div>
            <div>
              <label class="text-text-secondary text-sm block mb-2">选择文件</label>
              <div class="border-2 border-dashed border-border rounded-xl p-6 text-center cursor-pointer hover:border-primary/50 transition-colors"
                @click="fileInput?.click()" @dragover.prevent @drop.prevent="handleDrop">
                <input ref="fileInput" type="file" accept=".csv,.json" class="hidden" @change="handleFileChange" />
                <FileUp class="w-8 h-8 mx-auto mb-2 text-text-secondary opacity-50" />
                <p class="text-sm text-text-secondary">{{ importFile?.name || '点击或拖拽文件到此处' }}</p>
                <p class="text-xs text-text-secondary/50 mt-1">支持 CSV、JSON 格式</p>
              </div>
            </div>
            <div v-if="importResult" class="text-sm rounded-lg px-3 py-2"
              :class="importResult.success ? 'bg-success/10 text-success' : 'bg-error/10 text-error'">
              {{ importResult.message }}
            </div>
            <button @click="doImport" :disabled="importing || !importFile || !importForm.connId || !importForm.table"
              class="btn-primary w-full flex items-center justify-center gap-2 text-sm disabled:opacity-40">
              <Loader2 v-if="importing" class="w-4 h-4 animate-spin" />
              <Upload v-else class="w-4 h-4" />
              {{ importing ? '导入中...' : '开始导入' }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onMounted } from 'vue'
import { UploadCloud, Download, Upload, Loader2, FileUp } from 'lucide-vue-next'
import { instanceApi } from '../../api/instance'
import { queryApi, connectionApi } from '../../api'

const fileInput = ref<HTMLInputElement | null>(null)
const importFile = ref<File | null>(null)
const exporting = ref(false)
const importing = ref(false)
const exportDbs = ref<string[]>([])
const importResult = ref<{ success: boolean; message: string } | null>(null)
const exportMsg = ref<{ success: boolean; text: string } | null>(null)
const instances = ref<any[]>([])

const exportForm = reactive({ connId: null as number | null, database: '', sql: '', format: 'csv' })
const importForm = reactive({ connId: null as number | null, database: '', table: '', mode: 'append' })

onMounted(async () => {
  const res: any = await instanceApi.list().catch(() => [])
  instances.value = Array.isArray(res) ? res : (res?.data ?? [])
})

async function loadExportDbs() {
  exportDbs.value = []
  if (!exportForm.connId) return
  try {
    const res: any = await connectionApi.getDatabases(exportForm.connId)
    exportDbs.value = res?.databases || []
  } catch {
    // fallback: 尝试实例接口
    try {
      const res: any = await instanceApi.getDatabases(exportForm.connId)
      exportDbs.value = res?.databases || []
    } catch { }
  }
}

async function doExport() {
  if (!exportForm.connId || !exportForm.sql) return
  exporting.value = true
  exportMsg.value = null
  try {
    const res: any = await queryApi.exportData({
      connection_id: exportForm.connId,
      database: exportForm.database,
      sql: exportForm.sql,
    }, exportForm.format)
    const blob = new Blob([res], { type: exportForm.format === 'csv' ? 'text/csv' : 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `export_${Date.now()}.${exportForm.format}`
    a.click()
    URL.revokeObjectURL(url)
    exportMsg.value = { success: true, text: `导出成功（${exportForm.format.toUpperCase()} 格式）` }
  } catch (e: any) {
    exportMsg.value = { success: false, text: e?.detail || e?.message || '导出失败' }
  } finally {
    exporting.value = false
  }
}

function handleFileChange(e: Event) {
  const input = e.target as HTMLInputElement
  importFile.value = input.files?.[0] || null
  importResult.value = null
}

function handleDrop(e: DragEvent) {
  importFile.value = e.dataTransfer?.files?.[0] || null
  importResult.value = null
}

async function doImport() {
  if (!importFile.value || !importForm.connId || !importForm.table) return
  importing.value = true
  importResult.value = null
  try {
    const fd = new FormData()
    fd.append('connection_id', String(importForm.connId))
    fd.append('database', importForm.database)
    fd.append('table', importForm.table)
    fd.append('mode', importForm.mode)
    fd.append('file', importFile.value)
    const res: any = await queryApi.importData(fd)
    importResult.value = { success: true, message: res?.message || '导入成功' }
    importFile.value = null
    if (fileInput.value) fileInput.value.value = ''
  } catch (e: any) {
    importResult.value = { success: false, message: e?.detail || e?.message || '导入失败' }
  } finally {
    importing.value = false
  }
}
</script>
