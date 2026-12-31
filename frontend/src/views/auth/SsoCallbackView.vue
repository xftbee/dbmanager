<template>
  <div class="min-h-screen flex items-center justify-center"
    style="background: linear-gradient(135deg, #0d0d1a 0%, #111827 40%, #0a1628 100%);">
    <div class="w-full max-w-md px-4">
      <div class="rounded-2xl p-8 text-center"
        style="background: rgba(16, 28, 52, 0.85);
               border: 1px solid rgba(30,144,255,0.2);
               box-shadow: 0 20px 60px rgba(0,0,0,0.5), 0 0 0 1px rgba(255,255,255,0.05);">
        <h2 class="text-xl font-semibold text-white mb-3">单点登录</h2>
        <p v-if="status === 'working'" class="text-sm text-slate-400">正在完成登录，请稍候…</p>
        <template v-else-if="status === 'error'">
          <p class="text-sm text-red-400 mb-4">{{ message }}</p>
          <router-link to="/login" class="text-sm text-sky-400 hover:text-sky-300">返回登录页</router-link>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ssoApi } from '../../api/access'
import { useAuthStore } from '../../stores/auth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const status = ref<'working' | 'error'>('working')
const message = ref('')

onMounted(async () => {
  const code = String(route.query.login_code || '')
  if (!code) {
    status.value = 'error'
    message.value = '缺少登录码，请重新发起单点登录'
    return
  }
  try {
    const res = await ssoApi.oidcExchange(code)
    auth.setSession(res)
    await router.replace('/')
  } catch (e: any) {
    status.value = 'error'
    message.value = e?.detail || '登录码无效、已过期或已使用，请重新登录'
  }
})
</script>
