<template>
  <div class="h-full overflow-y-auto px-5 py-4">
    <!-- Server Info -->
    <div class="mb-4 rounded-xl p-4 flex items-center gap-4"
      style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
      <div class="w-10 h-10 rounded-xl flex items-center justify-center"
        style="background: linear-gradient(135deg, rgba(0,217,165,0.15), rgba(30,144,255,0.1)); border: 1px solid rgba(0,217,165,0.2)">
        <Server class="w-5 h-5 text-green-400" />
      </div>
      <div class="flex-1 grid grid-cols-4 gap-4">
        <div>
          <p class="text-[10px] text-gray-500">版本</p>
          <p class="text-sm font-bold text-white font-mono">{{ serverInfo.version || '-' }}</p>
        </div>
        <div>
          <p class="text-[10px] text-gray-500">Server ID</p>
          <p class="text-sm font-bold text-white font-mono">{{ serverInfo.server_id || '-' }}</p>
        </div>
        <div>
          <p class="text-[10px] text-gray-500">主机名</p>
          <p class="text-sm font-bold text-gray-300 font-mono">{{ serverInfo.hostname || '-' }}</p>
        </div>
        <div>
          <p class="text-[10px] text-gray-500">当前 Binlog</p>
          <p class="text-sm font-bold text-gray-300 font-mono">{{ serverInfo.current_binlog || '-' }}:{{ serverInfo.binlog_position }}</p>
        </div>
      </div>
    </div>

    <!-- Replication Status Cards -->
    <div class="grid grid-cols-3 gap-3 mb-4">
      <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <div class="flex items-center gap-2 mb-2">
          <span class="w-2 h-2 rounded-full"
            :class="status?.is_running ? 'bg-green-500 animate-pulse' : 'bg-red-500'"></span>
          <span class="text-[11px] text-gray-500">复制状态</span>
        </div>
        <p class="text-lg font-bold"
          :class="status?.is_running ? 'text-green-400' : 'text-red-400'">
          {{ status?.is_running ? '运行中' : status?.is_slave ? '已停止' : '未配置' }}
        </p>
      </div>

      <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <div class="flex items-center gap-2 mb-2">
          <Zap class="w-3.5 h-3.5 text-gray-500" />
          <span class="text-[11px] text-gray-500">复制延迟</span>
        </div>
        <p class="text-lg font-bold font-mono"
          :class="(status?.delay_sec || 0) > 10 ? 'text-red-400' : (status?.delay_sec || 0) > 0 ? 'text-amber-400' : 'text-green-400'">
          {{ status?.delay_sec || 0 }}s
        </p>
      </div>

      <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <div class="flex items-center gap-2 mb-2">
          <Network class="w-3.5 h-3.5 text-gray-500" />
          <span class="text-[11px] text-gray-500">角色</span>
        </div>
        <p class="text-lg font-bold" :class="topology?.is_master ? 'text-blue-400' : topology?.is_slave ? 'text-amber-400' : 'text-gray-500'">
          {{ topology?.is_master ? '主库' : topology?.is_slave ? '从库' : '独立' }}
        </p>
      </div>
    </div>

    <div class="grid grid-cols-2 gap-4">
      <!-- Left: Replication Details -->
      <div class="rounded-xl p-4"
        style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <h3 class="text-sm font-medium text-white mb-4 flex items-center gap-2">
          <GitBranch class="w-3.5 h-3.5 text-blue-400" />
          复制详情
        </h3>

        <div v-if="status" class="space-y-2">
          <!-- IO/SQL Thread -->
          <div class="grid grid-cols-2 gap-2 mb-3">
            <div class="rounded-lg p-3 text-center" style="background: rgba(255,255,255,0.03)">
              <p class="text-[10px] text-gray-500 mb-1">IO Thread</p>
              <span class="px-2 py-0.5 rounded text-[11px] font-bold"
                :class="status.io_running === 'Yes' ? 'bg-green-500/15 text-green-400' : 'bg-red-500/15 text-red-400'">
                {{ status.io_running || 'No' }}
              </span>
              <p v-if="status.io_running_error" class="text-[10px] text-red-400 mt-1 truncate max-w-[120px]">
                {{ status.io_running_error }}
              </p>
            </div>
            <div class="rounded-lg p-3 text-center" style="background: rgba(255,255,255,0.03)">
              <p class="text-[10px] text-gray-500 mb-1">SQL Thread</p>
              <span class="px-2 py-0.5 rounded text-[11px] font-bold"
                :class="status.sql_running === 'Yes' ? 'bg-green-500/15 text-green-400' : 'bg-red-500/15 text-red-400'">
                {{ status.sql_running || 'No' }}
              </span>
              <p v-if="status.sql_running_error" class="text-[10px] text-red-400 mt-1 truncate max-w-[120px]">
                {{ status.sql_running_error }}
              </p>
            </div>
          </div>

          <!-- Details Grid -->
          <div class="grid grid-cols-2 gap-x-4 gap-y-2 text-xs">
            <div class="flex justify-between">
              <span class="text-gray-500">主库地址</span>
              <span class="text-gray-300 font-mono">{{ status.master_host || '-' }}:{{ status.master_port || '-' }}</span>
            </div>
            <div class="flex justify-between">
              <span class="text-gray-500">主库用户</span>
              <span class="text-gray-300 font-mono">{{ status.master_user || '-' }}</span>
            </div>
            <div class="flex justify-between">
              <span class="text-gray-500">Master Log File</span>
              <span class="text-gray-300 font-mono text-[10px]">{{ status.master_log_file || '-' }}</span>
            </div>
            <div class="flex justify-between">
              <span class="text-gray-500">Read Position</span>
              <span class="text-gray-300 font-mono">{{ status.read_master_log_pos || '-' }}</span>
            </div>
            <div class="flex justify-between">
              <span class="text-gray-500">Exec Position</span>
              <span class="text-gray-300 font-mono">{{ status.exec_master_log_pos || '-' }}</span>
            </div>
            <div class="flex justify-between">
              <span class="text-gray-500">GTID Auto Position</span>
              <span class="text-gray-300 font-mono">{{ status.auto_position || '-' }}</span>
            </div>
            <div class="flex justify-between">
              <span class="text-gray-500">GTID Mode</span>
              <span class="text-gray-300 font-mono">{{ status.gtid_mode || '-' }}</span>
            </div>
            <div class="flex justify-between">
              <span class="text-gray-500">SQL Delay</span>
              <span class="text-gray-300 font-mono">{{ status.sql_delay || '-' }}s</span>
            </div>
          </div>
        </div>

        <div v-else class="text-center py-8">
          <GitBranch class="w-8 h-8 text-gray-700 mx-auto mb-2" />
          <p class="text-xs text-gray-600">该实例未配置复制</p>
        </div>
      </div>

      <!-- Right: Topology -->
      <div class="rounded-xl p-4"
        style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06)">
        <h3 class="text-sm font-medium text-white mb-4 flex items-center gap-2">
          <Network class="w-3.5 h-3.5 text-purple-400" />
          复制拓扑
        </h3>

        <!-- Topology Graph -->
        <div class="flex flex-col items-center py-4">
          <!-- Master Node -->
          <div class="w-48 rounded-xl p-3 text-center relative"
            style="background: linear-gradient(135deg, rgba(30,144,255,0.15), rgba(99,102,241,0.1)); border: 1px solid rgba(30,144,255,0.3)">
            <Database class="w-5 h-5 text-blue-400 mx-auto mb-1" />
            <p class="text-xs font-bold text-white">{{ topology?.local_host || '主库' }}</p>
            <p class="text-[10px] text-gray-500">{{ topology?.local_port || 3306 }}</p>
            <p class="text-[10px] text-blue-400 font-mono">ID: {{ topology?.local_server_id }}</p>
          </div>

          <!-- Connection Lines -->
          <div v-if="slaveHosts.length > 0" class="flex flex-col items-center my-1">
            <div class="w-0.5 h-6 bg-gradient-to-b from-blue-500 to-gray-600"></div>
            <span class="text-[10px] text-gray-600">{{ slaveHosts.length }} 个从库</span>
            <div class="w-0.5 h-3 bg-gradient-to-b from-gray-600 to-gray-600"></div>
          </div>

          <!-- Slave Nodes -->
          <div class="flex flex-wrap justify-center gap-2 mt-2">
            <div v-for="(slave, i) in slaveHosts" :key="i"
              class="w-32 rounded-xl p-2 text-center"
              style="background: linear-gradient(135deg, rgba(245,158,11,0.1), rgba(245,158,11,0.05)); border: 1px solid rgba(245,158,11,0.2)">
              <Server class="w-4 h-4 text-amber-400 mx-auto mb-1" />
              <p class="text-[11px] font-bold text-gray-300 truncate">{{ slave.host }}</p>
              <p class="text-[10px] text-gray-600">ID: {{ slave.server_id || '-' }}</p>
              <p v-if="slave.gtidExecuted" class="text-[10px] text-gray-600 font-mono truncate"
                :title="slave.gtidExecuted">GTID</p>
            </div>
          </div>

          <!-- No Slaves -->
          <div v-if="slaveHosts.length === 0 && topology?.is_master" class="text-center py-6">
            <GitBranch class="w-6 h-6 text-gray-700 mx-auto mb-1" />
            <p class="text-xs text-gray-600">暂无已注册的从库节点</p>
            <p class="text-[11px] text-gray-700 mt-1">SHOW SLAVE HOSTS 查看</p>
          </div>

          <!-- Not Master -->
          <div v-if="!topology?.is_master && !topology?.is_slave" class="text-center py-6">
            <Server class="w-8 h-8 text-gray-700 mx-auto mb-2" />
            <p class="text-xs text-gray-600">独立实例，无复制关系</p>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, inject, onMounted } from 'vue'
import { Server, GitBranch, Network, Zap, Database } from 'lucide-vue-next'
import { opsApi } from '@/api/ops'

const props = defineProps<{ instanceId: number }>()
const selectedInstanceId = inject<any>('selectedInstanceId', ref(0))

const serverInfo = ref<any>({})
const status = ref<any>(null)
const topology = ref<any>(null)
const slaveHosts = computed(() => topology.value?.slave_hosts || [])

async function loadAll() {
  const instId = selectedInstanceId.value || props.instanceId
  if (!instId) return
  try {
    const [serverRes, replRes, topoRes] = await Promise.all([
      opsApi.getServerInfo(instId),
      opsApi.getReplicationStatus(instId),
      opsApi.getReplicationTopology(instId)
    ])
    serverInfo.value = serverRes || {}
    status.value = replRes?.status || null
    topology.value = topoRes || null
  } catch (e) {
    console.error('加载复制信息失败', e)
  }
}

onMounted(() => {
  loadAll()
})

// Watch for instance changes
import { watch } from 'vue'
watch(selectedInstanceId, () => {
  loadAll()
})
</script>
