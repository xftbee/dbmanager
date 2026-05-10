<template>
  <div class="h-full overflow-y-auto px-5 py-4">
    <!-- Stats Cards -->
    <div class="grid grid-cols-4 gap-3 mb-4">
      <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <div class="flex items-center gap-2 mb-2">
          <Database class="w-3.5 h-3.5 text-blue-400" />
          <span class="text-[11px] text-gray-500">源表</span>
        </div>
        <p class="text-lg font-bold text-white font-mono">{{ config.source_table || '-' }}</p>
      </div>
      <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <div class="flex items-center gap-2 mb-2">
          <Archive class="w-3.5 h-3.5 text-purple-400" />
          <span class="text-[11px] text-gray-500">目标表</span>
        </div>
        <p class="text-lg font-bold text-white font-mono">{{ config.dest_table || '-' }}</p>
      </div>
      <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <div class="flex items-center gap-2 mb-2">
          <Rows3 class="w-3.5 h-3.5 text-green-400" />
          <span class="text-[11px] text-gray-500">预估行数</span>
        </div>
        <p class="text-lg font-bold text-white font-mono">{{ preview.estimated_rows?.toLocaleString() || '0' }}</p>
      </div>
      <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <div class="flex items-center gap-2 mb-2">
          <Layers class="w-3.5 h-3.5 text-amber-400" />
          <span class="text-[11px] text-gray-500">批次</span>
        </div>
        <p class="text-lg font-bold text-white font-mono">{{ preview.batch_count || 0 }}</p>
      </div>
    </div>

    <div class="grid grid-cols-2 gap-4">
      <!-- Left: Config -->
      <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <h3 class="text-sm font-medium text-white mb-4 flex items-center gap-2">
          <Settings class="w-3.5 h-3.5 text-indigo-400" />
          归档配置
        </h3>

        <div class="space-y-3">
          <div>
            <label class="text-[11px] text-gray-500 block mb-1">源数据库</label>
            <select v-model="config.source_database" @change="loadTables"
              class="w-full px-3 py-2 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none cursor-pointer"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
              <option v-for="db in databases" :key="db" :value="db" style="background: #1a2744">{{ db }}</option>
            </select>
          </div>

          <div>
            <label class="text-[11px] text-gray-500 block mb-1">源表</label>
            <select v-model="config.source_table" @change="loadColumns"
              class="w-full px-3 py-2 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none cursor-pointer"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
              <option value="" style="background: #1a2744">-- 选择表 --</option>
              <option v-for="t in tables" :key="t.Name" :value="t.Name" style="background: #1a2744">
                {{ t.Name }} ({{ t.Rows?.toLocaleString() || 0 }} 行)
              </option>
            </select>
          </div>

          <div>
            <label class="text-[11px] text-gray-500 block mb-1">目标表名</label>
            <input v-model="config.dest_table" placeholder="默认: {源表}_archive"
              class="w-full px-3 py-2 text-xs rounded-lg text-gray-300 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
          </div>

          <div>
            <label class="text-[11px] text-gray-500 block mb-1">时间分区列 *</label>
            <select v-model="config.time_column"
              class="w-full px-3 py-2 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none cursor-pointer"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
              <option value="" style="background: #1a2744">-- 选择列 --</option>
              <option v-for="c in columns" :key="c.Field" :value="c.Field" style="background: #1a2744">
                {{ c.Field }} ({{ c.Type }})
              </option>
            </select>
          </div>

          <div>
            <label class="text-[11px] text-gray-500 block mb-1">附加条件 (WHERE)</label>
            <input v-model="config.condition" placeholder="如: status = 'completed'"
              class="w-full px-3 py-2 text-xs rounded-lg text-gray-300 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
          </div>

          <div class="grid grid-cols-2 gap-2">
            <div>
              <label class="text-[11px] text-gray-500 block mb-1">最大行数</label>
              <input v-model.number="config.max_rows" type="number"
                class="w-full px-3 py-2 text-xs rounded-lg text-gray-300 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
            </div>
            <div>
              <label class="text-[11px] text-gray-500 block mb-1">批次大小</label>
              <input v-model.number="config.batch_size" type="number"
                class="w-full px-3 py-2 text-xs rounded-lg text-gray-300 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
            </div>
          </div>

          <label class="flex items-center gap-2 cursor-pointer">
            <input type="checkbox" v-model="config.delete_after"
              class="w-4 h-4 rounded accent-red-500" />
            <span class="text-xs text-red-400">归档后删除源数据（需谨慎）</span>
          </label>

          <div class="flex gap-2 pt-2">
            <button @click="previewArchive" :disabled="!canPreview || previewing"
              class="flex-1 flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg text-xs font-medium transition-all"
              :class="canPreview && !previewing
                ? 'text-white cursor-pointer'
                : 'text-gray-500 cursor-not-allowed'"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
              <Search v-if="!previewing" class="w-3.5 h-3.5" />
              <RefreshCw v-else class="w-3.5 h-3.5 animate-spin" />
              {{ previewing ? '预览中...' : '预览' }}
            </button>
            <button @click="startArchive" :disabled="!canStart || archiving"
              class="flex-1 flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg text-xs font-medium transition-all"
              :class="canStart && !archiving
                ? 'text-white cursor-pointer'
                : 'text-gray-500 cursor-not-allowed'"
              style="background: linear-gradient(135deg, #6366f1, #1e90ff)">
              <Play v-if="!archiving" class="w-3.5 h-3.5" />
              <RefreshCw v-else class="w-3.5 h-3.5 animate-spin" />
              {{ archiving ? '归档中...' : '开始归档' }}
            </button>
          </div>
        </div>
      </div>

      <!-- Right: Preview & Progress -->
      <div class="rounded-xl p-4 flex flex-col gap-4"
        style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <h3 class="text-sm font-medium text-white flex items-center gap-2">
          <Eye class="w-3.5 h-3.5 text-cyan-400" />
          预览与进度
        </h3>

        <!-- Progress -->
        <div v-if="currentTask" class="space-y-3">
          <div class="flex items-center justify-between text-xs">
            <span class="text-gray-400">{{ currentTask.status === 'running' ? '归档中' : currentTask.status }}</span>
            <span class="text-white font-mono font-bold">{{ currentTask.progress_pct?.toFixed(1) }}%</span>
          </div>
          <div class="h-2 rounded-full overflow-hidden" style="background: rgba(255,255,255,0.05)">
            <div class="h-full rounded-full transition-all duration-500"
              :class="currentTask.status === 'failed' ? 'bg-red-500' : 'bg-gradient-to-r from-indigo-500 to-blue-500'"
              :style="{ width: currentTask.progress_pct + '%' }">
            </div>
          </div>
          <div class="grid grid-cols-3 gap-2 text-center">
            <div class="rounded-lg p-2" style="background: rgba(255,255,255,0.03)">
              <p class="text-lg font-bold text-white font-mono">{{ currentTask.archived_rows?.toLocaleString() }}</p>
              <p class="text-[10px] text-gray-500">已归档</p>
            </div>
            <div class="rounded-lg p-2" style="background: rgba(255,255,255,0.03)">
              <p class="text-lg font-bold text-red-400 font-mono">{{ currentTask.deleted_rows?.toLocaleString() }}</p>
              <p class="text-[10px] text-gray-500">已删除</p>
            </div>
            <div class="rounded-lg p-2" style="background: rgba(255,255,255,0.03)">
              <p class="text-lg font-bold text-gray-400 font-mono">{{ currentTask.current_batch }}/{{ currentTask.total_batches }}</p>
              <p class="text-[10px] text-gray-500">批次</p>
            </div>
          </div>
          <div v-if="currentTask.error_message" class="p-2 rounded-lg text-xs text-red-400"
            style="background: rgba(255,71,87,0.08)">
            {{ currentTask.error_message }}
          </div>
          <button @click="cancelArchive"
            class="w-full px-3 py-1.5 rounded-lg text-xs text-red-400 transition-all hover:bg-red-500/10"
            style="border: 1px solid rgba(255,71,87,0.2)">
            取消归档
          </button>
        </div>

        <!-- Preview Info -->
        <div v-else-if="preview.estimated_rows > 0" class="space-y-2">
          <div class="flex items-center justify-between text-xs">
            <span class="text-gray-400">预估</span>
            <span class="text-white font-mono font-bold">{{ preview.estimated_rows?.toLocaleString() }} 行</span>
          </div>
          <div class="flex items-center justify-between text-xs">
            <span class="text-gray-400">批次</span>
            <span class="text-white font-mono">{{ preview.batch_count }} 批</span>
          </div>
          <div v-if="preview.time_range" class="flex items-center justify-between text-xs">
            <span class="text-gray-400">时间范围</span>
            <span class="text-gray-300 font-mono">{{ preview.time_range.min }} ~ {{ preview.time_range.max }}</span>
          </div>

          <!-- Sample Data -->
          <div v-if="preview.sample_rows?.length > 0">
            <p class="text-[11px] text-gray-500 mb-2">样本数据（前5条）</p>
            <div class="overflow-x-auto">
              <table class="w-full text-[10px]">
                <thead>
                  <tr>
                    <th v-for="k in Object.keys(preview.sample_rows[0])" :key="k"
                      class="px-2 py-1 text-left text-gray-500 font-medium whitespace-nowrap">
                      {{ k }}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(row, i) in preview.sample_rows" :key="i">
                    <td v-for="(v, k) in row" :key="k"
                      class="px-2 py-1 text-gray-400 font-mono whitespace-nowrap max-w-[120px] overflow-hidden text-ellipsis">
                      {{ v }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>

        <div v-else class="flex-1 flex flex-col items-center justify-center text-center">
          <Archive class="w-8 h-8 text-gray-700 mx-auto mb-2" />
          <p class="text-xs text-gray-600">配置参数后点击预览</p>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, inject } from 'vue'
import { Database, Archive, Rows3, Layers, Settings, Search, Play, Eye, RefreshCw } from 'lucide-vue-next'
import { opsApi } from '@/api/ops'
import { queryApi } from '@/api'

const props = defineProps<{ instanceId: number }>()
const selectedInstanceId = inject<any>('selectedInstanceId', ref(0))

const databases = ref<any[]>([])
const tables = ref<any[]>([])
const columns = ref<any[]>([])

const config = ref({
  source_database: '',
  source_table: '',
  dest_table: '',
  time_column: '',
  condition: '',
  max_rows: 100000,
  batch_size: 1000,
  delete_after: false
})

const preview = ref<any>({})
const previewing = ref(false)
const archiving = ref(false)
const currentTask = ref<any>(null)
const currentTaskId = ref('')

const canPreview = computed(() => !!config.value.source_table && !!config.value.time_column)
const canStart = computed(() => canPreview.value && preview.value.estimated_rows > 0)

async function loadDatabases() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId) return
  try {
    const res: any = await queryApi.execute({ connection_id: instId, sql: 'SHOW DATABASES' })
    databases.value = (res?.rows || []).map((r: any) => r[0]).filter((d: string) => !['information_schema', 'performance_schema', 'mysql', 'sys'].includes(d))
    if (databases.value.length > 0) {
      config.value.source_database = databases.value[0]
      loadTables()
    }
  } catch (e) {
    console.error('加载数据库失败', e)
  }
}

async function loadTables() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId || !config.value.source_database) return
  try {
    const res: any = await opsApi.listArchiveTables(instId, config.value.source_database)
    tables.value = res?.tables || []
  } catch (e) {
    console.error('加载表失败', e)
  }
}

async function loadColumns() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId || !config.value.source_table) return
  config.value.dest_table = `${config.value.source_table}_archive`
  columns.value = []
  try {
    const res: any = await queryApi.execute({
      connection_id: instId,
      sql: `SHOW COLUMNS FROM \`${config.value.source_table}\``
    })
    columns.value = res?.rows || []
  } catch (e) {
    console.error('加载列失败', e)
  }
}

async function previewArchive() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId) return
  previewing.value = true
  try {
    const res: any = await opsApi.previewArchive({
      instance_id: instId,
      source_database: config.value.source_database,
      source_table: config.value.source_table,
      dest_table: config.value.dest_table || undefined,
      time_column: config.value.time_column,
      condition: config.value.condition || undefined,
      max_rows: config.value.max_rows,
      batch_size: config.value.batch_size
    })
    preview.value = res || {}
  } catch (e: any) {
    console.error('预览失败', e)
  } finally {
    previewing.value = false
  }
}

async function startArchive() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId) return
  archiving.value = true
  try {
    const res: any = await opsApi.runArchive({
      instance_id: instId,
      source_database: config.value.source_database,
      source_table: config.value.source_table,
      dest_table: config.value.dest_table || undefined,
      time_column: config.value.time_column,
      condition: config.value.condition || undefined,
      max_rows: config.value.max_rows,
      batch_size: config.value.batch_size,
      delete_after: config.value.delete_after
    })
    currentTask.value = res
    currentTaskId.value = res?.task_id
    // 轮询状态
    pollStatus()
  } catch (e) {
    console.error('启动归档失败', e)
    archiving.value = false
  }
}

async function pollStatus() {
  const instId = selectedInstanceId.value || props.instanceId
  while (currentTask.value?.status === 'running') {
    try {
      const res: any = await opsApi.getArchiveStatus(instId, currentTaskId.value)
      currentTask.value = res
      if (currentTask.value.status !== 'running') {
        archiving.value = false
        break
      }
    } catch {}
    await new Promise(r => setTimeout(r, 2000))
  }
  archiving.value = false
}

async function cancelArchive() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId || !currentTaskId.value) return
  try {
    await opsApi.cancelArchive(instId, currentTaskId.value)
    currentTask.value = null
  } catch (e) {
    console.error('取消归档失败', e)
  }
}

import { queryApi } from '@/api'
import { watch } from 'vue'
watch(selectedInstanceId, () => {
  loadDatabases()
}, { immediate: true })
</script>
