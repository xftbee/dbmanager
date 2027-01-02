<template>
  <div class="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center z-50 p-4"
    @click.self="emit('close')">
    <div class="w-full max-w-md bg-bg-card border border-border rounded-2xl shadow-2xl p-6 animate-fade-in max-h-[90vh] overflow-y-auto">
      <div class="flex items-center justify-between mb-4">
        <h2 class="text-base font-semibold text-white flex items-center gap-2">
          <ShieldCheck class="w-4 h-4 text-primary" /> 二次验证（TOTP 2FA）
        </h2>
        <button @click="emit('close')" class="text-text-secondary hover:text-white">
          <X class="w-5 h-5" />
        </button>
      </div>

      <div v-if="loading" class="flex items-center justify-center py-8">
        <Loader2 class="w-5 h-5 text-primary animate-spin" />
      </div>

      <template v-else>
        <div v-if="error" class="text-xs text-error bg-error/10 border border-error/20 rounded-lg px-3 py-2 mb-3">
          {{ error }}
        </div>
        <div v-if="notice" class="text-xs text-success bg-success/10 border border-success/20 rounded-lg px-3 py-2 mb-3">
          {{ notice }}
        </div>

        <!-- 概览 -->
        <template v-if="mode === 'overview' && status">
          <div class="text-xs text-text-secondary space-y-2 mb-4">
            <div class="flex justify-between">
              <span>账号类型</span>
              <span class="text-text-primary">{{ status.local_account ? '本地账号' : 'SSO / 外部认证' }}</span>
            </div>
            <div class="flex justify-between">
              <span>2FA 状态</span>
              <span :class="status.enabled ? 'text-success' : (status.required ? 'text-warning' : 'text-text-primary')">
                {{ status.enabled ? '已开启' : (status.required ? '未开启（管理员强制要求）' : '未开启') }}
              </span>
            </div>
            <div v-if="status.enabled" class="flex justify-between">
              <span>剩余备份码</span>
              <span class="text-text-primary">{{ status.backup_codes_remaining }} 个（已用 {{ status.backup_codes_used }} 个）</span>
            </div>
          </div>

          <div v-if="!status.local_account" class="text-xs text-text-secondary">
            SSO / LDAP / OIDC 账号由身份提供方管理认证，不启用本地 2FA。
          </div>
          <div v-else-if="!status.enabled" class="flex justify-end">
            <button @click="startSetup" :disabled="busy" class="btn-primary text-sm flex items-center gap-1.5">
              <Loader2 v-if="busy" class="w-4 h-4 animate-spin" /> 开始绑定
            </button>
          </div>
          <div v-else class="space-y-2">
            <div class="flex gap-2">
              <button @click="mode = 'regenerate'; code = ''" class="btn-secondary text-xs flex-1">重新生成备份码</button>
              <button @click="mode = 'disable'; code = ''" class="text-xs flex-1 rounded-lg px-3 py-2 text-error border border-error/30 hover:bg-error/10">
                关闭 2FA
              </button>
            </div>
            <p class="text-[11px] text-text-secondary">
              开启后下次登录需同时输入密码与验证器 6 位验证码（或一次性备份码）。
            </p>
          </div>
        </template>

        <!-- 绑定：展示密钥与二维码 -->
        <template v-else-if="mode === 'setup' && setupData">
          <p class="text-xs text-text-secondary mb-3">用验证器 App（如 Google Authenticator / 微软 Authenticator）扫描二维码，或手工录入密钥：</p>
          <div class="flex justify-center mb-3">
            <img v-if="qrSrc" :src="qrSrc" alt="TOTP QR" class="w-40 h-40 bg-white p-2 rounded-lg" />
          </div>
          <div class="text-xs mb-1 text-text-secondary">密钥</div>
          <div class="font-mono text-xs text-primary bg-bg-secondary rounded-lg px-3 py-2 break-all select-all mb-3">
            {{ setupData.secret }}
          </div>
          <div class="text-xs text-text-secondary mb-1.5">输入验证器当前 6 位验证码完成绑定</div>
          <input v-model="code" type="text" maxlength="8" placeholder="6 位验证码" class="input-field text-sm mb-3"
            @keyup.enter="confirmBind" />
          <div class="flex justify-end gap-2">
            <button @click="mode = 'overview'" class="btn-secondary text-sm">取消</button>
            <button @click="confirmBind" :disabled="busy || !code.trim()" class="btn-primary text-sm flex items-center gap-1.5">
              <Loader2 v-if="busy" class="w-4 h-4 animate-spin" /> 确认绑定
            </button>
          </div>
        </template>

        <!-- 备份码展示 -->
        <template v-else-if="mode === 'backup'">
          <div class="text-xs text-warning bg-warning/10 border border-warning/20 rounded-lg px-3 py-2 mb-3">
            请立即保存以下一次性备份码：每个只能使用一次，关闭后无法再次查看。
          </div>
          <div class="grid grid-cols-2 gap-2 mb-3">
            <div v-for="c in backupCodes" :key="c"
              class="font-mono text-xs text-text-primary bg-bg-secondary rounded px-3 py-1.5 text-center select-all">
              {{ c }}
            </div>
          </div>
          <div class="flex justify-end gap-2">
            <button @click="copyCodes" class="btn-secondary text-sm">复制全部</button>
            <button @click="mode = 'overview'; backupCodes = []" class="btn-primary text-sm">我已保存</button>
          </div>
        </template>

        <!-- 关闭确认 -->
        <template v-else-if="mode === 'disable'">
          <p class="text-xs text-text-secondary mb-2">关闭 2FA 需要验证当前身份：输入验证器 6 位码或一次性备份码。</p>
          <input v-model="code" type="text" placeholder="验证码 / 备份码" class="input-field text-sm mb-3"
            @keyup.enter="confirmDisable" />
          <div class="flex justify-end gap-2">
            <button @click="mode = 'overview'" class="btn-secondary text-sm">取消</button>
            <button @click="confirmDisable" :disabled="busy || !code.trim()" class="text-sm rounded-lg px-3 py-2 text-error border border-error/30 hover:bg-error/10">
              确认关闭
            </button>
          </div>
        </template>

        <!-- 重新生成备份码 -->
        <template v-else-if="mode === 'regenerate'">
          <p class="text-xs text-text-secondary mb-2">校验当前验证码后，将生成 10 个新备份码，旧备份码全部失效。</p>
          <input v-model="code" type="text" placeholder="验证码 / 备份码" class="input-field text-sm mb-3"
            @keyup.enter="regenerate" />
          <div class="flex justify-end gap-2">
            <button @click="mode = 'overview'" class="btn-secondary text-sm">取消</button>
            <button @click="regenerate" :disabled="busy || !code.trim()" class="btn-primary text-sm">生成新备份码</button>
          </div>
        </template>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { ShieldCheck, X, Loader2 } from 'lucide-vue-next'
import { twoFactorApi } from '../../api'

const emit = defineEmits(['close'])

const loading = ref(true)
const status = ref<any>(null)
const mode = ref<'overview' | 'setup' | 'backup' | 'disable' | 'regenerate'>('overview')
const setupData = ref<any>(null)
const backupCodes = ref<string[]>([])
const code = ref('')
const busy = ref(false)
const error = ref('')
const notice = ref('')

const qrSrc = computed(() => setupData.value?.qr_svg
  ? 'data:image/svg+xml;utf8,' + encodeURIComponent(setupData.value.qr_svg)
  : '')

function errText(e: any) {
  const d = e?.detail
  if (d && typeof d === 'object') return d.message || d.code || '操作失败'
  return d || e?.message || '操作失败'
}

async function load() {
  loading.value = true
  try {
    status.value = await twoFactorApi.status()
  } catch (e: any) {
    error.value = errText(e)
  } finally {
    loading.value = false
  }
}

async function startSetup() {
  error.value = ''
  busy.value = true
  try {
    setupData.value = await twoFactorApi.setup()
    code.value = ''
    mode.value = 'setup'
  } catch (e: any) {
    error.value = errText(e)
  } finally {
    busy.value = false
  }
}

async function confirmBind() {
  error.value = ''
  busy.value = true
  try {
    const res: any = await twoFactorApi.bind(code.value.trim())
    backupCodes.value = res.backup_codes || []
    notice.value = res.message || '2FA 已开启'
    setupData.value = null
    await load()
    mode.value = 'backup'
  } catch (e: any) {
    error.value = errText(e)
  } finally {
    busy.value = false
  }
}

async function confirmDisable() {
  error.value = ''
  busy.value = true
  try {
    await twoFactorApi.disable(code.value.trim())
    notice.value = '已关闭 2FA'
    code.value = ''
    await load()
    mode.value = 'overview'
  } catch (e: any) {
    error.value = errText(e)
  } finally {
    busy.value = false
  }
}

async function regenerate() {
  error.value = ''
  busy.value = true
  try {
    const res: any = await twoFactorApi.regenerateBackupCodes(code.value.trim())
    backupCodes.value = res.backup_codes || []
    notice.value = res.message || '已生成新的备份码'
    code.value = ''
    await load()
    mode.value = 'backup'
  } catch (e: any) {
    error.value = errText(e)
  } finally {
    busy.value = false
  }
}

function copyCodes() {
  navigator.clipboard?.writeText(backupCodes.value.join('\n'))
  notice.value = '已复制到剪贴板'
}

onMounted(load)
</script>
