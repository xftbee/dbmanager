<template>
  <div class="h-full overflow-y-auto" style="background: #0d1117">
    <div class="p-5 max-w-[1500px] mx-auto">

      <!-- Header -->
      <div class="flex items-start justify-between mb-5">
        <div>
          <h2 class="text-base font-bold text-white flex items-center gap-2">
            <GitCompare class="w-4 h-4 text-blue-400" />
            表结构对比
          </h2>
          <p class="text-[11px] text-gray-600 mt-0.5">
            字段 / 索引 / 字符集差异 · 生成把「目标」对齐到「基准」的 DDL
          </p>
        </div>
        <button @click="swapSides" :disabled="!source.instanceId || !target.instanceId"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400
                 hover:bg-white/5 hover:text-gray-200 transition-all disabled:opacity-30"
          style="border: 1px solid rgba(255,255,255,0.08)" title="交换基准与目标">
          <ArrowLeftRight class="w-3.5 h-3.5" />
          交换
        </button>
      </div>

      <!-- 两侧选择 -->
      <div class="grid grid-cols-1 lg:grid-cols-[1fr_36px_1fr] gap-3 items-center mb-4">
        <div class="rounded-xl p-3.5"
          style="background: rgba(30,144,255,0.06); border: 1px solid rgba(30,144,255,0.18)">
          <div class="flex items-center gap-2 mb-2">
            <span class="text-[10px] px-1.5 py-0.5 rounded font-semibold"
              style="background: rgba(30,144,255,0.18); color: #6cb6ff">基准</span>
            <span class="text-[11px] text-gray-500">期望的结构（不会被修改）</span>
          </div>
          <div class="flex gap-2">
            <select v-model.number="source.instanceId" @change="onInstanceChange('source')"
              class="flex-1 min-w-0 px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
              <option :value="0" disabled>选择实例</option>
              <option v-for="i in usableInstances" :key="i.id" :value="i.id">
                {{ i.name }} · {{ i.db_type }}
              </option>
            </select>
            <select v-model="source.database" :disabled="!source.databases.length"
              class="flex-1 min-w-0 px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none disabled:opacity-40"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
              <option value="" disabled>{{ source.loadingDb ? '加载中…' : '选择库' }}</option>
              <option v-for="d in source.databases" :key="d" :value="d">{{ d }}</option>
            </select>
          </div>
        </div>

        <div class="hidden lg:flex items-center justify-center text-gray-700">
          <ArrowRight class="w-4 h-4" />
        </div>

        <div class="rounded-xl p-3.5"
          style="background: rgba(255,165,0,0.05); border: 1px solid rgba(255,165,0,0.18)">
          <div class="flex items-center gap-2 mb-2">
            <span class="text-[10px] px-1.5 py-0.5 rounded font-semibold"
              style="background: rgba(255,165,0,0.18); color: #ffb84d">目标</span>
            <span class="text-[11px] text-gray-500">现状（DDL 在它上面执行）</span>
          </div>
          <div class="flex gap-2">
            <select v-model.number="target.instanceId" @change="onInstanceChange('target')"
              class="flex-1 min-w-0 px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
              <option :value="0" disabled>选择实例</option>
              <option v-for="i in usableInstances" :key="i.id" :value="i.id">
                {{ i.name }} · {{ i.db_type }}
              </option>
            </select>
            <select v-model="target.database" :disabled="!target.databases.length"
              class="flex-1 min-w-0 px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none disabled:opacity-40"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
              <option value="" disabled>{{ target.loadingDb ? '加载中…' : '选择库' }}</option>
              <option v-for="d in target.databases" :key="d" :value="d">{{ d }}</option>
            </select>
          </div>
        </div>
      </div>

      <div class="flex items-center gap-2 mb-5">
        <button @click="runCompare"
          :disabled="!canCompare || loading"
          class="flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-xs font-medium text-white
                 transition-all disabled:opacity-35 disabled:cursor-not-allowed"
          style="background: linear-gradient(135deg, #1E90FF, #6366f1)">
          <Loader2 v-if="loading" class="w-3.5 h-3.5 animate-spin" />
          <GitCompare v-else class="w-3.5 h-3.5" />
          {{ loading ? '采集中…' : '开始对比' }}
        </button>
        <label class="flex items-center gap-1.5 text-[11px] text-gray-500 cursor-pointer select-none">
          <input type="checkbox" v-model="includeSame" class="accent-blue-500" />
          显示结构一致的表
        </label>
        <span v-if="loading" class="text-[11px] text-gray-600">
          正在并发采集两侧元数据，表多时需要几十秒
        </span>
        <span v-if="error" class="text-[11px] text-red-400">{{ error }}</span>
      </div>

      <template v-if="result">
        <!-- 统计 -->
        <div class="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-2.5 mb-4">
          <div v-for="c in statCards" :key="c.label" class="p-3 rounded-xl"
            :style="`background: ${c.bg}; border: 1px solid ${c.border}`">
            <p class="text-[10px] text-gray-500 mb-1">{{ c.label }}</p>
            <p class="text-lg font-bold leading-none" :style="`color: ${c.color}`">{{ c.value }}</p>
          </div>
        </div>

        <!-- 警告 -->
        <div v-if="result.warnings.length" class="mb-4 rounded-xl overflow-hidden"
          style="border: 1px solid rgba(255,165,0,0.2)">
          <div class="px-3 py-2 flex items-center gap-2"
            style="background: rgba(255,165,0,0.08)">
            <AlertTriangle class="w-3.5 h-3.5 text-orange-400 shrink-0" />
            <span class="text-xs text-orange-300 font-medium">对比上下文提醒</span>
          </div>
          <div class="px-3 py-2 space-y-1" style="background: rgba(255,255,255,0.015)">
            <p v-for="(w, i) in result.warnings" :key="i" class="text-[11px] text-gray-400 leading-relaxed">
              · {{ w }}
            </p>
          </div>
        </div>

        <!-- 概览 -->
        <div class="rounded-xl mb-4 px-3.5 py-2.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px]"
          style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.06)">
          <span class="text-gray-500">
            基准 <span class="text-blue-400 font-medium">{{ result.source.instance_name }}</span>
            <span class="text-gray-600">/</span>
            <span class="font-mono text-gray-300">{{ result.source.database }}</span>
            <span class="text-gray-600">（{{ result.source.table_count }} 表）</span>
          </span>
          <ArrowRight class="w-3 h-3 text-gray-700" />
          <span class="text-gray-500">
            目标 <span class="text-orange-400 font-medium">{{ result.target.instance_name }}</span>
            <span class="text-gray-600">/</span>
            <span class="font-mono text-gray-300">{{ result.target.database }}</span>
            <span class="text-gray-600">（{{ result.target.table_count }} 表）</span>
          </span>
          <span v-if="result.cross_family" class="px-1.5 py-0.5 rounded"
            style="background: rgba(255,71,87,0.12); color: #ff8a95">
            跨库类型：仅按语义家族比对
          </span>
        </div>

        <!-- DDL 面板 -->
        <div v-if="result.ddl" class="rounded-xl overflow-hidden mb-5"
          style="border: 1px solid rgba(255,255,255,0.08)">
          <div class="flex items-center justify-between px-3 py-2"
            style="background: rgba(255,255,255,0.03); border-bottom: 1px solid rgba(255,255,255,0.07)">
            <div class="flex items-center gap-2">
              <button @click="ddlOpen = !ddlOpen"
                class="flex items-center gap-1.5 text-xs font-semibold text-gray-300 hover:text-white">
                <component :is="ddlOpen ? ChevronDown : ChevronRight" class="w-3.5 h-3.5" />
                对齐 DDL
                <span class="text-[10px] font-normal text-gray-600">
                  （在目标库执行 · 共 {{ ddlStatementCount }} 条语句）
                </span>
              </button>
            </div>
            <button @click="copyDdl"
              class="flex items-center gap-1 px-2 py-1 rounded text-[11px] text-gray-400
                     hover:bg-white/5 hover:text-white transition-colors">
              <component :is="copied.ddl ? Check : Copy" class="w-3 h-3" />
              {{ copied.ddl ? '已复制' : '复制全部' }}
            </button>
          </div>
          <pre v-show="ddlOpen"
            class="px-3.5 py-3 text-[11px] leading-[1.7] font-mono text-gray-300 overflow-x-auto whitespace-pre"
            style="max-height: 340px; background: #0a0e14">{{ result.ddl }}</pre>
        </div>

        <!-- 过滤 -->
        <div class="flex items-center gap-2 mb-3">
          <div class="relative flex-1 max-w-xs">
            <Search class="w-3.5 h-3.5 absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-600" />
            <input v-model="filterText" placeholder="筛选表名 / 列名…"
              class="w-full pl-8 pr-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none
                     placeholder:text-gray-700"
              style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)" />
          </div>
          <div class="flex rounded-lg overflow-hidden" style="border: 1px solid rgba(255,255,255,0.08)">
            <button v-for="f in severityFilters" :key="f.value"
              @click="severityFilter = f.value"
              class="px-2.5 py-1.5 text-[11px] transition-colors"
              :style="severityFilter === f.value
                ? 'background: rgba(30,144,255,0.18); color: #6cb6ff'
                : 'color: #6b7280'">
              {{ f.label }}
            </button>
          </div>
          <span class="text-[11px] text-gray-600 ml-auto">
            {{ visibleTables.length }} 张表
          </span>
        </div>

        <!-- 差异列表 -->
        <div v-if="!visibleTables.length"
          class="flex flex-col items-center justify-center h-32 text-gray-700">
          <CheckCircle2 class="w-7 h-7 mb-2 text-green-900" />
          <p class="text-xs">{{ result.summary.total_changes === 0 ? '两侧结构完全一致' : '当前筛选条件下没有差异' }}</p>
        </div>

        <div class="space-y-2">
          <div v-for="t in visibleTables" :key="t.table" class="rounded-xl overflow-hidden"
            style="border: 1px solid rgba(255,255,255,0.07)">
            <!-- 表头 -->
            <div @click="toggleTable(t.table)"
              class="flex items-center gap-2.5 px-3 py-2 cursor-pointer select-none hover:bg-white/[0.03]"
              style="background: rgba(255,255,255,0.02)">
              <component :is="isOpen(t.table) ? ChevronDown : ChevronRight"
                class="w-3.5 h-3.5 text-gray-600 shrink-0" />
              <Database class="w-3.5 h-3.5 text-gray-600 shrink-0" />
              <span class="text-xs font-mono font-medium text-gray-200">{{ t.table }}</span>

              <span v-if="t.status === 'only_source'"
                class="text-[10px] px-1.5 py-0.5 rounded"
                style="background: rgba(0,200,83,0.12); color: #4ade80">目标库缺此表</span>
              <span v-else-if="t.status === 'only_target'"
                class="text-[10px] px-1.5 py-0.5 rounded"
                style="background: rgba(255,71,87,0.12); color: #ff8a95">目标库多出此表</span>
              <span v-else-if="t.status === 'same'"
                class="text-[10px] px-1.5 py-0.5 rounded"
                style="background: rgba(255,255,255,0.06); color: #9ca3af">一致</span>

              <div class="ml-auto flex items-center gap-1.5">
                <span v-if="t.danger_count" class="text-[10px] px-1.5 py-0.5 rounded"
                  style="background: rgba(255,71,87,0.14); color: #ff8a95">{{ t.danger_count }} 高风险</span>
                <span v-if="t.warning_count" class="text-[10px] px-1.5 py-0.5 rounded"
                  style="background: rgba(255,165,0,0.12); color: #ffb84d">{{ t.warning_count }} 警告</span>
                <span v-if="t.info_count" class="text-[10px] px-1.5 py-0.5 rounded"
                  style="background: rgba(255,255,255,0.05); color: #9ca3af">{{ t.info_count }} 提示</span>
              </div>
            </div>

            <!-- 差异明细 -->
            <div v-if="isOpen(t.table) && t.items.length" class="divide-y"
              style="border-top: 1px solid rgba(255,255,255,0.05); border-color: rgba(255,255,255,0.04)">
              <div v-for="(it, idx) in t.items" :key="idx" class="px-3 py-2.5 hover:bg-white/[0.015]">
                <div class="flex items-start gap-2.5">
                  <span class="text-[10px] px-1.5 py-0.5 rounded shrink-0 mt-0.5 font-medium"
                    :style="severityStyle(it.severity)">{{ severityLabel(it.severity) }}</span>
                  <div class="min-w-0 flex-1">
                    <div class="flex items-center gap-2 flex-wrap">
                      <span class="text-[11px] font-mono text-gray-300">{{ it.object }}</span>
                      <span class="text-[10px] text-gray-600">{{ kindLabel(it.kind) }}</span>
                    </div>
                    <p class="text-[11px] text-gray-500 mt-0.5 leading-relaxed">{{ it.detail }}</p>
                    <div v-if="it.left !== null || it.right !== null" class="flex items-center gap-1.5 mt-1 flex-wrap">
                      <code class="text-[10px] px-1.5 py-0.5 rounded"
                        style="background: rgba(30,144,255,0.1); color: #6cb6ff">{{ it.left ?? '—' }}</code>
                      <ArrowRight class="w-2.5 h-2.5 text-gray-700" />
                      <code class="text-[10px] px-1.5 py-0.5 rounded"
                        style="background: rgba(255,165,0,0.1); color: #ffb84d">{{ it.right ?? '—' }}</code>
                    </div>
                    <pre v-if="itemDdl(t, idx)"
                      class="mt-1.5 px-2 py-1.5 rounded text-[10px] font-mono text-gray-400 overflow-x-auto whitespace-pre"
                      style="background: #0a0e14; border: 1px solid rgba(255,255,255,0.05)">{{ itemDdl(t, idx) }}</pre>
                    <p v-else-if="it.ddl" class="text-[10px] text-gray-600 mt-1">
                      DDL 同上 —— 同一列的多个属性由一条 MODIFY 一起改完
                    </p>
                    <p v-else-if="it.manual_reason" class="text-[10px] text-orange-500/70 mt-1">
                      需人工处理：{{ it.manual_reason }}
                    </p>
                  </div>
                  <button v-if="itemDdl(t, idx)" @click="copyOne(itemDdl(t, idx)!, idx)"
                    class="shrink-0 p-1 rounded text-gray-600 hover:bg-white/5 hover:text-gray-300 transition-colors"
                    :title="copied.item === idx ? '已复制' : '复制此条 DDL'">
                    <component :is="copied.item === idx ? Check : Copy" class="w-3 h-3" />
                  </button>
                </div>
              </div>
            </div>
            <div v-else-if="isOpen(t.table)" class="px-3 py-3 text-[11px] text-gray-600"
              style="border-top: 1px solid rgba(255,255,255,0.04)">
              两侧该表结构一致。
            </div>
          </div>
        </div>
      </template>

      <!-- 空态 -->
      <div v-else-if="!loading" class="flex flex-col items-center justify-center h-52 text-gray-700">
        <GitCompare class="w-9 h-9 mb-2.5 text-gray-800" />
        <p class="text-xs">选择基准与目标库后开始对比</p>
        <p class="text-[11px] text-gray-700 mt-1">常用于：主从一致性校验、测试库与生产库漂移、迁移前预检</p>
      </div>

    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import {
  AlertTriangle, ArrowLeftRight, ArrowRight, Check, CheckCircle2, ChevronDown,
  ChevronRight, Copy, Database, GitCompare, Loader2, Search,
} from 'lucide-vue-next'
import { instanceApi } from '@/api/instance'
import { schemaApi, type SchemaDiffResult, type TableDiff } from '@/api/schema'

interface SideState {
  instanceId: number
  database: string
  databases: string[]
  loadingDb: boolean
}

const instances = ref<any[]>([])
const unsupported = ref<Record<string, string>>({})
const loading = ref(false)
const error = ref('')
const result = ref<SchemaDiffResult | null>(null)
const includeSame = ref(false)
// 默认折叠：首屏优先让用户看到差异列表，DDL 是看完差异才去复制的
const ddlOpen = ref(false)
const filterText = ref('')
const severityFilter = ref<'all' | 'danger' | 'warning'>('all')
const openTables = ref<Set<string>>(new Set())
const copied = reactive<{ ddl: boolean; item: number | null }>({ ddl: false, item: null })

const source = reactive<SideState>({ instanceId: 0, database: '', databases: [], loadingDb: false })
const target = reactive<SideState>({ instanceId: 0, database: '', databases: [], loadingDb: false })

const severityFilters = [
  { value: 'all' as const, label: '全部' },
  { value: 'danger' as const, label: '仅高风险' },
  { value: 'warning' as const, label: '警告以上' },
]

/** 文档型 / 键值型没有关系结构，直接从下拉里去掉，避免选了才报错 */
const usableInstances = computed(() =>
  instances.value.filter((i) => !unsupported.value[i.db_type]),
)

const canCompare = computed(() =>
  source.instanceId > 0 && !!source.database && target.instanceId > 0 && !!target.database,
)

const ddlStatementCount = computed(() => {
  if (!result.value?.ddl) return 0
  return result.value.ddl
    .split('\n')
    .filter((l) => l.trim() && !l.trim().startsWith('--')).length
})

const statCards = computed(() => {
  const s = result.value?.summary
  if (!s) return []
  return [
    { label: '对比表数', value: s.total_tables, bg: 'rgba(255,255,255,0.03)', border: 'rgba(255,255,255,0.07)', color: '#e5e7eb' },
    { label: '差异项', value: s.total_changes, bg: 'rgba(30,144,255,0.08)', border: 'rgba(30,144,255,0.16)', color: '#6cb6ff' },
    { label: '高风险', value: s.danger ?? 0, bg: 'rgba(255,71,87,0.09)', border: 'rgba(255,71,87,0.2)', color: '#ff8a95' },
    { label: '警告', value: s.warning ?? 0, bg: 'rgba(255,165,0,0.08)', border: 'rgba(255,165,0,0.18)', color: '#ffb84d' },
    { label: '提示', value: s.info ?? 0, bg: 'rgba(255,255,255,0.03)', border: 'rgba(255,255,255,0.07)', color: '#9ca3af' },
    { label: '结构一致', value: s.same ?? 0, bg: 'rgba(0,200,83,0.07)', border: 'rgba(0,200,83,0.16)', color: '#4ade80' },
  ]
})

const visibleTables = computed<TableDiff[]>(() => {
  if (!result.value) return []
  const kw = filterText.value.trim().toLowerCase()
  return result.value.tables.filter((t) => {
    if (t.status === 'same' && !includeSame.value) return false
    if (severityFilter.value === 'danger' && !t.danger_count) return false
    if (severityFilter.value === 'warning' && !(t.danger_count + t.warning_count)) return false
    if (!kw) return true
    return (
      t.table.toLowerCase().includes(kw) ||
      t.items.some((i) => i.object.toLowerCase().includes(kw) || i.detail.toLowerCase().includes(kw))
    )
  })
})

function severityStyle(sev: string): string {
  if (sev === 'danger') return 'background: rgba(255,71,87,0.16); color: #ff8a95'
  if (sev === 'warning') return 'background: rgba(255,165,0,0.14); color: #ffb84d'
  return 'background: rgba(255,255,255,0.06); color: #9ca3af'
}

function severityLabel(sev: string): string {
  return sev === 'danger' ? '高风险' : sev === 'warning' ? '警告' : '提示'
}

const KIND_LABELS: Record<string, string> = {
  table_added: '缺表', table_removed: '多表', table_engine: '存储引擎',
  table_collation: '表排序规则', table_comment: '表注释',
  column_added: '缺字段', column_removed: '多字段', column_type: '类型',
  column_nullable: '可空性', column_default: '默认值', column_collation: '字段排序规则',
  column_comment: '字段注释', column_generated: '生成列', column_order: '字段顺序',
  index_added: '缺索引', index_removed: '多索引', index_changed: '索引定义',
  index_renamed: '索引改名',
}

function kindLabel(kind: string): string {
  return KIND_LABELS[kind] || kind
}

function isOpen(table: string): boolean {
  return openTables.value.has(table)
}

/**
 * 同一列的多项差异（类型 / 可空性 / 注释）会生成同一条 `MODIFY COLUMN`，
 * 因为 MySQL 的 MODIFY 自带完整列定义。逐条都渲染出来会看到三遍一样的语句，
 * 所以只在第一次出现时展示，其余标「DDL 同上」。
 */
function itemDdl(t: TableDiff, idx: number): string | null {
  const ddl = t.items[idx]?.ddl
  if (!ddl) return null
  const firstIdx = t.items.findIndex((x) => x.ddl === ddl)
  return firstIdx === idx ? ddl : null
}

function toggleTable(table: string) {
  const next = new Set(openTables.value)
  if (next.has(table)) next.delete(table)
  else next.add(table)
  openTables.value = next
}

async function loadDatabases(side: SideState) {
  if (!side.instanceId) return
  side.loadingDb = true
  side.databases = []
  side.database = ''
  try {
    const res: any = await schemaApi.databases(side.instanceId)
    side.databases = res?.databases ?? []
    if (side.databases.length === 1) side.database = side.databases[0]
  } catch (e: any) {
    error.value = `加载库列表失败：${e?.detail || e?.message || e}`
  } finally {
    side.loadingDb = false
  }
}

function onInstanceChange(which: 'source' | 'target') {
  error.value = ''
  loadDatabases(which === 'source' ? source : target)
}

function swapSides() {
  const a = { id: source.instanceId, db: source.database, list: source.databases }
  source.instanceId = target.instanceId
  source.database = target.database
  source.databases = target.databases
  target.instanceId = a.id
  target.database = a.db
  target.databases = a.list
  result.value = null
}

async function runCompare() {
  if (!canCompare.value) return
  loading.value = true
  error.value = ''
  result.value = null
  openTables.value = new Set()
  try {
    const res = await schemaApi.compare({
      source: { instance_id: source.instanceId, database: source.database },
      target: { instance_id: target.instanceId, database: target.database },
      include_same: includeSame.value,
    })
    result.value = res
    // 默认展开有高风险差异的表，其余折叠 —— 一屏能看到最该看的东西
    openTables.value = new Set(
      (res.tables || []).filter((t) => t.danger_count > 0).map((t) => t.table),
    )
  } catch (e: any) {
    error.value = e?.detail || e?.message || '对比失败'
  } finally {
    loading.value = false
  }
}

async function copyText(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}

async function copyDdl() {
  if (!result.value?.ddl) return
  if (await copyText(result.value.ddl)) {
    copied.ddl = true
    setTimeout(() => { copied.ddl = false }, 2000)
  }
}

async function copyOne(ddl: string, idx: number) {
  if (await copyText(ddl)) {
    copied.item = idx
    setTimeout(() => { if (copied.item === idx) copied.item = null }, 2000)
  }
}

onMounted(async () => {
  try {
    const caps: any = await schemaApi.capabilities()
    unsupported.value = caps?.unsupported_types ?? {}
  } catch {
    // 能力接口失败不影响主流程：不支持的类型在选库时会报明确错误
  }
  try {
    const res: any = await instanceApi.list()
    instances.value = Array.isArray(res) ? res : (res?.data ?? [])
  } catch (e: any) {
    error.value = `加载实例列表失败：${e?.detail || e?.message || e}`
  }
})
</script>
