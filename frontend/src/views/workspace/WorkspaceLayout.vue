<template>
  <div class="flex flex-col h-screen overflow-hidden" style="background: #111827">
    <!-- Top Navigation Bar -->
    <header class="flex items-center h-11 px-3 flex-shrink-0 relative z-20"
      style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">

      <!-- Logo -->
      <div class="flex items-center gap-2 mr-5 pr-4"
        style="border-right: 1px solid rgba(255,255,255,0.07)">
        <div class="w-6 h-6 rounded-md flex items-center justify-center"
          style="background: linear-gradient(135deg, rgba(30,144,255,0.3), rgba(0,217,165,0.2));
                 border: 1px solid rgba(30,144,255,0.3);">
          <Database class="w-3.5 h-3.5 text-primary" />
        </div>
        <span class="font-bold text-white text-sm tracking-tight">DB<span class="text-primary">Manager</span></span>
      </div>

      <!-- Nav Links -->
      <nav class="flex items-center gap-0.5 flex-1">
        <router-link v-for="item in navItems" :key="item.path" :to="item.path"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium transition-all duration-150 relative group"
          :class="isActive(item.path)
            ? 'text-white'
            : 'text-gray-400 hover:text-gray-200 hover:bg-white/5'">
          <!-- Active indicator -->
          <div v-if="isActive(item.path)"
            class="absolute inset-0 rounded-md"
            style="background: linear-gradient(135deg, rgba(30,144,255,0.15), rgba(30,144,255,0.05));
                   border: 1px solid rgba(30,144,255,0.25)"></div>
          <component :is="item.icon" class="w-3.5 h-3.5 relative z-10" />
          <span class="relative z-10">{{ item.label }}</span>
        </router-link>
      </nav>

      <!-- Right Controls -->
      <div class="flex items-center gap-2">
        <!-- Connection Status -->
        <div v-if="connStore.activeConnectionId"
          class="hidden sm:flex items-center gap-1.5 text-xs px-2.5 py-1 rounded-md"
          style="background: rgba(0,217,165,0.08); border: 1px solid rgba(0,217,165,0.2)">
          <div class="status-dot-success"></div>
          <span class="text-success">{{ activeConnName }}</span>
        </div>

        <!-- Separator -->
        <div class="w-px h-5 bg-white/10"></div>

        <!-- User Menu -->
        <div class="relative" ref="userMenuRef">
          <button @click="showUserMenu = !showUserMenu"
            class="flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-xs transition-all duration-150
                   hover:bg-white/5 group"
            style="border: 1px solid transparent;"
            :style="showUserMenu ? 'background: rgba(255,255,255,0.06); border-color: rgba(255,255,255,0.1)' : ''">
            <div class="w-5 h-5 rounded-full flex items-center justify-center text-xs font-bold"
              style="background: linear-gradient(135deg, #1E90FF, #0066CC)">
              {{ userInitial }}
            </div>
            <span class="text-gray-300 hidden sm:block">{{ auth.user?.username }}</span>
            <span class="tag text-[10px]" :class="roleClass">{{ roleLabel }}</span>
            <ChevronDown class="w-3 h-3 text-gray-500 transition-transform"
              :class="showUserMenu ? 'rotate-180' : ''" />
          </button>

          <!-- Dropdown -->
          <Transition name="dropdown">
            <div v-if="showUserMenu"
              class="absolute top-full right-0 mt-1.5 w-48 rounded-xl shadow-modal py-1 z-50 animate-scale-in"
              style="background: #1a2744; border: 1px solid rgba(255,255,255,0.1)">
              <div class="px-3 py-2.5 border-b border-white/10 mb-1">
                <p class="text-xs font-semibold text-white">{{ auth.user?.username }}</p>
                <p class="text-[11px] text-gray-500 mt-0.5">{{ auth.user?.email || '数据库管理员' }}</p>
              </div>
              <button @click="showUserMenu = false"
                class="flex items-center gap-2.5 w-full px-3 py-2 text-xs text-gray-300
                       hover:text-white hover:bg-white/5 transition-colors">
                <UserCog class="w-3.5 h-3.5 text-gray-400" /> 个人设置
              </button>
              <div class="border-t border-white/10 my-1"></div>
              <button @click="handleLogout"
                class="flex items-center gap-2.5 w-full px-3 py-2 text-xs text-red-400
                       hover:text-red-300 hover:bg-red-500/10 transition-colors">
                <LogOut class="w-3.5 h-3.5" /> 退出登录
              </button>
            </div>
          </Transition>
        </div>
      </div>
    </header>

    <!-- Main Content -->
    <div class="flex flex-1 overflow-hidden">
      <!-- Left Sidebar -->
      <ConnectionSidebar class="flex-shrink-0" />

      <!-- Page Content -->
      <main class="flex-1 overflow-hidden bg-bg-primary">
        <router-view v-slot="{ Component }">
          <Transition name="page" mode="out-in">
            <component :is="Component" />
          </Transition>
        </router-view>
      </main>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Database, Terminal, Table2, Download, Upload, ClipboardList, Users, Server, Shield,
  ChevronDown, LogOut, UserCog, Activity, BookOpen, Wrench, ClipboardCheck, EyeOff, Clock, GitFork,
  Sparkles, Lightbulb, ScanSearch, HardDrive
} from 'lucide-vue-next'
import { useAuthStore } from '../../stores/auth'
import { useConnectionStore } from '../../stores/connections'
import ConnectionSidebar from '../../components/layout/ConnectionSidebar.vue'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const connStore = useConnectionStore()
const showUserMenu = ref(false)
const userMenuRef = ref<HTMLElement | null>(null)

const navItems = computed(() => {
  const items: any[] = [
    { path: '/query', label: 'SQL 查询', icon: Terminal },
    { path: '/data-browser', label: '数据浏览', icon: Table2 },
    { path: '/export', label: '数据导出', icon: Download },
    { path: '/import', label: '数据导入', icon: Upload },
    { path: '/audit', label: '审计日志', icon: ClipboardList },
  ]
  // 所有用户都可以看到权限管理
  items.push({ path: '/permissions', label: '权限管理', icon: Shield })
  items.push({ path: '/workflow', label: 'SQL工单', icon: ClipboardCheck })
  items.push({ path: '/knowledge', label: '知识库', icon: BookOpen })
  items.push({ path: '/ai-assistant', label: 'AI SQL助手', icon: Sparkles })
  items.push({ path: '/sql-optimizer', label: 'SQL优化器', icon: Lightbulb })
  if (auth.isAdmin) {
    items.push({ path: '/users', label: '用户管理', icon: Users })
    items.push({ path: '/instances', label: '实例管理', icon: Server })
    items.push({ path: '/monitor-dashboard', label: '监控大盘', icon: Activity })
    items.push({ path: '/masking', label: '数据脱敏', icon: EyeOff })
    items.push({ path: '/sensitive-data', label: '敏感数据发现', icon: ScanSearch })
    items.push({ path: '/monitor', label: '数据库监控', icon: Activity })
    items.push({ path: '/ops', label: '运维管理', icon: Wrench })
    items.push({ path: '/backup', label: '备份恢复', icon: HardDrive })
    items.push({ path: '/diagnostics', label: '参数诊断', icon: Lightbulb })
    items.push({ path: '/scheduler', label: '定时任务', icon: Clock })
    items.push({ path: '/explain', label: '执行计划', icon: GitFork })
  }
  return items
})

const isActive = (path: string) => route.path.startsWith(path)

const userInitial = computed(() => (auth.user?.username?.[0] || 'U').toUpperCase())
const roleClass = computed(() => ({
  'bg-yellow-500/20 text-yellow-400': auth.user?.role === 'admin',
  'bg-blue-500/20 text-blue-400': auth.user?.role === 'user',
  'bg-gray-500/20 text-gray-400': auth.user?.role === 'readonly',
}))
const roleLabel = computed(() => ({
  admin: '管理员', user: '用户', readonly: '只读'
}[auth.user?.role || 'user']))

const activeConnName = computed(() => {
  const c = connStore.connections.find(c => c.id === connStore.activeConnectionId)
  return c ? c.name : ''
})

async function handleLogout() {
  await auth.logout()
  router.push('/login')
}

function handleClickOutside(e: MouseEvent) {
  if (userMenuRef.value && !userMenuRef.value.contains(e.target as Node)) {
    showUserMenu.value = false
  }
}

onMounted(() => {
  connStore.fetchConnections()
  document.addEventListener('click', handleClickOutside)
})
onUnmounted(() => document.removeEventListener('click', handleClickOutside))
</script>

<style scoped>
.dropdown-enter-active, .dropdown-leave-active {
  transition: opacity 0.15s, transform 0.15s;
}
.dropdown-enter-from, .dropdown-leave-to {
  opacity: 0;
  transform: translateY(-6px) scale(0.97);
}

.page-enter-active { transition: opacity 0.15s ease-out; }
.page-leave-active { transition: opacity 0.1s ease-in; }
.page-enter-from, .page-leave-to { opacity: 0; }
</style>
