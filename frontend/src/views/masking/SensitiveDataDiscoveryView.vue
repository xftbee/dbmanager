<template>
  <div class="h-full overflow-y-auto" style="background: #111827">
    <div class="px-5 py-4 max-w-7xl mx-auto">

      <!-- Page Header -->
      <div class="flex items-center justify-between mb-5">
        <div class="flex items-center gap-2">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center"
            style="background: rgba(168,85,247,0.12); border: 1px solid rgba(168,85,247,0.25)">
            <Scan class="w-4 h-4 text-purple-400" />
          </div>
          <div>
            <h1 class="text-base font-bold text-white">敏感数据发现</h1>
            <p class="text-[11px] text-gray-600">自动扫描识别数据库中的敏感字段</p>
          </div>
        </div>
        <button @click="loadInstances" :disabled="loading"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white transition"
          style="border: 1px solid rgba(255,255,255,0.08)">
          <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
        </button>
      </div>

      <!-- Scan Form -->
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
            <option value="">选择数据库</option>
            <option v-for="db in databases" :key="db" :value="db">{{ db }}</option>
          </select>
        </div>
        <button @click="startScan" :disabled="!selectedInstanceId || !selectedDatabase || scanning"
          class="flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-medium text-white transition"
          :style="!selectedInstanceId || !selectedDatabase || scanning ? 'opacity:0.4; cursor:not-allowed' : 'background:#a855f7'">
          <RefreshCw v-if="scanning" class="w-3.5 h-3.5 animate-spin" />
          <Scan v-else class="w-3.5 h-3.5" />
          {{ scanning ? '扫描中...' : '开始扫描' }}
        </button>
        <p v-if="scanError" class="text-xs text-red-400">{{ scanError }}</p>
      </div>

      <!-- Scan Summary Cards -->
      <div v-if="scanResult" class="mb-5">
        <div class="flex items-center justify-between mb-3">
          <h3 class="text-sm font-semibold text-white">扫描结果</h3>
          <div class="flex items-center gap-4 text-xs text-gray-400">
            <span>扫描 {{ scanResult.scanned_tables }} / {{ scanResult.total_tables }} 张表</span>
            <span>发现 <span class="text-purple-400 font-medium">{{ scanResult.sensitive_columns.length }}</span> 个敏感字段</span>
            <span class="text-gray-600">|</span>
            <span>扫描时间: {{ formatTime(scanResult.scanned_at) }}</span>
          </div>
        </div>

        <!-- Summary Cards -->
        <div class="grid grid-cols-5 gap-3 mb-4">
          <div v-for="(count, type) in scanResult.summary" :key="type"
            class="rounded-xl px-3 py-2 flex items-center justify-between"
            style="background: rgba(168,85,247,0.08); border: 1px solid rgba(168,85,247,0.2)">
            <div>
              <p class="text-[11px] text-gray-400">{{ type }}</p>
              <p class="text-lg font-bold text-purple-300">{{ count }}</p>
            </div>
            <component :is="getSensitiveIcon(String(type))" class="w-5 h-5 text-purple-500/50" />
          </div>
        </div>

        <!-- Action Buttons -->
        <div class="flex items-center gap-3 mb-4">
          <button @click="selectAll" class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white transition"
            style="border: 1px solid rgba(255,255,255,0.1)">
            <CheckSquare class="w-3.5 h-3.5" /> 全选
          </button>
          <button @click="selectNone" class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white transition"
            style="border: 1px solid rgba(255,255,255,0.1)">
            <Square class="w-3.5 h-3.5" /> 取消全选
          </button>
          <button @click="selectHasRule" class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white transition"
            style="border: 1px solid rgba(255,255,255,0.1)">
            <Shield class="w-3.5 h-3.5" /> 已有规则
          </button>
          <button @click="generateRules" :disabled="selectedColumns.length === 0 || generating"
            class="flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-xs font-medium text-white transition"
            :style="selectedColumns.length === 0 || generating ? 'opacity:0.4; cursor:not-allowed' : 'background:#22c55e'">
            <Wand2 v-if="!generating" class="w-3.5 h-3.5" />
            <RefreshCw v-else class="w-3.5 h-3.5 animate-spin" />
            {{ generating ? '生成中...' : `生成规则 (${selectedColumns.length})` }}
          </button>
        </div>

        <!-- Sensitive Columns Table -->
        <div class="rounded-xl overflow-hidden" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)">
          <table class="w-full text-xs">
            <thead>
              <tr class="text-gray-500 border-b" style="border-color: rgba(255,255,255,0.06)">
                <th class="px-4 py-3 text-left font-medium w-8">
                  <input type="checkbox" @change="toggleAll" :checked="isAllSelected" class="rounded" />
                </th>
                <th class="px-4 py-3 text-left font-medium">表名</th>
                <th class="px-4 py-3 text-left font-medium">列名</th>
                <th class="px-4 py-3 text-left font-medium">数据类型</th>
                <th class="px-4 py-3 text-left font-medium">敏感类型</th>
                <th class="px-4 py-3 text-left font-medium">置信度</th>
                <th class="px-4 py-3 text-left font-medium">样例数据</th>
                <th class="px-4 py-3 text-left font-medium">规则状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="col in scanResult.sensitive_columns" :key="`${col.table_name}.${col.column_name}`"
                class="border-b last:border-0 hover:bg-white/5 transition-colors"
                style="border-color: rgba(255,255,255,0.04)">
                <td class="px-4 py-3">
                  <input type="checkbox" :checked="isSelected(col)" @change="toggleSelect(col)"
                    :disabled="col.has_rule" class="rounded" />
                </td>
                <td class="px-4 py-3 font-mono text-purple-300">{{ col.table_name }}</td>
                <td class="px-4 py-3 font-mono text-gray-200">{{ col.column_name }}</td>
                <td class="px-4 py-3 text-gray-500">{{ col.data_type }}</td>
                <td class="px-4 py-3">
                  <span class="px-2 py-0.5 rounded text-[10px]"
                    :style="getSensitiveTypeStyle(col.sensitive_type)">
                    {{ col.sensitive_type }}
                  </span>
                </td>
                <td class="px-4 py-3">
                  <span class="px-2 py-0.5 rounded text-[10px]"
                    :class="{
                      'bg-green-500/20 text-green-400': col.confidence === 'high',
                      'bg-yellow-500/20 text-yellow-400': col.confidence === 'medium',
                      'bg-gray-500/20 text-gray-400': col.confidence === 'low'
                    }">
                    {{ col.confidence === 'high' ? '高' : col.confidence === 'medium' ? '中' : '低' }}
                  </span>
                </td>
                <td class="px-4 py-3 font-mono text-[10px] text-gray-500 max-w-xs truncate">
                  {{ col.sample_values?.slice(0, 2).join(', ') || '-' }}
                </td>
                <td class="px-4 py-3">
                  <span v-if="col.has_rule" class="flex items-center gap-1 text-green-400">
                    <Shield class="w-3 h-3" /> 已有规则
                  </span>
                  <span v-else class="text-gray-500">未保护</span>
                </td>
              </tr>
              <tr v-if="scanResult.sensitive_columns.length === 0">
                <td colspan="8" class="px-4 py-12 text-center text-gray-500">
                  <ShieldCheck class="w-8 h-8 mx-auto mb-2 text-gray-700" />
                  未发现敏感字段，数据安全！
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Initial State -->
      <div v-else-if="!scanning" class="flex flex-col items-center justify-center py-16">
        <Scan class="w-12 h-12 text-gray-700 mb-4" />
        <p class="text-gray-500 text-sm">选择实例和数据库，点击"开始扫描"识别敏感字段</p>
        <p class="text-gray-600 text-xs mt-2">支持识别：手机号、身份证、银行卡、邮箱、姓名、地址、密码等敏感信息</p>
      </div>

    </div>

    <!-- Generate Rules Result Modal -->
    <div v-if="showResultModal" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50"
      @click.self="showResultModal = false">
      <div class="rounded-xl p-6 w-full max-w-md" style="background: #1f2937; border: 1px solid rgba(255,255,255,0.1)">
        <h3 class="text-base font-bold text-white mb-4">生成脱敏规则结果</h3>
        <div class="space-y-3">
          <div class="flex items-center justify-between p-3 rounded-lg" style="background: rgba(34,197,94,0.1); border: 1px solid rgba(34,197,94,0.2)">
            <span class="text-green-400 text-sm">成功创建</span>
            <span class="text-green-400 font-bold">{{ generateResult?.created_count || 0 }} 条</span>
          </div>
          <div v-if="generateResult?.skipped_count" class="flex items-center justify-between p-3 rounded-lg" style="background: rgba(234,179,8,0.1); border: 1px solid rgba(234,179,8,0.2)">
            <span class="text-yellow-400 text-sm">跳过（已存在）</span>
            <span class="text-yellow-400 font-bold">{{ generateResult?.skipped_count }} 条</span>
          </div>
          <div v-if="generateResult?.created?.length" class="mt-3">
            <p class="text-xs text-gray-400 mb-2">已创建的规则：</p>
            <div class="max-h-32 overflow-y-auto space-y-1">
              <p v-for="rule in generateResult.created" :key="rule" class="text-xs font-mono text-purple-300">
                {{ rule }}
              </p>
            </div>
          </div>
          <div v-if="generateResult?.skipped?.length" class="mt-3">
            <p class="text-xs text-gray-400 mb-2">跳过的列（已有规则）：</p>
            <div class="max-h-32 overflow-y-auto space-y-1">
              <p v-for="col in generateResult.skipped" :key="col" class="text-xs font-mono text-gray-500">
                {{ col }}
              </p>
            </div>
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button @click="goToMaskingRules"
            class="px-4 py-2 rounded-lg text-xs font-medium text-white"
            style="background:#a855f7">
            查看脱敏规则
          </button>
          <button @click="showResultModal = false"
            class="px-4 py-2 rounded-lg text-xs text-gray-400 hover:text-white"
            style="border: 1px solid rgba(255,255,255,0.1)">
            关闭
          </button>
        </div>
      </div>
    </div>

  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { RefreshCw, Scan, CheckSquare, Square, Shield, ShieldCheck, Wand2, Phone, Mail, CreditCard, User, MapPin, Key, Globe } from 'lucide-vue-next'
import { sensitiveDataApi, type SensitiveColumn, type ScanResult, type GenerateRulesResponse } from '@/api/sensitiveData'
import { instanceApi } from '@/api/instance'

const router = useRouter()

// State
const loading = ref(false)
const scanning = ref(false)
const generating = ref(false)
const scanError = ref('')
const instances = ref<any[]>([])
const databases = ref<string[]>([])
const selectedInstanceId = ref<number | ''>('')
const selectedDatabase = ref('')
const loadingDatabases = ref(false)
const scanResult = ref<ScanResult | null>(null)
const selectedColumns = ref<SensitiveColumn[]>([])
const showResultModal = ref(false)
const generateResult = ref<GenerateRulesResponse | null>(null)

// Computed
const isAllSelected = computed(() => {
  if (!scanResult.value) return false
  const selectable = scanResult.value.sensitive_columns.filter(c => !c.has_rule)
  return selectable.length > 0 && selectable.every(c => selectedColumns.value.some(s => s.column_name === c.column_name && s.table_name === c.table_name))
})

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

async function startScan() {
  if (!selectedInstanceId.value || !selectedDatabase.value) return

  scanning.value = true
  scanError.value = ''
  scanResult.value = null
  selectedColumns.value = []

  try {
    const res: any = await sensitiveDataApi.discover(
      Number(selectedInstanceId.value),
      selectedDatabase.value
    )
    scanResult.value = res
  } catch (e: any) {
    scanError.value = e?.detail || e?.message || '扫描失败'
  } finally {
    scanning.value = false
  }
}

function isSelected(col: SensitiveColumn): boolean {
  return selectedColumns.value.some(c => c.column_name === col.column_name && c.table_name === col.table_name)
}

function toggleSelect(col: SensitiveColumn) {
  if (col.has_rule) return
  const idx = selectedColumns.value.findIndex(c => c.column_name === col.column_name && c.table_name === col.table_name)
  if (idx >= 0) {
    selectedColumns.value.splice(idx, 1)
  } else {
    selectedColumns.value.push(col)
  }
}

function toggleAll() {
  if (isAllSelected.value) {
    selectedColumns.value = []
  } else {
    selectAll()
  }
}

function selectAll() {
  selectedColumns.value = scanResult.value?.sensitive_columns.filter(c => !c.has_rule) || []
}

function selectNone() {
  selectedColumns.value = []
}

function selectHasRule() {
  selectedColumns.value = scanResult.value?.sensitive_columns.filter(c => c.has_rule) || []
}

async function generateRules() {
  if (selectedColumns.value.length === 0) return

  generating.value = true
  try {
    const columns = selectedColumns.value.map(c => ({
      db_instance_id: selectedInstanceId.value as number,
      database: selectedDatabase.value,
      table_schema: selectedDatabase.value,
      table_name: c.table_name,
      column_name: c.column_name,
      sensitive_type: c.sensitive_type,
      data_type: c.data_type
    }))

    const res: any = await sensitiveDataApi.generateRules(columns)
    generateResult.value = res

    // Refresh scan result
    await startScan()

    showResultModal.value = true
  } catch (e: any) {
    alert('生成规则失败: ' + (e?.detail || e?.message || '未知错误'))
  } finally {
    generating.value = false
  }
}

function goToMaskingRules() {
  showResultModal.value = false
  router.push('/masking')
}

function formatTime(isoString: string): string {
  if (!isoString) return '-'
  try {
    const d = new Date(isoString)
    return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
  } catch {
    return isoString
  }
}

function getSensitiveIcon(type: string) {
  const iconMap: Record<string, any> = {
    '手机号': Phone,
    '邮箱': Mail,
    '银行卡': CreditCard,
    '姓名': User,
    '地址': MapPin,
    '密码': Key,
    'IP地址': Globe,
  }
  return iconMap[type] || Shield
}

function getSensitiveTypeStyle(type: string): string {
  const styleMap: Record<string, string> = {
    '手机号': 'background: rgba(34,197,94,0.2); color: #4ade80',
    '身份证': 'background: rgba(239,68,68,0.2); color: #f87171',
    '银行卡': 'background: rgba(168,85,247,0.2); color: #c084fc',
    '邮箱': 'background: rgba(59,130,246,0.2); color: #60a5fa',
    '姓名': 'background: rgba(236,72,153,0.2); color: #f472b6',
    '地址': 'background: rgba(249,115,22,0.2); color: #fb923c',
    '密码': 'background: rgba(239,68,68,0.2); color: #f87171',
    'IP地址': 'background: rgba(99,102,241,0.2); color: #a5b4fc',
  }
  return styleMap[type] || 'background: rgba(107,114,128,0.2); color: #9ca3af'
}

// Init
onMounted(() => {
  loadInstances()
})
</script>
