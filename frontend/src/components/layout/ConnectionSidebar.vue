<template>
  <aside class="w-60 flex flex-col h-full overflow-hidden"
    style="background: #0d1117; border-right: 1px solid rgba(255,255,255,0.07)">

    <!-- Header -->
    <div class="flex items-center justify-between px-3 py-2.5 flex-shrink-0"
      style="border-bottom: 1px solid rgba(255,255,255,0.06)">
      <span class="text-[10px] font-semibold text-gray-500 uppercase tracking-widest">数据库连接</span>
      <button @click="showAddModal = true"
        class="w-5 h-5 rounded flex items-center justify-center text-gray-500
               hover:text-primary hover:bg-primary/10 transition-all duration-150"
        title="添加连接">
        <Plus class="w-3.5 h-3.5" />
      </button>
    </div>

    <!-- Search -->
    <div class="px-2.5 py-2 flex-shrink-0" style="border-bottom: 1px solid rgba(255,255,255,0.05)">
      <div class="relative">
        <Search class="absolute left-2.5 top-1/2 -translate-y-1/2 w-3 h-3 text-gray-600" />
        <input v-model="searchText" type="text" placeholder="搜索连接..."
          class="w-full pl-7 pr-2.5 py-1.5 text-xs rounded-md text-gray-300 placeholder-gray-600
                 focus:outline-none transition-all duration-200"
          style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.07);"
          @focus="(e) => (e.target as HTMLInputElement).style.borderColor = 'rgba(30,144,255,0.4)'"
          @blur="(e) => (e.target as HTMLInputElement).style.borderColor = 'rgba(255,255,255,0.07)'" />
      </div>
    </div>

    <!-- Tree Content -->
    <div class="flex-1 overflow-y-auto py-1.5">
      <!-- Loading -->
      <div v-if="connStore.loading" class="flex items-center justify-center h-20">
        <Loader2 class="w-4 h-4 text-primary animate-spin" />
      </div>

      <!-- Connection Groups -->
      <template v-else-if="groupEntries.length">
        <div v-for="[group, conns] in groupEntries" :key="group" class="mb-1">
          <!-- Group Header -->
          <div class="flex items-center gap-1.5 px-3 py-1.5 cursor-pointer select-none group/header"
            @click="toggleGroup(group)">
            <ChevronRight class="w-3 h-3 text-gray-600 transition-transform duration-150 flex-shrink-0"
              :class="expandedGroups.has(group) ? 'rotate-90' : ''" />
            <Folder class="w-3 h-3 text-yellow-600/70 flex-shrink-0" />
            <span class="text-[11px] text-gray-500 font-medium flex-1 truncate">{{ group }}</span>
            <span class="text-[10px] text-gray-700 opacity-0 group-hover/header:opacity-100">{{ conns.length }}</span>
          </div>

          <!-- Connections -->
          <template v-if="expandedGroups.has(group)">
            <div v-for="conn in conns" :key="conn.id" class="group/conn">
              <!-- Connection Item -->
              <div
                class="flex items-center gap-2 px-3 py-1.5 mx-1 rounded-md cursor-pointer transition-all duration-100 relative"
                :class="activeConnId === conn.id
                  ? 'text-white'
                  : 'text-gray-400 hover:text-gray-200'"
                :style="activeConnId === conn.id
                  ? 'background: rgba(30,144,255,0.12); border: 1px solid rgba(30,144,255,0.2)'
                  : 'border: 1px solid transparent'"
                @click="selectConnection(conn)">

                <!-- DB Type colored dot -->
                <div class="w-1.5 h-1.5 rounded-full flex-shrink-0"
                  :style="{ background: dbColors[conn.db_type] || '#888' }"></div>

                <span class="flex-1 text-xs truncate font-medium">{{ conn.name }}</span>

                <!-- Loading spinner for this conn -->
                <Loader2 v-if="expandedDbs[conn.id]?.loading"
                  class="w-3 h-3 text-primary animate-spin flex-shrink-0" />
                <!-- DB Type badge -->
                <span v-else class="text-[9px] uppercase font-mono flex-shrink-0 opacity-40">{{ conn.db_type }}</span>

                <!-- Actions on hover -->
                <div class="absolute right-1.5 hidden group-hover/conn:flex items-center gap-0.5">
                  <button @click.stop="openEditModal(conn)"
                    class="btn-icon w-5 h-5 hover:text-primary hover:bg-primary/10">
                    <Pencil class="w-2.5 h-2.5" />
                  </button>
                  <button @click.stop="confirmDelete(conn)"
                    class="btn-icon w-5 h-5 hover:text-error hover:bg-error/10">
                    <Trash2 class="w-2.5 h-2.5" />
                  </button>
                </div>
              </div>

              <!-- Database Sub-tree -->
              <Transition name="tree-expand">
                <div v-if="activeConnId === conn.id && expandedDbs[conn.id]?.databases?.length">
                  <div v-for="dbName in expandedDbs[conn.id].databases" :key="dbName"
                    class="flex items-center gap-1.5 pl-8 pr-3 py-1.5 mx-1 rounded-md cursor-pointer
                           text-[11px] transition-all duration-100 group/db"
                    :class="selectedDb === dbName
                      ? 'text-primary bg-primary/8'
                      : 'text-gray-500 hover:text-gray-300'"
                    @click="selectDatabase(conn.id, dbName)">
                    <HardDrive class="w-3 h-3 flex-shrink-0" />
                    <span class="truncate flex-1">{{ dbName }}</span>
                    <ChevronRight v-if="selectedDb === dbName" class="w-2.5 h-2.5 opacity-50" />
                  </div>
                </div>
              </Transition>
            </div>
          </template>
        </div>
      </template>

      <!-- Empty State -->
      <div v-else class="flex flex-col items-center justify-center h-32 text-gray-600">
        <Database class="w-8 h-8 mb-2 opacity-25" />
        <p class="text-xs text-center leading-relaxed">暂无数据库连接<br/>
          <button @click="showAddModal = true" class="text-primary/70 hover:text-primary mt-0.5 transition-colors">点击添加</button>
        </p>
      </div>
    </div>

    <!-- Bottom Status Bar -->
    <div class="flex items-center justify-between px-3 py-2 flex-shrink-0"
      style="border-top: 1px solid rgba(255,255,255,0.05)">
      <span class="text-[10px] text-gray-600">
        {{ connStore.connections.length }} 个连接
      </span>
      <button @click="connStore.fetchConnections()"
        class="w-4 h-4 flex items-center justify-center text-gray-600 hover:text-gray-400 transition-colors">
        <RefreshCw class="w-3 h-3" />
      </button>
    </div>

    <!-- Modals -->
    <ConnectionFormModal v-if="showAddModal || editingConn"
      :connection="editingConn"
      @close="closeModal"
      @saved="onConnectionSaved" />

    <ConfirmModal v-if="deletingConn"
      :title="'删除连接 ' + deletingConn.name"
      message="此操作不可撤销，该连接的所有相关数据将一并删除，确认继续？"
      @confirm="doDelete"
      @cancel="deletingConn = null" />
  </aside>
</template>

<script setup lang="ts">
import { ref, computed, reactive } from 'vue'
import {
  Plus, Search, ChevronRight, Folder, Database, HardDrive,
  Pencil, Trash2, Loader2, RefreshCw
} from 'lucide-vue-next'
import { useConnectionStore } from '../../stores/connections'
import { connectionApi } from '../../api'
import type { DbConnection } from '../../types'
import ConnectionFormModal from '../../views/connections/ConnectionFormModal.vue'
import ConfirmModal from '../../views/common/ConfirmModal.vue'

const connStore = useConnectionStore()
const searchText = ref('')
const showAddModal = ref(false)
const editingConn = ref<DbConnection | null>(null)
const deletingConn = ref<DbConnection | null>(null)
const activeConnId = ref<number | null>(null)
const selectedDb = ref<string>('')
const expandedGroups = ref(new Set<string>(['未分组', '默认']))
const expandedDbs = reactive<Record<number, { databases: string[]; loading: boolean }>>({})

const dbColors: Record<string, string> = {
  mysql: '#F97316',
  postgresql: '#3B82F6',
  mongodb: '#22C55E',
  redis: '#EF4444',
}

const filteredConnections = computed(() => {
  if (!searchText.value) return connStore.connections
  const q = searchText.value.toLowerCase()
  return connStore.connections.filter(c =>
    c.name.toLowerCase().includes(q) || c.db_type.includes(q)
  )
})

const groupEntries = computed(() => {
  const groups: Record<string, DbConnection[]> = {}
  filteredConnections.value.forEach(c => {
    const g = c.group_name || '未分组'
    if (!groups[g]) groups[g] = []
    groups[g].push(c)
  })
  // Expand all groups on initial load
  Object.keys(groups).forEach(g => expandedGroups.value.add(g))
  return Object.entries(groups)
})

function toggleGroup(group: string) {
  if (expandedGroups.value.has(group)) expandedGroups.value.delete(group)
  else expandedGroups.value.add(group)
}

async function selectConnection(conn: DbConnection) {
  if (activeConnId.value === conn.id) {
    activeConnId.value = null
    selectedDb.value = ''
    return
  }
  activeConnId.value = conn.id
  selectedDb.value = ''
  connStore.setActiveConnection(conn.id)

  if (!expandedDbs[conn.id]) {
    expandedDbs[conn.id] = { databases: [], loading: true }
    const res: any = await connectionApi.getDatabases(conn.id).catch(() => ({ databases: [] }))
    expandedDbs[conn.id] = { databases: res.databases || [], loading: false }
  }
}

function selectDatabase(connId: number, dbName: string) {
  selectedDb.value = dbName
  window.dispatchEvent(new CustomEvent('db-selected', { detail: { connId, dbName } }))
}

function openEditModal(conn: DbConnection) { editingConn.value = conn }
function closeModal() { showAddModal.value = false; editingConn.value = null }
function confirmDelete(conn: DbConnection) { deletingConn.value = conn }

async function doDelete() {
  if (!deletingConn.value) return
  await connStore.deleteConnection(deletingConn.value.id)
  if (activeConnId.value === deletingConn.value.id) activeConnId.value = null
  deletingConn.value = null
}

async function onConnectionSaved() {
  closeModal()
  await connStore.fetchConnections()
}
</script>

<style scoped>
.tree-expand-enter-active {
  transition: all 0.2s ease-out;
  overflow: hidden;
}
.tree-expand-leave-active {
  transition: all 0.15s ease-in;
  overflow: hidden;
}
.tree-expand-enter-from,
.tree-expand-leave-to {
  opacity: 0;
  max-height: 0;
  transform: translateY(-4px);
}
.tree-expand-enter-to,
.tree-expand-leave-from {
  opacity: 1;
  max-height: 500px;
  transform: translateY(0);
}
</style>
