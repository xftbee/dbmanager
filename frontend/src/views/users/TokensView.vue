<template>
  <div class="p-5 space-y-4" style="color:#c9d1d9">
    <div class="flex items-start justify-between gap-4 flex-wrap">
      <div>
        <h1 class="text-lg font-semibold text-white">API Token</h1>
        <p class="text-[11px] text-gray-500 mt-1 leading-relaxed max-w-3xl">
          给 CI、脚本、监控系统用的长期凭据。请求头带
          <code class="text-gray-400">Authorization: Bearer dbm_...</code> 即可。
          与登录会话的区别是：Token <b class="text-gray-400">不会过期得那么快、也无法刷新</b>，
          一旦泄露要来这里吊销。
        </p>
      </div>
      <button class="px-3 py-1.5 text-xs rounded-lg"
        style="background:rgba(255,255,255,0.05); color:#c9d1d9; border:1px solid rgba(255,255,255,0.1)"
        @click="creating = true">
        + 新建 Token
      </button>
    </div>

    <p v-if="error" class="text-[11px] rounded-lg px-3 py-2"
      style="background:rgba(248,81,73,0.08); border:1px solid rgba(248,81,73,0.25); color:#f85149">
      {{ error }}
    </p>

    <!-- 只显示一次的明文 -->
    <div v-if="created" class="rounded-xl px-4 py-3 space-y-2"
      style="background:rgba(210,153,34,0.08); border:1px solid rgba(210,153,34,0.3)">
      <div class="text-xs font-medium" style="color:#d29922">
        请立即保存 —— 关掉后无法再次查看
      </div>
      <div class="flex items-center gap-2">
        <code class="flex-1 px-2 py-1.5 rounded text-[11px] font-mono break-all"
          style="background:rgba(0,0,0,0.3); color:#3fb950">{{ created.token }}</code>
        <button class="px-2 py-1.5 text-[10px] rounded"
          style="background:rgba(255,255,255,0.06); color:#c9d1d9; border:1px solid rgba(255,255,255,0.1)"
          @click="copy(created.token)">{{ copied ? '已复制' : '复制' }}</button>
      </div>
      <button class="text-[10px] text-gray-500 hover:text-gray-300" @click="created = null">
        我已保存，关闭
      </button>
    </div>

    <p v-if="!tokens.length" class="text-[11px] text-gray-600 rounded-lg px-3 py-3"
      style="background:rgba(255,255,255,0.02); border:1px dashed rgba(255,255,255,0.1)">
      还没有 Token。
    </p>

    <div v-for="t in tokens" :key="t.id" class="rounded-xl px-4 py-3"
      style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
      <div class="flex items-start gap-2 flex-wrap">
        <span class="text-xs font-medium text-gray-200">{{ t.name }}</span>
        <code class="text-[10px] px-1.5 py-0.5 rounded font-mono"
          style="background:rgba(255,255,255,0.05); color:#8b949e">{{ t.prefix }}…</code>
        <span v-for="s in scopeLabels(t.scopes)" :key="s"
          class="text-[10px] px-1.5 rounded"
          :style="s === 'read'
            ? 'color:#39c5cf; background:rgba(57,197,207,0.12)'
            : s === 'write'
              ? 'color:#d29922; background:rgba(210,153,34,0.12)'
              : 'color:#a371f7; background:rgba(163,113,247,0.12)'">
          {{ s }}
        </span>
        <span v-if="!t.active" class="text-[10px] text-red-500/80">已吊销</span>
        <span v-else-if="isExpired(t)" class="text-[10px] text-yellow-600">已过期</span>
        <span class="flex-1"></span>
        <button v-if="t.active" class="text-[10px] text-red-500/70 hover:text-red-400"
          @click="revoke(t)">吊销</button>
      </div>
      <div class="mt-1 text-[10px] text-gray-600">
        创建 {{ fmt(t.created_at) }}
        · 最近使用 {{ t.last_used_at ? fmt(t.last_used_at) : '从未' }}
        · {{ t.expires_at ? `到期 ${fmt(t.expires_at)}` : '永不过期' }}
      </div>
    </div>

    <!-- 新建 -->
    <div v-if="creating" class="fixed inset-0 z-50 flex items-center justify-center p-4"
      style="background:rgba(0,0,0,0.6)" @click.self="creating = false">
      <div class="w-full max-w-md rounded-xl p-4 space-y-3"
        style="background:#161b22; border:1px solid rgba(255,255,255,0.12)">
        <div class="text-sm font-medium text-white">新建 Token</div>
        <label class="text-[11px] text-gray-400 block">
          用途（便于日后辨认，如 "GitLab CI 部署"）
          <input v-model="newName" class="mt-1 w-full px-2 py-1.5 rounded text-xs"
            style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
        </label>
        <div class="text-[11px] text-gray-400">范围</div>
        <div class="flex items-center gap-3 text-[11px]">
          <label class="flex items-center gap-1.5">
            <input type="checkbox" checked disabled /> read（读）
          </label>
          <label class="flex items-center gap-1.5">
            <input v-model="newWrite" type="checkbox" /> write（写）
          </label>
        </div>
        <p class="text-[10px] text-gray-600">
          只读范围下所有写操作会被拒。给 CI 用的 Token 建议只给 read。
        </p>
        <label class="text-[11px] text-gray-400 block">
          有效期（天，留空=永不过期）
          <input v-model.number="newDays" type="number" placeholder="90"
            class="mt-1 w-full px-2 py-1.5 rounded text-xs"
            style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
        </label>
        <div class="flex justify-end gap-2 pt-1">
          <button class="px-3 py-1.5 text-xs rounded-lg"
            style="background:rgba(255,255,255,0.05); color:#8b949e; border:1px solid rgba(255,255,255,0.1)"
            @click="creating = false">取消</button>
          <button class="px-3 py-1.5 text-xs rounded-lg"
            style="background:rgba(63,185,80,0.15); color:#3fb950; border:1px solid rgba(63,185,80,0.3)"
            :disabled="saving" @click="create">{{ saving ? '创建中…' : '创建' }}</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { tokenApi } from '../../api/access'
import type { ApiTokenInfo, CreatedToken } from '../../api/access'

const tokens = ref<ApiTokenInfo[]>([])
const created = ref<CreatedToken | null>(null)
const creating = ref(false)
const saving = ref(false)
const copied = ref(false)
const error = ref('')
const newName = ref('')
const newWrite = ref(false)
const newDays = ref<number | ''>('')

async function load() {
  error.value = ''
  try {
    tokens.value = await tokenApi.list()
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '加载失败'
  }
}

function scopeLabels(scopes: Record<string, any>) {
  const out: string[] = []
  for (const k of ['read', 'write', 'admin']) if (scopes?.[k]) out.push(k)
  if (Array.isArray(scopes?.instance_ids) && scopes.instance_ids.length) {
    out.push(`实例 ${scopes.instance_ids.join(',')}`)
  }
  return out
}

function fmt(v?: string | null) {
  if (!v) return '—'
  const d = new Date(v)
  return isNaN(d.getTime()) ? '—' : d.toLocaleString('zh-CN')
}

function isExpired(t: ApiTokenInfo) {
  if (!t.expires_at) return false
  return new Date(t.expires_at).getTime() < Date.now()
}

async function create() {
  error.value = ''
  if (!newName.value.trim()) { error.value = '请填写用途'; return }
  saving.value = true
  try {
    const scopes = newWrite.value ? ['read', 'write'] : ['read']
    created.value = await tokenApi.create({
      name: newName.value.trim(),
      scopes,
      expires_days: newDays.value === '' ? null : Number(newDays.value),
    })
    creating.value = false
    newName.value = ''
    newWrite.value = false
    newDays.value = ''
    await load()
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '创建失败'
  } finally {
    saving.value = false
  }
}

async function revoke(t: ApiTokenInfo) {
  if (!confirm(`吊销「${t.name}」？使用它的脚本会立刻失去访问权限。`)) return
  try {
    await tokenApi.revoke(t.id)
    await load()
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '吊销失败'
  }
}

async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    copied.value = true
    setTimeout(() => (copied.value = false), 2000)
  } catch {
    error.value = '复制失败，请手动选中复制'
  }
}

onMounted(load)
</script>
