<template>
  <!-- Overlay -->
  <Teleport to="body">
    <div class="fixed inset-0 z-50 flex items-center justify-center"
      style="background: rgba(0,0,0,0.7); backdrop-filter: blur(6px)"
      @click.self="$emit('close')">

      <div class="w-full max-w-2xl mx-4 rounded-2xl overflow-hidden animate-scale-in"
        style="background: #141e2f;
               border: 1px solid rgba(255,255,255,0.1);
               box-shadow: 0 24px 80px rgba(0,0,0,0.6)">

        <!-- Header -->
        <div class="flex items-center justify-between px-5 py-4"
          style="border-bottom: 1px solid rgba(255,255,255,0.08)">
          <div class="flex items-center gap-2">
            <div class="w-7 h-7 rounded-lg flex items-center justify-center"
              :style="{ background: dbColors[form.db_type] + '22', border: '1px solid ' + dbColors[form.db_type] + '40' }">
              <span class="text-base leading-none">{{ dbTypes.find(t => t.value === form.db_type)?.emoji }}</span>
            </div>
            <h2 class="text-sm font-semibold text-white">{{ isEdit ? '编辑实例' : '新建数据库实例' }}</h2>
          </div>
          <button @click="$emit('close')"
            class="w-6 h-6 flex items-center justify-center rounded text-gray-500 hover:text-white hover:bg-white/10 transition-all">
            <X class="w-4 h-4" />
          </button>
        </div>

        <!-- Form Body -->
        <div class="px-5 py-4 space-y-4 max-h-[70vh] overflow-y-auto">

          <!-- DB Type Selector -->
          <div>
            <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-2">数据库类型</label>
            <div class="grid grid-cols-6 gap-2">
              <button v-for="t in dbTypes" :key="t.value" type="button"
                @click="form.db_type = t.value as DbType"
                class="flex flex-col items-center gap-1.5 py-3 rounded-xl transition-all duration-150"
                :style="form.db_type === t.value
                  ? `background: ${dbColors[t.value]}18; border: 1px solid ${dbColors[t.value]}50; color: ${dbColors[t.value]}`
                  : 'background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08); color: #888'">
                <span class="text-lg leading-none">{{ t.emoji }}</span>
                <span class="text-[11px] font-medium">{{ t.label }}</span>
              </button>
            </div>
          </div>

          <!-- Name -->
          <div>
            <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">实例名称</label>
            <input v-model="form.name" type="text" placeholder="如：生产 MySQL / 本地开发库"
              class="input-field text-sm" required />
          </div>

          <!-- Host + Port + Color -->
          <div class="grid grid-cols-7 gap-2.5">
            <div class="col-span-4">
              <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">主机地址</label>
              <input v-model="form.host" type="text" placeholder="127.0.0.1 或 hostname"
                class="input-field text-sm" required />
            </div>
            <div class="col-span-2">
              <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">端口</label>
              <input v-model.number="form.port" type="number" :placeholder="defaultPort"
                class="input-field text-sm" required />
            </div>
            <div class="col-span-1">
              <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">颜色</label>
              <input v-model="form.color" type="color"
                class="w-full h-10 rounded-lg cursor-pointer"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
            </div>
          </div>

          <!-- Database name -->
          <div v-if="form.db_type !== 'redis'">
            <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">
              {{ form.db_type === 'oracle' ? '服务名 service_name' : '默认数据库' }}
            </label>
            <input v-model="form.database" type="text"
              :placeholder="form.db_type === 'oracle'
                ? '必填，如 ORCLPDB1 / XEPDB1（thin 模式不支持 SID）'
                : form.db_type === 'mongodb' ? 'admin（默认认证库）' : '可选，留空则列出所有数据库'"
              class="input-field text-sm" />
            <p v-if="form.db_type === 'oracle'" class="mt-1 text-[11px] text-amber-500/80">
              Oracle 这里填的是 service_name，不是 schema；thin 模式连不上 SID 形式的库
            </p>
          </div>

          <!-- Username + Password -->
          <div v-if="form.db_type !== 'redis'" class="grid grid-cols-2 gap-2.5">
            <div>
              <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">用户名</label>
              <input v-model="form.username" type="text" placeholder="root / admin"
                class="input-field text-sm" autocomplete="off" />
            </div>
            <div>
              <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">
                密码<span v-if="isEdit" class="text-[10px] font-normal normal-case text-gray-600 ml-1">留空保持不变</span>
              </label>
              <input v-model="form.password" type="password" placeholder="••••••••"
                class="input-field text-sm" autocomplete="new-password" />
            </div>
          </div>

          <!-- Redis password -->
          <div v-else>
            <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">认证密码（可选）</label>
            <input v-model="form.password" type="password" placeholder="无密码则留空"
              class="input-field text-sm" />
          </div>

          <!-- 环境（决定审批门槛，和分组放一起） -->
          <div>
            <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">
              环境
              <span class="normal-case font-normal text-gray-600 ml-1">决定审批门槛</span>
            </label>
            <select v-model="form.env" class="input-field text-sm">
              <option v-for="e in envOptions" :key="e.value" :value="e.value">
                {{ e.label }}（{{ e.value }}）
              </option>
            </select>
            <p class="text-[10px] text-gray-500 mt-1">
              {{ envOptions.find(e => e.value === form.env)?.hint }}
            </p>
          </div>

          <!-- Group + Limit + Desc -->
          <div class="grid grid-cols-3 gap-2.5">
            <div>
              <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">分组</label>
              <input v-model="form.group_name" type="text" placeholder="如：开发环境"
                class="input-field text-sm" />
            </div>
            <div>
              <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">默认返回</label>
              <div class="relative">
                <input v-model.number="form.limit" type="number" min="1" max="100000" placeholder="200"
                  class="input-field text-sm pr-8" />
                <span class="absolute right-2.5 top-1/2 -translate-y-1/2 text-xs text-gray-500">条</span>
              </div>
            </div>
            <div>
              <label class="block text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">描述</label>
              <input v-model="form.description" type="text" placeholder="可选备注"
                class="input-field text-sm" />
            </div>
          </div>

          <!-- Test Result -->
          <Transition name="fade">
            <div v-if="testResult"
              class="flex items-center gap-2.5 px-3 py-2.5 rounded-xl text-sm"
              :style="testResult.success
                ? 'background: rgba(0,217,165,0.08); border: 1px solid rgba(0,217,165,0.2)'
                : 'background: rgba(255,71,87,0.08); border: 1px solid rgba(255,71,87,0.2)'">
              <CheckCircle v-if="testResult.success" class="w-4 h-4 text-success flex-shrink-0" />
              <AlertCircle v-else class="w-4 h-4 text-error flex-shrink-0" />
              <span :class="testResult.success ? 'text-success' : 'text-error'">{{ testResult.message }}</span>
              <span v-if="testResult.latency_ms" class="ml-auto text-xs opacity-60 font-mono">
                {{ testResult.latency_ms.toFixed(0) }}ms
              </span>
            </div>
          </Transition>
        </div>

        <!-- Footer -->
        <div class="flex items-center justify-between px-5 py-3.5"
          style="border-top: 1px solid rgba(255,255,255,0.07); background: rgba(0,0,0,0.2)">
          <!-- Test Connection -->
          <button type="button" @click="testConnection" :disabled="testing"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:bg-white/5 transition-all"
            style="border: 1px solid rgba(255,255,255,0.1)">
            <Zap v-if="!testing" class="w-3.5 h-3.5 text-yellow-500" />
            <Loader2 v-else class="w-3.5 h-3.5 animate-spin" />
            {{ testing ? '测试中...' : '测试连接' }}
          </button>

          <div class="flex items-center gap-2">
            <button @click="$emit('close')"
              class="px-3.5 py-1.5 rounded-lg text-xs text-gray-400 hover:text-gray-200 transition-all"
              style="border: 1px solid rgba(255,255,255,0.1)">
              取消
            </button>
            <button @click="handleSubmit" :disabled="saving"
              class="px-4 py-1.5 rounded-lg text-xs text-white font-semibold transition-all active:scale-95 disabled:opacity-50"
              style="background: linear-gradient(135deg, #1E90FF, #0066CC);
                     box-shadow: 0 2px 8px rgba(30,144,255,0.3)">
              <Loader2 v-if="saving" class="w-3.5 h-3.5 animate-spin inline mr-1" />
              {{ saving ? '保存中...' : isEdit ? '保存修改' : '创建实例' }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { ref, computed, reactive, watch } from 'vue'
import { X, Zap, Loader2, CheckCircle, AlertCircle } from 'lucide-vue-next'
import { instanceApi, type Instance, type InstanceForm, type InstanceEnv } from '../../api/instance'

const props = defineProps<{ instance?: Instance | null }>()
const emit = defineEmits<{ close: []; saved: [] }>()

const isEdit = computed(() => !!props.instance)

type DbType = 'mysql' | 'postgresql' | 'mongodb' | 'redis' | 'tidb' | 'oceanbase' | 'opengauss'
  | 'clickhouse' | 'starrocks' | 'doris' | 'greenplum' | 'dm8' | 'oracle'

const dbTypes = [
  { value: 'mysql',      label: 'MySQL',       emoji: '🐬' },
  { value: 'postgresql', label: 'PostgreSQL',  emoji: '🐘' },
  { value: 'mongodb',    label: 'MongoDB',     emoji: '🍃' },
  { value: 'redis',      label: 'Redis',       emoji: '🔴' },
  { value: 'tidb',       label: 'TiDB',        emoji: '🟦' },
  { value: 'oceanbase',  label: 'OceanBase',   emoji: '🌊' },
  { value: 'opengauss',  label: 'openGauss',   emoji: '🦭' },
  { value: 'clickhouse', label: 'ClickHouse',  emoji: '🖱️' },
  { value: 'starrocks',  label: 'StarRocks',   emoji: '⭐' },
  { value: 'doris',      label: 'Doris',       emoji: '🔷' },
  { value: 'greenplum',  label: 'Greenplum',   emoji: '🟢' },
  { value: 'dm8',        label: '达梦 DM8',    emoji: '🇨🇳' },
  { value: 'oracle',     label: 'Oracle',      emoji: '🅾️' },
]

const dbColors: Record<string, string> = {
  mysql: '#F97316', postgresql: '#3B82F6', mongodb: '#22C55E', redis: '#EF4444',
  tidb: '#1A73E8', oceanbase: '#00A1E0', opengauss: '#8B5CF6',
  clickhouse: '#FFCC00', starrocks: '#FF6B35', doris: '#4F86C6',
  greenplum: '#00C853', dm8: '#C0392B', oracle: '#C74634',
}

const defaultPortMap: Record<string, number> = {
  mysql: 3306, postgresql: 5432, mongodb: 27017, redis: 6379,
  tidb: 4000, oceanbase: 2883, opengauss: 5432,
  clickhouse: 8123, starrocks: 9030, doris: 9030,
  greenplum: 5432, dm8: 5236, oracle: 1521,
}

const defaultPort = computed(() => String(defaultPortMap[form.db_type] || 3306))

const form = reactive<InstanceForm>({
  name: props.instance?.name || '',
  db_type: (props.instance?.db_type || 'mysql') as DbType,
  host: props.instance?.host || '127.0.0.1',
  port: props.instance?.port || 3306,
  database: props.instance?.database || '',
  username: props.instance?.username || '',
  password: '',
  description: props.instance?.description || '',
  color: props.instance?.color || '#1E90FF',
  group_name: props.instance?.group_name || '',
  limit: props.instance?.limit || 200,
  env: (props.instance?.env || 'dev') as InstanceEnv,
})

/**
 * 环境选项。文案刻意写清后果 —— 只写「生产」的话，用户不知道选它意味着
 * 所有写操作都得走 3 级审批，最后会有人把生产标成开发来绕。
 */
const envOptions: { value: InstanceEnv; label: string; hint: string }[] = [
  { value: 'dev',     label: '开发',  hint: '写操作可直接执行' },
  { value: 'test',    label: '测试',  hint: '写操作可直接执行' },
  { value: 'staging', label: '预发',  hint: '写操作必须走工单，最低 2 级审批' },
  { value: 'prod',    label: '生产',  hint: '写操作必须走工单，最低 2 级审批' },
]

watch(() => form.db_type, (type) => {
  form.port = defaultPortMap[type] || 3306
})

const testing = ref(false)
const saving = ref(false)
const testResult = ref<{ success: boolean; message: string; latency_ms?: number } | null>(null)

async function testConnection() {
  testing.value = true
  testResult.value = null
  try {
    let res: any
    if (isEdit.value && props.instance) {
      res = await instanceApi.test(props.instance.id)
    } else {
      res = await instanceApi.testNew(form)
    }
    testResult.value = res
  } catch (e: any) {
    testResult.value = { success: false, message: e?.detail || '连接测试失败，请检查配置' }
  } finally {
    testing.value = false
  }
}

async function handleSubmit() {
  if (!form.name || !form.host) return
  // Oracle thin 模式没有 service_name 就连不上（只会得到 DPY-6005 的通用报错），
  // 在这里拦住比让用户对着「网络不通」排查半小时要好
  if (form.db_type === 'oracle' && !String(form.database || '').trim()) {
    alert('Oracle 需要填写 service_name（如 ORCLPDB1 / XEPDB1），不能只填主机和端口')
    return
  }
  saving.value = true
  try {
    if (isEdit.value && props.instance) {
      await instanceApi.update(props.instance.id, form)
    } else {
      await instanceApi.create(form)
    }
    emit('saved')
  } catch (e: any) {
    alert(e?.detail || '保存失败')
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.fade-enter-active, .fade-leave-active { transition: all 0.2s ease; }
.fade-enter-from, .fade-leave-to { opacity: 0; transform: translateY(-4px); }
</style>
