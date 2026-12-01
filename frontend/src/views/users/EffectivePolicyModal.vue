<template>
  <Teleport to="body">
    <div class="fixed inset-0 z-50 flex items-center justify-center"
      style="background: rgba(0,0,0,0.7); backdrop-filter: blur(6px)"
      @click.self="$emit('close')">

      <div class="w-full max-w-xl mx-4 rounded-2xl overflow-hidden animate-scale-in"
        style="background: #141e2f;
               border: 1px solid rgba(255,255,255,0.1);
               box-shadow: 0 24px 80px rgba(0,0,0,0.6)">

        <div class="flex items-center justify-between px-5 py-4"
          style="border-bottom: 1px solid rgba(255,255,255,0.08)">
          <div class="flex items-center gap-2">
            <ShieldCheck class="w-5 h-5 text-primary" />
            <h2 class="text-sm font-semibold text-white">实际生效的访问策略</h2>
          </div>
          <button @click="$emit('close')"
            class="w-6 h-6 flex items-center justify-center rounded text-gray-500 hover:text-white hover:bg-white/10 transition-all">
            <X class="w-4 h-4" />
          </button>
        </div>

        <div class="px-5 py-4 space-y-4 max-h-[70vh] overflow-y-auto">
          <!-- 多库时逐库看：策略按库计算，合在一起会掩盖差异。
               放在 loading 判定之外，切换库时按钮不会闪没。 -->
          <div v-if="dbs.length > 1" class="flex flex-wrap gap-1.5">
            <button v-for="d in dbs" :key="d" @click="switchDb(d)"
              class="text-[11px] px-2.5 py-1 rounded-lg transition-all"
              :style="activeDb === d
                ? 'background: rgba(30,144,255,0.15); border: 1px solid rgba(30,144,255,0.5); color:#58a6ff'
                : 'background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08); color:#8b949e'">
              {{ d }}
            </button>
          </div>

          <div v-if="loading" class="flex items-center gap-2 text-xs text-gray-400 py-6 justify-center">
            <Loader2 class="w-4 h-4 animate-spin" /> 正在解析策略…
          </div>

          <div v-else-if="error" class="rounded-xl px-4 py-3 text-xs"
            style="background: rgba(239,68,68,0.1); border: 1px solid rgba(239,68,68,0.3); color:#f87171">
            {{ error }}
          </div>

          <template v-else-if="policy">
            <!-- 结论 -->
            <div class="rounded-xl px-4 py-3"
              :style="`background: ${levelBg}; border: 1px solid ${levelBorder}`">
              <div class="flex items-center gap-2 mb-1">
                <span class="tag" :style="`background:${levelBorder}; color:${levelColor}; border:none`">
                  {{ policy.level_label }}
                </span>
                <span class="text-xs text-gray-400">
                  {{ policy.username || ('用户 #' + policy.user_id) }} ·
                  {{ policy.instance_name || ('实例 #' + policy.instance_id) }}
                  <template v-if="policy.database">· {{ policy.database }}</template>
                </span>
              </div>
              <p class="text-xs" style="color:#c9d1d9">{{ policy.describe }}</p>
            </div>

            <!-- 能力 -->
            <div class="grid grid-cols-2 gap-2">
              <div class="rounded-lg px-3 py-2 text-xs flex items-center gap-2"
                style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
                <component :is="policy.can_read ? CheckCircle2 : XCircle"
                  class="w-3.5 h-3.5" :style="`color:${policy.can_read ? '#3fb950' : '#f85149'}`" />
                <span style="color:#c9d1d9">{{ policy.can_read ? '可读' : '不可读' }}</span>
              </div>
              <div class="rounded-lg px-3 py-2 text-xs flex items-center gap-2"
                style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
                <component :is="policy.can_write ? CheckCircle2 : MinusCircle"
                  class="w-3.5 h-3.5" :style="`color:${policy.can_write ? '#d29922' : '#5b6472'}`" />
                <span style="color:#c9d1d9">{{ policy.can_write ? '可写' : '只读' }}</span>
              </div>
            </div>

            <!-- 表 / 列范围 -->
            <div>
              <p class="text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">表 / 列范围</p>
              <p class="text-xs mb-1.5" style="color:#d29922">{{ policy.scope_text }}</p>
              <div v-if="scopeRows.length" class="flex flex-wrap gap-1.5">
                <span v-for="r in scopeRows" :key="r.table" class="text-[11px] px-2 py-0.5 rounded"
                  style="background: rgba(255,255,255,0.05); color:#c9d1d9">
                  {{ r.table }} → {{ r.columns }}
                </span>
              </div>
            </div>

            <!-- 行过滤 -->
            <div>
              <p class="text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">行过滤</p>
              <p v-if="!filterRows.length" class="text-xs" style="color:#5b6472">不限行</p>
              <div v-else class="space-y-1">
                <div v-for="r in filterRows" :key="r.table" class="text-[11px] font-mono px-2 py-1 rounded"
                  style="background: rgba(63,185,80,0.08); border: 1px solid rgba(63,185,80,0.25); color:#3fb950">
                  {{ r.table === '*' ? '全部表' : r.table }}: {{ r.expr }}
                </div>
              </div>
            </div>

            <!-- 脱敏 -->
            <div>
              <p class="text-[11px] font-semibold text-gray-500 uppercase tracking-wider mb-1.5">结果脱敏</p>
              <p v-if="!policy.masked_columns.length" class="text-xs" style="color:#5b6472">该角色无脱敏列</p>
              <div v-else class="flex flex-wrap gap-1.5">
                <span v-for="c in policy.masked_columns" :key="c.table + '.' + c.column"
                  class="text-[11px] px-2 py-0.5 rounded"
                  style="background: rgba(210,153,34,0.1); border: 1px solid rgba(210,153,34,0.3); color:#d29922">
                  {{ c.table }}.{{ c.column }} ({{ c.mask_type }})
                </span>
              </div>
            </div>

            <!-- 备注 -->
            <div v-if="policy.notes.length" class="space-y-1">
              <p v-for="(n, i) in policy.notes" :key="i" class="text-[11px]" style="color:#5b6472">
                · {{ n }}
              </p>
            </div>
          </template>
        </div>

        <div class="px-5 py-3 flex justify-end gap-2"
          style="border-top: 1px solid rgba(255,255,255,0.08); background: rgba(0,0,0,0.2)">
          <button @click="$emit('close')" class="btn-secondary text-xs py-1.5 px-4">关闭</button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import {
  ShieldCheck, X, Loader2, CheckCircle2, XCircle, MinusCircle,
} from 'lucide-vue-next'
import { permissionApi, type EffectivePolicy } from '../../api/instance'

const props = defineProps<{
  userId: number
  instanceId: number
  instanceName?: string
  database?: string
  /** 该授权覆盖的库；多于一个时给切换按钮 */
  databases?: string[]
}>()
defineEmits<{ (e: 'close'): void }>()

const policy = ref<EffectivePolicy | null>(null)
const loading = ref(true)
const error = ref('')
const dbs = computed(() => props.databases || [])
const activeDb = ref(props.database || (props.databases || [])[0] || '')

function switchDb(name: string) {
  activeDb.value = name
  load()
}

const levelColor = computed(() => {
  switch (policy.value?.level) {
    case 'admin': return '#f85149'
    case 'granted': return '#3fb950'
    default: return '#8b949e'
  }
})
const levelBorder = computed(() => `${levelColor.value}55`)
const levelBg = computed(() => `${levelColor.value}12`)

const scopeRows = computed(() => {
  const scope = policy.value?.scope
  if (!scope) return []
  return Object.entries(scope).map(([table, cols]) => ({
    table,
    columns: Array.isArray(cols) ? cols.join(', ') : '全列',
  }))
})

const filterRows = computed(() =>
  Object.entries(policy.value?.row_filters || {}).map(([table, expr]) => ({ table, expr }))
)

async function load() {
  loading.value = true
  error.value = ''
  try {
    const res: any = await permissionApi.getEffective(
      props.instanceId, activeDb.value || undefined, props.userId,
    )
    policy.value = res
  } catch (e: any) {
    // 后端把配置损坏单独标成 409，这里要原样显示原因，不能只说「加载失败」
    error.value = e?.detail?.message || e?.detail || '策略解析失败'
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>
