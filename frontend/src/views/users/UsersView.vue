<template>
  <div class="p-5 h-full overflow-y-auto">
    <div class="flex items-center justify-between mb-5">
      <h1 class="text-xl font-bold text-white flex items-center gap-2">
        <Users class="w-5 h-5 text-primary" /> 用户管理
      </h1>
      <button @click="showAddModal = true" class="btn-primary flex items-center gap-2 text-sm">
        <UserPlus class="w-4 h-4" /> 添加用户
      </button>
    </div>

    <!-- Users Table -->
    <div class="card overflow-hidden">
      <div v-if="loading" class="flex items-center justify-center h-24">
        <Loader2 class="w-5 h-5 text-primary animate-spin" />
      </div>
      <table v-else class="w-full text-sm border-collapse">
        <thead>
          <tr class="bg-bg-secondary border-b border-border">
            <th v-for="h in ['用户名', '邮箱', '全名', '角色', '状态', '最后登录', '操作']" :key="h"
              class="px-4 py-3 text-left text-text-secondary font-semibold border-r border-border">{{ h }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="user in users" :key="user.id" class="hover:bg-bg-hover border-b border-border/50 transition-colors">
            <td class="px-4 py-3 border-r border-border/30">
              <div class="flex items-center gap-2">
                <div class="w-7 h-7 rounded-full bg-primary/20 flex items-center justify-center text-xs font-bold text-primary">
                  {{ user.username[0].toUpperCase() }}
                </div>
                <span class="text-text-primary font-medium">{{ user.username }}</span>
              </div>
            </td>
            <td class="px-4 py-3 text-text-secondary border-r border-border/30">{{ user.email }}</td>
            <td class="px-4 py-3 text-text-secondary border-r border-border/30">{{ user.full_name || '-' }}</td>
            <td class="px-4 py-3 border-r border-border/30">
              <span class="tag text-xs" :class="{
                'bg-yellow-500/20 text-yellow-400': user.role === 'admin',
                'bg-blue-500/20 text-blue-400': user.role === 'user',
                'bg-gray-500/20 text-gray-400': user.role === 'readonly'
              }">{{ roleLabels[user.role] }}</span>
            </td>
            <td class="px-4 py-3 border-r border-border/30">
              <span class="tag text-xs" :class="user.is_active ? 'bg-success/20 text-success' : 'bg-error/20 text-error'">
                {{ user.is_active ? '正常' : '禁用' }}
              </span>
            </td>
            <td class="px-4 py-3 text-text-secondary text-xs border-r border-border/30">
              {{ user.last_login ? formatTime(user.last_login) : '从未' }}
            </td>
            <td class="px-4 py-3">
              <div class="flex items-center gap-2">
                <button @click="openEdit(user)" class="text-xs text-primary hover:underline">编辑</button>
                <button @click="toggleActive(user)" class="text-xs hover:underline"
                  :class="user.is_active ? 'text-warning' : 'text-success'">
                  {{ user.is_active ? '禁用' : '启用' }}
                </button>
                <button v-if="user.id !== currentUser?.id" @click="resetTwoFactor(user)"
                  class="text-xs text-warning hover:underline">重置2FA</button>
                <button v-if="user.id !== currentUser?.id" @click="confirmDelete(user)"
                  class="text-xs text-error hover:underline">删除</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- Add/Edit Modal -->
    <div v-if="showAddModal || editingUser" class="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center z-50">
      <div class="w-full max-w-md bg-bg-card border border-border rounded-2xl shadow-2xl p-6 animate-fade-in">
        <div class="flex items-center justify-between mb-5">
          <h2 class="text-base font-semibold text-white">{{ editingUser ? '编辑用户' : '添加用户' }}</h2>
          <button @click="closeModal"><X class="w-5 h-5 text-text-secondary hover:text-white" /></button>
        </div>
        <div class="space-y-3">
          <div v-if="!editingUser">
            <label class="text-text-secondary text-sm block mb-1.5">用户名</label>
            <input v-model="userForm.username" type="text" class="input-field" placeholder="username" />
          </div>
          <div>
            <label class="text-text-secondary text-sm block mb-1.5">邮箱</label>
            <input v-model="userForm.email" type="email" class="input-field" placeholder="user@example.com" />
          </div>
          <div>
            <label class="text-text-secondary text-sm block mb-1.5">全名</label>
            <input v-model="userForm.full_name" type="text" class="input-field" />
          </div>
          <div v-if="!editingUser">
            <label class="text-text-secondary text-sm block mb-1.5">密码</label>
            <input v-model="userForm.password" type="password" class="input-field" placeholder="••••••••" />
          </div>
          <div>
            <label class="text-text-secondary text-sm block mb-1.5">角色</label>
            <select v-model="userForm.role" class="input-field text-sm">
              <option value="admin">管理员</option>
              <option value="user">普通用户</option>
              <option value="readonly">只读用户</option>
            </select>
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-5">
          <button @click="closeModal" class="btn-secondary text-sm">取消</button>
          <button @click="saveUser" :disabled="saving" class="btn-primary flex items-center gap-1.5 text-sm">
            <Loader2 v-if="saving" class="w-4 h-4 animate-spin" />
            保存
          </button>
        </div>
      </div>
    </div>

    <!-- Delete Confirm -->
    <ConfirmModal v-if="deletingUser"
      :title="'删除用户 ' + deletingUser.username"
      message="此操作不可撤销。"
      @confirm="doDelete"
      @cancel="deletingUser = null" />
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted } from 'vue'
import { Users, UserPlus, X, Loader2 } from 'lucide-vue-next'
import { userApi, twoFactorApi } from '../../api'
import { useAuthStore } from '../../stores/auth'
import type { User } from '../../types'
import ConfirmModal from '../common/ConfirmModal.vue'

const auth = useAuthStore()
const currentUser = computed(() => auth.user)
const users = ref<User[]>([])
const loading = ref(false)
const saving = ref(false)
const showAddModal = ref(false)
const editingUser = ref<User | null>(null)
const deletingUser = ref<User | null>(null)
const roleLabels: Record<string, string> = { admin: '管理员', user: '普通用户', readonly: '只读' }

const userForm = reactive({
  username: '', email: '', full_name: '', password: '', role: 'user' as string
})

async function loadUsers() {
  loading.value = true
  try {
    users.value = await userApi.list() as any
  } finally {
    loading.value = false
  }
}

function openEdit(user: User) {
  editingUser.value = user
  Object.assign(userForm, { username: user.username, email: user.email, full_name: user.full_name || '', role: user.role })
}

function closeModal() {
  showAddModal.value = false
  editingUser.value = null
  Object.assign(userForm, { username: '', email: '', full_name: '', password: '', role: 'user' })
}

async function saveUser() {
  saving.value = true
  try {
    if (editingUser.value) {
      await userApi.update(editingUser.value.id, { email: userForm.email, full_name: userForm.full_name, role: userForm.role })
    } else {
      await userApi.create(userForm)
    }
    await loadUsers()
    closeModal()
  } catch (e: any) {
    alert(e?.detail || '保存失败')
  } finally {
    saving.value = false
  }
}

async function toggleActive(user: User) {
  await userApi.update(user.id, { is_active: !user.is_active })
  await loadUsers()
}

async function resetTwoFactor(user: User) {
  if (!confirm(`确认重置用户 ${user.username} 的 2FA？其现有登录会话将全部失效。`)) return
  try {
    const res: any = await twoFactorApi.reset(user.id)
    alert(res?.message || '已重置')
  } catch (e: any) {
    const d = e?.detail
    alert((d && typeof d === 'object') ? (d.message || d.code) : (d || '重置失败'))
  }
}

function confirmDelete(user: User) {
  deletingUser.value = user
}

async function doDelete() {
  if (!deletingUser.value) return
  await userApi.delete(deletingUser.value.id)
  deletingUser.value = null
  await loadUsers()
}

function formatTime(t: string) {
  return new Date(t).toLocaleString('zh-CN', { dateStyle: 'short', timeStyle: 'short' })
}

onMounted(loadUsers)
</script>
