<template>
  <div class="p-6 h-full overflow-y-auto">
    <div class="max-w-2xl mx-auto">
      <h1 class="text-xl font-bold text-white mb-6 flex items-center gap-2">
        <Upload class="w-5 h-5 text-warning" /> 数据导入
      </h1>

      <div class="card p-6 space-y-4">
        <div>
          <label class="text-text-secondary text-sm block mb-1.5">实例</label>
          <select v-model="importForm.connId" @change="onConnChange" class="input-field text-sm">
            <option :value="null">选择实例</option>
            <option v-for="c in instances.filter((c: any) => ['mysql','postgresql'].includes(c.db_type))" :key="c.id" :value="c.id">
              {{ c.name }} ({{ c.db_type }})
            </option>
          </select>
        </div>
        <div>
          <label class="text-text-secondary text-sm block mb-1.5">目标数据库</label>
          <select v-model="importForm.database" @change="onDbChange" class="input-field text-sm" :disabled="!importForm.connId || loadingDbs">
            <option value="">选择数据库</option>
            <option v-for="db in databases" :key="db" :value="db">{{ db }}</option>
          </select>
        </div>
        <div>
          <label class="text-text-secondary text-sm block mb-1.5">目标表名</label>
          <select v-model="importForm.table" class="input-field text-sm" :disabled="!importForm.database || loadingTables">
            <option value="">选择表</option>
            <option v-for="t in tables" :key="t" :value="t">{{ t }}</option>
          </select>
        </div>
        <div>
          <label class="text-text-secondary text-sm block mb-1.5">导入模式</label>
          <div class="flex gap-2">
            <button v-for="m in [{ v: 'append', l: '追加' }, { v: 'replace', l: '替换' }]" :key="m.v"
              @click="importForm.mode = m.v"
              class="flex-1 py-1.5 text-xs rounded-lg border transition-all"
              :class="importForm.mode === m.v
                ? 'border-warning bg-warning/10 text-warning'
                : 'border-border text-text-secondary hover:border-border-light'">
              {{ m.l }}
            </button>
          </div>
        </div>
        <div>
          <label class="text-text-secondary text-sm block mb-2">选择文件</label>
          <div class="border-2 border-dashed border-border rounded-xl p-8 text-center cursor-pointer
                      hover:border-primary/50 transition-colors"
            @click="fileInput?.click()" @dragover.prevent @drop.prevent="handleDrop">
            <input ref="fileInput" type="file" accept=".csv,.json" class="hidden" @change="handleFileChange" />
            <FileUp class="w-9 h-9 mx-auto mb-2 text-text-secondary opacity-40" />
            <p class="text-sm text-text-secondary">{{ importFile?.name || '点击或拖拽文件到此处' }}</p>
            <p class="text-xs text-text-secondary/50 mt-1">支持 CSV、JSON 格式</p>
          </div>
        </div>
        <div v-if="importResult" class="text-sm rounded-lg px-3 py-2"
          :class="importResult.success ? 'bg-success/10 text-success' : 'bg-error/10 text-error'">
          {{ importResult.message }}
        </div>
        <button @click="doImport" :disabled="importing || !importFile || !importForm.connId || !importForm.table"
          class="btn-primary w-full flex items-center justify-center gap-2 text-sm disabled:opacity-40 py-2.5">
          <Loader2 v-if="importing" class="w-4 h-4 animate-spin" />
          <Upload v-else class="w-4 h-4" />
          {{ importing ? '导入中...' : '开始导入' }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onMounted } from 'vue'
import { Upload, Loader2, FileUp } from 'lucide-vue-next'
import { instanceApi } from '../../api/instance'
import { connectionApi, queryApi } from '../../api'

const fileInput = ref<HTMLInputElement | null>(null)
const importFile = ref<File | null>(null)
const importing = ref(false)
const importResult = ref<{ success: boolean; message: string } | null>(null)
const instances = ref<any[]>([])
const databases = ref<string[]>([])
const tables = ref<string[]>([])
const loadingDbs = ref(false)
const loadingTables = ref(false)
const importForm = reactive({ connId: null as number | null, database: '', table: '', mode: 'append' })

onMounted(async () => {
  const res: any = await instanceApi.list().catch(() => [])
  instances.value = Array.isArray(res) ? res : (res?.data ?? [])
})

async function onConnChange() {
  importForm.database = ''
  importForm.table = ''
  databases.value = []
  tables.value = []
  if (!importForm.connId) return
  loadingDbs.value = true
  const res: any = await connectionApi.getDatabases(importForm.connId).catch(() => null)
  databases.value = res?.databases || []
  loadingDbs.value = false
}

async function onDbChange() {
  importForm.table = ''
  tables.value = []
  if (!importForm.connId || !importForm.database) return
  loadingTables.value = true
  const res: any = await connectionApi.getTables(importForm.connId, importForm.database).catch(() => null)
  tables.value = (res?.tables || []).map((t: any) => t.name || t)
  loadingTables.value = false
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
  const fd = new FormData()
  fd.append('connection_id', String(importForm.connId))
  fd.append('database', importForm.database)
  fd.append('table', importForm.table)
  fd.append('mode', importForm.mode)
  fd.append('file', importFile.value)
  const res: any = await queryApi.importData(fd).catch((e: any) => {
    importResult.value = { success: false, message: e?.detail || e?.message || '导入失败' }
    return null
  })
  if (res) {
    importResult.value = { success: true, message: res?.message || '导入成功' }
    importFile.value = null
    if (fileInput.value) fileInput.value.value = ''
  }
  importing.value = false
}
</script>
