<template>
  <div class="p-5 space-y-4" style="color:#c9d1d9">
    <div class="flex items-start justify-between gap-4 flex-wrap">
      <div>
        <h1 class="text-lg font-semibold text-white">单点登录</h1>
        <p class="text-[11px] text-gray-500 mt-1 leading-relaxed max-w-3xl">
          LDAP 用目录账号直接校验；OIDC 走授权码流程。
          <b class="text-gray-400">平台不会自动接管同名本地账号</b> ——
          否则能改目录的人就能直接变成平台管理员。需要合并历史账号时在这里显式绑定。
        </p>
      </div>
      <button class="px-3 py-1.5 text-xs rounded-lg"
        style="background:rgba(255,255,255,0.05); color:#c9d1d9; border:1px solid rgba(255,255,255,0.1)"
        @click="openCreate">
        + 新建提供方
      </button>
    </div>

    <p v-if="error" class="text-[11px] rounded-lg px-3 py-2"
      style="background:rgba(248,81,73,0.08); border:1px solid rgba(248,81,73,0.25); color:#f85149">
      {{ error }}
    </p>
    <p v-if="notice" class="text-[11px] rounded-lg px-3 py-2"
      style="background:rgba(63,185,80,0.08); border:1px solid rgba(63,185,80,0.25); color:#3fb950">
      {{ notice }}
    </p>

    <p v-if="!providers.length" class="text-[11px] text-gray-600 rounded-lg px-3 py-3"
      style="background:rgba(255,255,255,0.02); border:1px dashed rgba(255,255,255,0.1)">
      还没有配置 SSO。当前只能用本地账号登录。配置 LDAP 或 OIDC 后，登录页会出现对应的登录按钮。
    </p>

    <div v-for="p in providers" :key="p.id" class="rounded-xl px-4 py-3"
      style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
      <div class="flex items-start gap-2 flex-wrap">
        <span class="text-[10px] px-1.5 py-0.5 rounded"
          :style="p.type === 'ldap'
            ? 'color:#39c5cf; background:rgba(57,197,207,0.12); border:1px solid rgba(57,197,207,0.3)'
            : 'color:#a371f7; background:rgba(163,113,247,0.12); border:1px solid rgba(163,113,247,0.3)'">
          {{ p.type.toUpperCase() }}
        </span>
        <span class="text-xs font-medium text-gray-200">{{ p.name }}</span>
        <span v-if="!p.enabled" class="text-[10px] text-gray-600">已停用</span>
        <span class="text-[10px] text-gray-600">默认角色 {{ p.default_role }}</span>
        <span v-if="p.auto_create_user" class="text-[10px] text-yellow-600">自动建号</span>
        <span class="flex-1"></span>
        <button class="text-[10px] text-gray-500 hover:text-gray-300" @click="openEdit(p)">编辑</button>
        <button class="text-[10px] text-red-500/70 hover:text-red-400" @click="remove(p)">删除</button>
      </div>
      <div class="mt-1 text-[10px] text-gray-600">
        <template v-if="p.type === 'ldap'">
          {{ p.config.server_uri }} · base {{ p.config.base_dn || '—' }} ·
          过滤器 {{ p.config.user_filter || '(uid={username})' }}
        </template>
        <template v-else>
          {{ p.config.issuer }} · client {{ p.config.client_id }}
        </template>
      </div>
      <div v-if="Object.keys(p.group_role_map || {}).length" class="mt-1 text-[10px] text-gray-500">
        组映射：
        <span v-for="(role, grp) in p.group_role_map" :key="grp" class="mr-2">
          {{ grp }} → {{ role }}
        </span>
      </div>
    </div>

    <!-- 编辑 -->
    <div v-if="editing" class="fixed inset-0 z-50 flex items-center justify-center p-4"
      style="background:rgba(0,0,0,0.6)" @click.self="editing = null">
      <div class="w-full max-w-2xl rounded-xl p-4 space-y-3 max-h-[85vh] overflow-y-auto"
        style="background:#161b22; border:1px solid rgba(255,255,255,0.12)">
        <div class="text-sm font-medium text-white">{{ editing.id ? '编辑提供方' : '新建提供方' }}</div>

        <div class="grid grid-cols-3 gap-3">
          <label class="text-[11px] text-gray-400">
            名称
            <input v-model="form.name" class="mt-1 w-full px-2 py-1.5 rounded text-xs"
              style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
          </label>
          <label class="text-[11px] text-gray-400">
            类型
            <select v-model="form.type" :disabled="!!editing.id"
              class="mt-1 w-full px-2 py-1.5 rounded text-xs"
              style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9">
              <option value="ldap">LDAP / AD</option>
              <option value="oidc">OIDC</option>
            </select>
          </label>
          <label class="text-[11px] text-gray-400">
            默认角色
            <select v-model="form.default_role" class="mt-1 w-full px-2 py-1.5 rounded text-xs"
              style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9">
              <option value="readonly">readonly</option>
              <option value="user">user</option>
              <option value="admin">admin</option>
            </select>
          </label>
        </div>

        <!-- LDAP 字段 -->
        <template v-if="form.type === 'ldap'">
          <div class="grid grid-cols-2 gap-3">
            <label class="text-[11px] text-gray-400">
              服务器地址
              <input v-model="form.config.server_uri" placeholder="ldap://dc1.corp.local:389"
                class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
            <label class="text-[11px] text-gray-400">
              Base DN
              <input v-model="form.config.base_dn" placeholder="ou=people,dc=corp,dc=local"
                class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
            <label class="text-[11px] text-gray-400">
              服务账号 DN（可留空=匿名搜索）
              <input v-model="form.config.bind_dn" placeholder="cn=svc,ou=svc,dc=corp,dc=local"
                class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
            <label class="text-[11px] text-gray-400">
              服务账号密码（回显为 ******，不改则保留原值）
              <input v-model="form.config.bind_password" type="password" placeholder="******"
                class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
            <label class="text-[11px] text-gray-400">
              用户过滤器
              <input v-model="form.config.user_filter" placeholder="(sAMAccountName={username})"
                class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
            <label class="text-[11px] text-gray-400">
              组属性
              <input v-model="form.config.attr_group" placeholder="memberOf"
                class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
          </div>
          <label class="text-[11px] text-gray-400 flex items-center gap-1.5">
            <input v-model="form.config.use_ssl" type="checkbox" /> 使用 LDAPS（636）
          </label>
        </template>

        <!-- OIDC 字段 -->
        <template v-else>
          <div class="grid grid-cols-2 gap-3">
            <label class="text-[11px] text-gray-400">
              Issuer
              <input v-model="form.config.issuer" placeholder="https://idp.corp.local"
                class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
            <label class="text-[11px] text-gray-400">
              Client ID
              <input v-model="form.config.client_id" class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
            <label class="text-[11px] text-gray-400">
              Client Secret（回显为 ******）
              <input v-model="form.config.client_secret" type="password" placeholder="******"
                class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
            <label class="text-[11px] text-gray-400">
              回调地址
              <input v-model="form.config.redirect_uri" placeholder="http://localhost:5173/sso/callback"
                class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
            <label class="text-[11px] text-gray-400">
              Authorization Endpoint
              <input v-model="form.config.authorization_endpoint" class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
            <label class="text-[11px] text-gray-400">
              Token Endpoint
              <input v-model="form.config.token_endpoint" class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
            <label class="text-[11px] text-gray-400">
              JWKS URI（验签用，必填）
              <input v-model="form.config.jwks_uri" class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
            <label class="text-[11px] text-gray-400">
              用户名声明
              <input v-model="form.config.username_claim" placeholder="preferred_username"
                class="mt-1 w-full px-2 py-1.5 rounded text-xs"
                style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            </label>
          </div>
        </template>

        <label class="text-[11px] text-gray-400 block">
          组 → 角色映射（每行一个，如 <code class="text-gray-500">dbm-admins=admin</code>）
          <textarea :value="groupMapText" @input="groupMapText = ($event.target as HTMLTextAreaElement).value"
            rows="3" class="mt-1 w-full px-2 py-1.5 rounded text-xs font-mono"
            style="background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9"></textarea>
        </label>

        <div class="flex items-center gap-3 justify-end pt-1">
          <label class="text-[11px] text-gray-400 flex items-center gap-1.5">
            <input v-model="form.enabled" type="checkbox" /> 启用
          </label>
          <label class="text-[11px] text-gray-400 flex items-center gap-1.5">
            <input v-model="form.auto_create_user" type="checkbox" /> 自动建号
          </label>
          <button class="px-3 py-1.5 text-xs rounded-lg"
            style="background:rgba(255,255,255,0.05); color:#8b949e; border:1px solid rgba(255,255,255,0.1)"
            @click="editing = null">取消</button>
          <button class="px-3 py-1.5 text-xs rounded-lg"
            style="background:rgba(63,185,80,0.15); color:#3fb950; border:1px solid rgba(63,185,80,0.3)"
            :disabled="saving" @click="save">{{ saving ? '保存中…' : '保存' }}</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ssoApi } from '../../api/access'
import type { SsoProvider, SsoType } from '../../api/access'

const providers = ref<SsoProvider[]>([])
const error = ref('')
const notice = ref('')
const saving = ref(false)
const editing = ref<{ id?: number } | null>(null)
const groupMapText = ref('')

const form = ref({
  name: '',
  type: 'ldap' as SsoType,
  default_role: 'user',
  enabled: true,
  auto_create_user: false,
  config: {} as Record<string, any>,
})

function defaultConfig(type: SsoType) {
  return type === 'ldap'
    ? { server_uri: '', base_dn: '', bind_dn: '', bind_password: '', user_filter: '(uid={username})',
        attr_uid: 'uid', attr_mail: 'mail', attr_display: 'cn', attr_group: 'memberOf', use_ssl: false }
    : { issuer: '', client_id: '', client_secret: '', redirect_uri: '', authorization_endpoint: '',
        token_endpoint: '', jwks_uri: '', username_claim: 'preferred_username',
        email_claim: 'email', name_claim: 'name', groups_claim: 'groups', scopes: 'openid profile email' }
}

async function load() {
  error.value = ''
  try {
    providers.value = await ssoApi.adminList()
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '加载失败'
  }
}

function openCreate() {
  form.value = { name: '', type: 'ldap', default_role: 'user', enabled: true,
    auto_create_user: false, config: defaultConfig('ldap') }
  groupMapText.value = ''
  editing.value = {}
}

function openEdit(p: SsoProvider) {
  form.value = {
    name: p.name, type: p.type, default_role: p.default_role,
    enabled: p.enabled, auto_create_user: p.auto_create_user,
    config: { ...defaultConfig(p.type), ...p.config },
  }
  groupMapText.value = Object.entries(p.group_role_map || {})
    .map(([g, r]) => `${g}=${r}`).join('\n')
  editing.value = { id: p.id }
}

function parseGroupMap(): Record<string, string> {
  const out: Record<string, string> = {}
  for (const line of groupMapText.value.split('\n')) {
    const t = line.trim()
    if (!t || !t.includes('=')) continue
    const i = t.lastIndexOf('=')
    const g = t.slice(0, i).trim()
    const r = t.slice(i + 1).trim()
    if (g && r) out[g] = r
  }
  return out
}

async function save() {
  error.value = ''
  if (!form.value.name.trim()) { error.value = '请填写名称'; return }
  saving.value = true
  try {
    const payload = {
      name: form.value.name.trim(),
      type: form.value.type,
      config: form.value.config,
      enabled: form.value.enabled,
      auto_create_user: form.value.auto_create_user,
      default_role: form.value.default_role,
      group_role_map: parseGroupMap(),
    }
    if (editing.value?.id) {
      await ssoApi.adminUpdate(editing.value.id, payload)
      notice.value = '已保存'
    } else {
      await ssoApi.adminCreate(payload)
      notice.value = '已创建'
    }
    editing.value = null
    await load()
    setTimeout(() => (notice.value = ''), 3000)
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '保存失败'
  } finally {
    saving.value = false
  }
}

async function remove(p: SsoProvider) {
  if (!confirm(`删除提供方「${p.name}」？已通过它登录的用户仍保留，但下次登录会被拒。`)) return
  try {
    await ssoApi.adminRemove(p.id)
    notice.value = '已删除'
    await load()
    setTimeout(() => (notice.value = ''), 3000)
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '删除失败'
  }
}

onMounted(load)
</script>
