<template>
  <div class="p-6 h-full overflow-y-auto">
    <div class="max-w-2xl mx-auto">
      <h1 class="text-xl font-bold text-white mb-6 flex items-center gap-2">
        <Download class="w-5 h-5 text-success" /> 数据导出
      </h1>

      <div class="card p-6 space-y-4">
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
            class="input-field font-mono text-xs h-28 resize-none"></textarea>
        </div>
        <div>
          <label class="text-text-secondary text-sm block mb-1.5">导出格式</label>
          <div class="flex gap-2">
            <button v-for="fmt in ['csv', 'json']" :key="fmt" @click="exportForm.format = fmt"
              class="flex-1 py-1.5 text-xs rounded-lg border transition-all"
              :class="exportForm.format === fmt
                ? 'border-success bg-success/15 text-success'
                : 'border-border text-text-secondary hover:border-border-light'">
              {{ fmt.toUpperCase() }}
            </button>
          </div>
        </div>
        <div v-if="exportMsg" class="text-xs rounded-lg px-3 py-2"
          :class="exportMsg.success ? 'bg-success/10 text-success' : 'bg-error/10 text-error'">
          {{ exportMsg.text }}
        </div>
        <button @click="doExport" :disabled="exporting || !exportForm.connId || !exportForm.sql"
          class="btn-primary w-full flex items-center justify-center gap-2 text-sm disabled:opacity-40 py-2.5">
          <Loader2 v-if="exporting" class="w-4 h-4 animate-spin" />
          <Download v-else class="w-4 h-4" />
          {{ exporting ? '导出中...' : '开始导出' }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onMounted } from 'vue'
import { Download, Loader2 } from 'lucide-vue-next'
import { instanceApi } from '../../api/instance'
import { queryApi, connectionApi } from '../../api'

const exporting = ref(false)
const exportDbs = ref<string[]>([])
const exportMsg = ref<{ success: boolean; text: string } | null>(null)
const instances = ref<any[]>([])
const exportForm = reactive({ connId: null as number | null, database: '', sql: '', format: 'csv' })

onMounted(async () => {
  const res: any = await instanceApi.list().catch(() => [])
  instances.value = Array.isArray(res) ? res : (res?.data ?? [])
})

async function loadExportDbs() {
  exportDbs.value = []
  if (!exportForm.connId) return
  const res: any = await connectionApi.getDatabases(exportForm.connId).catch(() => null)
  if (res?.databases) { exportDbs.value = res.databases; return }
  const res2: any = await instanceApi.getDatabases(exportForm.connId).catch(() => null)
  exportDbs.value = res2?.databases || []
}

async function doExport() {
  if (!exportForm.connId || !exportForm.sql) return
  exporting.value = true
  exportMsg.value = null
  const res: any = await queryApi.exportData({
    connection_id: exportForm.connId,
    database: exportForm.database,
    sql: exportForm.sql,
  }, exportForm.format).catch((e: any) => {
    exportMsg.value = { success: false, text: e?.detail || e?.message || '导出失败' }
    return null
  })
  if (res) {
    const blob = new Blob([res], { type: exportForm.format === 'csv' ? 'text/csv' : 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `export_${Date.now()}.${exportForm.format}`
    a.click()
    URL.revokeObjectURL(url)
    exportMsg.value = { success: true, text: `导出成功（${exportForm.format.toUpperCase()} 格式）` }
  }
  exporting.value = false
}
</script>
