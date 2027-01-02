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
      <nav class="flex items-center gap-0.5 flex-1 overflow-hidden">
        <!-- 核心功能 -->
        <router-link v-for="item in coreNavItems" :key="item.path" :to="item.path"
          class="flex items-center gap-1.5 px-2.5 py-1.5 rounded-md text-xs font-medium transition-all duration-150 relative group flex-shrink-0"
          :class="isActive(item.path)
            ? 'text-white'
            : 'text-gray-400 hover:text-gray-200 hover:bg-white/5'">
          <div v-if="isActive(item.path)"
            class="absolute inset-0 rounded-md"
            style="background: linear-gradient(135deg, rgba(30,144,255,0.15), rgba(30,144,255,0.05));
                   border: 1px solid rgba(30,144,255,0.25)"></div>
          <component :is="item.icon" class="w-3.5 h-3.5 relative z-10" />
          <span class="relative z-10 whitespace-nowrap">{{ item.label }}</span>
        </router-link>

        <!-- 更多菜单按钮 -->
        <div class="relative flex-shrink-0" ref="moreMenuRef">
          <button @click="onToggleMore($event)"
            class="flex items-center gap-1 px-2.5 py-1.5 rounded-md text-xs font-medium transition-all duration-150 text-gray-400 hover:text-gray-200 hover:bg-white/5"
            :class="{ 'text-white bg-white/10': showMoreMenu || moreMenuActive }">
            <MoreHorizontal class="w-3.5 h-3.5" />
            <span>更多</span>
            <ChevronDown class="w-3 h-3 transition-transform" :class="showMoreMenu ? 'rotate-180' : ''" />
          </button>
        </div>
      </nav>

      <!-- 更多下拉菜单 (Teleport 到 body，避免 overflow-hidden 裁切) -->
      <Teleport to="body">
        <div v-if="showMoreMenu"
          ref="moreDropdownRef"
          class="fixed rounded-xl shadow-2xl py-1 z-[9999]"
          :style="dropdownPosition"
          style="background: #1e293b; border: 1px solid rgba(255,255,255,0.15)">
          <!-- 分组：数据管理 -->
          <div class="px-3 py-1.5 text-[10px] text-gray-500 font-semibold">数据管理</div>
          <router-link v-for="item in moreNavItemsGroup1" :key="item.path" :to="item.path"
            @click="showMoreMenu = false"
            class="flex items-center gap-2.5 px-3 py-2 text-xs transition-colors"
            :class="isActive(item.path)
              ? 'text-primary bg-primary/10'
              : 'text-gray-300 hover:text-white hover:bg-white/5'">
            <component :is="item.icon" class="w-3.5 h-3.5" />
            <span>{{ item.label }}</span>
          </router-link>

          <div class="border-t border-white/10 my-1"></div>
          <!-- 分组：智能与优化 -->
          <div class="px-3 py-1.5 text-[10px] text-gray-500 font-semibold">智能与优化</div>
          <router-link v-for="item in moreNavItemsGroup2" :key="item.path" :to="item.path"
            @click="showMoreMenu = false"
            class="flex items-center gap-2.5 px-3 py-2 text-xs transition-colors"
            :class="isActive(item.path)
              ? 'text-primary bg-primary/10'
              : 'text-gray-300 hover:text-white hover:bg-white/5'">
            <component :is="item.icon" class="w-3.5 h-3.5" />
            <span>{{ item.label }}</span>
          </router-link>

          <template v-if="auth.isAdmin">
            <div class="border-t border-white/10 my-1"></div>
            <!-- 分组：运维管理 -->
            <div class="px-3 py-1.5 text-[10px] text-gray-500 font-semibold">运维管理</div>
            <router-link v-for="item in moreNavItemsGroup3" :key="item.path" :to="item.path"
              @click="showMoreMenu = false"
              class="flex items-center gap-2.5 px-3 py-2 text-xs transition-colors"
              :class="isActive(item.path)
                ? 'text-primary bg-primary/10'
                : 'text-gray-300 hover:text-white hover:bg-white/5'">
              <component :is="item.icon" class="w-3.5 h-3.5" />
              <span>{{ item.label }}</span>
            </router-link>

            <div class="border-t border-white/10 my-1"></div>
            <!-- 分组：系统管理 -->
            <div class="px-3 py-1.5 text-[10px] text-gray-500 font-semibold">系统管理</div>
            <router-link v-for="item in moreNavItemsGroup4" :key="item.path" :to="item.path"
              @click="showMoreMenu = false"
              class="flex items-center gap-2.5 px-3 py-2 text-xs transition-colors"
              :class="isActive(item.path)
                ? 'text-primary bg-primary/10'
                : 'text-gray-300 hover:text-white hover:bg-white/5'">
              <component :is="item.icon" class="w-3.5 h-3.5" />
              <span>{{ item.label }}</span>
            </router-link>
          </template>
        </div>
      </Teleport>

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
              style="background: #1e293b; border: 1px solid rgba(255,255,255,0.1)">
              <div class="px-3 py-2.5 border-b border-white/10 mb-1">
                <p class="text-xs font-semibold text-white">{{ auth.user?.username }}</p>
                <p class="text-[11px] text-gray-500 mt-0.5">{{ auth.user?.email || '数据库管理员' }}</p>
              </div>
              <button @click="showUserMenu = false"
                class="flex items-center gap-2.5 w-full px-3 py-2 text-xs text-gray-300
                       hover:text-white hover:bg-white/5 transition-colors">
                <UserCog class="w-3.5 h-3.5 text-gray-400" /> 个人设置
              </button>
              <button @click="showUserMenu = false; showTwoFactor = true"
                class="flex items-center gap-2.5 w-full px-3 py-2 text-xs text-gray-300
                       hover:text-white hover:bg-white/5 transition-colors">
                <ShieldCheck class="w-3.5 h-3.5 text-gray-400" /> 二次验证
                <span v-if="twoFactorHint" class="ml-auto w-1.5 h-1.5 rounded-full bg-warning"></span>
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
    <TwoFactorModal v-if="showTwoFactor" @close="closeTwoFactor" />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Database, Terminal, Table2, Download, Upload, ClipboardList, Users, Server, Shield,
  ChevronDown, LogOut, UserCog, Activity, BookOpen, Wrench, ClipboardCheck, EyeOff, Clock, GitFork,
  Sparkles, Lightbulb, ScanSearch, HardDrive, MoreHorizontal, Stethoscope, ShieldCheck, FileText, Gauge, BookMarked, Siren, CheckCircle2, ListTree, GitCompare, FileSpreadsheet, ShieldAlert, History, ArrowLeftRight, KeyRound, KeySquare
} from 'lucide-vue-next'
import { useAuthStore } from '../../stores/auth'
import { useConnectionStore } from '../../stores/connections'
import ConnectionSidebar from '../../components/layout/ConnectionSidebar.vue'
import TwoFactorModal from '../../components/common/TwoFactorModal.vue'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const connStore = useConnectionStore()
const showUserMenu = ref(false)
const userMenuRef = ref<HTMLElement | null>(null)
const showMoreMenu = ref(false)
const moreMenuRef = ref<HTMLElement | null>(null)
const moreDropdownRef = ref<HTMLElement | null>(null)
const dropdownPosition = ref({})
const showTwoFactor = ref(false)
const twoFactorHint = ref(localStorage.getItem('two_factor_setup_required') === '1')

function closeTwoFactor() {
  showTwoFactor.value = false
  twoFactorHint.value = false
  localStorage.removeItem('two_factor_setup_required')
}

// 核心导航（始终显示在顶部）
const coreNavItems = computed(() => [
  { path: '/query', label: 'SQL 查询', icon: Terminal },
  { path: '/data-browser', label: '数据浏览', icon: Table2 },
  { path: '/export', label: '数据导出', icon: Download },
  { path: '/import', label: '数据导入', icon: Upload },
])

// 更多菜单 - 数据管理
const moreNavItemsGroup1 = computed(() => [
  { path: '/audit', label: '审计日志', icon: ClipboardList },
  { path: '/permissions', label: '权限管理', icon: Shield },
  { path: '/workflow', label: 'SQL 工单', icon: ClipboardCheck },
  { path: '/changes', label: '变更时间轴', icon: History },
  { path: '/masking', label: '数据脱敏', icon: EyeOff },
  { path: '/sensitive-data', label: '敏感数据发现', icon: ScanSearch },
  { path: '/schema-diff', label: '表结构对比', icon: GitCompare },
  { path: '/data-dictionary', label: '数据字典', icon: FileSpreadsheet },
  { path: '/sql-rules', label: 'SQL 审核规则', icon: ShieldAlert },
  { path: '/approval-policy', label: '审批策略', icon: ShieldCheck },
  { path: '/sso', label: '单点登录', icon: KeyRound },
  { path: '/tokens', label: 'API Token', icon: KeySquare },
])

// 更多菜单 - 智能与优化
const moreNavItemsGroup2 = computed(() => [
  { path: '/aiops/diagnosis', label: 'AI 运维诊断', icon: Stethoscope },
  { path: '/aiops/actions', label: '处置中心', icon: ShieldCheck },
  { path: '/aiops/inspection', label: '巡检报告', icon: FileText },
  { path: '/aiops/slo', label: 'SLO 错误预算', icon: Gauge },
  { path: '/aiops/cases', label: '故障案例库', icon: BookMarked },
  { path: '/aiops/triage', label: '自动初诊', icon: Siren },
  { path: '/aiops/verifications', label: '处置验证', icon: CheckCircle2 },
  { path: '/aiops/metric-catalog', label: '指标目录', icon: ListTree },
  { path: '/knowledge', label: '知识库', icon: BookOpen },
  { path: '/ai-assistant', label: 'AI SQL 助手', icon: Sparkles },
  { path: '/sql-optimizer', label: 'SQL 优化器', icon: Lightbulb },
  { path: '/explain', label: '执行计划', icon: GitFork },
])

// 更多菜单 - 运维管理（admin only）
const moreNavItemsGroup3 = computed(() => auth.isAdmin ? [
  { path: '/monitor-dashboard', label: '监控大盘', icon: Activity },
  { path: '/monitor', label: '数据库监控', icon: Activity },
  { path: '/ops', label: '运维管理', icon: Wrench },
  { path: '/switchover', label: '切换编排', icon: ArrowLeftRight },
  { path: '/backup', label: '备份恢复', icon: HardDrive },
  { path: '/diagnostics', label: '参数诊断', icon: Lightbulb },
  { path: '/scheduler', label: '定时任务', icon: Clock },
] : [])

// 更多菜单 - 系统管理（admin only）
const moreNavItemsGroup4 = computed(() => auth.isAdmin ? [
  { path: '/users', label: '用户管理', icon: Users },
  { path: '/instances', label: '实例管理', icon: Server },
] : [])

// 更多菜单是否有激活项
const moreMenuActive = computed(() => {
  const allMore = [
    ...moreNavItemsGroup1.value,
    ...moreNavItemsGroup2.value,
    ...moreNavItemsGroup3.value,
    ...moreNavItemsGroup4.value,
  ]
  return allMore.some(item => isActive(item.path))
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

function onToggleMore(e: MouseEvent) {
  // 计算下拉菜单位置（基于按钮位置）
  const btn = (e.currentTarget as HTMLElement)
  const rect = btn.getBoundingClientRect()
  dropdownPosition.value = {
    top: `${rect.bottom + 6}px`,
    left: `${rect.left}px`,
    width: '13rem',
  }
  showMoreMenu.value = !showMoreMenu.value
}

async function handleLogout() {
  await auth.logout()
  router.push('/login')
}

function handleClickOutside(e: MouseEvent) {
  // 用户菜单
  if (userMenuRef.value && !userMenuRef.value.contains(e.target as Node)) {
    showUserMenu.value = false
  }
  // 更多菜单：点击按钮区域外 + 下拉菜单区域外才关闭
  const clickedInButton = moreMenuRef.value?.contains(e.target as Node)
  const clickedInDropdown = moreDropdownRef.value?.contains(e.target as Node)
  if (!clickedInButton && !clickedInDropdown) {
    showMoreMenu.value = false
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
