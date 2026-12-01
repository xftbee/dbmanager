<template>
  <div class="p-5 h-full overflow-y-auto">
    <h1 class="text-xl font-bold text-white mb-5 flex items-center gap-2">
      <Shield class="w-5 h-5 text-primary" /> 权限管理
    </h1>

    <!-- 标签页 -->
    <div class="flex gap-2 mb-5">
      <button @click="activeTab = 'my'" 
        :class="activeTab === 'my' ? 'bg-primary/20 text-primary border-primary/50' : 'text-gray-400 hover:text-white'"
        class="px-4 py-2 rounded-lg text-sm font-medium border transition-colors">
        我的权限
      </button>
      <button v-if="isAdmin" @click="activeTab = 'pending'" 
        :class="activeTab === 'pending' ? 'bg-primary/20 text-primary border-primary/50' : 'text-gray-400 hover:text-white'"
        class="px-4 py-2 rounded-lg text-sm font-medium border transition-colors">
        待审批
        <span v-if="pendingCount" class="ml-1 px-1.5 py-0.5 rounded-full bg-red-500/20 text-red-400 text-xs">
          {{ pendingCount }}
        </span>
      </button>
      <button v-if="isAdmin" @click="activeTab = 'all'" 
        :class="activeTab === 'all' ? 'bg-primary/20 text-primary border-primary/50' : 'text-gray-400 hover:text-white'"
        class="px-4 py-2 rounded-lg text-sm font-medium border transition-colors">
        全部权限
      </button>
    </div>

    <!-- 我的权限申请 -->
    <div v-if="activeTab === 'my'">
      <div class="flex justify-end mb-4">
        <button @click="showApply = true" class="btn-primary flex items-center gap-2 text-sm">
          <Plus class="w-4 h-4" /> 申请权限
        </button>
      </div>

      <div class="grid grid-cols-1 gap-3">
        <div v-for="p in myPermissions" :key="p.id"
          class="card px-5 py-4">
          <div class="flex items-start gap-4">
            <div class="w-10 h-10 rounded-xl flex items-center justify-center"
              :style="{ background: getStatusColor(p.status) + '22', border: `1px solid ${getStatusColor(p.status)}44` }">
              <component :is="getStatusIcon(p.status)" class="w-5 h-5" :style="{ color: getStatusColor(p.status) }" />
            </div>
            <div class="flex-1">
              <div class="flex items-center gap-2">
                <span class="text-text-primary font-semibold">{{ p.instance_name || '实例 #' + p.instance_id }}</span>
                <span class="tag" :class="`type-${p.permission_type}`">{{ p.permission_type }}</span>
                <span class="tag" :class="`status-${p.status}`">{{ statusMap[p.status] || p.status }}</span>
              </div>
              <p class="text-text-secondary text-xs mt-1">
                申请数据库: {{ formatDatabases(p.databases) }}
              </p>
              <p v-if="scopeTextOf(p.table_scope)" class="text-xs mt-1" style="color:#d29922">
                数据范围: {{ scopeTextOf(p.table_scope) }}
              </p>
              <p v-if="rowFilterTextOf(p.row_filter)" class="text-xs mt-1" style="color:#3fb950">
                行过滤: {{ rowFilterTextOf(p.row_filter) }}
              </p>
              <p v-if="p.reason" class="text-text-secondary/70 text-xs mt-1">理由: {{ p.reason }}</p>
              <p class="text-text-secondary/50 text-xs mt-1">{{ formatTime(p.created_at) }}</p>
            </div>
            <!-- 只看申请单会误判：审批人有权限收紧范围，实际生效的可能更小 -->
            <button v-if="p.status === 'approved'" @click="openPolicy(p.user_id || auth.user?.id || 0, p)"
              class="btn-secondary text-xs py-1 px-3 shrink-0">生效策略</button>
          </div>
        </div>

        <div v-if="!myPermissions.length" class="flex flex-col items-center justify-center h-40 text-text-secondary">
          <Shield class="w-10 h-10 mb-3 opacity-20" />
          <p class="text-sm">暂无权限申请</p>
        </div>
      </div>
    </div>

    <!-- 待审批 -->
    <div v-if="activeTab === 'pending'">
      <div class="grid grid-cols-1 gap-3">
        <div v-for="p in pendingPermissions" :key="p.id"
          class="card px-5 py-4">
          <div class="flex items-start gap-4">
            <div class="w-10 h-10 rounded-xl flex items-center justify-center bg-blue-500/20 border border-blue-500/40">
              <User class="w-5 h-5 text-blue-400" />
            </div>
            <div class="flex-1">
              <div class="flex items-center gap-2">
                <span class="text-text-primary font-semibold">{{ p.username }}</span>
                <span class="text-text-secondary text-sm">申请访问</span>
                <span class="text-text-primary font-semibold">{{ p.instance_name || '实例 #' + p.instance_id }}</span>
              </div>
              <p class="text-text-secondary text-xs mt-1">
                申请数据库: {{ formatDatabases(p.databases) }}
              </p>
              <p v-if="scopeTextOf(p.table_scope)" class="text-xs mt-1" style="color:#d29922">
                数据范围: {{ scopeTextOf(p.table_scope) }}
              </p>
              <p v-if="rowFilterTextOf(p.row_filter)" class="text-xs mt-1" style="color:#3fb950">
                行过滤: {{ rowFilterTextOf(p.row_filter) }}
              </p>
              <p class="tag mt-2" :class="`type-${p.permission_type}`">{{ p.permission_type }}</p>
              <p v-if="p.reason" class="text-text-secondary/70 text-xs mt-2">理由: {{ p.reason }}</p>
              <p class="text-text-secondary/50 text-xs mt-2">{{ formatTime(p.created_at) }}</p>
            </div>
            <div class="flex flex-col gap-2">
              <button @click="approve(p)" class="btn-success text-xs py-1.5 px-3">批准</button>
              <button @click="reject(p)" class="btn-danger text-xs py-1.5 px-3">拒绝</button>
            </div>
          </div>
        </div>

        <div v-if="!pendingPermissions.length" class="flex flex-col items-center justify-center h-40 text-text-secondary">
          <CheckCircle class="w-10 h-10 mb-3 opacity-20" />
          <p class="text-sm">暂无待审批申请</p>
        </div>
      </div>
    </div>

    <!-- 全部权限 -->
    <div v-if="activeTab === 'all'">
      <div class="grid grid-cols-1 gap-3">
        <div v-for="a in allAccess" :key="a.id"
          class="card px-5 py-4 flex items-center gap-4">
          <div class="w-10 h-10 rounded-xl flex items-center justify-center bg-emerald-500/20 border border-emerald-500/40">
            <CheckCircle class="w-5 h-5 text-emerald-400" />
          </div>
          <div class="flex-1">
            <div class="flex items-center gap-2">
              <span class="text-text-primary font-semibold">用户 #{{ a.user_id }}</span>
              <span class="text-text-secondary text-sm">有权限访问</span>
              <span class="text-text-primary font-semibold">{{ a.instance_name || '实例 #' + a.instance_id }}</span>
              <span class="tag" :class="`type-${a.permission_type}`">{{ a.permission_type }}</span>
            </div>
            <p class="text-text-secondary text-xs mt-1">
              数据库: {{ formatDatabases(a.databases) }}
            </p>
            <p class="text-xs mt-1" :style="scopeTextOf(a.table_scope) ? 'color:#d29922' : 'color:#5b6472'">
              数据范围: {{ scopeTextOf(a.table_scope) || '整库（全表全列）' }}
            </p>
          </div>
          <button @click="openPolicy(a.user_id, a)" class="btn-secondary text-xs py-1 px-3">生效策略</button>
          <button @click="revokeAccess(a)" class="btn-danger text-xs py-1 px-3">撤销</button>
        </div>

        <div v-if="!allAccess.length" class="flex flex-col items-center justify-center h-40 text-text-secondary">
          <Shield class="w-10 h-10 mb-3 opacity-20" />
          <p class="text-sm">暂无已授权权限</p>
        </div>
      </div>
    </div>

    <!-- 申请权限弹窗 -->
    <ApplyPermissionModal v-if="showApply" @close="showApply = false" @applied="onApplied" />

    <!-- 生效策略弹窗 -->
    <EffectivePolicyModal v-if="policyTarget"
      :user-id="policyTarget.userId"
      :instance-id="policyTarget.instanceId"
      :instance-name="policyTarget.instanceName"
      :databases="policyTarget.databases"
      @close="policyTarget = null" />
    
    <!-- 拒绝弹窗 -->
    <ConfirmModal v-if="rejecting" title="拒绝申请" message="请输入拒绝理由" @confirm="confirmReject" @cancel="rejecting = null">
      <textarea v-model="rejectReason" class="input-field text-sm w-full h-24 resize-none" placeholder="可选"></textarea>
    </ConfirmModal>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { Shield, Plus, User, CheckCircle, XCircle, Clock, AlertCircle } from 'lucide-vue-next'
import { permissionApi, type Permission, type UserAccess } from '../../api/instance'
import { useAuthStore } from '../../stores/auth'
import ApplyPermissionModal from './ApplyPermissionModal.vue'
import EffectivePolicyModal from './EffectivePolicyModal.vue'
import ConfirmModal from '../common/ConfirmModal.vue'

const auth = useAuthStore()
const activeTab = ref('my')
const showApply = ref(false)
const rejecting = ref<Permission | null>(null)
const rejectReason = ref('')

const myPermissions = ref<Permission[]>([])
const pendingPermissions = ref<Permission[]>([])
const allAccess = ref<UserAccess[]>([])
/** 打开「生效策略」弹窗的目标（用户 + 实例 + 该授权覆盖的库） */
const policyTarget = ref<{
  userId: number; instanceId: number; instanceName?: string; databases: string[]
} | null>(null)

function dbListOf(dbs: string | string[] | undefined): string[] {
  if (!dbs) return []
  try {
    const arr = typeof dbs === 'string' ? JSON.parse(dbs) : dbs
    return Array.isArray(arr) ? arr.map(String) : []
  } catch { return [] }
}

function openPolicy(userId: number, source: { instance_id: number; instance_name?: string; databases: string | string[] }) {
  if (!userId) return
  policyTarget.value = {
    userId,
    instanceId: source.instance_id,
    instanceName: source.instance_name,
    databases: dbListOf(source.databases),
  }
}

const isAdmin = computed(() => auth.user?.role === 'admin')
const pendingCount = computed(() => pendingPermissions.value.length)

const statusMap: Record<string, string> = {
  pending: '待审批', approved: '已通过', rejected: '已拒绝'
}
const statusIcons: Record<string, any> = {
  pending: Clock, approved: CheckCircle, rejected: XCircle
}
const statusColors: Record<string, string> = {
  pending: '#F59E0B', approved: '#10B981', rejected: '#EF4444'
}
const typeColors: Record<string, string> = {
  read: '#3B82F6', write: '#F59E0B', admin: '#EF4444'
}

function getStatusIcon(status: string) { return statusIcons[status] || Clock }
function getStatusColor(status: string) { return statusColors[status] || '#666' }

function formatDatabases(dbs: string | string[]) {
  try {
    const arr = typeof dbs === 'string' ? JSON.parse(dbs) : dbs
    return arr.join(', ') || '全部'
  } catch { return String(dbs) }
}

/**
 * 把 table_scope 渲染成人能读的一句话。
 * 后端存 JSON 字符串，NULL 表示库级授权 —— 这个差别必须在界面上看得见，
 * 否则「整库」和「只有 orders.id」会显示成一样。
 */
function scopeTextOf(raw?: string | null) {
  if (!raw) return ''
  try {
    const obj = JSON.parse(raw)
    if (!obj || typeof obj !== 'object') return ''
    const parts = Object.entries(obj).map(([t, c]) =>
      Array.isArray(c) ? `${t}(${c.join('/')})` : `${t}(全列)`
    )
    return parts.length ? parts.join('、') : ''
  } catch {
    return ''
  }
}

/** 行过滤（JSON 字符串）→ 一行可读文本；存坏了不展示，避免误导 */
function rowFilterTextOf(raw?: string | null) {
  if (!raw) return ''
  try {
    const obj = JSON.parse(raw)
    if (!obj || typeof obj !== 'object') return ''
    const parts = Object.entries(obj).map(([t, e]) =>
      `${t === '*' ? '全部表' : t}: ${String(e)}`
    )
    return parts.length ? parts.join('；') : ''
  } catch {
    return ''
  }
}

function formatTime(t: string) {
  return new Date(t).toLocaleString('zh-CN')
}

async function fetchMyPermissions() {
  const data: any = await permissionApi.getMy()
  const list = Array.isArray(data) ? data : (data?.data ?? [])
  myPermissions.value = list.map((p: any) => ({
    ...p,
    status_text: statusMap[p.status] || p.status
  }))
}

async function fetchPending() {
  if (!isAdmin.value) return
  const data: any = await permissionApi.getPending()
  pendingPermissions.value = Array.isArray(data) ? data : (data?.data ?? [])
}

async function fetchAllAccess() {
  if (!isAdmin.value) return
  const data: any = await permissionApi.getAccess()
  allAccess.value = Array.isArray(data) ? data : (data?.data ?? [])
}

async function approve(p: Permission) {
  await permissionApi.approve(p.id, 'approved')
  await fetchPending()
  await fetchAllAccess()
}

async function reject(p: Permission) {
  rejecting.value = p
}

async function confirmReject() {
  if (!rejecting.value) return
  await permissionApi.approve(rejecting.value.id, 'rejected', rejectReason.value || undefined)
  rejecting.value = null
  rejectReason.value = ''
  await fetchPending()
}

async function revokeAccess(a: UserAccess) {
  if (!confirm('确认撤销该用户的访问权限？')) return
  await permissionApi.revoke(a.id)
  await fetchAllAccess()
}

async function onApplied() {
  showApply.value = false
  await fetchMyPermissions()
}

onMounted(async () => {
  await fetchMyPermissions()
  await fetchPending()
  await fetchAllAccess()
})
</script>

<style scoped>
.type-read { @apply bg-blue-500/20 text-blue-400; }
.type-write { @apply bg-amber-500/20 text-amber-400; }
.type-admin { @apply bg-red-500/20 text-red-400; }
.status-pending { @apply bg-amber-500/20 text-amber-400; }
.status-approved { @apply bg-emerald-500/20 text-emerald-400; }
.status-rejected { @apply bg-red-500/20 text-red-400; }
</style>
