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

    <div class="flex items-center justify-between mb-4">
      <!-- 视图切换：平铺 / 拓扑 -->
      <div class="flex items-center gap-1 p-0.5 rounded-lg" style="background: rgba(255,255,255,0.04)">
        <button v-for="m in viewModes" :key="m.value" @click="switchView(m.value)"
          class="px-3 py-1 rounded-md text-xs flex items-center gap-1.5 transition-colors"
          :class="viewMode === m.value ? 'bg-primary/20 text-primary' : 'text-text-secondary hover:text-text-primary'">
          <component :is="m.icon" class="w-3.5 h-3.5" /> {{ m.label }}
        </button>
      </div>
      <button @click="showAdd = true" class="btn-primary flex items-center gap-2 text-sm">
        <Plus class="w-4 h-4" /> 新建实例
      </button>
    </div>

    <!-- 拓扑视图：主从缩进列表 -->
    <div v-if="viewMode === 'tree'" class="card overflow-hidden">
      <div class="px-4 py-3 flex items-center gap-3" style="border-bottom: 1px solid rgba(255,255,255,0.07)">
        <Network class="w-4 h-4 text-primary" />
        <span class="text-sm font-semibold text-text-primary">实例拓扑</span>
        <span class="text-xs text-text-secondary">
          {{ forest?.relations || 0 }} 条关系 · {{ forest?.groups_with_children || 0 }} 个分组
        </span>
        <span class="flex-1" />
        <button @click="fetchTopology" class="btn-secondary text-xs py-1 px-3 flex items-center gap-1">
          <RefreshCw class="w-3 h-3" :class="topoLoading ? 'animate-spin' : ''" /> 刷新
        </button>
      </div>

      <div v-if="!flatTree.length" class="py-10 text-center text-text-secondary text-sm">
        暂无可展示实例
      </div>

      <div v-for="node in flatTree" :key="node.instance_id"
        class="flex items-center gap-2 py-2 pr-4 hover:bg-white/[0.03] transition-colors"
        :style="{ paddingLeft: (16 + node.depth * 22) + 'px' }">
        <span v-if="node.depth > 0" class="text-gray-600 text-xs select-none">└</span>
        <component :is="dbTypeIcon(node.db_type)" class="w-4 h-4 flex-shrink-0 text-blue-400/70" />
        <span class="text-sm text-text-primary truncate">{{ node.name }}</span>
        <span class="tag text-xs" :class="`db-badge-${node.db_type}`">{{ node.db_type }}</span>
        <span v-if="node.relation_label"
          class="px-2 py-0.5 rounded text-xs"
          :style="node.relation_type === 'cluster_member_of'
            ? 'background: rgba(168,85,247,0.15); color:#c084fc'
            : 'background: rgba(30,144,255,0.15); color:#60a5fa'">
          {{ node.relation_label }}
        </span>
        <span v-if="node.app_name" class="px-2 py-0.5 rounded text-xs bg-gray-700/40 text-gray-400">{{ node.app_name }}</span>
        <span class="text-text-secondary text-xs truncate">{{ node.host }}:{{ node.port }}</span>
        <button v-if="healthMap[node.instance_id]" @click="goHealth(node.instance_id)"
          class="px-2 py-0.5 rounded-full text-xs font-bold"
          :style="healthBadgeStyle(healthMap[node.instance_id])">
          {{ healthMap[node.instance_id].score ?? '未采集' }}
        </button>
        <span class="flex-1" />
        <button @click="openTopo(node)" class="btn-secondary text-xs py-1 px-2.5">拓扑</button>
      </div>

      <div class="px-4 py-2.5 text-xs text-text-secondary/70" style="border-top: 1px solid rgba(255,255,255,0.07)">
        配置主从/集群关系后，同一子树 10 分钟内 3 条以上告警会合并为 1 条集群级事件，子告警自动抑制。
      </div>
    </div>

    <!-- 平铺视图 -->
    <div v-else class="grid grid-cols-1 gap-3">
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
              <!-- 环境徽章：生产用红色，是因为它意味着"写操作要走工单 + 多级审批"，
                   不是普通标签。灰色化会让最该被注意到的信息变得最不显眼。 -->
              <span class="px-2 py-0.5 rounded text-xs font-medium" :style="envBadgeStyle(inst.env)">
                {{ envLabel(inst.env) }}
              </span>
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

    <!-- 拓扑关系编辑（仅 admin 后端会校验） -->
    <div v-if="topoInst" class="fixed inset-0 z-50 flex items-center justify-center bg-black/60" @click.self="closeTopo">
      <div class="card w-[440px] p-5">
        <h3 class="text-sm font-semibold text-text-primary">设置拓扑关系</h3>
        <p class="text-xs text-text-secondary mt-1 mb-4">
          当前节点：<span class="text-text-primary">{{ topoInst.name }}</span>
        </p>

        <label class="block text-xs text-text-secondary mb-1">父节点（主库 / 集群代表）</label>
        <select v-model="topoParent" class="input-field text-sm mb-3">
          <option :value="null">— 不设置（解除关系）—</option>
          <option v-for="p in parentCandidates" :key="p.id" :value="p.id">
            {{ p.name }}（{{ p.db_type }}）
          </option>
        </select>

        <template v-if="topoParent">
          <label class="block text-xs text-text-secondary mb-1">关系类型</label>
          <select v-model="topoType" class="input-field text-sm mb-3">
            <option v-for="t in topoTypes" :key="t.value" :value="t.value">{{ t.label }}</option>
          </select>

          <label class="block text-xs text-text-secondary mb-1">业务标签（可选）</label>
          <input v-model="topoApp" class="input-field text-sm mb-4" placeholder="该实例服务的应用，例如 订单服务" />
        </template>

        <p class="text-xs text-text-secondary/70 mb-4">
          父节点必须是已存在实例；写入时会校验成环（不能把自己的后代设成自己的父节点）。
        </p>

        <div class="flex justify-end gap-2">
          <button @click="closeTopo" class="btn-secondary text-xs py-1.5 px-3">取消</button>
          <button v-if="topoHasRelation" @click="removeTopo" class="btn-danger text-xs py-1.5 px-3">解除关系</button>
          <button @click="saveTopo" :disabled="topoSaving" class="btn-primary text-xs py-1.5 px-3">
            {{ topoSaving ? '保存中…' : '保存' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { Server, Database, HardDrive, Plus, Zap, RefreshCw, Loader2, CheckCircle, Network, List } from 'lucide-vue-next'
import { instanceApi, type Instance, type InstanceHealth } from '../../api/instance'
import { topologyApi, type TopologyForest, type TopologyNode } from '../../api/topology'
import InstanceFormModal from './InstanceFormModal.vue'

const router = useRouter()
const instances = ref<Instance[]>([])
const showAdd = ref(false)
const editInst = ref<Instance | null>(null)
const loadingMeta = ref<Record<number, boolean>>({})
/**
 * 环境徽章的配色。生产红、预发黄，是因为选中它们意味着"这个实例上的写操作
 * 必须走工单且要更多人签字"，属于风险提示而不是分类标签。
 */
const ENV_META: Record<string, { label: string; color: string; bg: string; border: string }> = {
  dev:     { label: '开发', color: '#8b949e', bg: 'rgba(139,148,158,0.15)', border: 'rgba(139,148,158,0.3)' },
  test:    { label: '测试', color: '#39c5cf', bg: 'rgba(57,197,207,0.15)',  border: 'rgba(57,197,207,0.3)' },
  staging: { label: '预发', color: '#d29922', bg: 'rgba(210,153,34,0.15)',  border: 'rgba(210,153,34,0.3)' },
  prod:    { label: '生产', color: '#f85149', bg: 'rgba(248,81,73,0.15)',   border: 'rgba(248,81,73,0.3)' },
}

function envLabel(env?: string) {
  return ENV_META[env || 'dev']?.label || '开发'
}

function envBadgeStyle(env?: string) {
  const m = ENV_META[env || 'dev'] || ENV_META.dev
  return `color:${m.color}; background:${m.bg}; border:1px solid ${m.border}`
}

const healthMap = ref<Record<number, InstanceHealth>>({})

// ── 拓扑视图 ──────────────────────────────────────────────
const viewMode = ref<'list' | 'tree'>('list')
const viewModes = [
  { value: 'list' as const, label: '平铺', icon: List },
  { value: 'tree' as const, label: '拓扑', icon: Network },
]
const forest = ref<TopologyForest | null>(null)
const topoLoading = ref(false)

const flatTree = computed<TopologyNode[]>(() => {
  const out: TopologyNode[] = []
  const walk = (n: TopologyNode) => {
    out.push(n)
    ;(n.children || []).forEach(walk)
  }
  ;(forest.value?.groups || []).forEach(walk)
  return out
})

async function fetchTopology() {
  topoLoading.value = true
  try {
    forest.value = await topologyApi.forest()
  } catch (e) {
    console.error('加载拓扑失败', e)
  } finally {
    topoLoading.value = false
  }
}

function switchView(mode: 'list' | 'tree') {
  viewMode.value = mode
  if (mode === 'tree' && !forest.value) fetchTopology()
}

// 编辑弹窗状态
const topoInst = ref<Instance | null>(null)
const topoParent = ref<number | null>(null)
const topoType = ref('replica_of')
const topoApp = ref('')
const topoTypes = ref<{ value: string; label: string }[]>([
  { value: 'replica_of', label: '从库（主从复制）' },
  { value: 'cluster_member_of', label: '集群成员' },
])
const topoHasRelation = ref(false)
const topoSaving = ref(false)

/** 父节点候选：排除自己（后端还会拦成环，这里先挡掉自引用减少无效请求） */
const parentCandidates = computed(() =>
  instances.value.filter((i) => i.id !== topoInst.value?.id)
)

async function openTopo(node: { instance_id: number }) {
  const inst = instances.value.find((i) => i.id === node.instance_id)
  if (!inst) return
  topoInst.value = inst
  topoParent.value = null
  topoType.value = 'replica_of'
  topoApp.value = ''
  topoHasRelation.value = false
  try {
    const detail: any = await topologyApi.detail(inst.id)
    const rel = detail?.relation
    if (rel) {
      topoHasRelation.value = true
      topoParent.value = rel.parent_instance_id
      topoType.value = rel.relation_type || 'replica_of'
      topoApp.value = rel.app_name || ''
    }
  } catch (e) {
    console.error('加载实例拓扑失败', e)
  }
  if (!topoTypes.value.length) fetchRelationTypes()
}

async function fetchRelationTypes() {
  try {
    topoTypes.value = await topologyApi.relationTypes()
  } catch {
    /* 用内置默认值兜底 */
  }
}

function closeTopo() {
  topoInst.value = null
}

async function saveTopo() {
  if (!topoInst.value) return
  if (!topoParent.value) {
    // 选「不设置」= 解除
    if (topoHasRelation.value) return removeTopo()
    return closeTopo()
  }
  topoSaving.value = true
  try {
    await topologyApi.upsert(topoInst.value.id, {
      parent_instance_id: topoParent.value,
      relation_type: topoType.value,
      app_name: topoApp.value || undefined,
    })
    await fetchTopology()
    closeTopo()
  } catch (e: any) {
    alert('保存失败：' + (e?.detail || e?.message || '未知错误'))
  } finally {
    topoSaving.value = false
  }
}

async function removeTopo() {
  if (!topoInst.value) return
  topoSaving.value = true
  try {
    await topologyApi.remove(topoInst.value.id)
    await fetchTopology()
    closeTopo()
  } catch (e: any) {
    alert('解除失败：' + (e?.detail || e?.message || '未知错误'))
  } finally {
    topoSaving.value = false
  }
}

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
    oracle: Database,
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
  fetchTopology()
})
</script>
