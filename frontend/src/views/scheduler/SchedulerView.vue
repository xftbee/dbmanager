<template>
  <div class="h-full overflow-y-auto" style="background: #111827">
    <div class="px-5 py-4 max-w-5xl mx-auto">

      <!-- Header -->
      <div class="flex items-center justify-between mb-5">
        <div class="flex items-center gap-2">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center"
            style="background: rgba(99,102,241,0.12); border: 1px solid rgba(99,102,241,0.25)">
            <Clock class="w-4 h-4 text-indigo-400" />
          </div>
          <div>
            <h1 class="text-base font-bold text-white">定时任务</h1>
            <p class="text-[11px] text-gray-600">Cron 表达式 · 周期执行 · 执行历史</p>
          </div>
        </div>
        <button @click="showCreateModal = true"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-white"
          style="background: linear-gradient(135deg, #6366f1, #1E90FF)">
          <Plus class="w-3.5 h-3.5" /> 新建任务
        </button>
      </div>

      <!-- Task List -->
      <div v-if="tasks.length" class="space-y-2">
        <div v-for="task in tasks" :key="task.id"
          class="rounded-xl p-4 transition-all"
          style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
          <div class="flex items-start justify-between">
            <div class="flex-1">
              <div class="flex items-center gap-2 mb-1">
                <span class="text-sm font-semibold text-white">{{ task.name }}</span>
                <!-- Status Badge -->
                <span class="px-1.5 py-0.5 rounded text-[10px]"
                  :style="task.enabled
                    ? 'background: rgba(0,200,83,0.15); color: #00c853; border: 1px solid rgba(0,200,83,0.2)'
                    : 'background: rgba(255,255,255,0.05); color: #6b7280; border: 1px solid rgba(255,255,255,0.08)'">
                  {{ task.enabled ? '运行中' : '已暂停' }}
                </span>
              </div>
              <p v-if="task.description" class="text-[11px] text-gray-500 mb-1.5">{{ task.description }}</p>
              <div class="flex items-center gap-4 text-[10px] text-gray-600">
                <span><span class="text-gray-500">Cron:</span>
                  <code class="ml-1 px-1 rounded text-yellow-400"
                    style="background: rgba(255,255,255,0.06)">{{ task.cron_expression }}</code>
                </span>
                <span><span class="text-gray-500">库:</span> {{ task.database_name }}</span>
                <span v-if="task.last_run_at"><span class="text-gray-500">上次:</span> {{ formatTime(task.last_run_at) }}</span>
              </div>
              <!-- SQL preview -->
              <div class="mt-2 rounded-lg px-2.5 py-1.5 max-w-2xl"
                style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.06)">
                <code class="text-[10px] text-gray-400 font-mono line-clamp-1">{{ task.sql_content }}</code>
              </div>
            </div>

            <!-- Actions -->
            <div class="flex items-center gap-1 ml-4">
              <button @click="runNow(task)"
                class="p-1.5 rounded-lg text-green-400 hover:bg-green-500/10 transition-all"
                title="立即执行">
                <Play class="w-3.5 h-3.5" />
              </button>
              <button @click="viewHistory(task)"
                class="p-1.5 rounded-lg text-blue-400 hover:bg-blue-500/10 transition-all"
                title="执行历史">
                <List class="w-3.5 h-3.5" />
              </button>
              <button @click="toggleTask(task)"
                class="p-1.5 rounded-lg transition-all"
                :class="task.enabled ? 'text-orange-400 hover:bg-orange-500/10' : 'text-gray-400 hover:bg-white/5'"
                :title="task.enabled ? '暂停' : '启用'">
                <Pause v-if="task.enabled" class="w-3.5 h-3.5" />
                <Play v-else class="w-3.5 h-3.5" />
              </button>
              <button @click="editTask(task)"
                class="p-1.5 rounded-lg text-gray-400 hover:bg-white/5 transition-all"
                title="编辑">
                <Pencil class="w-3.5 h-3.5" />
              </button>
              <button @click="deleteTask(task)"
                class="p-1.5 rounded-lg text-red-400 hover:bg-red-500/10 transition-all"
                title="删除">
                <Trash class="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
        </div>
      </div>

      <div v-else-if="!loading" class="flex flex-col items-center justify-center h-40 text-gray-700">
        <Clock class="w-8 h-8 mb-2 text-gray-800" />
        <p class="text-xs">暂无定时任务，点击右上角新建</p>
      </div>

      <!-- Execution History Modal -->
      <Teleport to="body">
        <div v-if="showHistory" class="fixed inset-0 z-50 flex items-center justify-center"
          style="background: rgba(0,0,0,0.55)">
          <div class="w-[660px] max-h-[70vh] flex flex-col rounded-2xl"
            style="background: #0d1117; border: 1px solid rgba(255,255,255,0.1)">
            <div class="px-4 py-3 flex items-center justify-between"
              style="border-bottom: 1px solid rgba(255,255,255,0.07)">
              <span class="text-sm font-semibold text-white">执行历史 - {{ selectedTask?.name }}</span>
              <button @click="showHistory = false" class="text-gray-500 hover:text-gray-300">
                <X class="w-4 h-4" />
              </button>
            </div>
            <div class="overflow-y-auto flex-1">
              <table class="w-full text-xs">
                <thead>
                  <tr style="background: rgba(255,255,255,0.02)">
                    <th class="px-3 py-2 text-left text-gray-500">状态</th>
                    <th class="px-3 py-2 text-left text-gray-500">开始时间</th>
                    <th class="px-3 py-2 text-right text-gray-500">耗时</th>
                    <th class="px-3 py-2 text-left text-gray-500">结果/错误</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="e in executions" :key="e.id"
                    style="border-bottom: 1px solid rgba(255,255,255,0.04)">
                    <td class="px-3 py-2">
                      <span class="px-1.5 py-0.5 rounded text-[10px]"
                        :style="execStatusStyle(e.status)">{{ e.status }}</span>
                    </td>
                    <td class="px-3 py-2 text-gray-400">{{ formatTime(e.started_at) }}</td>
                    <td class="px-3 py-2 text-right text-gray-500">{{ e.duration_ms ? e.duration_ms + 'ms' : '—' }}</td>
                    <td class="px-3 py-2 text-gray-500 font-mono">
                      {{ e.result_summary || e.error_message || '—' }}
                    </td>
                  </tr>
                  <tr v-if="!executions.length">
                    <td colspan="4" class="px-3 py-8 text-center text-gray-700">暂无执行记录</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </Teleport>

      <!-- Create/Edit Modal -->
      <Teleport to="body">
        <div v-if="showCreateModal || showEditModal" class="fixed inset-0 z-50 flex items-center justify-center"
          style="background: rgba(0,0,0,0.55)">
          <div class="w-[560px] rounded-2xl" style="background: #0d1117; border: 1px solid rgba(255,255,255,0.1)">
            <div class="px-4 py-3 flex items-center justify-between"
              style="border-bottom: 1px solid rgba(255,255,255,0.07)">
              <span class="text-sm font-semibold text-white">{{ showEditModal ? '编辑任务' : '新建任务' }}</span>
              <button @click="closeFormModal" class="text-gray-500 hover:text-gray-300"><X class="w-4 h-4" /></button>
            </div>
            <div class="p-4 space-y-3">
              <div>
                <label class="text-[11px] text-gray-500">任务名称 *</label>
                <input v-model="form.name" placeholder="每日数据归档"
                  class="w-full mt-1 px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none"
                  style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
              </div>
              <div>
                <label class="text-[11px] text-gray-500">描述</label>
                <input v-model="form.description" placeholder="可选..."
                  class="w-full mt-1 px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none"
                  style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
              </div>
              <div class="grid grid-cols-2 gap-3">
                <div>
                  <label class="text-[11px] text-gray-500">实例 *</label>
                  <select v-model="form.instance_id"
                    class="w-full mt-1 px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
                    style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
                    <option :value="0" style="background: #0d1117">选择实例</option>
                    <option v-for="inst in instances" :key="inst.id" :value="inst.id"
                      style="background: #0d1117">{{ inst.name }}</option>
                  </select>
                </div>
                <div>
                  <label class="text-[11px] text-gray-500">数据库 *</label>
                  <input v-model="form.database_name" placeholder="mydb"
                    class="w-full mt-1 px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none"
                    style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
                </div>
              </div>
              <div>
                <label class="text-[11px] text-gray-500">
                  Cron 表达式 *
                  <span class="text-gray-700">（分 时 日 月 周）</span>
                </label>
                <input v-model="form.cron_expression" placeholder="0 2 * * *  (每天凌晨 2 点)"
                  class="w-full mt-1 px-3 py-1.5 text-xs rounded-lg text-gray-300 font-mono focus:outline-none"
                  style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
                <div class="mt-1 flex gap-2 flex-wrap">
                  <button v-for="preset in cronPresets" :key="preset.cron"
                    @click="form.cron_expression = preset.cron"
                    class="px-2 py-0.5 rounded text-[10px] text-gray-500 hover:text-gray-300 transition-all"
                    style="border: 1px solid rgba(255,255,255,0.06)">
                    {{ preset.label }}
                  </button>
                </div>
              </div>
              <div>
                <label class="text-[11px] text-gray-500">SQL *</label>
                <textarea v-model="form.sql_content" rows="4" placeholder="DELETE FROM log WHERE created_at < DATE_SUB(NOW(), INTERVAL 30 DAY)"
                  class="w-full mt-1 px-3 py-1.5 text-xs rounded-lg text-gray-300 font-mono focus:outline-none resize-none"
                  style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.1)" />
              </div>
            </div>
            <div v-if="formError" class="px-4 pb-2">
              <p class="text-xs text-red-400">{{ formError }}</p>
            </div>
            <div class="px-4 pb-4 flex justify-end gap-2">
              <button @click="closeFormModal"
                class="px-4 py-1.5 rounded-lg text-xs text-gray-400 hover:text-gray-200 transition-all"
                style="border: 1px solid rgba(255,255,255,0.08)">取消</button>
              <button @click="submitForm" :disabled="submitting"
                class="px-4 py-1.5 rounded-lg text-xs text-white disabled:opacity-40"
                style="background: linear-gradient(135deg, #6366f1, #1E90FF)">
                <Loader2 v-if="submitting" class="w-3.5 h-3.5 inline animate-spin mr-1" />
                {{ showEditModal ? '保存' : '创建' }}
              </button>
            </div>
          </div>
        </div>
      </Teleport>

    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { Clock, Plus, Play, Pause, Pencil, Trash, List, X, Loader2 } from 'lucide-vue-next'
import http from '@/api/http'
import { instanceApi } from '@/api/instance'

const tasks = ref<any[]>([])
const loading = ref(false)
const instances = ref<any[]>([])
const selectedTask = ref<any>(null)
const executions = ref<any[]>([])
const showHistory = ref(false)
const showCreateModal = ref(false)
const showEditModal = ref(false)
const submitting = ref(false)
const formError = ref('')

const form = ref({
  name: '',
  description: '',
  sql_content: '',
  instance_id: 0,
  database_name: '',
  cron_expression: '',
})

const cronPresets = [
  { label: '每分钟', cron: '* * * * *' },
  { label: '每5分钟', cron: '*/5 * * * *' },
  { label: '每小时', cron: '0 * * * *' },
  { label: '每天凌晨2点', cron: '0 2 * * *' },
  { label: '每天正午', cron: '0 12 * * *' },
  { label: '每周一早8点', cron: '0 8 * * 1' },
  { label: '每月1号凌晨3点', cron: '0 3 1 * *' },
]

function formatTime(ts?: string): string {
  if (!ts) return '—'
  return new Date(ts).toLocaleString('zh-CN')
}

function execStatusStyle(status: string): string {
  const map: Record<string, string> = {
    SUCCESS: 'background: rgba(0,200,83,0.15); color: #00c853',
    FAILED: 'background: rgba(255,71,87,0.15); color: #ff4757',
    RUNNING: 'background: rgba(30,144,255,0.15); color: #1e90ff',
    TIMEOUT: 'background: rgba(255,165,0,0.15); color: #ffa500',
  }
  return map[status] || 'color: #6b7280'
}

async function loadTasks() {
  loading.value = true
  try {
    const res: any = await http.get('/scheduler/tasks')
    tasks.value = res || []
  } catch (e) {
    console.error(e)
  } finally {
    loading.value = false
  }
}

async function loadInstances() {
  try {
    const res: any = await instanceApi.list()
    instances.value = res || []
  } catch (e) {}
}

async function runNow(task: any) {
  try {
    await http.post(`/scheduler/tasks/${task.id}/run`, {})
    alert('执行已触发，请稍后查看执行历史')
    await loadTasks()
  } catch (e: any) {
    alert('触发失败: ' + (e?.message || '未知错误'))
  }
}

async function toggleTask(task: any) {
  try {
    await http.post(`/scheduler/tasks/${task.id}/toggle`, { enabled: !task.enabled })
    await loadTasks()
  } catch (e: any) {
    alert('操作失败')
  }
}

async function deleteTask(task: any) {
  if (!confirm(`确定删除任务 "${task.name}"？`)) return
  try {
    await http.delete(`/scheduler/tasks/${task.id}`)
    await loadTasks()
  } catch (e) {
    alert('删除失败')
  }
}

function editTask(task: any) {
  selectedTask.value = task
  Object.assign(form.value, {
    name: task.name,
    description: task.description,
    sql_content: task.sql_content,
    instance_id: task.instance_id,
    database_name: task.database_name,
    cron_expression: task.cron_expression,
  })
  showEditModal.value = true
}

async function viewHistory(task: any) {
  selectedTask.value = task
  try {
    const res: any = await http.get(`/scheduler/tasks/${task.id}/executions`)
    executions.value = res || []
  } catch (e) {
    executions.value = []
  }
  showHistory.value = true
}

function closeFormModal() {
  showCreateModal.value = false
  showEditModal.value = false
  formError.value = ''
  form.value = { name: '', description: '', sql_content: '', instance_id: 0, database_name: '', cron_expression: '' }
}

async function submitForm() {
  formError.value = ''
  if (!form.value.name || !form.value.sql_content || !form.value.instance_id || !form.value.database_name || !form.value.cron_expression) {
    formError.value = '请填写所有必填字段'
    return
  }
  submitting.value = true
  try {
    if (showEditModal.value && selectedTask.value) {
      await http.put(`/scheduler/tasks/${selectedTask.value.id}`, form.value)
    } else {
      await http.post('/scheduler/tasks', form.value)
    }
    closeFormModal()
    await loadTasks()
  } catch (e: any) {
    formError.value = e?.message || '保存失败'
  } finally {
    submitting.value = false
  }
}

onMounted(() => {
  loadTasks()
  loadInstances()
})
</script>
