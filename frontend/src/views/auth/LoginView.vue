<template>
  <div class="min-h-screen flex items-center justify-center relative overflow-hidden"
    style="background: linear-gradient(135deg, #0d0d1a 0%, #111827 40%, #0a1628 100%);">

    <!-- Animated Background -->
    <div class="fixed inset-0 pointer-events-none overflow-hidden">
      <!-- Grid lines -->
      <div class="absolute inset-0 opacity-[0.04]"
        style="background-image: linear-gradient(rgba(30,144,255,1) 1px, transparent 1px),
               linear-gradient(90deg, rgba(30,144,255,1) 1px, transparent 1px);
               background-size: 60px 60px;">
      </div>
      <!-- Orbs -->
      <div class="absolute -top-32 -right-32 w-96 h-96 rounded-full opacity-20 blur-3xl animate-pulse-slow"
        style="background: radial-gradient(circle, #1E90FF, transparent 70%)"></div>
      <div class="absolute -bottom-32 -left-32 w-80 h-80 rounded-full opacity-15 blur-3xl animate-pulse-slow"
        style="background: radial-gradient(circle, #00D9A5, transparent 70%); animation-delay: 1.5s"></div>
      <div class="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 w-[600px] h-[600px] rounded-full opacity-5 blur-3xl"
        style="background: radial-gradient(circle, #1E90FF, transparent 70%)"></div>
    </div>

    <!-- Floating DB Icons -->
    <div class="fixed inset-0 pointer-events-none">
      <div v-for="(item, i) in floatingItems" :key="i"
        class="absolute opacity-[0.06] animate-pulse-slow"
        :style="{ left: item.x, top: item.y, animationDelay: item.delay, fontSize: item.size }">
        {{ item.icon }}
      </div>
    </div>

    <!-- Login Box -->
    <div class="relative z-10 w-full max-w-md px-4">
      <!-- Logo -->
      <div class="text-center mb-8">
        <div class="inline-flex items-center justify-center w-16 h-16 rounded-2xl mb-4 relative animate-scale-in"
          style="background: linear-gradient(135deg, rgba(30,144,255,0.3), rgba(0,217,165,0.15));
                 border: 1px solid rgba(30,144,255,0.4);
                 box-shadow: 0 0 40px rgba(30,144,255,0.2);">
          <Database class="w-8 h-8 text-primary" />
          <div class="absolute inset-0 rounded-2xl animate-ping opacity-20"
            style="border: 1px solid #1E90FF"></div>
        </div>
        <h1 class="text-3xl font-bold text-white animate-fade-in">
          DB<span class="gradient-text">Manager</span>
        </h1>
        <p class="text-text-secondary text-sm mt-1 animate-fade-in">企业级数据库管理平台</p>
      </div>

      <!-- Card -->
      <div class="rounded-2xl p-8 animate-slide-up"
        style="background: rgba(16, 28, 52, 0.85);
               backdrop-filter: blur(20px);
               border: 1px solid rgba(30,144,255,0.2);
               box-shadow: 0 20px 60px rgba(0,0,0,0.5), 0 0 0 1px rgba(255,255,255,0.05);">

        <h2 class="text-xl font-semibold text-white mb-6">登录账户</h2>

        <form @submit.prevent="handleLogin" class="space-y-4">
          <!-- Username -->
          <div>
            <label class="block text-text-secondary text-xs font-medium mb-1.5 uppercase tracking-wider">用户名</label>
            <div class="relative">
              <User class="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-text-secondary" />
              <input v-model="form.username" type="text" placeholder="请输入用户名"
                class="w-full pl-10 pr-4 py-2.5 rounded-lg text-sm text-text-primary placeholder-text-secondary
                       focus:outline-none transition-all duration-200"
                style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.1);"
                @focus="focusUsername = true" @blur="focusUsername = false"
                :style="[
                  'background: rgba(255,255,255,0.04); border: 1px solid ' + (focusUsername ? 'rgba(30,144,255,0.6)' : 'rgba(255,255,255,0.1)') + '; box-shadow: ' + (focusUsername ? '0 0 0 3px rgba(30,144,255,0.1)' : 'none')
                ]"
                required autocomplete="username" />
            </div>
          </div>

          <!-- Password -->
          <div>
            <label class="block text-text-secondary text-xs font-medium mb-1.5 uppercase tracking-wider">密码</label>
            <div class="relative">
              <Lock class="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-text-secondary" />
              <input v-model="form.password" :type="showPassword ? 'text' : 'password'"
                placeholder="请输入密码"
                class="w-full pl-10 pr-10 py-2.5 rounded-lg text-sm text-text-primary placeholder-text-secondary
                       focus:outline-none transition-all duration-200"
                @focus="focusPassword = true" @blur="focusPassword = false"
                :style="[
                  'background: rgba(255,255,255,0.04); border: 1px solid ' + (focusPassword ? 'rgba(30,144,255,0.6)' : 'rgba(255,255,255,0.1)') + '; box-shadow: ' + (focusPassword ? '0 0 0 3px rgba(30,144,255,0.1)' : 'none')
                ]"
                required autocomplete="current-password" />
              <button type="button" @click="showPassword = !showPassword"
                class="absolute right-3 top-1/2 -translate-y-1/2 text-text-secondary hover:text-primary transition-colors">
                <Eye v-if="!showPassword" class="w-4 h-4" />
                <EyeOff v-else class="w-4 h-4" />
              </button>
            </div>
          </div>

          <!-- 2FA 第二因素（开启 TOTP 后出现） -->
          <div v-if="step === 'totp'">
            <label class="block text-text-secondary text-xs font-medium mb-1.5 uppercase tracking-wider">
              二次验证
            </label>
            <div class="relative">
              <ShieldCheck class="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-primary" />
              <input v-model="form.code" type="text" inputmode="text" autocomplete="one-time-code"
                placeholder="6 位验证码或一次性备份码"
                class="w-full pl-10 pr-4 py-2.5 rounded-lg text-sm text-text-primary placeholder-text-secondary
                       focus:outline-none transition-all duration-200"
                style="background: rgba(255,255,255,0.04); border: 1px solid rgba(30,144,255,0.45);" />
            </div>
            <div class="flex items-center justify-between mt-2">
              <span class="text-[11px] text-text-secondary">已通过密码校验，请输入验证器 App 中的 6 位码</span>
              <button type="button" @click="backToPassword"
                class="text-[11px] text-primary hover:underline">换个账号</button>
            </div>
          </div>

          <!-- Error -->
          <div v-if="error"
            class="flex items-center gap-2 text-error text-sm rounded-lg px-3 py-2.5 animate-fade-in"
            style="background: rgba(255,71,87,0.1); border: 1px solid rgba(255,71,87,0.2)">
            <AlertCircle class="w-4 h-4 flex-shrink-0" />
            {{ error }}
          </div>

          <!-- Submit -->
          <button type="submit" :disabled="loading"
            class="w-full flex items-center justify-center gap-2 py-2.5 rounded-lg font-semibold text-sm
                   text-white transition-all duration-200 active:scale-95 disabled:opacity-60 mt-2"
            style="background: linear-gradient(135deg, #1E90FF, #0066CC);
                   box-shadow: 0 4px 15px rgba(30,144,255,0.35);"
            :style="!loading ? 'background: linear-gradient(135deg, #1E90FF, #0066CC)' : ''">
            <Loader2 v-if="loading" class="w-4 h-4 animate-spin" />
            <LogIn v-else class="w-4 h-4" />
            <span>{{ loading ? '登录中...' : (step === 'totp' ? '验证并登录' : '安全登录') }}</span>
          </button>
        </form>

        <!-- Divider & Hint -->
        <div class="mt-5 pt-4" style="border-top: 1px solid rgba(255,255,255,0.07)">
          <p class="text-text-secondary text-xs text-center">
            默认账号 <span class="text-primary/80 font-mono">admin</span>
            &nbsp;/&nbsp;密码 <span class="text-primary/80 font-mono">Admin@123456</span>
          </p>
        </div>
      </div>

      <!-- Supported DB -->
      <div class="flex items-center justify-center gap-4 mt-6">
        <div v-for="db in dbSupport" :key="db.name"
          class="flex items-center gap-1.5 text-xs opacity-50 hover:opacity-80 transition-opacity">
          <div class="w-2 h-2 rounded-full" :style="{ background: db.color }"></div>
          <span class="text-text-secondary">{{ db.name }}</span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { Database, User, Lock, Eye, EyeOff, AlertCircle, Loader2, LogIn, ShieldCheck } from 'lucide-vue-next'
import { useAuthStore } from '../../stores/auth'

const router = useRouter()
const auth = useAuthStore()

const form = ref({ username: '', password: '', code: '' })
const step = ref<'password' | 'totp'>('password')
const loading = ref(false)
const error = ref('')
const showPassword = ref(false)
const focusUsername = ref(false)
const focusPassword = ref(false)

const dbSupport = [
  { name: 'MySQL', color: '#F97316' },
  { name: 'PostgreSQL', color: '#3B82F6' },
  { name: 'MongoDB', color: '#22C55E' },
  { name: 'Redis', color: '#EF4444' },
]

const floatingItems = [
  { icon: '🗄️', x: '10%', y: '15%', delay: '0s', size: '2rem' },
  { icon: '⚡', x: '85%', y: '20%', delay: '0.5s', size: '1.5rem' },
  { icon: '🔐', x: '5%', y: '70%', delay: '1s', size: '1.8rem' },
  { icon: '📊', x: '90%', y: '65%', delay: '1.5s', size: '2rem' },
  { icon: '🌐', x: '50%', y: '8%', delay: '0.8s', size: '1.6rem' },
]

function backToPassword() {
  step.value = 'password'
  form.value.code = ''
  error.value = ''
}

async function handleLogin() {
  error.value = ''
  loading.value = true
  try {
    const code = form.value.code.trim()
    const extra = step.value === 'totp'
      ? (/^\d{6}$/.test(code) ? { totp_code: code } : { backup_code: code })
      : undefined
    const res = await auth.login(form.value.username, form.value.password, extra)
    if (res?.two_factor_required && !res?.access_token) {
      step.value = 'totp'
      form.value.code = ''
      return
    }
    if (res?.two_factor_setup_required) {
      // 管理员默认要求 2FA：登录成功后提示尽快绑定
      localStorage.setItem('two_factor_setup_required', '1')
    }
    router.push('/')
  } catch (e: any) {
    const detail = e?.detail
    error.value = (detail && typeof detail === 'object')
      ? (detail.message || detail.code || '登录失败')
      : (detail || e?.message || '登录失败，请检查账号密码')
    if (step.value === 'totp') form.value.code = ''
  } finally {
    loading.value = false
  }
}
</script>
