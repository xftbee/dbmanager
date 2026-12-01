<template>
  <div class="p-5 space-y-4" style="color:#c9d1d9">
    <!-- 头部 -->
    <div class="flex items-start justify-between gap-4 flex-wrap">
      <div>
        <h1 class="text-lg font-semibold text-white">切换编排</h1>
        <p class="text-[11px] text-gray-500 mt-1 leading-relaxed max-w-3xl">
          主从切换与 MGR 主节点转移的<b class="text-gray-400">受控执行入口</b>：
          先预检（只读，逐项读实时状态）→ 二次确认 → 分步执行并逐步留痕 → 事后校验。
          目标一旦被提升，自动回滚会双写，因此<b class="text-gray-400">此后只给人工处置清单</b>。
        </p>
      </div>
      <div class="flex items-center gap-2">
        <button class="px-3 py-1.5 text-xs rounded-lg transition"
          style="background:rgba(255,255,255,0.05); color:#c9d1d9; border:1px solid rgba(255,255,255,0.1)"
          :disabled="loading" @click="load(true)">
          {{ loading ? '探测中…' : '重新探测' }}
        </button>
        <button class="px-3 py-1.5 text-xs rounded-lg transition"
          style="background:rgba(255,255,255,0.05); color:#8b949e; border:1px solid rgba(255,255,255,0.1)"
          :disabled="syncing" @click="syncTopology" title="按实时状态校正拓扑：缺的补、错的改、主节点残留的反向关系清掉">
          {{ syncing ? '校正中…' : '校正拓扑' }}
        </button>
      </div>
    </div>

    <p v-if="error" class="text-[11px] rounded-lg px-3 py-2"
      style="background:rgba(248,81,73,0.08); border:1px solid rgba(248,81,73,0.25); color:#f85149">
      {{ error }}
    </p>
    <p v-if="notice" class="text-[11px] rounded-lg px-3 py-2"
      style="background:rgba(63,185,80,0.08); border:1px solid rgba(63,185,80,0.25); color:#3fb950">
      {{ notice }}
    </p>

    <!-- 组卡片 -->
    <div v-if="groups.length" class="grid grid-cols-1 xl:grid-cols-2 gap-3">
      <div v-for="g in groups" :key="g.key" class="rounded-xl px-4 py-3"
        style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
        <div class="flex items-start gap-2 flex-wrap">
          <span class="text-[10px] px-1.5 py-0.5 rounded shrink-0"
            :style="g.action === 'mgr_set_primary'
              ? 'color:#a371f7; background:rgba(163,113,247,0.12); border:1px solid rgba(163,113,247,0.3)'
              : 'color:#39c5cf; background:rgba(57,197,207,0.12); border:1px solid rgba(57,197,207,0.3)'">
            {{ g.action_label }}
          </span>
          <span class="text-xs font-medium text-gray-200">{{ g.title }}</span>
          <span class="flex-1"></span>
          <span v-if="!g.topology_registered" class="text-[10px] text-gray-600">拓扑未登记</span>
        </div>

        <div class="mt-2 flex items-center gap-2 flex-wrap">
          <span class="text-[11px] text-gray-500">当前主</span>
          <span class="text-[11px] font-medium" style="color:#3fb950">
            {{ g.primary?.name || '未识别' }}
          </span>
          <span class="text-[11px] text-gray-600 font-mono">
            {{ g.primary?.host }}:{{ g.primary?.port }}
          </span>
        </div>

        <div class="mt-2 space-y-1">
          <div v-for="(m, mi) in g.members" :key="`${g.key}-${m.member_id || m.instance_id || mi}`"
            class="flex items-center gap-2 text-[11px] rounded px-2 py-1"
            style="background:rgba(255,255,255,0.02)">
            <span class="w-1.5 h-1.5 rounded-full shrink-0"
              :style="`background:${m.state === 'ONLINE' || m.role === 'primary' ? '#3fb950' : (m.state === 'DEGRADED' ? '#d29922' : '#f85149')}`"></span>
            <span class="text-gray-300">{{ m.name }}</span>
            <span class="text-gray-600 font-mono">{{ m.port }}</span>
            <span class="text-[10px] px-1 rounded"
              :style="isPrimary(m, g)
                ? 'color:#3fb950; background:rgba(63,185,80,0.12)'
                : 'color:#8b949e; background:rgba(139,148,158,0.12)'">
              {{ isPrimary(m, g) ? 'PRIMARY' : (m.role || 'SECONDARY') }}
            </span>
            <span class="flex-1"></span>
            <span v-if="m.delay_sec !== undefined && m.delay_sec !== null"
              class="text-gray-600">延迟 {{ m.delay_sec }}s</span>
          </div>
        </div>

        <div class="mt-3 flex items-center gap-2">
          <button class="px-3 py-1 text-[11px] rounded-lg font-medium transition disabled:opacity-40"
            style="background:rgba(30,144,255,0.16); color:#58a6ff; border:1px solid rgba(30,144,255,0.3)"
            :disabled="!g.switchable" @click="openGroup(g)">
            发起切换
          </button>
          <span v-if="!g.switchable" class="text-[11px]" style="color:#d29922">{{ g.reason }}</span>
          <span v-else class="text-[11px] text-gray-600">
            {{ g.gtid === false ? '位点式复制' : (g.action === 'mgr_set_primary' ? '单主组复制' : 'GTID 复制') }}
          </span>
        </div>
      </div>
    </div>

    <div v-else-if="!loading" class="rounded-xl px-4 py-6 text-center text-xs text-gray-500"
      style="background:rgba(255,255,255,0.02); border:1px dashed rgba(255,255,255,0.08)">
      没有发现可切换的组。需要至少一个 MySQL 实例处于「主从」或「MGR 成员」关系，且在本平台登记过。
    </div>

    <p v-if="warnings.length" class="text-[11px] text-gray-600">
      探测告警：{{ warnings.join('；') }}
    </p>

    <!-- 切换面板 -->
    <div v-if="selected" class="rounded-xl px-4 py-3 space-y-3"
      style="background:rgba(30,144,255,0.04); border:1px solid rgba(30,144,255,0.22)">
      <div class="flex items-center gap-2 flex-wrap">
        <span class="text-xs font-medium text-white">{{ selected.title }}</span>
        <span class="text-[11px] text-gray-500">{{ selected.action_label }}</span>
        <span class="flex-1"></span>
        <button class="text-[11px] text-gray-500 hover:text-gray-300" @click="closeGroup">关闭</button>
      </div>

      <!-- 目标选择 -->
      <div class="flex items-center gap-2 flex-wrap">
        <span class="text-[11px] text-gray-500">提升目标</span>
        <select v-model="targetId" @change="resetResult"
          class="text-[11px] px-2 py-1 rounded outline-none"
          style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9">
          <option :value="null">请选择</option>
          <option v-for="m in switchTargets" :key="String(m.instance_id)" :value="m.instance_id">
            {{ m.name }}（{{ m.host }}:{{ m.port }}）
          </option>
        </select>

        <button class="px-3 py-1 text-[11px] rounded-lg transition disabled:opacity-40"
          style="background:rgba(255,255,255,0.06); color:#c9d1d9; border:1px solid rgba(255,255,255,0.12)"
          :disabled="!targetId || prechecking" @click="runPrecheck">
          {{ prechecking ? '预检中…' : '执行预检' }}
        </button>

        <span class="text-[11px] text-gray-600">预检只读，不会改动任何状态</span>
      </div>

      <!-- 高级：改挂地址 -->
      <details v-if="selected.action === 'mysql_switchover'" class="text-[11px]">
        <summary class="cursor-pointer text-gray-500 hover:text-gray-300">高级：源端改挂地址（默认自动推断）</summary>
        <div class="mt-2 flex items-center gap-2 flex-wrap">
          <input v-model="replHost" placeholder="留空=自动（源端已观测到的从库地址）"
            class="px-2 py-1 rounded outline-none w-64"
            style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
          <input v-model="replPort" placeholder="端口" type="number"
            class="px-2 py-1 rounded outline-none w-24"
            style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
          <span class="text-gray-600">
            容器 / 云上 NAT 环境里，实例登记地址往往只是运维访问路径，数据库之间连不通
          </span>
        </div>
      </details>

      <!-- 预检结果 -->
      <div v-if="precheck" class="space-y-2">
        <div class="flex items-center gap-2 flex-wrap">
          <span class="text-[11px] px-2 py-0.5 rounded"
            :style="`color:${LEVEL_STYLE[precheck.level].fg}; background:${LEVEL_STYLE[precheck.level].bg}; border:1px solid ${LEVEL_STYLE[precheck.level].border}`">
            预检结论：{{ LEVEL_STYLE[precheck.level].label }}
          </span>
          <span class="text-[11px] text-gray-500">
            {{ precheck.items.filter(i => i.level === 'ok').length }} 项通过 ·
            {{ precheck.items.filter(i => i.level === 'warn').length }} 项警告 ·
            {{ precheck.items.filter(i => i.level === 'block').length }} 项阻断
          </span>
          <span v-if="precheck.replication_endpoint" class="text-[11px] text-gray-600 font-mono">
            改挂地址 {{ precheck.replication_endpoint.host }}:{{ precheck.replication_endpoint.port }}
            （{{ endpointLabel(precheck.replication_endpoint.source) }}）
          </span>
        </div>

        <div class="grid grid-cols-1 md:grid-cols-2 gap-1.5">
          <div v-for="it in precheck.items" :key="it.key" class="rounded-lg px-2.5 py-1.5"
            :style="`background:${LEVEL_STYLE[it.level].bg}; border:1px solid ${LEVEL_STYLE[it.level].border}`">
            <div class="flex items-start gap-2">
              <span class="text-[10px] shrink-0 mt-0.5 font-medium"
                :style="`color:${LEVEL_STYLE[it.level].fg}`">{{ LEVEL_STYLE[it.level].label }}</span>
              <div class="min-w-0">
                <div class="text-[11px] text-gray-200 leading-snug">{{ it.title }}</div>
                <div v-if="it.detail" class="text-[10px] text-gray-500 leading-snug mt-0.5 break-words">
                  {{ it.detail }}
                </div>
              </div>
            </div>
          </div>
        </div>

        <p v-for="(n, i) in precheck.notes" :key="`note-${i}`" class="text-[11px] text-gray-500">
          · {{ n }}
        </p>

        <!-- 执行计划 -->
        <div class="rounded-lg px-3 py-2" style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.06)">
          <div class="text-[11px] text-gray-400 mb-1">执行计划（{{ precheck.plan.length }} 步）</div>
          <div class="flex items-center gap-1 flex-wrap">
            <template v-for="(p, i) in precheck.plan" :key="p.key">
              <span class="text-[10px] px-1.5 py-0.5 rounded"
                :style="p.irreversible
                  ? 'color:#d29922; background:rgba(210,153,34,0.12); border:1px solid rgba(210,153,34,0.3)'
                  : 'color:#8b949e; background:rgba(139,148,158,0.1); border:1px solid rgba(139,148,158,0.22)'">
                {{ i + 1 }}. {{ p.title }}{{ p.irreversible ? '（不可逆）' : '' }}
              </span>
              <span v-if="i < precheck.plan.length - 1" class="text-gray-700">→</span>
            </template>
          </div>
        </div>

        <!-- 二次确认 -->
        <div v-if="!task" class="rounded-lg px-3 py-2.5"
          style="background:rgba(210,153,34,0.06); border:1px solid rgba(210,153,34,0.28)">
          <div class="text-[11px] text-gray-300 leading-relaxed">
            将把 <b style="color:#3fb950">{{ selected.primary?.name }}</b> 的写入角色交给
            <b style="color:#58a6ff">{{ targetName }}</b>。
            <template v-if="selected.action === 'mysql_switchover'">
              执行期间源端会先停写，业务写入会有秒级阻塞。
            </template>
            <template v-else>
              MGR 由组复制自行完成选举，应用需重连到新的可写节点。
            </template>
          </div>
          <div class="mt-2 flex items-center gap-2 flex-wrap">
            <input v-model="confirmText" placeholder="输入 SWITCH 确认"
              class="px-2 py-1 rounded outline-none text-[11px] w-40 font-mono"
              style="background:rgba(0,0,0,0.25); border:1px solid rgba(255,255,255,0.12); color:#c9d1d9" />
            <button class="px-3 py-1 text-[11px] rounded-lg font-medium transition disabled:opacity-40"
              style="background:rgba(248,81,73,0.16); color:#f85149; border:1px solid rgba(248,81,73,0.35)"
              :disabled="precheck.level === 'block' || confirmText.trim().toUpperCase() !== 'SWITCH' || submitting"
              @click="execute">
              {{ submitting ? '提交中…' : '执行切换' }}
            </button>
            <span v-if="precheck.level === 'block'" class="text-[11px]" style="color:#f85149">
              存在阻断项，服务端也会拒绝执行
            </span>
          </div>
        </div>
      </div>

      <!-- 执行结果 -->
      <div v-if="task" class="space-y-2">
        <div class="flex items-center gap-2 flex-wrap">
          <span class="text-[11px] font-mono text-gray-400">{{ task.task_no }}</span>
          <span class="text-[10px] px-1.5 py-0.5 rounded"
            :style="`color:${statusStyle(task.status).fg}; background:${statusStyle(task.status).bg}; border:1px solid ${statusStyle(task.status).border}`">
            {{ statusStyle(task.status).label }}
          </span>
          <span v-if="task.phase" class="text-[11px] text-gray-500">当前步骤 {{ task.phase }}</span>
          <span class="flex-1"></span>
          <button v-if="task.rollback_allowed" class="px-2.5 py-1 text-[11px] rounded-lg"
            style="background:rgba(210,153,34,0.14); color:#d29922; border:1px solid rgba(210,153,34,0.34)"
            @click="doRollback">
            回滚
          </button>
        </div>

        <div class="space-y-1">
          <div v-for="s in task.steps" :key="s.key" class="flex items-start gap-2 rounded px-2 py-1"
            :style="s.status === 'failed'
              ? 'background:rgba(248,81,73,0.08); border:1px solid rgba(248,81,73,0.22)'
              : 'background:rgba(255,255,255,0.02)'">
            <span class="w-1.5 h-1.5 rounded-full mt-1.5 shrink-0"
              :style="`background:${s.status === 'done' ? '#3fb950' : (s.status === 'failed' ? '#f85149' : '#58a6ff')}`"></span>
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-2 flex-wrap">
                <span class="text-[11px] text-gray-200">{{ s.title }}</span>
                <span v-if="s.elapsed_ms !== undefined" class="text-[10px] text-gray-600">{{ s.elapsed_ms }}ms</span>
              </div>
              <div v-if="s.detail" class="text-[10px] text-gray-500 break-words leading-snug">{{ s.detail }}</div>
              <div v-if="s.sql && s.sql.length" class="text-[10px] text-gray-600 font-mono mt-0.5 break-all">
                {{ s.sql.join(' ; ') }}
              </div>
            </div>
          </div>
        </div>

        <div v-if="task.verify" class="rounded-lg px-3 py-2"
          :style="task.verify.ok
            ? 'background:rgba(63,185,80,0.07); border:1px solid rgba(63,185,80,0.25)'
            : 'background:rgba(248,81,73,0.07); border:1px solid rgba(248,81,73,0.25)'">
          <div class="text-[11px]" :style="`color:${task.verify.ok ? '#3fb950' : '#f85149'}`">
            事后校验：{{ task.verify.summary }}
          </div>
        </div>

        <div v-if="task.error" class="rounded-lg px-3 py-2 text-[11px] leading-relaxed"
          style="background:rgba(248,81,73,0.07); border:1px solid rgba(248,81,73,0.25); color:#f85149">
          {{ task.error }}
        </div>

        <div v-if="!task.rollback_allowed && (task.status === 'failed' || task.status === 'succeeded')"
          class="text-[11px] text-gray-600">
          回滚门禁：{{ task.rollback_reason }}
        </div>

        <div class="flex items-center gap-2">
          <button class="px-3 py-1 text-[11px] rounded-lg"
            style="background:rgba(255,255,255,0.05); color:#c9d1d9; border:1px solid rgba(255,255,255,0.1)"
            @click="resetResult">
            再切一次
          </button>
          <button class="px-3 py-1 text-[11px] rounded-lg"
            style="background:rgba(255,255,255,0.05); color:#8b949e; border:1px solid rgba(255,255,255,0.1)"
            @click="load(true)">
            刷新组状态
          </button>
        </div>
      </div>
    </div>

    <!-- 历史任务 -->
    <div class="rounded-xl px-4 py-3"
      style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
      <div class="flex items-center gap-2 mb-2">
        <span class="text-[11px] text-gray-400">最近切换任务</span>
        <span class="flex-1"></span>
        <span class="text-[11px] text-gray-700">共 {{ history.length }} 条</span>
      </div>
      <div v-if="!history.length" class="text-[11px] text-gray-600 py-2">暂无记录</div>
      <div v-else class="space-y-1">
        <div v-for="t in history" :key="t.id" class="flex items-center gap-2 text-[11px] rounded px-2 py-1.5 cursor-pointer hover:bg-white/[0.03]"
          @click="openTask(t)">
          <span class="font-mono text-gray-500 shrink-0">{{ t.task_no }}</span>
          <span class="text-[10px] px-1.5 py-0.5 rounded shrink-0"
            :style="`color:${statusStyle(t.status).fg}; background:${statusStyle(t.status).bg}; border:1px solid ${statusStyle(t.status).border}`">
            {{ statusStyle(t.status).label }}
          </span>
          <span class="text-gray-300 truncate">
            {{ t.source_instance_name }} → {{ t.target_instance_name }}
          </span>
          <span class="text-gray-600 shrink-0">{{ t.action_label }}</span>
          <span class="flex-1"></span>
          <span class="text-gray-600 shrink-0">{{ t.created_at }}</span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import {
  LEVEL_STYLE,
  statusStyle,
  switchoverApi,
  type GroupMember,
  type PrecheckResult,
  type ReplicationEndpoint,
  type SwitchoverGroup,
  type SwitchoverTask,
} from '../../api/switchover'

const groups = ref<SwitchoverGroup[]>([])
const warnings = ref<string[]>([])
const loading = ref(false)
const syncing = ref(false)
const error = ref('')
const notice = ref('')

const selected = ref<SwitchoverGroup | null>(null)
const targetId = ref<number | null>(null)
const replHost = ref('')
const replPort = ref<number | string>('')

const precheck = ref<PrecheckResult | null>(null)
const prechecking = ref(false)
const submitting = ref(false)
const confirmText = ref('')
const task = ref<SwitchoverTask | null>(null)
const history = ref<SwitchoverTask[]>([])

let timer: number | null = null

const switchTargets = computed<GroupMember[]>(() => {
  const g = selected.value
  if (!g) return []
  const primaryId = g.primary?.instance_id
  return g.members.filter((m) => m.instance_id && m.instance_id !== primaryId)
})

const targetName = computed(() => {
  const m = switchTargets.value.find((x) => x.instance_id === targetId.value)
  return m?.name || '（未选择）'
})

function isPrimary(m: GroupMember, g: SwitchoverGroup) {
  if (g.action === 'mgr_set_primary') return (m.role || '').toUpperCase() === 'PRIMARY'
  return m.instance_id === g.primary?.instance_id
}

function endpointLabel(source: ReplicationEndpoint['source']) {
  return source === 'manual' ? '手工指定' : source === 'observed' ? '源端观测' : '登记地址'
}

async function load(force = false) {
  loading.value = true
  error.value = ''
  try {
    const res = await switchoverApi.candidates(force)
    groups.value = res.groups || []
    warnings.value = res.warnings || []
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '探测失败'
  } finally {
    loading.value = false
  }
  await loadHistory()
}

async function loadHistory() {
  try {
    const res = await switchoverApi.tasks(20)
    history.value = res.items || []
  } catch {
    /* 历史列表失败不影响主流程 */
  }
}

function openGroup(g: SwitchoverGroup) {
  selected.value = g
  const first = g.members.find((m) => m.instance_id && m.instance_id !== g.primary?.instance_id)
  targetId.value = first?.instance_id ?? null
  replHost.value = ''
  replPort.value = ''
  resetResult()
}

function closeGroup() {
  selected.value = null
  resetResult()
  stopPolling()
}

function resetResult() {
  precheck.value = null
  task.value = null
  confirmText.value = ''
  error.value = ''
  notice.value = ''
}

async function runPrecheck() {
  const group = selected.value
  const sourceId = group?.primary?.instance_id
  if (!group || !sourceId || !targetId.value) {
    error.value = '源实例未在本平台登记或未选择目标，无法预检'
    return
  }
  prechecking.value = true
  error.value = ''
  try {
    precheck.value = await switchoverApi.precheck({
      source_instance_id: sourceId,
      target_instance_id: targetId.value,
      action: group.action,
      replication_host: replHost.value || null,
      replication_port: replPort.value === '' ? null : Number(replPort.value),
    })
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '预检失败'
  } finally {
    prechecking.value = false
  }
}

async function execute() {
  const group = selected.value
  const sourceId = group?.primary?.instance_id
  if (!group || !sourceId || !targetId.value) return
  submitting.value = true
  error.value = ''
  try {
    const created = await switchoverApi.createTask({
      source_instance_id: sourceId,
      target_instance_id: targetId.value,
      action: group.action,
      replication_host: replHost.value || null,
      replication_port: replPort.value === '' ? null : Number(replPort.value),
      confirm: confirmText.value.trim().toUpperCase(),
    })
    await pollTask(created.id)
    startPolling(created.id)
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '提交失败'
  } finally {
    submitting.value = false
  }
}

async function pollTask(id: number) {
  try {
    task.value = await switchoverApi.task(id)
    if (['succeeded', 'failed', 'rolled_back', 'manual_required'].includes(task.value.status)) {
      stopPolling()
      await loadHistory()
      // 切换成功后组状态已变，刷新卡片
      if (task.value.status === 'succeeded') await load(true)
    }
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '读取任务失败'
  }
}

function startPolling(id: number) {
  stopPolling()
  timer = window.setInterval(() => pollTask(id), 1200)
}

function stopPolling() {
  if (timer !== null) {
    window.clearInterval(timer)
    timer = null
  }
}

async function doRollback() {
  if (!task.value) return
  const ok = window.confirm('回滚会解除源端只读并恢复原复制关系。确认执行？')
  if (!ok) return
  try {
    const res = await switchoverApi.rollback(task.value.id, 'ROLLBACK')
    notice.value = res.detail
    await pollTask(task.value.id)
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '回滚失败'
  }
}

async function syncTopology() {
  syncing.value = true
  error.value = ''
  notice.value = ''
  try {
    const res = await switchoverApi.syncTopology()
    const parts = [`新增 ${res.created} 条`, `修正 ${res.updated} 条`, `清除反向 ${res.removed} 条`, `无变化 ${res.unchanged} 条`]
    notice.value = `拓扑校正完成：${parts.join('，')}（共 ${res.groups} 个组）`
    await load(true)
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '补登记失败'
  } finally {
    syncing.value = false
  }
}

function openTask(t: SwitchoverTask) {
  const g = groups.value.find(
    (x) => x.primary?.instance_id === t.source_instance_id && x.action === t.action,
  )
  if (g) {
    selected.value = g
  } else if (t.precheck?.source) {
    // 切换成功后主从角色已互换，原来的组可能匹配不上了；
    // 用任务快照里记录的源/目标拼一个只读的「历史组」，保证详情仍可查看。
    selected.value = {
      key: `history:${t.id}`,
      action: t.action,
      action_label: t.action_label,
      title: `${t.source_instance_name} → ${t.target_instance_name}`,
      primary: t.precheck.source,
      members: t.precheck.target ? [t.precheck.target] : [],
      switchable: false,
      reason: '历史任务，组状态已变化',
      topology_registered: true,
    }
  } else {
    selected.value = null
    return
  }
  targetId.value = t.target_instance_id
  precheck.value = t.precheck
  task.value = t
  if (t.status === 'running') startPolling(t.id)
}

onMounted(() => load(false))
onUnmounted(stopPolling)
</script>
