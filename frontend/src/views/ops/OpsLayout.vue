<template>
  <div class="h-full overflow-hidden" style="background: #0d1117">
    <div class="h-full flex flex-col">

      <!-- Header -->
      <div class="px-5 py-4 flex items-center justify-between flex-shrink-0"
        style="border-bottom: 1px solid rgba(255,255,255,0.06)">
        <div class="flex items-center gap-3">
          <div class="w-9 h-9 rounded-xl flex items-center justify-center"
            style="background: linear-gradient(135deg, rgba(99,102,241,0.2), rgba(30,144,255,0.15)); border: 1px solid rgba(99,102,241,0.3)">
            <Wrench class="w-4 h-4 text-indigo-400" />
          </div>
          <div>
            <h1 class="text-base font-bold text-white">运维管理</h1>
            <p class="text-[11px] text-gray-600">Binlog解析 · 数据归档 · 无锁DDL · 复制关系</p>
          </div>
        </div>

        <div class="flex items-center gap-2">
          <!-- Instance Selector -->
          <select v-model="selectedInstanceId"
            @change="onInstanceChange"
            class="px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none cursor-pointer"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
            <option v-for="inst in instances" :key="inst.id" :value="inst.id"
              style="background: #1a2744">
              {{ inst.name }} ({{ inst.host }}:{{ inst.port }})
            </option>
          </select>
          <button @click="refreshAll"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400
                   hover:text-gray-200 hover:bg-white/5 transition-all"
            style="border: 1px solid rgba(255,255,255,0.08)">
            <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" />
            刷新
          </button>
        </div>
      </div>

      <!-- Tab Navigation -->
      <div class="px-5 pt-3 flex-shrink-0" style="border-bottom: 1px solid rgba(255,255,255,0.06)">
        <div class="flex gap-1">
          <button v-for="tab in tabs" :key="tab.key"
            @click="switchTab(tab.key)"
            class="flex items-center gap-2 px-4 py-2.5 rounded-t-lg text-xs font-medium transition-all relative"
            :class="activeTab === tab.key
              ? 'text-white'
              : 'text-gray-500 hover:text-gray-300'">
            <component :is="tab.icon" class="w-3.5 h-3.5" />
            <span>{{ tab.label }}</span>
            <!-- Active Indicator -->
            <div v-if="activeTab === tab.key"
              class="absolute bottom-0 left-0 right-0 h-0.5 rounded-full"
              style="background: linear-gradient(90deg, #6366f1, #1e90ff)">
            </div>
          </button>
        </div>
      </div>

      <!-- Content Area -->
      <div class="flex-1 overflow-hidden">
        <BinlogView v-if="activeTab === 'binlog'" ref="binlogRef"
          :instance-id="selectedInstanceId" :key="'binlog-'+selectedInstanceId" />
        <ArchiveView v-else-if="activeTab === 'archive'"
          :instance-id="selectedInstanceId" :key="'archive-'+selectedInstanceId" />
        <TablespaceView v-else-if="activeTab === 'tablespace'"
          :key="'tablespace-'+selectedInstanceId" />
        <LockAnalysisView v-else-if="activeTab === 'lock'"
          :key="'lock-'+selectedInstanceId" />
        <DDLView v-else-if="activeTab === 'ddl'"
          :instance-id="selectedInstanceId" :key="'ddl-'+selectedInstanceId" />
        <ReplicationView v-else-if="activeTab === 'replication'"
          :instance-id="selectedInstanceId" :key="'replication-'+selectedInstanceId" />
        <AlertView v-else-if="activeTab === 'alert'" :key="'alert-'+selectedInstanceId" />
      </div>

    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted, markRaw, provide } from 'vue'
import { RefreshCw, Wrench, Binary, Archive, Wand2, GitBranch, BarChart3, Lock, Bell } from 'lucide-vue-next'
import BinlogView from './BinlogView.vue'
import ArchiveView from './ArchiveView.vue'
import DDLView from './DDLView.vue'
import ReplicationView from './ReplicationView.vue'
import TablespaceView from './TablespaceView.vue'
import LockAnalysisView from './LockAnalysisView.vue'
import AlertView from './AlertView.vue'
import { instanceApi } from '@/api/instance'

const selectedInstanceId = ref<number>(0)
const instances = ref<any[]>([])
const loading = ref(false)
const activeTab = ref('binlog')

// Provide instance id to child components
provide('selectedInstanceId', selectedInstanceId)

const tabs = [
  { key: 'binlog', label: 'Binlog解析', icon: markRaw(Binary) },
  { key: 'archive', label: '数据归档', icon: markRaw(Archive) },
  { key: 'tablespace', label: '表空间分析', icon: markRaw(BarChart3) },
  { key: 'lock', label: '锁分析', icon: markRaw(Lock) },
  { key: 'ddl', label: '无锁DDL', icon: markRaw(Wand2) },
  { key: 'replication', label: '复制关系', icon: markRaw(GitBranch) },
  { key: 'alert', label: '告警管理', icon: markRaw(Bell) }
]

const binlogRef = ref()

async function loadInstances() {
  try {
    const res: any = await instanceApi.list()
    instances.value = res || []
    if (instances.value.length > 0 && !selectedInstanceId.value) {
      selectedInstanceId.value = instances.value[0].id
    }
  } catch (e) {
    console.error('加载实例失败', e)
  }
}

function onInstanceChange() {
  // Child components will react via key change
}

async function refreshAll() {
  loading.value = true
  try {
    await loadInstances()
    if (binlogRef.value?.refresh) {
      await binlogRef.value.refresh()
    }
  } finally {
    loading.value = false
  }
}

function switchTab(tab: string) {
  activeTab.value = tab
}

onMounted(() => {
  loadInstances()
})
</script>
