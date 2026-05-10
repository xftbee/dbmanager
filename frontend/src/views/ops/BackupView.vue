<template>
  <div class="h-full overflow-y-auto" style="background: #111827">
    <div class="px-5 py-4 max-w-7xl mx-auto">

      <!-- Page Header -->
      <div class="flex items-center justify-between mb-5">
        <div class="flex items-center gap-2">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center"
            style="background: rgba(30,144,255,0.12); border: 1px solid rgba(30,144,255,0.25)">
            <HardDrive class="w-4 h-4 text-primary" />
          </div>
          <div>
            <h1 class="text-base font-bold text-white">备份与恢复</h1>
            <p class="text-[11px] text-gray-600">MySQL 逻辑备份（mysqldump）+ 数据恢复</p>
          </div>
        </div>
        <button @click="loadAll" :disabled="loading"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white transition"
          style="border: 1px solid rgba(255,255,255,0.08)">
          <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
        </button>
      </div>

      <!-- Tabs -->
      <div class="flex gap-1 mb-4">
        <button v-for="tab in tabs" :key="tab.key"
          @click="activeTab = tab.key"
          class="px-4 py-2 rounded-lg text-xs font-medium transition"
          :class="activeTab === tab.key
            ? 'bg-blue-500/20 text-blue-400 border border-blue-500/30'
            : 'text-gray-500 hover:text-gray-300 border border-transparent hover:border-gray-700'">
          {{ tab.label }}
        </button>
      </div>

      <!-- Tab: 创建备份 -->
      <div v-if="activeTab === 'create'">
        <div class="flex items-end gap-3 mb-5 p-4 rounded-xl"
          style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)">
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">实例</label>
            <select v-model="selectedInstanceId" @change="onInstanceChange"
              class="px-3 py-2 rounded-lg text-xs text-gray-300 border"
              style="background:#1f2937; border-color:rgba(255,255,255,0.1); min-width:160px">
              <option value="">选择实例</option>
              <option v-for="inst in instances" :key="inst.id" :value="inst.id">
                {{ inst.name }} ({{ inst.db_type }})
              </option>
            </select>
          </div>
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">数据库</label>
            <select v-model="selectedDatabase"
              :disabled="!selectedInstanceId || loadingDatabases"
              class="px-3 py-2 rounded-lg text-xs text-gray-300 border"
              style="background:#1f2937; border-color:rgba(255,255,255,0.1); min-width:130px">
              <option value="">全库备份</option>
              <option v-for="db in databases" :key="db" :value="db">{{ db }}</option>
            </select>
          </div>
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">备份类型</label>
            <select v-model="backupType"
              class="px-3 py-2 rounded-lg text-xs text-gray-300 border"
              style="background:#1f2937; border-color:rgba(255,255,255,0.1); min-width:100px">
              <option value="full">全量备份</option>
            </select>
          </div>
          <button @click="createBackup" :disabled="!selectedInstanceId || creating"
            class="flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-medium text-white transition"
            :style="!selectedInstanceId || creating ? 'opacity:0.4; cursor:not-allowed' : 'background:#1E90FF'">
            <RefreshCw v-if="creating" class="w-3.5 h-3.5 animate-spin" />
            <HardDrive v-else class="w-3.5 h-3.5" />
            {{ creating ? '备份中...' : '立即备份' }}
          </button>
        </div>

        <!-- Create Result -->
        <div v-if="createResult" class="p-4 rounded-xl mb-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)">
          <div v-if="createResult.status === 'success'" class="flex items-center gap-2 text-green-400">
            <CheckCircle class="w-4 h-4" />
            <span class="text-sm">{{ createResult.message }}</span>
          </div>
          <div v-else class="flex items-center gap-2 text-red-400">
            <AlertCircle class="w-4 h-4" />
            <span class="text-sm">{{ createResult.error }}</span>
          </div>
        </div>

        <!-- Info Cards -->
        <div class="grid grid-cols-3 gap-3 mb-4">
          <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
            <div class="flex items-center gap-2 mb-2">
              <FileText class="w-4 h-4 text-blue-400" />
              <span class="text-xs text-gray-400">备份格式</span>
            </div>
            <p class="text-sm text-white font-medium">mysqldump + gzip</p>
            <p class="text-[11px] text-gray-500 mt-1">压缩 SQL 文件，节省空间</p>
          </div>
          <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
            <div class="flex items-center gap-2 mb-2">
              <Clock class="w-4 h-4 text-amber-400" />
              <span class="text-xs text-gray-400">备份超时</span>
            </div>
            <p class="text-sm text-white font-medium">1 小时</p>
            <p class="text-[11px] text-gray-500 mt-1">超时自动终止</p>
          </div>
          <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
            <div class="flex items-center gap-2 mb-2">
              <Database class="w-4 h-4 text-purple-400" />
              <span class="text-xs text-gray-400">支持范围</span>
            </div>
            <p class="text-sm text-white font-medium">表、结构、视图</p>
            <p class="text-[11px] text-gray-500 mt-1">存储过程、触发器、事件</p>
          </div>
        </div>
      </div>

      <!-- Tab: 备份历史 -->
      <div v-if="activeTab === 'history'">
        <!-- Filters -->
        <div class="flex items-end gap-3 mb-4">
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">实例筛选</label>
            <select v-model="filterInstanceId" @change="loadBackupHistory"
              class="px-3 py-2 rounded-lg text-xs text-gray-300 border"
              style="background:#1f2937; border-color:rgba(255,255,255,0.1); min-width:150px">
              <option value="">全部实例</option>
              <option v-for="inst in instances" :key="inst.id" :value="inst.id">
                {{ inst.name }}
              </option>
            </select>
          </div>
          <button @click="loadBackupHistory"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white transition"
            style="border: 1px solid rgba(255,255,255,0.08)">
            <RefreshCw class="w-3.5 h-3.5" /> 刷新
          </button>
        </div>

        <!-- History Table -->
        <div class="rounded-xl overflow-hidden" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)">
          <table class="w-full text-xs">
            <thead>
              <tr class="text-gray-500 border-b" style="border-color: rgba(255,255,255,0.06)">
                <th class="px-4 py-3 text-left font-medium">实例</th>
                <th class="px-4 py-3 text-left font-medium">数据库</th>
                <th class="px-4 py-3 text-left font-medium">备份类型</th>
                <th class="px-4 py-3 text-left font-medium">状态</th>
                <th class="px-4 py-3 text-left font-medium">文件大小</th>
                <th class="px-4 py-3 text-left font-medium">创建时间</th>
                <th class="px-4 py-3 text-left font-medium">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="task in backupHistory" :key="task.id"
                class="border-b last:border-0 hover:bg-white/5 transition-colors"
                style="border-color: rgba(255,255,255,0.04)">
                <td class="px-4 py-3 text-gray-200">{{ task.instance_name || task.instance_id }}</td>
                <td class="px-4 py-3 font-mono text-gray-300">{{ task.database_name || '全库' }}</td>
                <td class="px-4 py-3">
                  <span class="px-2 py-0.5 rounded text-[10px] bg-blue-500/20 text-blue-400">
                    {{ task.backup_type === 'full' ? '全量' : task.backup_type }}
                  </span>
                </td>
                <td class="px-4 py-3">
                  <span v-if="task.status === 'success'" class="flex items-center gap-1 text-green-400">
                    <CheckCircle class="w-3 h-3" /> 成功
                  </span>
                  <span v-else-if="task.status === 'failed'" class="flex items-center gap-1 text-red-400">
                    <AlertCircle class="w-3 h-3" /> 失败
                  </span>
                  <span v-else-if="task.status === 'pending'" class="flex items-center gap-1 text-amber-400">
                    <Clock class="w-3 h-3" /> 进行中
                  </span>
                  <span v-else class="text-gray-500">{{ task.status }}</span>
                </td>
                <td class="px-4 py-3 text-gray-400">{{ formatSize(task.file_size) }}</td>
                <td class="px-4 py-3 text-gray-500">{{ formatDate(task.created_at) }}</td>
                <td class="px-4 py-3">
                  <button v-if="task.status === 'success' && task.file_path"
                    @click="showRestoreModal(task)"
                    class="px-2 py-1 rounded text-[11px] text-blue-400 hover:bg-blue-500/10 transition-colors">
                    恢复
                  </button>
                </td>
              </tr>
              <tr v-if="backupHistory.length === 0">
                <td colspan="7" class="px-4 py-12 text-center text-gray-500">
                  暂无备份记录
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- Pagination -->
        <div v-if="backupTotal > backupPageSize" class="flex items-center justify-between mt-4">
          <span class="text-xs text-gray-500">共 {{ backupTotal }} 条记录</span>
          <div class="flex gap-2">
            <button @click="backupPage--" :disabled="backupPage <= 1"
              class="px-3 py-1 rounded text-xs text-gray-400 hover:text-white"
              style="border: 1px solid rgba(255,255,255,0.1)">
              上一页
            </button>
            <span class="px-3 py-1 text-xs text-gray-400">{{ backupPage }} / {{ Math.ceil(backupTotal / backupPageSize) }}</span>
            <button @click="backupPage++" :disabled="backupPage >= Math.ceil(backupTotal / backupPageSize)"
              class="px-3 py-1 rounded text-xs text-gray-400 hover:text-white"
              style="border: 1px solid rgba(255,255,255,0.1)">
              下一页
            </button>
          </div>
        </div>
      </div>

      <!-- Tab: 备份文件 -->
      <div v-if="activeTab === 'files'">
        <div class="flex items-end gap-3 mb-4">
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">选择实例查看文件</label>
            <select v-model="filesInstanceId" @change="loadBackupFiles"
              class="px-3 py-2 rounded-lg text-xs text-gray-300 border"
              style="background:#1f2937; border-color:rgba(255,255,255,0.1); min-width:160px">
              <option value="">选择实例</option>
              <option v-for="inst in instances" :key="inst.id" :value="inst.id">
                {{ inst.name }}
              </option>
            </select>
          </div>
          <button @click="loadBackupFiles" :disabled="!filesInstanceId || loading"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white transition"
            style="border: 1px solid rgba(255,255,255,0.08)">
            <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
          </button>
        </div>

        <!-- Files Table -->
        <div v-if="backupFiles.length > 0" class="rounded-xl overflow-hidden" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)">
          <table class="w-full text-xs">
            <thead>
              <tr class="text-gray-500 border-b" style="border-color: rgba(255,255,255,0.06)">
                <th class="px-4 py-3 text-left font-medium">文件名</th>
                <th class="px-4 py-3 text-left font-medium">大小</th>
                <th class="px-4 py-3 text-left font-medium">创建时间</th>
                <th class="px-4 py-3 text-left font-medium">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="file in backupFiles" :key="file.path"
                class="border-b last:border-0 hover:bg-white/5 transition-colors"
                style="border-color: rgba(255,255,255,0.04)">
                <td class="px-4 py-3 font-mono text-gray-300">{{ file.filename }}</td>
                <td class="px-4 py-3 text-gray-400">{{ formatSize(file.size) }}</td>
                <td class="px-4 py-3 text-gray-500">{{ formatDate(file.created_at) }}</td>
                <td class="px-4 py-3">
                  <div class="flex gap-2">
                    <button @click="restoreFromFile(file)"
                      class="px-2 py-1 rounded text-[11px] text-blue-400 hover:bg-blue-500/10 transition-colors">
                      恢复
                    </button>
                    <button @click="deleteBackupFile(file)"
                      class="px-2 py-1 rounded text-[11px] text-red-400 hover:bg-red-500/10 transition-colors">
                      删除
                    </button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-else-if="filesInstanceId" class="flex flex-col items-center justify-center py-16">
          <HardDrive class="w-12 h-12 text-gray-700 mb-4" />
          <p class="text-gray-500 text-sm">暂无备份文件</p>
        </div>
        <div v-else class="flex flex-col items-center justify-center py-16">
          <HardDrive class="w-12 h-12 text-gray-700 mb-4" />
          <p class="text-gray-500 text-sm">请选择实例查看备份文件</p>
        </div>
      </div>

    </div>

    <!-- Restore Modal -->
    <div v-if="showRestoreModalFlag" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50"
      @click.self="showRestoreModalFlag = false">
      <div class="rounded-xl p-6 w-full max-w-md" style="background: #1f2937; border: 1px solid rgba(255,255,255,0.1)">
        <h3 class="text-base font-bold text-white mb-4">恢复数据库</h3>
        <div class="space-y-4">
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">目标数据库</label>
            <input v-model="restoreTargetDb" type="text"
              class="w-full px-3 py-2 rounded-lg text-xs text-white border"
              style="background:#111827; border-color:rgba(255,255,255,0.1)"
              placeholder="留空则恢复到原数据库" />
          </div>
          <div class="p-3 rounded-lg" style="background: rgba(239,68,68,0.1); border: 1px solid rgba(239,68,68,0.2)">
            <p class="text-xs text-red-400">警告：恢复操作会覆盖目标数据库中的数据！</p>
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button @click="showRestoreModalFlag = false"
            class="px-4 py-2 rounded-lg text-xs text-gray-400 hover:text-white"
            style="border: 1px solid rgba(255,255,255,0.1)">取消</button>
          <button @click="confirmRestore" :disabled="restoring"
            class="px-4 py-2 rounded-lg text-xs font-medium text-white"
            style="background:#1E90FF">
            {{ restoring ? '恢复中...' : '确认恢复' }}
          </button>
        </div>
      </div>
    </div>

  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { RefreshCw, HardDrive, CheckCircle, AlertCircle, Clock, FileText, Database } from 'lucide-vue-next'
import { backupApi, type BackupTask, type BackupFile } from '@/api/backup'
import { instanceApi } from '@/api/instance'

// State
const loading = ref(false)
const creating = ref(false)
const restoring = ref(false)
const activeTab = ref('create')
const tabs = [
  { key: 'create', label: '创建备份' },
  { key: 'history', label: '备份历史' },
  { key: 'files', label: '备份文件' }
]

const instances = ref<any[]>([])
const databases = ref<string[]>([])
const selectedInstanceId = ref<number | ''>('')
const selectedDatabase = ref('')
const loadingDatabases = ref(false)
const backupType = ref('full')
const createResult = ref<{ status: string; message?: string; error?: string } | null>(null)

// Backup History
const backupHistory = ref<any[]>([])
const backupTotal = ref(0)
const backupPage = ref(1)
const backupPageSize = ref(20)
const filterInstanceId = ref<number | ''>('')

// Backup Files
const backupFiles = ref<BackupFile[]>([])
const filesInstanceId = ref<number | ''>('')

// Restore Modal
const showRestoreModalFlag = ref(false)
const restoreTargetDb = ref('')
const pendingRestoreTask = ref<any>(null)
const pendingRestoreFile = ref<any>(null)

// Methods
async function loadInstances() {
  try {
    const res: any = await instanceApi.list()
    instances.value = res || []
  } catch (e) {
    console.error('加载实例失败', e)
  }
}

async function onInstanceChange() {
  selectedDatabase.value = ''
  databases.value = []
  if (!selectedInstanceId.value) return

  loadingDatabases.value = true
  try {
    const res: any = await instanceApi.getDatabases(Number(selectedInstanceId.value))
    databases.value = res || []
  } catch (e) {
    console.error('加载数据库失败', e)
  } finally {
    loadingDatabases.value = false
  }
}

async function createBackup() {
  if (!selectedInstanceId.value) return

  creating.value = true
  createResult.value = null
  try {
    const res: any = await backupApi.create({
      instance_id: Number(selectedInstanceId.value),
      database: selectedDatabase.value || undefined,
      backup_type: backupType.value
    })
    createResult.value = { status: 'success', message: res?.message || '备份任务已创建' }
  } catch (e: any) {
    createResult.value = { status: 'error', error: e?.detail || e?.message || '创建备份失败' }
  } finally {
    creating.value = false
  }
}

async function loadBackupHistory() {
  loading.value = true
  try {
    const params: any = { page: backupPage.value, page_size: backupPageSize.value }
    if (filterInstanceId.value) params.instance_id = filterInstanceId.value

    const res: any = await backupApi.list(params)
    backupHistory.value = res?.items || []
    backupTotal.value = res?.total || 0
  } catch (e) {
    console.error('加载备份历史失败', e)
  } finally {
    loading.value = false
  }
}

async function loadBackupFiles() {
  if (!filesInstanceId.value) return

  loading.value = true
  try {
    const res: any = await backupApi.files(Number(filesInstanceId.value))
    backupFiles.value = res?.files || []
  } catch (e) {
    console.error('加载备份文件失败', e)
  } finally {
    loading.value = false
  }
}

function showRestoreModal(task: any) {
  pendingRestoreTask.value = task
  pendingRestoreFile.value = null
  restoreTargetDb.value = ''
  showRestoreModalFlag.value = true
}

function restoreFromFile(file: BackupFile) {
  pendingRestoreFile.value = file
  pendingRestoreTask.value = null
  restoreTargetDb.value = ''
  showRestoreModalFlag.value = true
}

async function confirmRestore() {
  restoring.value = true
  try {
    let instanceId: number
    let filePath: string

    if (pendingRestoreTask.value) {
      instanceId = pendingRestoreTask.value.instance_id
      filePath = pendingRestoreTask.value.file_path
    } else if (pendingRestoreFile.value) {
      instanceId = Number(filesInstanceId.value)
      filePath = pendingRestoreFile.value.path
    } else {
      return
    }

    const res: any = await backupApi.restore({
      instance_id: instanceId,
      file_path: filePath,
      target_database: restoreTargetDb.value || undefined
    })

    if (res.status === 'success') {
      alert('恢复成功！')
    } else {
      alert('恢复失败: ' + (res.error || '未知错误'))
    }
    showRestoreModalFlag.value = false
  } catch (e: any) {
    alert('恢复失败: ' + (e?.detail || e?.message || '未知错误'))
  } finally {
    restoring.value = false
  }
}

async function deleteBackupFile(file: BackupFile) {
  if (!confirm(`确定要删除备份文件 "${file.filename}" 吗？`)) return

  try {
    await backupApi.deleteFile(file.path)
    await loadBackupFiles()
  } catch (e: any) {
    alert('删除失败: ' + (e?.detail || e?.message || '未知错误'))
  }
}

async function loadAll() {
  loading.value = true
  try {
    await Promise.all([
      loadInstances(),
      loadBackupHistory()
    ])
  } finally {
    loading.value = false
  }
}

function formatSize(bytes: number): string {
  if (!bytes) return '-'
  if (bytes < 1024) return bytes + ' B'
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB'
  if (bytes < 1024 * 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + ' MB'
  return (bytes / 1024 / 1024 / 1024).toFixed(2) + ' GB'
}

function formatDate(dateStr: string): string {
  if (!dateStr) return '-'
  try {
    const d = new Date(dateStr)
    return d.toLocaleString('zh-CN', {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit'
    })
  } catch {
    return dateStr
  }
}

// Init
onMounted(() => {
  loadInstances()
})
</script>
