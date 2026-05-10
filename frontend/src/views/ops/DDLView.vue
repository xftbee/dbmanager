<template>
  <div class="h-full overflow-y-auto px-5 py-4">
    <!-- Prerequisites Check -->
    <div v-if="prereq && !prereq.gh_ost?.available"
      class="mb-4 rounded-xl p-4 flex items-start gap-3"
      style="background: rgba(255,71,87,0.08); border: 1px solid rgba(255,71,87,0.2)">
      <AlertCircle class="w-4 h-4 text-red-400 flex-shrink-0 mt-0.5" />
      <div>
        <p class="text-xs font-medium text-red-400">gh-ost 未安装</p>
        <p class="text-[11px] text-gray-500 mt-0.5">{{ prereq.gh_ost?.install_hint || '请在服务器安装 gh-ost' }}</p>
      </div>
    </div>
    <div v-if="prereq && !prereq.binlog?.is_ready && prereq.gh_ost?.available"
      class="mb-4 rounded-xl p-4 flex items-start gap-3"
      style="background: rgba(245,158,11,0.08); border: 1px solid rgba(245,158,11,0.2)">
      <AlertTriangle class="w-4 h-4 text-amber-400 flex-shrink-0 mt-0.5" />
      <div>
        <p class="text-xs font-medium text-amber-400">Binlog 配置异常</p>
        <p class="text-[11px] text-gray-500 mt-0.5">{{ prereq.binlog?.warning }}</p>
      </div>
    </div>

    <!-- Ready Banner -->
    <div v-if="prereq?.ready"
      class="mb-4 rounded-xl p-3 flex items-center gap-3"
      style="background: rgba(0,217,165,0.06); border: 1px solid rgba(0,217,165,0.15)">
      <CheckCircle class="w-4 h-4 text-green-400" />
      <div class="flex items-center gap-4 text-[11px] text-gray-400">
        <span>gh-ost: <span class="text-green-400">{{ prereq.gh_ost?.version }}</span></span>
        <span>binlog: <span class="text-green-400">{{ prereq.binlog?.binlog_format }}</span></span>
      </div>
    </div>

    <!-- Task List -->
    <div v-if="tasks.length > 0" class="mb-4 rounded-xl p-4"
      style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
      <h3 class="text-sm font-medium text-white mb-3 flex items-center gap-2">
        <ListTodo class="w-3.5 h-3.5 text-purple-400" />
        DDL 任务列表
      </h3>
      <div class="space-y-2">
        <div v-for="t in tasks" :key="t.task_id"
          class="flex items-center justify-between px-3 py-2 rounded-lg cursor-pointer transition-all hover:bg-white/[0.03]"
          :class="currentTaskId === t.task_id ? 'bg-indigo-500/10 border border-indigo-500/20' : 'border border-transparent'"
          style="border: 1px solid rgba(255,255,255,0.04)"
          @click="selectTask(t)">
          <div class="flex items-center gap-3">
            <span class="px-1.5 py-0.5 rounded text-[10px] font-bold"
              :class="getStatusClass(t.status)">{{ t.status }}</span>
            <span class="text-xs text-gray-300 font-mono">{{ t.database }}.{{ t.table }}</span>
            <span class="text-[11px] text-gray-600 truncate max-w-[200px]">{{ t.alter_statement }}</span>
          </div>
          <div class="flex items-center gap-2">
            <span class="text-xs font-mono text-gray-500">{{ t.progress_pct?.toFixed(1) }}%</span>
            <button v-if="t.status === 'running'" @click.stop="cancelTask(t.task_id)"
              class="text-[11px] text-red-400 hover:bg-red-500/10 px-2 py-0.5 rounded">
              取消
            </button>
          </div>
        </div>
      </div>
    </div>

    <div class="grid grid-cols-2 gap-4">
      <!-- Left: Config -->
      <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <h3 class="text-sm font-medium text-white mb-4 flex items-center gap-2">
          <Wand2 class="w-3.5 h-3.5 text-indigo-400" />
          无锁 DDL 配置
        </h3>

        <div class="space-y-3">
          <div>
            <label class="text-[11px] text-gray-500 block mb-1">数据库</label>
            <select v-model="config.database" @change="loadDDLTables"
              class="w-full px-3 py-2 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none cursor-pointer"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
              <option v-for="db in databases" :key="db" :value="db" style="background: #1a2744">{{ db }}</option>
            </select>
          </div>

          <div>
            <label class="text-[11px] text-gray-500 block mb-1">目标表</label>
            <select v-model="config.table" @change="loadTableInfo"
              class="w-full px-3 py-2 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none cursor-pointer"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
              <option value="" style="background: #1a2744">-- 选择表 --</option>
              <option v-for="t in tables" :key="t.Name" :value="t.Name" style="background: #1a2744">
                {{ t.Name }} ({{ t.Rows?.toLocaleString() || 0 }} 行)
              </option>
            </select>
          </div>

          <div>
            <label class="text-[11px] text-gray-500 block mb-1">表信息</label>
            <div class="p-2 rounded-lg text-[11px]" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
              <p class="text-gray-400">行数: <span class="text-white font-mono">{{ tableInfo.row_count?.toLocaleString() || 0 }}</span></p>
              <p class="text-gray-400 font-mono mt-1 text-[10px] whitespace-pre-wrap">{{ tableInfo.create_statement?.slice(0, 200) || '未选择表' }}</p>
            </div>
          </div>

          <div>
            <label class="text-[11px] text-gray-500 block mb-1">DDL 语句 *</label>
            <textarea v-model="config.alter_statement" rows="3" placeholder="如: ADD COLUMN new_col INT DEFAULT 0"
              class="w-full px-3 py-2 text-xs rounded-lg text-gray-300 focus:outline-none resize-none font-mono"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
            </textarea>
          </div>

          <div class="grid grid-cols-2 gap-2">
            <div>
              <label class="text-[11px] text-gray-500 block mb-1">批次大小</label>
              <input v-model.number="config.batch_size" type="number"
                class="w-full px-3 py-2 text-xs rounded-lg text-gray-300 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
            </div>
            <div>
              <label class="text-[11px] text-gray-500 block mb-1">超时(秒)</label>
              <input v-model.number="config.timeout" type="number"
                class="w-full px-3 py-2 text-xs rounded-lg text-gray-300 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
            </div>
          </div>

          <button @click="startDDL" :disabled="!canStart || starting"
            class="w-full flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg text-xs font-medium transition-all"
            :class="canStart && !starting ? 'text-white cursor-pointer' : 'text-gray-500 cursor-not-allowed'"
            style="background: linear-gradient(135deg, #6366f1, #1e90ff)">
            <Play v-if="!starting" class="w-3.5 h-3.5" />
            <RefreshCw v-else class="w-3.5 h-3.5 animate-spin" />
            {{ starting ? '启动中...' : '执行无锁DDL' }}
          </button>
        </div>
      </div>

      <!-- Right: Progress & Log -->
      <div class="rounded-xl p-4 flex flex-col gap-4"
        style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <h3 class="text-sm font-medium text-white flex items-center gap-2">
          <Activity class="w-3.5 h-3.5 text-cyan-400" />
          任务进度
        </h3>

        <div v-if="currentTask" class="space-y-3 flex-1">
          <!-- Phase Progress -->
          <div class="flex items-center justify-between text-xs">
            <span class="text-gray-400">阶段: <span class="text-white">{{ currentTask.phase }}</span></span>
            <span class="text-white font-mono font-bold">{{ currentTask.progress_pct?.toFixed(1) }}%</span>
          </div>
          <div class="h-2 rounded-full overflow-hidden" style="background: rgba(255,255,255,0.05)">
            <div class="h-full rounded-full transition-all duration-500 bg-gradient-to-r from-indigo-500 to-purple-500"
              :style="{ width: currentTask.progress_pct + '%' }">
            </div>
          </div>

          <!-- Stats -->
          <div class="grid grid-cols-2 gap-2">
            <div class="rounded-lg p-2 text-center" style="background: rgba(255,255,255,0.03)">
              <p class="text-lg font-bold text-white font-mono">{{ currentTask.copied_rows?.toLocaleString() }}</p>
              <p class="text-[10px] text-gray-500">已复制行</p>
            </div>
            <div class="rounded-lg p-2 text-center" style="background: rgba(255,255,255,0.03)">
              <p class="text-lg font-bold text-gray-400 font-mono">{{ currentTask.total_rows?.toLocaleString() }}</p>
              <p class="text-[10px] text-gray-500">总行数</p>
            </div>
          </div>

          <!-- Last Log -->
          <div class="flex-1">
            <p class="text-[11px] text-gray-500 mb-1">最近日志</p>
            <pre class="text-[10px] text-gray-400 font-mono p-2 rounded-lg h-32 overflow-y-auto"
              style="background: rgba(0,0,0,0.2); border: 1px solid rgba(255,255,255,0.04)">
{{ currentTask.last_log || '等待日志...' }}
            </pre>
          </div>

          <div v-if="currentTask.error_message" class="p-2 rounded-lg text-xs text-red-400"
            style="background: rgba(255,71,87,0.08)">
            {{ currentTask.error_message }}
          </div>

          <button v-if="currentTask.status === 'running'" @click="cancelTask(currentTask.task_id)"
            class="w-full px-3 py-1.5 rounded-lg text-xs text-red-400 transition-all hover:bg-red-500/10"
            style="border: 1px solid rgba(255,71,87,0.2)">
            取消任务
          </button>
        </div>

        <div v-else class="flex-1 flex flex-col items-center justify-center text-center">
          <Wand2 class="w-8 h-8 text-gray-700 mx-auto mb-2" />
          <p class="text-xs text-gray-600">选择表并输入 DDL 语句后启动</p>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, inject, onMounted, onUnmounted } from 'vue'
import { AlertCircle, AlertTriangle, CheckCircle, Wand2, Activity, Play, RefreshCw, ListTodo } from 'lucide-vue-next'
import { opsApi } from '@/api/ops'
import { queryApi } from '@/api'

const props = defineProps<{ instanceId: number }>()
const selectedInstanceId = inject<any>('selectedInstanceId', ref(0))

const prereq = ref<any>(null)
const tasks = ref<any[]>([])
const currentTask = ref<any>(null)
const currentTaskId = ref('')

const databases = ref<any[]>([])
const tables = ref<any[]>([])
const tableInfo = ref<any>({})

const config = ref({
  database: '',
  table: '',
  alter_statement: '',
  batch_size: 1000,
  timeout: 3600
})

const starting = ref(false)

const canStart = computed(() => !!config.value.table && !!config.value.alter_statement.trim())

let pollTimer: any = null

function getStatusClass(status: string) {
  const map: Record<string, string> = {
    running: 'bg-green-500/15 text-green-400',
    completed: 'bg-blue-500/15 text-blue-400',
    failed: 'bg-red-500/15 text-red-400',
    cancelled: 'bg-gray-500/15 text-gray-400'
  }
  return map[status] || 'bg-gray-500/15 text-gray-400'
}

async function checkPrereq() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId) return
  try {
    const res: any = await opsApi.checkDDLPrerequisites(instId)
    prereq.value = res
  } catch (e) {
    console.error('检查前置条件失败', e)
  }
}

async function loadDatabases() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId) return
  try {
    const res: any = await queryApi.execute({ connection_id: instId, sql: 'SHOW DATABASES' })
    databases.value = (res?.rows || []).map((r: any) => r[0]).filter((d: string) => !['information_schema', 'performance_schema', 'mysql', 'sys'].includes(d))
    if (databases.value.length > 0) {
      config.value.database = databases.value[0]
      loadDDLTables()
    }
  } catch {}
}

async function loadDDLTables() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId || !config.value.database) return
  try {
    const res: any = await opsApi.listArchiveTables(instId, config.value.database)
    tables.value = res?.tables || []
  } catch {}
}

async function loadTableInfo() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId || !config.value.table) return
  try {
    const res: any = await opsApi.getDDLTableInfo(instId, config.value.database, config.value.table)
    tableInfo.value = res || {}
  } catch {}
}

async function startDDL() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId) return
  starting.value = true
  try {
    const res: any = await opsApi.startOnlineDDL({
      instance_id: instId,
      database: config.value.database,
      table: config.value.table,
      alter_statement: config.value.alter_statement,
      batch_size: config.value.batch_size,
      timeout: config.value.timeout
    })
    currentTask.value = res
    currentTaskId.value = res?.task_id
    await loadTasks()
    startPolling()
  } catch (e) {
    console.error('启动 DDL 失败', e)
  } finally {
    starting.value = false
  }
}

async function loadTasks() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId) return
  try {
    const res: any = await opsApi.listDDLTasks(instId)
    tasks.value = res?.tasks || []
  } catch {}
}

function selectTask(t: any) {
  currentTask.value = t
  currentTaskId.value = t.task_id
}

async function cancelTask(taskId: string) {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId) return
  try {
    await opsApi.cancelDDL(instId, taskId)
    await loadTasks()
    if (currentTaskId.value === taskId) {
      currentTask.value = null
    }
  } catch {}
}

function startPolling() {
  stopPolling()
  pollTimer = setInterval(async () => {
    if (!currentTaskId.value) return
    const instId = selectedInstanceId.value || props.instanceId
    if (!instId) return
    try {
      const res: any = await opsApi.getDDLStatus(instId, currentTaskId.value)
      currentTask.value = res
      if (currentTask.value.status !== 'running') {
        stopPolling()
        await loadTasks()
      }
    } catch {}
  }, 3000)
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

onMounted(() => {
  checkPrereq()
  loadDatabases()
  loadTasks()
})

onUnmounted(() => {
  stopPolling()
})
</script>
