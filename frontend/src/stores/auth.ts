import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import type { User } from '../types'
import { authApi } from '../api'

export const useAuthStore = defineStore('auth', () => {
  const user = ref<User | null>(null)
  const accessToken = ref<string | null>(localStorage.getItem('access_token'))

  const isLoggedIn = computed(() => !!accessToken.value && !!user.value)
  const isAdmin = computed(() => user.value?.role === 'admin')

  function setSession(res: any) {
    accessToken.value = res.access_token
    user.value = res.user
    localStorage.setItem('access_token', res.access_token)
    localStorage.setItem('refresh_token', res.refresh_token)
    localStorage.setItem('user', JSON.stringify(res.user))
  }

  async function login(username: string, password: string,
    extra?: { totp_code?: string; backup_code?: string }) {
    const res: any = await authApi.login({ username, password, ...(extra || {}) })
    // 开启了 2FA 时第一步响应不含 token：由登录页继续收集第二因素
    if (res?.access_token) {
      setSession(res)
    }
    return res
  }

  async function logout() {
    // 先调后端记录登出日志（忽略错误）
    try { await authApi.logout() } catch { }
    user.value = null
    accessToken.value = null
    localStorage.removeItem('access_token')
    localStorage.removeItem('refresh_token')
    localStorage.removeItem('user')
  }

  function loadFromStorage() {
    const stored = localStorage.getItem('user')
    if (stored) {
      try { user.value = JSON.parse(stored) } catch { }
    }
  }

  return { user, accessToken, isLoggedIn, isAdmin, login, setSession, logout, loadFromStorage }
})
