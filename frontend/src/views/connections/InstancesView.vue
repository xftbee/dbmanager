<template>
  <div class="p-5 h-full overflow-y-auto">
    <h1 class="text-xl font-bold text-white mb-5 flex items-center gap-2">
      <Server class="w-5 h-5 text-primary" /> 实例管理
    </h1>
    
    <!-- 统计卡片 -->
    <div class="grid grid-cols-4 gap-3 mb-5">
      <div class="card px-4 py-3">
        <div class="flex items-center gap-2">
          <Server class="w-4 h-4 text-blue-400" />
          <span class="text-text-secondary text-xs">实例总数</span>
        </div>
        <p class="text-xl font-bold text-white mt-1">{{ instances.length }}</p>
      </div>
      <div class="card px-4 py-3">
        <div class="flex items-center gap-2">
          <Database class="w-4 h-4 text-green-400" />
          <span class="text-text-secondary text-xs">MySQL</span>
        </div>
        <p class="text-xl font-bold text-white mt-1">{{ instances.filter(i => i.db_type === 'mysql').length }}</p>
      </div>
      <div class="card px-4 py-3">
        <div class="flex items-center gap-2">
          <HardDrive class="w-4 h-4 text-purple-400" />
          <span class="text-text-secondary text-xs">PostgreSQL</span>
        </div>
        <p class="text-xl font-bold text-white mt-1">{{ instances.filter(i => i.db_type === 'postgresql').length }}</p>
      </div>
      <div class="card px-4 py-3">
        <div class="flex items-center gap-2">
          <CheckCircle class="w-4 h-4 text-emerald-400" />
          <span class="text-text-secondary text-xs">已加载元数据</span>
        </div>
        <p class="text-xl font-bold text-white mt-1">{{ instances.filter(i => i.metadata_loaded).length }}</p>
      </div>
    </div>

    <div class="flex justify-end mb-4">
      <button @click="showAdd = true" class="btn-primary flex items-center gap-2 text-sm">
        <Plus class="w-4 h-4" /> 新建实例
      </button>
    </div>

    <div class="grid grid-cols-1 gap-3">
      <div v-for="inst in instances" :key="inst.id"
        class="card px-5 py-4 hover:border-primary/30 transition-colors">
        <div class="flex items-start gap-4">
          <div class="w-10 h-10 rounded-xl flex items-center justify-center flex-shrink-0"
            :style="{ background: inst.color + '22', border: `1px solid ${inst.color}44` }">
            <component :is="dbTypeIcon(inst.db_type)" class="w-5 h-5" :style="{ color: inst.color }" />
          </div>
          <div class="flex-1 min-w-0">
            <div class="flex items-center gap-2">
              <span class="text-text-primary font-semibold">{{ inst.name }}</span>
              <span class="tag text-xs" :class="`db-badge-${inst.db_type}`">{{ inst.db_type }}</span>
              <span v-if="inst.group_name" class="px-2 py-0.5 rounded text-xs bg-gray-700/50 text-gray-400">{{ inst.group_name }}</span>
              <span v-if="inst.metadata_loaded" class="px-2 py-0.5 rounded text-xs bg-emerald-500/20 text-emerald-400">已加载</span>
              <!-- 健康分徽章 -->
              <button v-if="healthMap[inst.id]" @click="goHealth(inst.id)"
                class="px-2 py-0.5 rounded-full text-xs font-bold flex items-center gap-1 transition-all hover:scale-105"
                :style="healthBadgeStyle(healthMap[inst.id])"
                :title="healthMap[inst.id].score === null ? '尚未采集指标' : '查看健康详情'">
                <span class="w-1.5 h-1.5 rounded-full" :style="{ background: healthDotColor(healthMap[inst.id].level) }" />
                {{ healthMap[inst.id].score === null ? '未采集' : healthMap[inst.id].score }}
              </button>
            </div>
            <p class="text-text-secondary text-xs mt-0.5">{{ inst.host }}:{{ inst.port }}{{ inst.database ? ' / ' + inst.database : '' }}</p>
            <p v-if="inst.description" class="text-text-secondary/70 text-xs mt-1">{{ inst.description }}</p>
          </div>
          <div class="flex items-center gap-2 flex-shrink-0">
            <button @click="loadMetadata(inst)" :disabled="loadingMeta[inst.id]"
              class="btn-secondary text-xs py-1 px-3 flex items-center gap-1">
              <Loader2 v-if="loadingMeta[inst.id]" class="w-3 h-3 animate-spin" />
              <RefreshCw v-else class="w-3 h-3" />
              {{ loadingMeta[inst.id] ? '加载中...' : '加载元数据' }}
            </button>
            <button @click="editInst = inst" class="btn-secondary text-xs py-1 px-3">编辑</button>
            <button @click="testInst(inst)" class="btn-secondary text-xs py-1 px-3 flex items-center gap-1">
              <Zap class="w-3 h-3" /> 测试
            </button>
            <button @click="deleteInst(inst)" class="btn-danger text-xs py-1 px-3">删除</button>
          </div>
        </div>
      </div>

      <div v-if="!instances.length" class="flex flex-col items-center justify-center h-40 text-text-secondary">
        <Server class="w-10 h-10 mb-3 opacity-20" />
        <p class="text-sm">暂无实例，点击右上角添加</p>
      </div>
    </div>

    <!-- 添加/编辑弹窗 -->
    <InstanceFormModal v-if="showAdd || editInst"
      :instance="editInst"
      @close="showAdd = false; editInst = null"
      @saved="onSaved" />
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { Server, Database, HardDrive, Plus, Zap, RefreshCw, Loader2, CheckCircle } from 'lucide-vue-next'
import { instanceApi, type Instance, type InstanceHealth } from '../../api/instance'
import InstanceFormModal from './InstanceFormModal.vue'

const router = useRouter()
const instances = ref<Instance[]>([])
const showAdd = ref(false)
const editInst = ref<Instance | null>(null)
const loadingMeta = ref<Record<number, boolean>>({})
const healthMap = ref<Record<number, InstanceHealth>>({})

const healthBadgeStyle = (h: InstanceHealth) => {
  const map: Record<string, { bg: string; border: string; color: string }> = {
    good: { bg: 'rgba(0,217,165,0.1)', border: 'rgba(0,217,165,0.3)', color: '#00D9A5' },
    warn: { bg: 'rgba(255,193,7,0.1)', border: 'rgba(255,193,7,0.3)', color: '#ffc107' },
    critical: { bg: 'rgba(255,71,87,0.1)', border: 'rgba(255,71,87,0.3)', color: '#FF4757' },
    unknown: { bg: 'rgba(255,255,255,0.05)', border: 'rgba(255,255,255,0.15)', color: '#9ca3af' },
  }
  const s = map[h.level] ?? map.unknown
  return { background: s.bg, border: `1px solid ${s.border}`, color: s.color }
}

const healthDotColor = (level: string) =>
  ({ good: '#00D9A5', warn: '#ffc107', critical: '#FF4757', unknown: '#6b7280' }[level] ?? '#6b7280')

const goHealth = (id: number) => router.push(`/health/${id}`)

async function fetchHealth() {
  try {
    const res: any = await instanceApi.getHealthBatch()
    const items = res?.items ?? {}
    const mapped: Record<number, InstanceHealth> = {}
    for (const [k, v] of Object.entries(items)) mapped[Number(k)] = v as InstanceHealth
    healthMap.value = mapped
  } catch (e) {
    console.error('加载健康分失败', e)
  }
}

const dbTypeIcon = (type: string) => {
  const map: Record<string, any> = {
    mysql: Database,
    postgresql: HardDrive,
    mongodb: Database,
    redis: Database,
    tidb: Database,
    oceanbase: Database,
    opengauss: HardDrive,
    clickhouse: Database,
    starrocks: Database,
    doris: Database,
    greenplum: HardDrive,
    dm8: Database,
  }
  return map[type] || Database
}

async function fetchInstances() {
  const data: any = await instanceApi.list()
  instances.value = Array.isArray(data) ? data : (data?.data ?? [])
}

async function loadMetadata(inst: Instance) {
  loadingMeta.value[inst.id] = true
  try {
    const res: any = await instanceApi.loadMetadata(inst.id)
    // http 拦截器已返回 response.data，res 即是数据本身
    const result = res?.success !== undefined ? res : (res?.data ?? res)
    if (result.success) {
      alert(`✅ 元数据加载成功！共 ${result.databases?.length || 0} 个数据库`)
      await fetchInstances()
    } else {
      alert(`❌ ${result.message}`)
    }
  } catch (e: any) {
    alert('加载失败: ' + (e?.detail || e?.message))
  } finally {
    loadingMeta.value[inst.id] = false
  }
}

async function testInst(inst: Instance) {
  try {
    const res: any = await instanceApi.test(inst.id)
    alert(res.success ? `✅ 连接成功 (${res.latency_ms?.toFixed(0)}ms)` : `❌ ${res.message}`)
  } catch (e: any) {
    alert('测试失败: ' + (e?.detail || e?.message))
  }
}

async function deleteInst(inst: Instance) {
  if (!confirm(`确认删除实例 "${inst.name}"？\n这将同时删除所有关联的元数据。`)) return
  await instanceApi.delete(inst.id)
  await fetchInstances()
}

async function onSaved() {
  showAdd.value = false
  editInst.value = null
  await fetchInstances()
}

onMounted(() => {
  fetchInstances()
  fetchHealth()
})
</script>
