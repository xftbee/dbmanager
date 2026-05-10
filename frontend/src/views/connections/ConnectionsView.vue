<template>
  <div class="p-5 h-full overflow-y-auto">
    <h1 class="text-xl font-bold text-white mb-5 flex items-center gap-2">
      <Database class="w-5 h-5 text-primary" /> 连接管理
    </h1>
    <div class="flex justify-end mb-4">
      <button @click="showAdd = true" class="btn-primary flex items-center gap-2 text-sm">
        <Plus class="w-4 h-4" /> 新建连接
      </button>
    </div>
    <div class="grid grid-cols-1 gap-3">
      <div v-for="conn in connStore.connections" :key="conn.id"
        class="card px-5 py-4 flex items-center gap-4 hover:border-primary/30 transition-colors">
        <div class="w-10 h-10 rounded-xl flex items-center justify-center flex-shrink-0"
          :style="{ background: conn.color + '22', border: `1px solid ${conn.color}44` }">
          <Database class="w-5 h-5" :style="{ color: conn.color }" />
        </div>
        <div class="flex-1 min-w-0">
          <div class="flex items-center gap-2">
            <span class="text-text-primary font-semibold">{{ conn.name }}</span>
            <span class="tag text-xs" :class="`db-badge-${conn.db_type}`">{{ conn.db_type }}</span>
            <span v-if="conn.group_name" class="text-xs text-text-secondary/60">{{ conn.group_name }}</span>
          </div>
          <p class="text-text-secondary text-xs mt-0.5">{{ conn.host }}:{{ conn.port }}{{ conn.database ? ' / ' + conn.database : '' }}</p>
        </div>
        <div class="flex items-center gap-2 flex-shrink-0">
          <button @click="editConn = conn" class="btn-secondary text-xs py-1 px-3">编辑</button>
          <button @click="testConn(conn)" class="btn-secondary text-xs py-1 px-3 flex items-center gap-1">
            <Zap class="w-3 h-3" /> 测试
          </button>
          <button @click="deleteConn(conn)" class="btn-danger text-xs py-1 px-3">删除</button>
        </div>
      </div>
      <div v-if="!connStore.connections.length" class="flex flex-col items-center justify-center h-40 text-text-secondary">
        <Database class="w-10 h-10 mb-3 opacity-20" />
        <p class="text-sm">暂无连接，点击右上角添加</p>
      </div>
    </div>

    <ConnectionFormModal v-if="showAdd || editConn"
      :connection="editConn"
      @close="showAdd = false; editConn = null"
      @saved="onSaved" />
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { Database, Plus, Zap } from 'lucide-vue-next'
import { useConnectionStore } from '../../stores/connections'
import { connectionApi } from '../../api'
import type { DbConnection } from '../../types'
import ConnectionFormModal from './ConnectionFormModal.vue'

const connStore = useConnectionStore()
const showAdd = ref(false)
const editConn = ref<DbConnection | null>(null)

async function testConn(conn: DbConnection) {
  try {
    const res: any = await connectionApi.test(conn.id)
    alert(res.success ? `✅ 连接成功 (${res.latency_ms?.toFixed(0)}ms)` : `❌ ${res.message}`)
  } catch (e: any) {
    alert('测试失败: ' + (e?.detail || e?.message))
  }
}

async function deleteConn(conn: DbConnection) {
  if (!confirm(`确认删除连接 "${conn.name}"？`)) return
  await connStore.deleteConnection(conn.id)
}

async function onSaved() {
  showAdd.value = false
  editConn.value = null
  await connStore.fetchConnections()
}

onMounted(() => connStore.fetchConnections())
</script>
