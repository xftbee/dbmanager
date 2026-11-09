<template>
  <div class="h-full overflow-y-auto px-5 py-4">
    <!-- Mode Toggle -->
    <div class="mb-4 flex items-center gap-2 p-1 rounded-xl w-fit"
      style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)">
      <button v-for="m in modes" :key="m.key"
        @click="activeMode = m.key"
        class="flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-xs font-medium transition-all"
        :class="activeMode === m.key
          ? 'text-white shadow-sm'
          : 'text-gray-500 hover:text-gray-300'"
        :style="activeMode === m.key
          ? 'background: linear-gradient(135deg, #6366f1, #1e90ff); box-shadow: 0 2px 8px rgba(99,102,241,0.3)'
          : ''">
        <component :is="m.icon" class="w-3.5 h-3.5" />
        {{ m.label }}
      </button>
    </div>

    <!-- ======================== -->
    <!-- 连接读取模式 -->
    <!-- ======================== -->
    <template v-if="activeMode === 'stream'">
      <!-- Binlog Check Warning -->
      <div v-if="binlogCheck && !binlogCheck.binlog_enabled"
        class="mb-4 rounded-xl p-4 flex items-start gap-3"
        style="background: rgba(255,71,87,0.08); border: 1px solid rgba(255,71,87,0.2)">
        <AlertCircle class="w-4 h-4 text-red-400 flex-shrink-0 mt-0.5" />
        <div>
          <p class="text-xs font-medium text-red-400">Binlog 未启用</p>
          <p class="text-[11px] text-gray-500 mt-0.5">{{ binlogCheck.warning || '请在 MySQL 配置中启用 binlog' }}</p>
        </div>
      </div>

      <!-- Binlog Files Section -->
      <div class="mb-4 rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <div class="flex items-center justify-between mb-3">
          <h3 class="text-sm font-medium text-white flex items-center gap-2">
            <Database class="w-3.5 h-3.5 text-blue-400" />
            Binlog 文件列表
          </h3>
          <button @click="loadBinlogFiles" class="text-[11px] text-gray-500 hover:text-gray-300 transition-colors">
            <RefreshCw class="w-3 h-3" />
          </button>
        </div>

        <div v-if="binlogFiles.length > 0" class="space-y-1">
          <div v-for="f in binlogFiles" :key="f.Log_name"
            class="flex items-center justify-between px-3 py-2 rounded-lg text-xs cursor-pointer transition-all"
            :class="selectedFile === f.Log_name
              ? 'bg-blue-500/10 border border-blue-500/30'
              : 'hover:bg-white/5 border border-transparent'"
            @click="selectFile(f)">
            <div class="flex items-center gap-3">
              <FileText class="w-3.5 h-3.5 text-gray-500" />
              <span class="text-gray-300 font-mono">{{ f.Log_name }}</span>
              <span v-if="f.Log_name === currentLogFile"
                class="px-1.5 py-0.5 rounded text-[10px] font-bold"
                style="background: rgba(0,217,165,0.1); color: #00D9A5">
                CURRENT
              </span>
            </div>
            <span class="text-gray-600 font-mono">{{ formatSize(f.File_size) }}</span>
          </div>
        </div>

        <div v-else-if="loadingFiles" class="text-center py-6 text-xs text-gray-600">
          <RefreshCw class="w-4 h-4 animate-spin mx-auto mb-1" />
          加载中...
        </div>
        <div v-else class="text-center py-6 text-xs text-gray-600">
          未找到 binlog 文件
        </div>

        <div v-if="binlogFiles.length > 0" class="mt-3 pt-3 flex items-center gap-4 text-[11px] text-gray-500"
          style="border-top: 1px solid rgba(255,255,255,0.05)">
          <span>共 {{ binlogFiles.length }} 个文件</span>
          <span>总大小 {{ formatSize(totalSize) }}</span>
          <span>当前: <span class="text-gray-400 font-mono">{{ currentLogFile || '-' }}</span></span>
        </div>
      </div>

      <!-- Filter Bar (连接读取) -->
      <div class="mb-4 rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="text-[11px] text-gray-500 block mb-1">数据库</label>
            <input v-model="filterDatabase" placeholder="过滤数据库"
              class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
          </div>
          <div>
            <label class="text-[11px] text-gray-500 block mb-1">表名</label>
            <input v-model="filterTable" placeholder="过滤表名"
              class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
          </div>
          <div>
            <label class="text-[11px] text-gray-500 block mb-1">关键字</label>
            <input v-model="filterKeyword" placeholder="数据内容关键字"
              class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
          </div>
          <div>
            <label class="text-[11px] text-gray-500 block mb-1">时间范围</label>
            <input v-model="filterTimeRange" placeholder="如: 2024-01-01 00:00:00"
              class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
          </div>
        </div>
        <div class="mt-3 flex items-center gap-2">
          <button @click="parseBinlog"
            :disabled="!selectedFile || parsing"
            class="flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-xs font-medium transition-all"
            :class="selectedFile && !parsing
              ? 'text-white cursor-pointer'
              : 'text-gray-500 cursor-not-allowed'"
            style="background: linear-gradient(135deg, #6366f1, #1e90ff)">
            <Search v-if="!parsing" class="w-3.5 h-3.5" />
            <RefreshCw v-else class="w-3.5 h-3.5 animate-spin" />
            {{ parsing ? '解析中...' : '解析 Binlog' }}
          </button>
          <span class="text-[11px] text-gray-600">限 {{ limit }} 条事件</span>
        </div>
      </div>
    </template>

    <!-- ======================== -->
    <!-- 本地上传模式 -->
    <!-- ======================== -->
    <template v-else-if="activeMode === 'upload'">
      <!-- 上传区域 -->
      <div
        class="mb-4 rounded-xl p-6 flex flex-col items-center justify-center cursor-pointer transition-all"
        :class="isDragging ? 'border-blue-400/50' : ''"
        style="background: rgba(255,255,255,0.03); border: 2px dashed rgba(255,255,255,0.1)"
        @dragover.prevent="isDragging = true"
        @dragleave.prevent="isDragging = false"
        @drop.prevent="handleDrop"
        @click="triggerFileInput">
        <input ref="fileInputRef" type="file" class="hidden" accept=".bin,.log,.000001,.000002"
          @change="handleFileChange" />
        <UploadCloud class="w-10 h-10 mb-3" :class="isDragging ? 'text-blue-400' : 'text-gray-600'" />
        <p class="text-xs text-gray-300 font-medium mb-1">
          {{ uploadFile ? uploadFile.name : '拖拽 binlog 文件到此处，或点击选择' }}
        </p>
        <p class="text-[11px] text-gray-600">
          支持 .bin / .log / .00000x 格式，最大 500MB
        </p>
        <p v-if="uploadFile && !uploading" class="mt-2 text-[11px] text-gray-500">
          {{ (uploadFile.size / 1024 / 1024).toFixed(2) }} MB
        </p>
      </div>

      <!-- 上传进度条 -->
      <div v-if="uploading" class="mb-4 rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <div class="flex items-center gap-3">
          <RefreshCw class="w-4 h-4 text-blue-400 animate-spin" />
          <div class="flex-1">
            <p class="text-xs text-gray-300">正在解析 binlog 文件...</p>
            <p class="text-[11px] text-gray-600 mt-0.5">mysqlbinlog 处理中，请稍候</p>
          </div>
        </div>
      </div>

      <!-- 上传模式过滤条件 -->
      <div v-if="uploadFile && !uploading" class="mb-4 rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="text-[11px] text-gray-500 block mb-1">数据库</label>
            <input v-model="filterDatabase" placeholder="过滤数据库"
              class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
          </div>
          <div>
            <label class="text-[11px] text-gray-500 block mb-1">表名</label>
            <input v-model="filterTable" placeholder="过滤表名"
              class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
          </div>
          <div class="col-span-2">
            <label class="text-[11px] text-gray-500 block mb-1">关键字</label>
            <input v-model="filterKeyword" placeholder="数据内容关键字"
              class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
          </div>
        </div>
        <div class="mt-3 flex items-center gap-2">
          <button @click="uploadAndParse"
            :disabled="uploading"
            class="flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-xs font-medium text-white transition-all"
            :class="uploading ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'"
            style="background: linear-gradient(135deg, #6366f1, #1e90ff)">
            <RefreshCw v-if="uploading" class="w-3.5 h-3.5 animate-spin" />
            <Search v-else class="w-3.5 h-3.5" />
            {{ uploading ? '解析中...' : '解析 binlog 文件' }}
          </button>
          <span class="text-[11px] text-gray-600">限 {{ limit }} 条事件</span>
          <button v-if="uploadFile && !uploading" @click="clearUpload"
            class="ml-auto text-[11px] text-gray-600 hover:text-gray-400 transition-colors">
            <X class="w-3.5 h-3.5 inline" /> 清除
          </button>
        </div>
      </div>
    </template>

    <!-- ======================== -->
    <!-- Events Table (共用) -->
    <!-- ======================== -->
    <div class="rounded-xl overflow-hidden" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
      <div class="px-4 py-3 flex items-center justify-between"
        style="border-bottom: 1px solid rgba(255,255,255,0.06)">
        <h3 class="text-sm font-medium text-white flex items-center gap-2">
          <List class="w-3.5 h-3.5 text-purple-400" />
          Binlog Events
          <span v-if="events.length > 0"
            class="px-1.5 py-0.5 rounded-full text-[10px] font-bold"
            style="background: rgba(99,102,241,0.15); color: #818cf8">
            {{ events.length }}
          </span>
        </h3>
        <button v-if="events.length > 0" @click="generateRollback"
          class="flex items-center gap-1.5 px-3 py-1 rounded-lg text-[11px] text-amber-400
                 hover:bg-amber-500/10 transition-all"
          style="border: 1px solid rgba(245,158,11,0.2)">
          <Undo2 class="w-3 h-3" />
          生成回滚SQL
        </button>
      </div>

      <div class="overflow-x-auto">
        <table class="w-full text-xs">
          <thead>
            <tr style="background: rgba(255,255,255,0.02)">
              <th class="px-3 py-2 text-left text-gray-500 font-medium">时间</th>
              <th class="px-3 py-2 text-left text-gray-500 font-medium">类型</th>
              <th class="px-3 py-2 text-left text-gray-500 font-medium">库.表</th>
              <th class="px-3 py-2 text-left text-gray-500 font-medium">Server ID</th>
              <th class="px-3 py-2 text-left text-gray-500 font-medium">行数据</th>
              <th class="px-3 py-2 text-left text-gray-500 font-medium">回滚SQL</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(ev, i) in events" :key="i"
              class="border-t transition-colors hover:bg-white/[0.02]"
              style="border-color: rgba(255,255,255,0.04)">
              <td class="px-3 py-2 text-gray-500 font-mono text-[11px]">
                {{ ev.timestamp ? formatTime(ev.timestamp) : '-' }}
              </td>
              <td class="px-3 py-2">
                <span class="px-1.5 py-0.5 rounded text-[10px] font-bold"
                  :class="getEventTypeClass(ev.event_type)">
                  {{ ev.event_type || '-' }}
                </span>
              </td>
              <td class="px-3 py-2 text-gray-400">
                <span class="font-mono">{{ ev.database || '*' }}</span>
                <span class="text-gray-600">.</span>
                <span class="text-gray-300">{{ ev.table || '*' }}</span>
              </td>
              <td class="px-3 py-2 text-gray-600 font-mono">{{ ev.server_id || '-' }}</td>
              <td class="px-3 py-2">
                <pre v-if="ev.row_data" class="text-[10px] text-gray-500 font-mono max-w-xs overflow-x-auto">{{ formatRow(ev.row_data) }}</pre>
                <span v-else class="text-gray-700">-</span>
              </td>
              <td class="px-3 py-2">
                <code v-if="ev.rollback_sql" class="text-[10px] text-green-400 font-mono bg-green-500/10 px-1.5 py-0.5 rounded">
                  {{ truncate(ev.rollback_sql, 40) }}
                </code>
                <span v-else class="text-gray-700">-</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="events.length === 0 && !parsing && !uploading" class="py-12 text-center">
        <Binary class="w-8 h-8 text-gray-700 mx-auto mb-2" />
        <p class="text-xs text-gray-600">
          {{ activeMode === 'upload' ? '上传 binlog 文件并点击解析' : '选择 binlog 文件并点击解析' }}
        </p>
      </div>
    </div>

    <!-- Rollback SQL Modal -->
    <div v-if="showRollbackModal" class="fixed inset-0 z-50 flex items-center justify-center p-4"
      style="background: rgba(0,0,0,0.7)">
      <div class="rounded-xl w-full max-w-3xl overflow-hidden" style="background: #1a2744; border: 1px solid rgba(255,255,255,0.1)">
        <div class="px-5 py-4 flex items-center justify-between"
          style="border-bottom: 1px solid rgba(255,255,255,0.08)">
          <h3 class="text-sm font-bold text-white">回滚 SQL</h3>
          <button @click="showRollbackModal = false" class="text-gray-500 hover:text-gray-300">
            <X class="w-4 h-4" />
          </button>
        </div>
        <div class="p-5">
          <pre class="text-xs text-green-400 font-mono whitespace-pre-wrap bg-black/20 p-4 rounded-lg max-h-96 overflow-y-auto">{{ rollbackSql || '未生成' }}</pre>
        </div>
        <div class="px-5 py-4 flex items-center justify-end gap-2"
          style="border-top: 1px solid rgba(255,255,255,0.08)">
          <button @click="copyRollback"
            class="flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-xs text-gray-300
                   hover:bg-white/5 transition-all"
            style="border: 1px solid rgba(255,255,255,0.1)">
            <Copy class="w-3.5 h-3.5" />
            复制
          </button>
          <button @click="showRollbackModal = false"
            class="px-4 py-1.5 rounded-lg text-xs text-white"
            style="background: linear-gradient(135deg, #6366f1, #1e90ff)">
            关闭
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, inject, onMounted } from 'vue'
import {
  AlertCircle, Database, FileText, RefreshCw, Search, List, Undo2, X, Copy, Binary,
  UploadCloud, Server
} from 'lucide-vue-next'
import { opsApi } from '@/api/ops'

const props = defineProps<{ instanceId: number }>()
const selectedInstanceId = inject<any>('selectedInstanceId', ref(0))

// ========================
// 模式切换
// ========================
type Mode = 'stream' | 'upload'
const activeMode = ref<Mode>('stream')
const modes = [
  { key: 'stream' as Mode, label: '连接读取', icon: Server },
  { key: 'upload' as Mode, label: '本地上传', icon: UploadCloud }
]

// ========================
// 连接读取模式
// ========================
const binlogFiles = ref<any[]>([])
const currentLogFile = ref('')
const totalSize = ref(0)
const selectedFile = ref('')
const loadingFiles = ref(false)
const parsing = ref(false)
const binlogCheck = ref<any>(null)

// ========================
// 本地上传模式
// ========================
const uploadFile = ref<File | null>(null)
const uploading = ref(false)
const isDragging = ref(false)
const fileInputRef = ref<HTMLInputElement | null>(null)

function triggerFileInput() {
  fileInputRef.value?.click()
}

function handleFileChange(e: Event) {
  const input = e.target as HTMLInputElement
  if (input.files?.[0]) {
    uploadFile.value = input.files[0]
  }
}

function handleDrop(e: DragEvent) {
  isDragging.value = false
  const file = e.dataTransfer?.files?.[0]
  if (file) {
    uploadFile.value = file
  }
}

function clearUpload() {
  uploadFile.value = null
  events.value = []
  if (fileInputRef.value) fileInputRef.value.value = ''
}

async function uploadAndParse() {
  if (!uploadFile.value) return
  uploading.value = true
  events.value = []
  try {
    const res: any = await opsApi.uploadBinlogFile(uploadFile.value, {
      database: filterDatabase.value || undefined,
      table: filterTable.value || undefined,
      keyword: filterKeyword.value || undefined,
      limit: limit.value
    })
    if (res.success !== false) {
      events.value = res?.events || []
    } else {
      console.error('上传解析失败:', res.message, res.install_hint)
      alert(`解析失败: ${res.message}\n${res.install_hint || ''}`)
    }
  } catch (e: any) {
    console.error('上传解析异常', e)
    alert(`解析失败: ${e.response?.data?.detail || e.message || '未知错误'}`)
  } finally {
    uploading.value = false
  }
}

// ========================
// 通用
// ========================
const events = ref<any[]>([])
const filterDatabase = ref('')
const filterTable = ref('')
const filterKeyword = ref('')
const filterTimeRange = ref('')
const limit = ref(500)
const showRollbackModal = ref(false)
const rollbackSql = ref('')

function formatSize(bytes: number) {
  if (!bytes) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let i = 0
  while (bytes >= 1024 && i < units.length - 1) {
    bytes /= 1024
    i++
  }
  return `${bytes.toFixed(1)} ${units[i]}`
}

function formatTime(ts: string) {
  try {
    const d = new Date(ts)
    return d.toLocaleString('zh-CN', { hour12: false })
  } catch { return ts }
}

function truncate(str: string, len: number) {
  return str.length > len ? str.slice(0, len) + '...' : str
}

function formatRow(row: any) {
  return JSON.stringify(row, null, 0).slice(0, 200)
}

function getEventTypeClass(type: string) {
  const map: Record<string, string> = {
    'WriteRowsEvent': 'bg-green-500/15 text-green-400',
    'UpdateRowsEvent': 'bg-amber-500/15 text-amber-400',
    'DeleteRowsEvent': 'bg-red-500/15 text-red-400',
    'RotateEvent': 'bg-blue-500/15 text-blue-400',
    'FormatDescription': 'bg-purple-500/15 text-purple-400'
  }
  return map[type || ''] || 'bg-gray-500/15 text-gray-400'
}

async function loadBinlogFiles() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId) return
  loadingFiles.value = true
  try {
    const checkRes: any = await opsApi.checkBinlog(instId)
    binlogCheck.value = checkRes

    const res: any = await opsApi.listBinlogFiles(instId)
    binlogFiles.value = res?.files || []
    currentLogFile.value = res?.current_log_file || ''
    totalSize.value = res?.total_size || 0
    if (binlogFiles.value.length > 0 && !selectedFile.value) {
      selectedFile.value = currentLogFile.value || binlogFiles.value[0]?.Log_name || ''
    }
  } catch (e: any) {
    console.error('加载 binlog 文件失败', e)
  } finally {
    loadingFiles.value = false
  }
}

function selectFile(f: any) {
  selectedFile.value = f.Log_name
}

async function parseBinlog() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId || !selectedFile.value) return
  parsing.value = true
  events.value = []
  try {
    const res: any = await opsApi.parseBinlogEvents({
      instance_id: instId,
      start_file: selectedFile.value,
      start_pos: 4,
      database: filterDatabase.value || undefined,
      table: filterTable.value || undefined,
      keyword: filterKeyword.value || undefined,
      start_time: filterTimeRange.value || undefined,
      limit: limit.value
    })
    events.value = res?.events || []
  } catch (e: any) {
    console.error('解析 binlog 失败', e)
  } finally {
    parsing.value = false
  }
}

async function generateRollback() {
  if (activeMode.value === 'stream') {
    const instId = selectedInstanceId.value || props.instanceId
    if (!instId) return
    try {
      const res: any = await opsApi.generateRollbackSql({
        instance_id: instId,
        start_file: selectedFile.value,
        database: filterDatabase.value || undefined,
        table: filterTable.value || undefined,
        keyword: filterKeyword.value || undefined,
        start_time: filterTimeRange.value || undefined,
        limit: limit.value
      })
      rollbackSql.value = res?.sql || ''
      showRollbackModal.value = true
    } catch (e) {
      console.error('生成回滚 SQL 失败', e)
    }
  } else {
    // 本地上传模式：直接从内存中的 events 生成回滚 SQL
    const rollback_statements: string[] = []
    for (const ev of events.value) {
      if (ev.rollback_sql) {
        rollback_statements.push(`-- ${ev.event_type} @ ${ev.timestamp || ''}`)
        rollback_statements.push(ev.rollback_sql)
        rollback_statements.push('')
      }
    }
    const header = [
      '-- =============================================',
      '-- Binlog 回滚 SQL（由 DBManager 自动生成）',
      `-- 生成时间: ${new Date().toLocaleString('zh-CN')}`,
      '-- 警告：执行前请先备份数据！',
      '-- 建议：在测试环境验证后再执行',
      '-- =============================================',
      '',
      'SET SQL_LOG_BIN = 0;  -- 禁止写入 binlog，防止循环复制',
      ''
    ]
    rollbackSql.value = header.join('\n') + (rollback_statements.join('\n') || '-- 未找到可回滚的事件')
    showRollbackModal.value = true
  }
}

async function copyRollback() {
  try {
    await navigator.clipboard.writeText(rollbackSql.value)
  } catch {}
}

async function refresh() {
  await loadBinlogFiles()
}

defineExpose({ refresh })

onMounted(() => {
  loadBinlogFiles()
})
</script>
