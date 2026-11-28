<template>
  <div class="h-full overflow-y-auto" style="background: #0d1117">
    <div class="p-5 max-w-6xl mx-auto">

      <!-- Header -->
      <div class="mb-5">
        <h2 class="text-base font-bold text-white flex items-center gap-2">
          <BookMarked class="w-4 h-4 text-emerald-400" />
          数据字典导出
        </h2>
        <p class="text-[11px] text-gray-600 mt-0.5">
          表 / 字段 / 索引一次性导出为 HTML · CSV · Markdown，可直接交付评审或归档
        </p>
      </div>

      <!-- 选择区 -->
      <div class="rounded-xl p-4 mb-4"
        style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
        <div class="flex flex-wrap items-end gap-2.5">
          <div class="min-w-[180px] flex-1">
            <label class="block text-[10px] text-gray-500 mb-1">实例</label>
            <select v-model.number="instanceId" @change="onInstanceChange"
              class="w-full px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
              <option :value="0" disabled>选择实例</option>
              <option v-for="i in usableInstances" :key="i.id" :value="i.id">
                {{ i.name }} · {{ i.db_type }}
              </option>
            </select>
          </div>
          <div class="min-w-[160px] flex-1">
            <label class="block text-[10px] text-gray-500 mb-1">库 / Schema</label>
            <select v-model="database" :disabled="!databases.length"
              class="w-full px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none disabled:opacity-40"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
              <option value="" disabled>{{ loadingDb ? '加载中…' : '选择库' }}</option>
              <option v-for="d in databases" :key="d" :value="d">{{ d }}</option>
            </select>
          </div>
          <button @click="scan" :disabled="!instanceId || !database || scanning"
            class="flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-medium text-white
                   transition-all disabled:opacity-35"
            style="background: linear-gradient(135deg, #1E90FF, #6366f1)">
            <Loader2 v-if="scanning" class="w-3.5 h-3.5 animate-spin" />
            <ScanSearch v-else class="w-3.5 h-3.5" />
            {{ scanning ? '扫描中…' : '扫描预览' }}
          </button>
        </div>

        <p class="text-[10px] text-gray-700 mt-2.5 leading-relaxed">
          扫描会把整库的列与索引读一遍，大库（上千张表）可能要几十秒；
          下载时会重新采集一次，保证拿到的是导出时刻的结构。
        </p>
      </div>

      <p v-if="error" class="text-[11px] text-red-400 mb-3">{{ error }}</p>

      <!-- 预览 -->
      <template v-if="snapshot">
        <div class="grid grid-cols-2 md:grid-cols-4 gap-2.5 mb-4">
          <div v-for="c in previewCards" :key="c.label" class="p-3 rounded-xl"
            :style="`background: ${c.bg}; border: 1px solid ${c.border}`">
            <p class="text-[10px] text-gray-500 mb-1">{{ c.label }}</p>
            <p class="text-lg font-bold leading-none" :style="`color: ${c.color}`">{{ c.value }}</p>
          </div>
        </div>

        <!-- 采集告警 -->
        <div v-if="snapshot.errors?.length" class="rounded-xl overflow-hidden mb-4"
          style="border: 1px solid rgba(255,165,0,0.2)">
          <div class="px-3 py-2 flex items-center gap-2" style="background: rgba(255,165,0,0.08)">
            <AlertTriangle class="w-3.5 h-3.5 text-orange-400 shrink-0" />
            <span class="text-xs text-orange-300 font-medium">采集告警（导出的字典可能不完整）</span>
          </div>
          <div class="px-3 py-2 space-y-1" style="background: rgba(255,255,255,0.015)">
            <p v-for="(e2, i) in snapshot.errors" :key="i" class="text-[11px] text-gray-400">· {{ e2 }}</p>
          </div>
        </div>

        <!-- 下载 -->
        <div class="rounded-xl p-4 mb-4"
          style="background: rgba(0,200,83,0.04); border: 1px solid rgba(0,200,83,0.16)">
          <div class="flex items-center justify-between flex-wrap gap-3">
            <div>
              <p class="text-xs font-semibold text-gray-200">导出 {{ snapshot.table_count }} 张表</p>
              <p class="text-[10px] text-gray-600 mt-0.5">{{ formatHint }}</p>
            </div>
            <div class="flex flex-wrap gap-2">
              <button v-for="f in formats" :key="f.value" @click="download(f.value)"
                :disabled="downloading !== ''"
                class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs transition-all
                       disabled:opacity-40 disabled:cursor-not-allowed"
                :style="`background: ${f.bg}; border: 1px solid ${f.border}; color: ${f.color}`">
                <component :is="downloading === f.value ? Loader2 : Download"
                  class="w-3.5 h-3.5" :class="downloading === f.value ? 'animate-spin' : ''" />
                {{ downloading === f.value ? '生成中…' : f.label }}
              </button>
            </div>
          </div>
          <p v-if="downloaded" class="text-[10px] text-green-500/80 mt-2">
            已下载 {{ downloaded }}
          </p>
        </div>

        <!-- 表清单 -->
        <div class="flex items-center gap-2 mb-2">
          <div class="relative flex-1 max-w-xs">
            <Search class="w-3.5 h-3.5 absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-600" />
            <input v-model="filterText" placeholder="筛选表名 / 注释…"
              class="w-full pl-8 pr-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none placeholder:text-gray-700"
              style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)" />
          </div>
          <span class="text-[11px] text-gray-600">{{ filteredTables.length }} / {{ snapshot.table_count }}</span>
        </div>

        <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
          <table class="w-full text-xs">
            <thead>
              <tr style="background: rgba(255,255,255,0.03)">
                <th class="px-3 py-2 text-left text-gray-500 font-semibold">表名</th>
                <th class="px-3 py-2 text-left text-gray-500 font-semibold">注释</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">字段</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">索引</th>
                <th class="px-3 py-2 text-left text-gray-500 font-semibold">引擎</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">估算行数</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="t in filteredTables" :key="t.table"
                class="hover:bg-white/[0.02] cursor-pointer"
                style="border-bottom: 1px solid rgba(255,255,255,0.04)"
                @click="toggleDetail(t.table)">
                <td class="px-3 py-2 font-mono text-gray-200">
                  <div class="flex items-center gap-1.5">
                    <component :is="isOpen(t.table) ? ChevronDown : ChevronRight"
                      class="w-3 h-3 text-gray-700" />
                    {{ t.table }}
                  </div>
                </td>
                <td class="px-3 py-2 text-gray-500 truncate max-w-[280px]">{{ t.comment || '—' }}</td>
                <td class="px-3 py-2 text-right text-gray-400">{{ t.column_count }}</td>
                <td class="px-3 py-2 text-right text-gray-400">{{ t.index_count }}</td>
                <td class="px-3 py-2 font-mono text-[10px] text-gray-600">{{ t.engine || '—' }}</td>
                <td class="px-3 py-2 text-right text-gray-500">
                  {{ t.est_rows !== null ? t.est_rows.toLocaleString() : '—' }}
                </td>
              </tr>
              <tr v-if="isOpenTable && openTableData">
                <td colspan="6" class="px-3 py-3" style="background: rgba(255,255,255,0.012)">
                  <div class="text-[10px] text-gray-600 mb-1.5 font-mono">{{ openTableData.table }} 字段明细</div>
                  <table class="w-full text-[11px]">
                    <thead>
                      <tr>
                        <th class="text-left text-gray-600 font-medium pb-1 pr-3">字段</th>
                        <th class="text-left text-gray-600 font-medium pb-1 pr-3">类型</th>
                        <th class="text-left text-gray-600 font-medium pb-1 pr-3">可空</th>
                        <th class="text-left text-gray-600 font-medium pb-1 pr-3">默认值</th>
                        <th class="text-left text-gray-600 font-medium pb-1">注释</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="c in openTableData.columns" :key="c.name">
                        <td class="py-0.5 pr-3 font-mono text-gray-300">{{ c.name }}</td>
                        <td class="py-0.5 pr-3 font-mono text-blue-400/80">{{ c.data_type }}</td>
                        <td class="py-0.5 pr-3" :class="c.nullable ? 'text-gray-600' : 'text-orange-400/70'">
                          {{ c.nullable ? 'YES' : 'NO' }}
                        </td>
                        <td class="py-0.5 pr-3 font-mono text-gray-500">{{ c.default ?? '—' }}</td>
                        <td class="py-0.5 text-gray-500">{{ c.comment || '—' }}</td>
                      </tr>
                    </tbody>
                  </table>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>

      <!-- 空态 -->
      <div v-else-if="!scanning" class="flex flex-col items-center justify-center h-48 text-gray-700">
        <BookMarked class="w-9 h-9 mb-2.5 text-gray-800" />
        <p class="text-xs">选择实例与库，点击「扫描预览」</p>
        <p class="text-[11px] text-gray-700 mt-1">HTML 可直接浏览器打开或打印成 PDF；CSV 带 BOM，Excel 双击不乱码</p>
      </div>

    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  AlertTriangle, BookMarked, ChevronDown, ChevronRight, Download,
  Loader2, ScanSearch, Search,
} from 'lucide-vue-next'
import { instanceApi } from '@/api/instance'
import { schemaApi, type SchemaSnapshot, type TableSnap } from '@/api/schema'

const instances = ref<any[]>([])
const unsupported = ref<Record<string, string>>({})
const instanceId = ref(0)
const database = ref('')
const databases = ref<string[]>([])
const loadingDb = ref(false)
const scanning = ref(false)
const error = ref('')
const snapshot = ref<SchemaSnapshot | null>(null)
const filterText = ref('')
const openTable = ref('')
const downloading = ref('')
const downloaded = ref('')

const formats = [
  {
    value: 'html' as const, label: 'HTML 字典',
    bg: 'rgba(0,200,83,0.1)', border: 'rgba(0,200,83,0.25)', color: '#4ade80',
  },
  {
    value: 'csv' as const, label: 'CSV（Excel）',
    bg: 'rgba(30,144,255,0.1)', border: 'rgba(30,144,255,0.25)', color: '#6cb6ff',
  },
  {
    value: 'markdown' as const, label: 'Markdown',
    bg: 'rgba(255,255,255,0.05)', border: 'rgba(255,255,255,0.12)', color: '#9ca3af',
  },
]

const usableInstances = computed(() => instances.value.filter((i) => !unsupported.value[i.db_type]))

const filteredTables = computed<TableSnap[]>(() => {
  if (!snapshot.value) return []
  const kw = filterText.value.trim().toLowerCase()
  if (!kw) return snapshot.value.tables
  return snapshot.value.tables.filter(
    (t) => t.table.toLowerCase().includes(kw) || (t.comment || '').toLowerCase().includes(kw),
  )
})

const isOpenTable = computed(() => !!openTable.value)
const openTableData = computed<TableSnap | null>(
  () => snapshot.value?.tables.find((t) => t.table === openTable.value) ?? null,
)

const previewCards = computed(() => {
  const s = snapshot.value
  if (!s) return []
  const cols = s.tables.reduce((n, t) => n + t.column_count, 0)
  const idx = s.tables.reduce((n, t) => n + t.index_count, 0)
  return [
    { label: '表数量', value: s.table_count, bg: 'rgba(0,200,83,0.07)', border: 'rgba(0,200,83,0.16)', color: '#4ade80' },
    { label: '字段总数', value: cols, bg: 'rgba(30,144,255,0.08)', border: 'rgba(30,144,255,0.16)', color: '#6cb6ff' },
    { label: '索引总数', value: idx, bg: 'rgba(255,255,255,0.03)', border: 'rgba(255,255,255,0.07)', color: '#e5e7eb' },
    { label: '采集告警', value: s.errors?.length ?? 0, bg: (s.errors?.length ?? 0) > 0 ? 'rgba(255,165,0,0.08)' : 'rgba(255,255,255,0.03)', border: (s.errors?.length ?? 0) > 0 ? 'rgba(255,165,0,0.18)' : 'rgba(255,255,255,0.07)', color: (s.errors?.length ?? 0) > 0 ? '#ffb84d' : '#6b7280' },
  ]
})

const formatHint = computed(() =>
  `HTML 自包含、内置搜索（${snapshot.value?.table_count ?? 0} 张表）· CSV 带 BOM 供 Excel 直接打开 · Markdown 适合放进仓库文档`,
)

function isOpen(table: string): boolean {
  return openTable.value === table
}

function toggleDetail(table: string) {
  openTable.value = openTable.value === table ? '' : table
}

async function onInstanceChange() {
  databases.value = []
  database.value = ''
  snapshot.value = null
  error.value = ''
  if (!instanceId.value) return
  loadingDb.value = true
  try {
    const res: any = await schemaApi.databases(instanceId.value)
    databases.value = res?.databases ?? []
    if (databases.value.length === 1) database.value = databases.value[0]
  } catch (e: any) {
    error.value = `加载库列表失败：${e?.detail || e?.message || e}`
  } finally {
    loadingDb.value = false
  }
}

async function scan() {
  if (!instanceId.value || !database.value) return
  scanning.value = true
  error.value = ''
  snapshot.value = null
  openTable.value = ''
  try {
    snapshot.value = await schemaApi.snapshot(instanceId.value, database.value)
    if (!snapshot.value.tables.length) {
      error.value = '该库没有采集到任何表，请确认库名与账号权限'
    }
  } catch (e: any) {
    error.value = e?.detail || e?.message || '扫描失败'
  } finally {
    scanning.value = false
  }
}

async function download(format: 'html' | 'csv' | 'markdown') {
  if (!instanceId.value || !database.value) return
  downloading.value = format
  error.value = ''
  downloaded.value = ''
  try {
    const { blob, filename } = await schemaApi.downloadDictionary(
      instanceId.value, database.value, format,
    )
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    // 立即 revoke 会让部分浏览器拿不到内容，延迟释放
    setTimeout(() => URL.revokeObjectURL(url), 5000)
    downloaded.value = filename
  } catch (e: any) {
    error.value = e?.detail || e?.message || '导出失败'
  } finally {
    downloading.value = ''
  }
}

onMounted(async () => {
  try {
    const caps: any = await schemaApi.capabilities()
    unsupported.value = caps?.unsupported_types ?? {}
  } catch { /* 忽略：下载时后端会给出明确错误 */ }
  try {
    const res: any = await instanceApi.list()
    instances.value = Array.isArray(res) ? res : (res?.data ?? [])
  } catch (e: any) {
    error.value = `加载实例列表失败：${e?.detail || e?.message || e}`
  }
})
</script>
