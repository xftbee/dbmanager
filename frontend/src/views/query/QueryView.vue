<template>
  <div class="flex flex-col h-full overflow-hidden" style="background: #111827">
    <!-- ── Tab Bar ── -->
    <div class="flex items-center flex-shrink-0 overflow-x-auto"
      style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07); min-height: 36px">
      <div class="flex items-center min-w-0">
        <div v-for="tab in tabStore.tabs" :key="tab.id"
          class="group/tab flex items-center gap-1.5 cursor-pointer transition-all duration-100 flex-shrink-0 max-w-44 relative"
          :class="tab.id === tabStore.activeTabId
            ? 'text-white'
            : 'text-gray-500 hover:text-gray-300'"
          style="height: 36px; padding: 0 12px; border-right: 1px solid rgba(255,255,255,0.06)"
          @click="tabStore.activeTabId = tab.id"
          @dblclick="startRenameTab(tab.id, tab.title)">

          <!-- Active underline -->
          <div v-if="tab.id === tabStore.activeTabId"
            class="absolute bottom-0 left-0 right-0 h-[2px]"
            style="background: linear-gradient(90deg, #1E90FF, #00D9A5)"></div>

          <Terminal class="w-3 h-3 flex-shrink-0"
            :class="tab.id === tabStore.activeTabId ? 'text-primary' : ''" />

          <!-- Title / Rename -->
          <span v-if="renamingTabId !== tab.id" class="text-xs truncate max-w-28">{{ tab.title }}</span>
          <input v-else v-model="renameValue"
            @blur="finishRename(tab.id)"
            @keydown.enter="finishRename(tab.id)"
            @keydown.esc="renamingTabId = ''"
            class="text-xs bg-transparent border-b border-primary outline-none w-20"
            @click.stop />

          <!-- Unsaved dot -->
          <div v-if="tab.sql && tab.id !== tabStore.activeTabId"
            class="w-1.5 h-1.5 rounded-full bg-blue-500/60 flex-shrink-0"></div>

          <!-- Close -->
          <button @click.stop="tabStore.closeTab(tab.id)"
            class="opacity-0 group-hover/tab:opacity-100 flex-shrink-0 w-4 h-4 flex items-center justify-center
                   rounded hover:bg-red-500/20 hover:text-red-400 transition-all">
            <X class="w-2.5 h-2.5" />
          </button>
        </div>
      </div>

      <!-- Add Tab -->
      <button @click="tabStore.addTab()"
        class="flex-shrink-0 w-8 h-9 flex items-center justify-center text-gray-600
               hover:text-gray-300 hover:bg-white/5 transition-all duration-150">
        <Plus class="w-3.5 h-3.5" />
      </button>
    </div>

    <!-- ── Active Tab Content ── -->
    <template v-if="activeTab">
      <!-- Toolbar -->
      <div class="flex items-center gap-1.5 px-3 py-1.5 flex-shrink-0"
        style="background: #111827; border-bottom: 1px solid rgba(255,255,255,0.06)">

        <!-- Instance Selector -->
        <div class="relative">
          <select v-model="activeTab.connectionId" @change="onConnectionChange"
            class="text-xs pl-2.5 pr-6 py-1.5 rounded-md text-gray-300 cursor-pointer
                   focus:outline-none transition-all duration-200 appearance-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1);
                   min-width: 140px;">
            <option :value="undefined" style="background: #1a2744">选择实例</option>
            <option v-for="c in instanceStore.instances" :key="c.id" :value="c.id"
              style="background: #1a2744">{{ c.name }} ({{ c.db_type }})</option>
          </select>
          <ChevronDown class="absolute right-2 top-1/2 -translate-y-1/2 w-3 h-3 text-gray-500 pointer-events-none" />
        </div>

        <!-- Database Selector -->
        <div v-if="databases.length > 0" class="relative">
          <select v-model="activeTab.database"
            class="text-xs pl-2.5 pr-6 py-1.5 rounded-md text-gray-300 cursor-pointer
                   focus:outline-none transition-all appearance-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1);
                   min-width: 120px">
            <option value="" style="background: #1a2744">选择数据库</option>
            <option v-for="db in databases" :key="db" :value="db" style="background: #1a2744">{{ db }}</option>
          </select>
          <ChevronDown class="absolute right-2 top-1/2 -translate-y-1/2 w-3 h-3 text-gray-500 pointer-events-none" />
        </div>

        <div class="w-px h-4 bg-white/10 mx-0.5"></div>

        <!-- Execute Button -->
        <button @click="executeQuery" :disabled="!activeTab.connectionId || executing"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-semibold text-white
                 transition-all duration-150 disabled:opacity-40 disabled:cursor-not-allowed active:scale-95"
          style="background: linear-gradient(135deg, #1E90FF, #0066CC);
                 box-shadow: 0 2px 8px rgba(30,144,255,0.3)">
          <Play v-if="!executing" class="w-3 h-3" />
          <Loader2 v-else class="w-3 h-3 animate-spin" />
          {{ executing ? '执行中' : '执行 (F5)' }}
        </button>

        <!-- Explain Button -->
        <button @click="goExplain"
          :disabled="!activeTab.connectionId || !activeTab.sql?.trim()"
          class="flex items-center gap-1 px-2.5 py-1.5 rounded-md text-xs transition-all duration-150
                 disabled:opacity-40 disabled:cursor-not-allowed hover:bg-white/5 text-gray-400 hover:text-purple-300"
          style="border: 1px solid rgba(255,255,255,0.07)">
          <GitFork class="w-3 h-3" /> 分析计划
        </button>

        <!-- Format Button -->
        <button @click="formatSQL"
          class="flex items-center gap-1 px-2.5 py-1.5 rounded-md text-xs text-gray-400
                 hover:text-gray-200 hover:bg-white/5 transition-all duration-150"
          style="border: 1px solid rgba(255,255,255,0.07)">
          <AlignLeft class="w-3 h-3" /> 格式化
        </button>

        <!-- Submit to Workflow -->
        <button @click="() => { if (activeTab?.sql?.trim()) { workflowSql = activeTab.sql; workflowConnectionId = activeTab.connectionId; workflowDatabase = activeTab.database ?? ''; workflowTitle = '工单'; showWorkflowDialog = true } }"
          class="flex items-center gap-1 px-2.5 py-1.5 rounded-md text-xs text-orange-400
                 hover:text-orange-300 hover:bg-orange-500/10 transition-all duration-150"
          style="border: 1px solid rgba(255,165,0,0.3)">
          <AlertCircle class="w-3 h-3" /> 提交工单
        </button>

        <!-- Favorites -->
        <button @click="showFavoriteModal = true"
          class="flex items-center gap-1 px-2.5 py-1.5 rounded-md text-xs text-gray-400
                 hover:text-yellow-400 hover:bg-yellow-500/10 transition-all duration-150"
          style="border: 1px solid rgba(255,255,255,0.07)">
          <Star class="w-3 h-3" /> 收藏
        </button>

        <!-- Favorites Panel -->
        <button @click="showFavorites = !showFavorites"
          class="flex items-center gap-1 px-2.5 py-1.5 rounded-md text-xs transition-all duration-150"
          :class="showFavorites
            ? 'text-primary bg-primary/10 border-primary/30'
            : 'text-gray-400 hover:text-gray-200 hover:bg-white/5'"
          style="border: 1px solid rgba(255,255,255,0.07)">
          <BookMarked class="w-3 h-3" /> 收藏夹
        </button>

        <!-- Right: Execution Stats -->
        <div class="ml-auto flex items-center gap-3 text-xs text-gray-600 font-mono">
          <span v-if="activeTab.result">
            <span class="text-success">{{ activeTab.result.total_rows }}</span> 行
          </span>
          <span v-if="activeTab.result">
            <span :class="activeTab.result.execution_time_ms > 500 ? 'text-warning' : 'text-gray-400'">
              {{ activeTab.result.execution_time_ms.toFixed(1) }}
            </span>ms
          </span>
          <div v-if="activeTab.connectionId" class="flex items-center gap-1.5">
            <div class="status-dot-success"></div>
            <span class="text-gray-600">已连接</span>
          </div>
        </div>
      </div>

      <!-- 行级过滤提示：静默过滤会被当成全量去做汇总，宁可多一行提示 -->
      <div v-if="rowFilterNote" class="px-3 py-1.5 text-[11px] flex items-center gap-1.5 shrink-0"
        style="background: rgba(210,153,34,0.08); border-bottom: 1px solid rgba(210,153,34,0.22); color:#d29922">
        <ShieldAlert class="w-3 h-3 shrink-0" />
        <span>{{ rowFilterNote }}</span>
      </div>

      <!-- ── Main Area ── -->
      <div class="flex flex-1 overflow-hidden">
        <!-- Editor + Result Panel -->
        <div class="flex flex-col flex-1 overflow-hidden">
          <!-- Monaco Editor -->
          <div class="flex-none" :style="{ height: editorHeight + 'px' }">
            <MonacoSQLEditor
              :model-value="activeTab.sql"
              :db-type="activeConnection?.db_type"
              @update:model-value="tabStore.updateTab(activeTab!.id, { sql: $event })"
              @execute="executeQuery"
            />
          </div>

          <!-- Resize Handle -->
          <div class="flex-shrink-0 flex items-center justify-center cursor-ns-resize group"
            style="height: 6px; background: rgba(255,255,255,0.03); border-top: 1px solid rgba(255,255,255,0.06); border-bottom: 1px solid rgba(255,255,255,0.06)"
            @mousedown="startResize">
            <div class="w-12 h-0.5 rounded-full bg-white/10 group-hover:bg-primary/40 transition-colors"></div>
          </div>

          <!-- Result Panel -->
          <div class="flex-1 overflow-hidden flex flex-col min-h-0">
            <!-- Result Table -->
            <QueryResultTable
              v-if="activeTab.result"
              :result="activeTab.result"
              :connection-id="activeTab.connectionId"
              :database="activeTab.database"
              :sql="activeTab.sql"
            />
            <!-- Error -->
            <div v-else-if="activeTab.error"
              class="m-4 flex items-start gap-3 p-4 rounded-xl animate-fade-in"
              style="background: rgba(255,71,87,0.08); border: 1px solid rgba(255,71,87,0.2)">
              <AlertCircle class="w-4 h-4 text-error flex-shrink-0 mt-0.5" />
              <div class="flex-1 min-w-0">
                <p class="text-error text-xs font-semibold mb-1">执行错误</p>
                <pre class="text-red-400/80 text-xs font-mono whitespace-pre-wrap">{{ activeTab.error }}</pre>
              </div>
            </div>
            <!-- Placeholder -->
            <div v-else class="flex flex-col items-center justify-center h-full text-gray-700 select-none">
              <Terminal class="w-10 h-10 mb-3 opacity-15" />
              <p class="text-sm font-medium mb-1">尚无查询结果</p>
              <p class="text-xs opacity-60">选择连接后，按 <kbd class="px-1.5 py-0.5 rounded text-[10px]"
                style="background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.12)">F5</kbd> 或点击执行按钮</p>
            </div>
          </div>
        </div>

        <!-- Favorites Sidebar -->
        <Transition name="slide-left">
          <FavoritesSidebar v-if="showFavorites"
            @insert="insertSQL"
            @close="showFavorites = false" />
        </Transition>
      </div>
    </template>

    <!-- No tabs state -->
    <div v-else class="flex-1 flex items-center justify-center text-gray-700">
      <button @click="tabStore.addTab()" class="flex items-center gap-2 text-sm text-primary/60 hover:text-primary transition-colors">
        <Plus class="w-4 h-4" /> 新建查询
      </button>
    </div>

    <!-- Save Favorite Modal -->
    <SaveFavoriteModal v-if="showFavoriteModal && activeTab"
      :sql="activeTab.sql"
      :connection-id="activeTab.connectionId"
      :db-type="activeConnection?.db_type"
      :database="activeTab.database"
      @close="showFavoriteModal = false"
      @saved="showFavoriteModal = false" />

    <!-- 提交工单弹窗 -->
    <Teleport to="body">
      <Transition name="modal">
        <div v-if="showWorkflowDialog" class="fixed inset-0 z-50 flex items-center justify-center" style="background: rgba(0,0,0,0.7)">
          <div class="w-full max-w-md rounded-xl p-6 shadow-2xl" style="background: #1a2744; border: 1px solid rgba(255,255,255,0.1)">
            <div class="flex items-center justify-between mb-4">
              <div class="flex items-center gap-2">
                <div class="w-8 h-8 rounded-lg flex items-center justify-center" style="background: rgba(30,144,255,0.15)">
                  <AlertCircle class="w-4 h-4 text-primary" />
                </div>
                <h3 class="text-sm font-bold text-white">提交SQL工单审批</h3>
              </div>
              <button @click="showWorkflowDialog = false" class="text-gray-500 hover:text-white">
                <X class="w-4 h-4" />
              </button>
            </div>

            <p class="text-xs text-gray-400 mb-4">
              该 SQL 被拦截，需要管理员审批后才能执行。请填写工单信息并提交。
            </p>

            <div class="mb-3">
              <label class="block text-[11px] text-gray-400 mb-1">工单标题</label>
              <input v-model="workflowTitle" type="text"
                class="w-full px-3 py-2 rounded-lg text-xs text-white placeholder-gray-600"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)"
                placeholder="请输入工单标题" />
            </div>

            <div class="mb-3">
              <label class="block text-[11px] text-gray-400 mb-1">SQL 内容</label>
              <textarea v-model="workflowSql" rows="5" readonly
                class="w-full px-3 py-2 rounded-lg text-xs text-gray-300 font-mono resize-none"
                style="background: rgba(0,0,0,0.3); border: 1px solid rgba(255,255,255,0.1)" />
            </div>

            <div class="flex gap-2 justify-end">
              <button @click="showWorkflowDialog = false"
                class="px-4 py-2 rounded-lg text-xs text-gray-400 hover:text-white transition"
                style="border: 1px solid rgba(255,255,255,0.1)">
                取消
              </button>
              <button @click="submitToWorkflow" :disabled="workflowSubmitting"
                class="flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-medium text-white transition"
                style="background: #1E90FF">
                <Loader2 v-if="workflowSubmitting" class="w-3.5 h-3.5 animate-spin" />
                {{ workflowSubmitting ? '提交中...' : '提交工单' }}
              </button>
            </div>
          </div>
        </div>
      </Transition>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import {
  Terminal, X, Plus, Play, Loader2, AlignLeft, Star,
  BookMarked, AlertCircle, ChevronDown, GitFork, ShieldAlert
} from 'lucide-vue-next'
import { useTabStore } from '../../stores/tabs'
import { useInstanceStore } from '../../stores/instances'
import { queryApi } from '../../api'
import { instanceApi } from '../../api/instance'
import { workflowApi } from '../../api/workflow'
import MonacoSQLEditor from '../../components/editor/MonacoSQLEditor.vue'
import QueryResultTable from '../../components/data/QueryResultTable.vue'
import FavoritesSidebar from './FavoritesSidebar.vue'
import SaveFavoriteModal from './SaveFavoriteModal.vue'

const tabStore = useTabStore()
const instanceStore = useInstanceStore()
const router = useRouter()

const activeTab = computed(() => tabStore.getActiveTab())
const activeConnection = computed(() => {
  if (!activeTab.value?.connectionId) return null
  return instanceStore.instances.find((c: any) => c.id === activeTab.value!.connectionId) || null
})

const databases = ref<string[]>([])
const executing = ref(false)
const showFavorites = ref(false)
const showFavoriteModal = ref(false)
const editorHeight = ref(280)
const showWorkflowDialog = ref(false)
const workflowSql = ref('')
const workflowConnectionId = ref<number | undefined>()
const workflowDatabase = ref('')
const workflowTitle = ref('')
const workflowSubmitting = ref(false)
const renamingTabId = ref('')
const renameValue = ref('')

function handleDbSelected(e: Event) {
  const { connId, dbName } = (e as CustomEvent).detail
  if (activeTab.value) {
    tabStore.updateTab(activeTab.value.id, { connectionId: connId, database: dbName })
    loadDatabases(connId)
  }
}

/** 后端把行过滤改写结果透出在 result.row_filters 上 */
const rowFilterNote = computed(() => {
  const r: any = (activeTab.value as any)?.result
  if (!r?.row_filters?.length) return ''
  const parts = r.row_filters.map((f: any) => `${f.table === '*' ? '全部表' : f.table}: ${f.expr}`)
  return `已按行级权限过滤（${parts.join('；')}），结果不包含未授权行；聚合也只覆盖授权范围`
})

onMounted(async () => {
  window.addEventListener('db-selected', handleDbSelected)
  window.addEventListener('keydown', handleKeydown)
  // 加载实例列表
  await instanceStore.fetchInstances()
  if (activeTab.value?.connectionId) loadDatabases(activeTab.value.connectionId)
})

onUnmounted(() => {
  window.removeEventListener('db-selected', handleDbSelected)
  window.removeEventListener('keydown', handleKeydown)
})

async function loadDatabases(instanceId: number) {
  const res: any = await instanceApi.getDatabases(instanceId).catch(() => [])
  // 提取 name 字段作为字符串数组
  databases.value = Array.isArray(res) ? res.map((db: any) => db.name) : []
}

async function onConnectionChange() {
  databases.value = []
  if (activeTab.value?.connectionId) await loadDatabases(activeTab.value.connectionId)
}

function handleKeydown(e: KeyboardEvent) {
  if (e.key === 'F5') { e.preventDefault(); executeQuery() }
}

async function executeQuery() {
  if (!activeTab.value?.connectionId || executing.value) return

  // ── 前端高危SQL检测 ────────────────────────────────────────
  const sql = (activeTab.value.sql || '').trim()
  const dangerousPattern = /^\s*(DROP|TRUNCATE)\s+/i
  const deleteNoWhere = /^\s*DELETE\s+FROM\s+\w+\s*$/i
  const alterDrop = /^\s*ALTER\s+TABLE\s+.*\b(DROP|MODIFY|RENAME)\b/i
  if (dangerousPattern.test(sql) || deleteNoWhere.test(sql) || alterDrop.test(sql)) {
    const confirmed = confirm(
      '⚠️ 检测到高风险 SQL 操作！\n\n' +
      '此类操作（DROP / TRUNCATE / DELETE 无 WHERE / ALTER DROP）需要提交工单审批后执行。\n\n' +
      '请前往「SQL工单」页面提交审批，或联系管理员。'
    )
    if (!confirmed) return
  }

  executing.value = true
  tabStore.updateTab(activeTab.value.id, { isExecuting: true, error: undefined })
  try {
    const result: any = await queryApi.execute({
      connection_id: activeTab.value.connectionId,
      database: activeTab.value.database,
      sql: activeTab.value.sql,
      limit: 1000,
    })
    // 检查后端是否返回了需要审批的错误
    if (result?.code === 'REQUIRES_APPROVAL') {
      // 打开提交工单弹窗
      workflowSql.value = activeTab.value.sql || ''
      workflowConnectionId.value = activeTab.value.connectionId
      workflowDatabase.value = activeTab.value.database || ''
      workflowTitle.value = result?.sql_type ? `工单: ${result.sql_type} 操作` : '高危SQL工单'
      showWorkflowDialog.value = true
      return
    }
    tabStore.setResult(activeTab.value.id, result)
  } catch (e: any) {
    const detail = e?.detail
    if (detail && typeof detail === 'object' && detail.code === 'REQUIRES_APPROVAL') {
      tabStore.setResult(activeTab.value.id, undefined,
        `🚫 高风险操作被拦截：${detail.message}\n请前往「SQL工单」页面提交审批`)
    } else {
      tabStore.setResult(activeTab.value.id, undefined, e?.detail || e?.message || '执行失败')
    }
  } finally {
    executing.value = false
  }
}

async function submitToWorkflow() {
  if (!workflowConnectionId.value) return
  workflowSubmitting.value = true
  try {
    await workflowApi.create({
      title: workflowTitle.value || '高危SQL工单',
      sql_content: workflowSql.value,
      instance_id: workflowConnectionId.value,
      database_name: workflowDatabase.value,
    })
    showWorkflowDialog.value = false
    alert('工单已提交，请等待管理员审批')
    router.push('/workflow')
  } catch (e: any) {
    alert('提交失败: ' + (e?.detail || e?.message || '未知错误'))
  } finally {
    workflowSubmitting.value = false
  }
}

function formatSQL() {
  if (!activeTab.value) return
  const sql = activeTab.value.sql
    .replace(/\s+/g, ' ')
    .replace(/\s*,\s*/g, ',\n       ')
    .replace(/\b(SELECT|FROM|WHERE|JOIN|LEFT\s+JOIN|RIGHT\s+JOIN|INNER\s+JOIN|ON|GROUP\s+BY|ORDER\s+BY|HAVING|LIMIT|UNION|INSERT\s+INTO|UPDATE|SET|DELETE\s+FROM|CREATE\s+TABLE|ALTER\s+TABLE)\b/gi, '\n$1 ')
    .trim()
  tabStore.updateTab(activeTab.value.id, { sql })
}

function insertSQL(sql: string) {
  if (activeTab.value) tabStore.updateTab(activeTab.value.id, { sql })
}

function startRenameTab(id: string, title: string) {
  renamingTabId.value = id
  renameValue.value = title
}

function finishRename(id: string) {
  if (renameValue.value.trim()) tabStore.updateTab(id, { title: renameValue.value.trim() })
  renamingTabId.value = ''
}

let resizing = false, startY = 0, startH = 0
function startResize(e: MouseEvent) {
  resizing = true; startY = e.clientY; startH = editorHeight.value
  document.addEventListener('mousemove', onResize)
  document.addEventListener('mouseup', stopResize)
}
function onResize(e: MouseEvent) {
  if (!resizing) return
  editorHeight.value = Math.max(100, Math.min(700, startH + (e.clientY - startY)))
}
function stopResize() {
  resizing = false
  document.removeEventListener('mousemove', onResize)
  document.removeEventListener('mouseup', stopResize)
}

// ── 执行计划分析 ──────────────────────────────────────
function goExplain() {
  if (!activeTab.value?.connectionId || !activeTab.value?.sql?.trim()) return
  router.push({
    path: '/explain',
    query: {
      connection_id: String(activeTab.value.connectionId),
      database: activeTab.value.database || '',
      sql: activeTab.value.sql.trim(),
    }
  })
}
</script>

<style scoped>
.slide-left-enter-active, .slide-left-leave-active {
  transition: all 0.2s ease;
}
.slide-left-enter-from, .slide-left-leave-to {
  opacity: 0;
  transform: translateX(16px);
  width: 0;
}
</style>
