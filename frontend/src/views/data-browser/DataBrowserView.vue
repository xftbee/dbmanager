<template>
  <div class="flex h-full overflow-hidden" style="background: #111827">
    <!-- Left Panel: Resource Explorer -->
    <div class="w-64 flex flex-col overflow-hidden flex-shrink-0"
      style="background: #0d1117; border-right: 1px solid rgba(255,255,255,0.07)">

      <!-- Header -->
      <div class="px-3 py-2.5 flex-shrink-0 flex items-center justify-between"
        style="border-bottom: 1px solid rgba(255,255,255,0.07)">
        <span class="text-[10px] font-semibold text-gray-500 uppercase tracking-widest">资源管理器</span>
        <button @click="refresh" class="w-4 h-4 flex items-center justify-center text-gray-600 hover:text-gray-400 transition-colors">
          <RefreshCw class="w-3 h-3" :class="loadingDbs ? 'animate-spin' : ''" />
        </button>
      </div>

      <!-- Connection Select -->
      <div class="p-2 flex-shrink-0" style="border-bottom: 1px solid rgba(255,255,255,0.05)">
        <div class="relative">
          <select v-model="selectedConnId" @change="onConnChange"
            class="w-full pl-2.5 pr-6 py-1.5 text-xs rounded-md text-gray-300 cursor-pointer
                   focus:outline-none appearance-none transition-all"
            style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)">
            <option :value="null" style="background: #1a2744">选择数据库连接</option>
            <option v-for="c in connStore.connections" :key="c.id" :value="c.id"
              style="background: #1a2744">{{ c.name }} ({{ c.db_type }})</option>
          </select>
          <ChevronDown class="absolute right-2 top-1/2 -translate-y-1/2 w-3 h-3 text-gray-600 pointer-events-none" />
        </div>
      </div>

      <!-- DB / Table Tree -->
      <div class="flex-1 overflow-y-auto py-1">
        <div v-if="loadingDbs" class="flex items-center justify-center h-16">
          <Loader2 class="w-4 h-4 text-primary animate-spin" />
        </div>
        <template v-else>
          <div v-for="db in databases" :key="db">
            <!-- Database Row -->
            <div class="flex items-center gap-1.5 px-3 py-1.5 cursor-pointer transition-colors select-none"
              :class="expandedDb === db
                ? 'text-primary'
                : (selectedDb === db ? 'text-gray-200' : 'text-gray-400 hover:text-gray-200')"
              :style="expandedDb === db ? 'background: rgba(30,144,255,0.08)' : ''"
              :title="expandedDb === db ? '点击收起' : '点击展开'"
              @click="toggleDb(db)">
              <ChevronRight class="w-3 h-3 flex-shrink-0 transition-transform duration-150"
                :class="expandedDb === db ? 'rotate-90' : ''" />
              <HardDrive class="w-3 h-3 flex-shrink-0" :class="expandedDb === db ? 'text-primary' : 'text-blue-400/50'" />
              <span class="text-xs truncate flex-1">{{ db }}</span>
              <span v-if="expandedDb === db && !loadingTables" class="text-[10px] text-gray-600 font-mono">
                {{ tables.length }}
              </span>
            </div>

            <!-- Tables -->
            <template v-if="expandedDb === db">
              <div v-if="loadingTables" class="flex items-center justify-center py-3">
                <Loader2 class="w-3.5 h-3.5 text-primary animate-spin" />
              </div>
              <div v-else-if="!tables.length" class="pl-8 pr-3 py-1.5 text-[10px] text-gray-700">
                无数据表
              </div>
              <div v-else v-for="table in tables" :key="table.name"
                class="flex items-center gap-2 pl-8 pr-3 py-1.5 cursor-pointer transition-all duration-100"
                :class="selectedTable === table.name
                  ? 'text-white'
                  : 'text-gray-500 hover:text-gray-300'"
                :style="selectedTable === table.name
                  ? 'background: rgba(30,144,255,0.1); border-left: 2px solid #1E90FF'
                  : ''"
                @click="selectTable(table.name)">
                <Table2 class="w-3 h-3 flex-shrink-0" :class="selectedTable === table.name ? 'text-primary' : 'text-gray-700'" />
                <span class="text-xs truncate flex-1">{{ table.name }}</span>
                <span v-if="table.rows !== undefined" class="text-[10px] text-gray-700 font-mono">
                  {{ formatRowCount(table.rows) }}
                </span>
              </div>
            </template>
          </div>
        </template>
      </div>
    </div>

    <!-- Right Panel: Table Content -->
    <div class="flex-1 flex flex-col overflow-hidden">
      <!-- No Selection -->
      <div v-if="!selectedTable" class="flex flex-col items-center justify-center h-full text-gray-700 select-none">
        <div class="w-16 h-16 rounded-2xl flex items-center justify-center mb-4"
          style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
          <Table2 class="w-8 h-8 opacity-30" />
        </div>
        <p class="text-sm font-medium mb-1">选择数据表</p>
        <p class="text-xs opacity-50">从左侧选择连接和数据表</p>
      </div>

      <template v-else>
        <!-- Table Toolbar -->
        <div class="flex items-center gap-2 px-4 py-2 flex-shrink-0"
          style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
          <!-- Breadcrumb -->
          <div class="flex items-center gap-1 text-xs">
            <span class="text-gray-600">{{ connStore.connections.find(c => c.id === selectedConnId)?.name }}</span>
            <ChevronRight class="w-3 h-3 text-gray-700" />
            <span class="text-gray-500">{{ selectedDb }}</span>
            <ChevronRight class="w-3 h-3 text-gray-700" />
            <span class="text-white font-medium">{{ selectedTable }}</span>
          </div>

          <div class="w-px h-4 bg-white/10 mx-1"></div>

          <!-- Filter -->
          <div class="relative">
            <Search class="absolute left-2 top-1/2 -translate-y-1/2 w-3 h-3 text-gray-600" />
            <input v-model="tableFilter" type="text" placeholder="过滤条件..."
              class="pl-6 pr-2.5 py-1 text-xs rounded text-gray-300 placeholder-gray-600
                     focus:outline-none transition-all w-28 focus:w-40"
              style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)" />
          </div>

          <!-- Row count -->
          <div class="flex items-center gap-1 text-xs text-gray-600">
            <span class="text-gray-400 font-mono">{{ tableResult?.total_rows || 0 }}</span> 行
          </div>

          <div class="ml-auto flex items-center gap-1.5">
            <button @click="loadTableData"
              class="flex items-center gap-1 px-2.5 py-1 rounded text-xs text-gray-400
                     hover:text-gray-200 hover:bg-white/5 transition-all"
              style="border: 1px solid rgba(255,255,255,0.08)">
              <RefreshCw class="w-3 h-3" :class="loadingData ? 'animate-spin' : ''" /> 刷新
            </button>
          </div>
        </div>

        <!-- Sub-Tabs -->
        <div class="flex items-center flex-shrink-0"
          style="background: #111827; border-bottom: 1px solid rgba(255,255,255,0.06)">
          <button v-for="t in panelTabs" :key="t.key"
            @click="activeTab = t.key"
            class="flex items-center gap-1.5 px-4 py-2 text-xs transition-all relative"
            :class="activeTab === t.key ? 'text-white' : 'text-gray-500 hover:text-gray-300'">
            <div v-if="activeTab === t.key"
              class="absolute bottom-0 left-0 right-0 h-[2px]"
              style="background: #1E90FF"></div>
            <component :is="t.icon" class="w-3 h-3" />
            {{ t.label }}
          </button>
          <div class="flex-1"></div>
          <button v-if="activeTab === 'data' && selectedTable"
            @click="onInsertRow"
            class="flex items-center gap-1 px-2.5 py-1.5 rounded-md text-xs transition-all
                   text-green-400 hover:bg-green-500/10 mr-2"
            style="border: 1px solid rgba(74,222,128,0.2)">
            <Plus class="w-3 h-3" /> 插入行
          </button>
        </div>

        <!-- Tab Content -->
        <div class="flex-1 overflow-auto">
          <!-- Data Tab -->
          <template v-if="activeTab === 'data'">
            <div v-if="loadingData" class="flex items-center justify-center h-20">
              <Loader2 class="w-5 h-5 text-primary animate-spin" />
            </div>
            <QueryResultTable
              v-else-if="tableResult"
              :result="tableResult"
              :enable-edit="true"
              :connection-id="selectedConnId ?? undefined"
              :database="selectedDb"
              @edit-row="onEditRow"
              @delete-row="onDeleteRow"
            />
            <div v-else class="flex items-center justify-center h-32 text-gray-700 text-xs">暂无数据</div>
          </template>

          <!-- Schema Tab -->
          <template v-else-if="activeTab === 'schema'">
            <table class="w-full border-collapse text-xs">
              <thead>
                <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                  <th v-for="h in schemaHeaders" :key="h"
                    class="px-3 py-2.5 text-left text-gray-500 font-semibold whitespace-nowrap"
                    style="border-right: 1px solid rgba(255,255,255,0.05)">{{ h }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="col in schema?.columns || []" :key="col.field"
                  class="transition-colors"
                  style="border-bottom: 1px solid rgba(255,255,255,0.04)"
                  @mouseenter="(e) => (e.currentTarget as HTMLElement).style.background='rgba(255,255,255,0.03)'"
                  @mouseleave="(e) => (e.currentTarget as HTMLElement).style.background=''">
                  <td class="px-3 py-2 font-medium" style="border-right: 1px solid rgba(255,255,255,0.04)">
                    <div class="flex items-center gap-1.5">
                      <span v-if="col.key === 'PRI'" class="w-3 h-3 text-yellow-500">🔑</span>
                      <span v-else class="w-3 h-3 text-gray-700">▪</span>
                      <span class="text-gray-200">{{ col.field }}</span>
                    </div>
                  </td>
                  <td class="px-3 py-2 font-mono text-cyan-400" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ col.type }}</td>
                  <td class="px-3 py-2" style="border-right: 1px solid rgba(255,255,255,0.04)"
                    :class="col.null === 'YES' ? 'text-yellow-500/70' : 'text-gray-600'">
                    {{ col.null === 'YES' ? 'YES' : 'NO' }}
                  </td>
                  <td class="px-3 py-2" style="border-right: 1px solid rgba(255,255,255,0.04)">
                    <span v-if="col.key === 'PRI'" class="tag bg-yellow-500/15 text-yellow-400 text-[10px]">PK</span>
                    <span v-else-if="col.key === 'UNI'" class="tag bg-blue-500/15 text-blue-400 text-[10px]">UNI</span>
                    <span v-else-if="col.key === 'MUL'" class="tag bg-purple-500/15 text-purple-400 text-[10px]">IDX</span>
                  </td>
                  <td class="px-3 py-2 text-gray-600 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">
                    {{ col.default ?? '-' }}
                  </td>
                  <td class="px-3 py-2 text-gray-600">{{ col.extra }}</td>
                </tr>
              </tbody>
            </table>
          </template>

          <!-- Index Tab -->
          <template v-else>
            <table class="w-full border-collapse text-xs">
              <thead>
                <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                  <th v-for="h in ['索引名', '列', '唯一', '类型']" :key="h"
                    class="px-3 py-2.5 text-left text-gray-500 font-semibold"
                    style="border-right: 1px solid rgba(255,255,255,0.05)">{{ h }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="idx in schema?.indexes || []" :key="idx.name"
                  style="border-bottom: 1px solid rgba(255,255,255,0.04)">
                  <td class="px-3 py-2 text-gray-300 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ idx.name }}</td>
                  <td class="px-3 py-2 text-gray-400 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ idx.column }}</td>
                  <td class="px-3 py-2" style="border-right: 1px solid rgba(255,255,255,0.04)">
                    <span :class="idx.unique ? 'text-green-400' : 'text-gray-600'">{{ idx.unique ? '✓ 唯一' : '—' }}</span>
                  </td>
                  <td class="px-3 py-2 text-gray-600">{{ idx.type || 'BTREE' }}</td>
                </tr>
              </tbody>
            </table>
          </template>
        </div>
      </template>
    </div>

    <!-- Data Edit Modal -->
    <DataEditModal
      :visible="showEditModal"
      :instance-id="selectedConnId || 0"
      :database="selectedDb"
      :table-name="selectedTable"
      :primary-key="primaryKey || 'id'"
      :operation="editOperation"
      :initial-data="editRowData"
      @close="onModalClose"
      @success="onEditSuccess"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, markRaw, watch } from 'vue'
import { ChevronRight, HardDrive, Table2, RefreshCw, Loader2, Search, ChevronDown, AlignLeft, Key, Pencil, Trash, Plus } from 'lucide-vue-next'
import { useConnectionStore } from '../../stores/connections'
import { connectionApi, queryApi } from '../../api'
import type { QueryResult } from '../../types'
import QueryResultTable from '../../components/data/QueryResultTable.vue'
import DataEditModal from './DataEditModal.vue'

// ── 行编辑/删除状态 ──────────────────────────────────
const showEditModal = ref(false)
const editOperation = ref<'insert' | 'update' | 'delete'>('update')
const editRowData = ref<Record<string, any>>({})
const primaryKey = ref('id')

function onEditRow(row: Record<string, any>) {
  editOperation.value = 'update'
  editRowData.value = { ...row }
  showEditModal.value = true
}

function onDeleteRow(row: Record<string, any>) {
  editOperation.value = 'delete'
  editRowData.value = { ...row }
  showEditModal.value = true
}

function onInsertRow() {
  editOperation.value = 'insert'
  editRowData.value = {}
  showEditModal.value = true
}

function onEditSuccess() {
  showEditModal.value = false
  loadTableData()  // 刷新数据
}

function onModalClose() {
  showEditModal.value = false
}

const connStore = useConnectionStore()
const selectedConnId = ref<number | null>(null)
const selectedDb = ref('')        // 当前库（右侧内容与查询用）
const expandedDb = ref('')        // 树里展开的库（与 selectedDb 解耦：收起不清空右侧）
const tablesDb = ref('')          // tables 当前属于哪个库，避免重复请求
const selectedTable = ref('')
const databases = ref<string[]>([])
const tables = ref<any[]>([])
const tableResult = ref<QueryResult | null>(null)
const schema = ref<any>(null)
const loadingDbs = ref(false)

// 从 schema 中检测主键列（必须在 schema 定义之后）
watch(() => schema.value, (s) => {
  if (!s?.columns) return
  const pk = s.columns.find((c: any) => c.key === 'PRI')
  if (pk) primaryKey.value = pk.name
}, { immediate: true })
const loadingTables = ref(false)
const loadingData = ref(false)
const activeTab = ref('data')
const tableFilter = ref('')

const panelTabs = [
  { key: 'data', label: '数据', icon: markRaw(Table2) },
  { key: 'schema', label: '结构', icon: markRaw(AlignLeft) },
  { key: 'indexes', label: '索引', icon: markRaw(Key) },
]

const schemaHeaders = ['字段名', '类型', '允许NULL', '键', '默认值', '额外']

function formatRowCount(n: number | undefined) {
  if (n === undefined) return ''
  if (n >= 1000000) return (n / 1000000).toFixed(1) + 'M'
  if (n >= 1000) return (n / 1000).toFixed(1) + 'k'
  return String(n)
}

async function loadDatabases() {
  if (!selectedConnId.value) return
  loadingDbs.value = true
  const res: any = await connectionApi.getDatabases(selectedConnId.value).catch(() => ({ databases: [] }))
  databases.value = res.databases || []
  loadingDbs.value = false
}

async function loadTables(db: string) {
  if (!selectedConnId.value) return
  loadingTables.value = true
  const res: any = await connectionApi.getTables(selectedConnId.value, db).catch(() => ({ tables: [] }))
  tables.value = res.tables || []
  tablesDb.value = db
  loadingTables.value = false
}

async function onConnChange() {
  databases.value = []
  selectedDb.value = ''
  expandedDb.value = ''
  tablesDb.value = ''
  tables.value = []
  selectedTable.value = ''
  if (!selectedConnId.value) return
  await loadDatabases()
}

/**
 * 点击库名：未展开则展开并选中；已展开则收起（右侧内容保持不变）
 */
async function toggleDb(db: string) {
  // 已展开 → 收起
  if (expandedDb.value === db) {
    expandedDb.value = ''
    return
  }

  expandedDb.value = db
  // 切换到另一个库时清空表选中；回到原库则保留右侧当前表
  const sameDb = selectedDb.value === db
  if (!sameDb) {
    selectedDb.value = db
    selectedTable.value = ''
  }
  if (!selectedConnId.value) return
  // 表清单已加载过则不重复请求
  if (tablesDb.value === db) return
  await loadTables(db)
}

async function selectTable(table: string) {
  selectedTable.value = table
  activeTab.value = 'data'
  await loadTableData()
  connectionApi.getTableSchema(selectedConnId.value!, selectedDb.value, table)
    .then((res: any) => schema.value = res)
    .catch(() => schema.value = null)
}

async function loadTableData() {
  if (!selectedConnId.value || !selectedTable.value) return
  loadingData.value = true
  const conn = connStore.connections.find(c => c.id === selectedConnId.value)
  let sql = `SELECT * FROM \`${selectedTable.value}\` LIMIT 500`
  if (conn?.db_type === 'postgresql') sql = `SELECT * FROM "${selectedTable.value}" LIMIT 500`
  if (conn?.db_type === 'redis') sql = 'KEYS *'
  tableResult.value = await queryApi.execute({
    connection_id: selectedConnId.value!,
    database: selectedDb.value,
    sql,
  }).catch(() => null) as any
  loadingData.value = false
}

async function refresh() {
  if (!selectedConnId.value) return
  const keepExpanded = expandedDb.value
  await loadDatabases()
  // 刷新后保留展开态：库还在就重新拉一次表清单
  if (keepExpanded && databases.value.includes(keepExpanded)) {
    expandedDb.value = keepExpanded
    tablesDb.value = ''
    await loadTables(keepExpanded)
  } else {
    expandedDb.value = ''
    tablesDb.value = ''
    tables.value = []
  }
}
</script>
