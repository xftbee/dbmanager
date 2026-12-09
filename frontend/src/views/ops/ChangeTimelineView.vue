<template>
  <div class="p-5 space-y-4" style="color:#c9d1d9">
    <!-- 头部 -->
    <div class="flex items-start justify-between gap-4 flex-wrap">
      <div>
        <h1 class="text-lg font-semibold text-white">变更时间轴</h1>
        <p class="text-[11px] text-gray-500 mt-1 leading-relaxed max-w-3xl">
          排查故障时先看这里：告警时刻之前，有没有人动过东西。
          工单执行 / 处置动作 / 备份恢复 / 参数变更由平台自动埋点；
          <b class="text-gray-400">平台外动作（发版、扩容、手工切换）必须人工登记</b>，否则 RCA 只能看到一半事实。
        </p>
      </div>
      <div class="flex items-center gap-2">
        <button class="px-3 py-1.5 text-xs rounded-lg transition"
          style="background:rgba(255,255,255,0.05); color:#c9d1d9; border:1px solid rgba(255,255,255,0.1)"
          :disabled="loading" @click="load(true)">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
        <button class="px-3 py-1.5 text-xs rounded-lg font-medium transition"
          style="background:rgba(30,144,255,0.16); color:#58a6ff; border:1px solid rgba(30,144,255,0.3)"
          @click="openCreate">
          + 登记变更
        </button>
      </div>
    </div>

    <!-- 最近一次变更：值班人最想第一时间知道「刚才是不是有人动过」 -->
    <div v-if="latest" class="rounded-lg px-3 py-2 flex items-center gap-2 flex-wrap"
      style="background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.07)">
      <span class="text-[11px] text-gray-500">最近一次变更</span>
      <span class="text-[11px] font-medium" :style="`color:${sourceColor(latest.source).fg}`">
        {{ latest.source_label }}
      </span>
      <span class="text-[11px] text-gray-300">{{ latest.title }}</span>
      <span class="text-[11px] text-gray-600">·</span>
      <span class="text-[11px] text-gray-500">{{ agoText(latest.occurred_at) }}</span>
      <span class="text-[11px] text-gray-600">·</span>
      <span class="text-[11px] text-gray-500">{{ latest.instance_name || '平台级' }}</span>
      <span v-if="latest.related_alert_count"
        class="text-[11px] px-1.5 py-0.5 rounded"
        :title="relatedTitle(latest)"
        style="color:#f0883e; background:rgba(240,136,62,0.12); border:1px solid rgba(240,136,62,0.28)">
        其后 {{ alertWindow }} 分钟 {{ latest.related_alert_count }} 条告警
      </span>
    </div>

    <!-- 筛选 -->
    <div class="flex items-center gap-2 flex-wrap rounded-xl px-3 py-2"
      style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
      <div class="flex rounded-lg overflow-hidden" style="border:1px solid rgba(255,255,255,0.1)">
        <button v-for="w in windows" :key="w.value"
          class="px-2.5 py-1 text-[11px] transition"
          :style="hours === w.value
            ? 'background:rgba(30,144,255,0.18); color:#58a6ff'
            : 'color:#8b949e'"
          @click="setWindow(w.value)">
          {{ w.label }}
        </button>
      </div>

      <select v-model="instanceId" @change="load(true)"
        class="text-[11px] px-2 py-1 rounded outline-none max-w-[200px]"
        style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9">
        <option :value="null">全部实例（含平台级）</option>
        <option v-for="i in instances" :key="i.id" :value="i.id">
          {{ i.name }}（{{ i.db_type }}:{{ i.port }}）
        </option>
      </select>

      <select v-model="source" @change="load(true)"
        class="text-[11px] px-2 py-1 rounded outline-none"
        style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9">
        <option value="">全部来源</option>
        <option v-for="s in sourceOptions" :key="s.value" :value="s.value">{{ s.label }}</option>
      </select>

      <span class="text-[11px] text-gray-600">
        共 {{ total }} 条<span v-if="events.length < total"> · 已加载 {{ events.length }}</span>
      </span>

      <!-- 叠加告警：默认开。关掉是给「只想确认有没有人动过东西」的人用的 -->
      <label class="flex items-center gap-1.5 text-[11px] text-gray-400 cursor-pointer select-none">
        <input type="checkbox" v-model="showAlerts" @change="load(true)" class="cursor-pointer" />
        叠加告警<span v-if="showAlerts" class="text-gray-600">（{{ alerts.length }}）</span>
      </label>

      <span class="flex-1"></span>
      <span v-if="alertsTruncated" class="text-[11px]" style="color:#d29922">
        告警已截断至最近 500 条，关联数可能偏小
      </span>
      <span class="text-[11px] text-gray-700">
        窗口口径：近 {{ hours }} 小时（滑动窗口，不是自然日）
      </span>
    </div>

    <p v-if="error" class="text-[11px] rounded-lg px-3 py-2"
      style="background:rgba(248,81,73,0.08); border:1px solid rgba(248,81,73,0.25); color:#f85149">
      {{ error }}
    </p>

    <!-- 时间轴：变更与告警叠在同一条线上，谁先谁后不用在脑子里对齐 -->
    <div v-if="timeline.length" class="rounded-xl px-4 py-3"
      style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
      <!-- 只有告警、没有变更：最容易被误读成「这段时间没人动过东西」 -->
      <p v-if="!events.length" class="text-[11px] rounded-lg px-3 py-2 mb-2"
        style="background:rgba(240,136,62,0.08); border:1px solid rgba(240,136,62,0.25); color:#f0883e">
        这段时间没有任何变更记录，只有告警。平台上没有记录，不等于没人动过东西 ——
        发版、扩容、配置中心改参、手工切换都不经本系统，需要手动「登记变更」。
      </p>
      <div v-for="group in groups" :key="group.key">
        <!-- 日期分隔：只做视觉分组，不加额外查询（后端按 occurred_at 倒序返回） -->
        <div class="flex items-center gap-2 mb-2 mt-1">
          <span class="text-[11px] font-medium text-gray-400">{{ group.label }}</span>
          <span class="text-[11px] text-gray-700">
            {{ group.changes }} 条变更<template v-if="showAlerts && group.alerts"> · {{ group.alerts }} 条告警</template>
          </span>
          <span class="flex-1 h-px" style="background:rgba(255,255,255,0.06)"></span>
        </div>

        <div v-for="it in group.items" :key="it.key" class="flex gap-3">
          <div class="w-11 shrink-0 text-right text-[11px] text-gray-500 pt-1 font-mono">
            {{ hhmm(it.at) }}
          </div>

          <div class="shrink-0 flex flex-col items-center" style="width:10px">
            <span v-if="it.kind === 'change'" class="w-2 h-2 rounded-full mt-1.5 shrink-0"
              :style="`background:${sourceColor(it.change?.source || 'manual').fg}`"></span>
            <span v-else class="mt-1.5 shrink-0"
              :style="`width:7px;height:7px;transform:rotate(45deg);background:${alertLevelColor(it.alert?.level || 'warning')}`"></span>
            <span v-if="!it.last" class="w-px flex-1"
              style="background:rgba(255,255,255,0.07)"></span>
          </div>

          <div class="flex-1 min-w-0 pb-3">
            <!-- 变更 -->
            <div v-if="it.kind === 'change' && it.change" class="rounded-lg px-3 py-2"
              style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.06)">
              <div class="flex items-start gap-2 flex-wrap">
                <span class="text-[10px] px-1.5 py-0.5 rounded shrink-0"
                  :style="`color:${sourceColor(it.change.source).fg}; background:${sourceColor(it.change.source).bg}; border:1px solid ${sourceColor(it.change.source).border}`">
                  {{ it.change.source_label }}
                </span>
                <span class="text-xs text-gray-200 leading-relaxed">{{ it.change.title }}</span>
                <span class="flex-1"></span>
                <button v-if="it.change.detail" class="text-[11px] text-gray-500 hover:text-gray-300 shrink-0"
                  @click="toggle(it.change.id)">
                  {{ expanded.has(it.change.id) ? '收起明细' : '明细' }}
                </button>
              </div>

              <div class="mt-1 text-[11px] text-gray-600 flex items-center gap-1.5 flex-wrap">
                <span>{{ it.change.instance_name || '平台级变更' }}</span>
                <span class="text-gray-700">·</span>
                <span>{{ it.change.operator_name || '系统' }}</span>
                <template v-if="it.change.trace_id">
                  <span class="text-gray-700">·</span>
                  <span class="font-mono text-gray-700">trace {{ it.change.trace_id }}</span>
                </template>
                <!-- 因果提示：只说「其后有告警」，不说「就是它导致的」 -->
                <span v-if="it.change.related_alert_count"
                  class="px-1.5 py-0.5 rounded cursor-help"
                  :title="relatedTitle(it.change)"
                  style="color:#f0883e; background:rgba(240,136,62,0.12); border:1px solid rgba(240,136,62,0.28)">
                  其后 {{ alertWindow }} 分钟 {{ it.change.related_alert_count }} 条告警
                </span>
              </div>

              <div v-if="expanded.has(it.change.id)" class="mt-2 rounded px-2 py-1.5 font-mono text-[11px] space-y-0.5"
                style="background:rgba(0,0,0,0.25); border:1px solid rgba(255,255,255,0.05)">
                <div v-for="row in detailRows(it.change.detail)" :key="row.k" class="flex gap-2">
                  <span class="text-gray-600 shrink-0">{{ row.k }}</span>
                  <span class="text-gray-400 break-all">{{ row.v }}</span>
                </div>
              </div>
            </div>

            <!-- 告警：紧凑一行，不抢变更的视觉重量，但要一眼看得出级别 -->
            <div v-else-if="it.alert" class="rounded-lg px-3 py-1.5"
              :style="`background:${alertLevelColor(it.alert.level)}12; border:1px solid ${alertLevelColor(it.alert.level)}38; border-left-width:2px`">
              <div class="flex items-start gap-2 flex-wrap">
                <span class="text-[10px] px-1 py-0.5 rounded shrink-0"
                  :style="`color:${alertLevelColor(it.alert.level)}; background:${alertLevelColor(it.alert.level)}1f`">
                  告警 · {{ ALERT_LEVEL_LABELS[it.alert.level] || it.alert.level }}
                </span>
                <span class="text-[11px] text-gray-300 leading-relaxed">{{ it.alert.message || it.alert.metric }}</span>
                <span class="flex-1"></span>
                <span class="text-[10px] text-gray-600 shrink-0">{{ it.alert.instance_name || '实例 ' + it.alert.instance_id }}</span>
              </div>
              <div class="mt-0.5 text-[10px] text-gray-600 font-mono">
                {{ it.alert.metric }} · {{ it.alert.status }}<template v-if="it.alert.source !== 'rule'"> · {{ it.alert.source }}</template>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div v-if="events.length < total" class="text-center pt-1">
        <button class="px-3 py-1.5 text-[11px] rounded-lg transition"
          style="background:rgba(255,255,255,0.05); color:#c9d1d9; border:1px solid rgba(255,255,255,0.1)"
          :disabled="loading" @click="loadMore">
          {{ loading ? '加载中…' : `加载更多（还有 ${total - events.length} 条）` }}
        </button>
      </div>
    </div>

    <!-- 空态：区分「这段没变更」和「筛太窄」，两者要给不同建议 -->
    <div v-else-if="!loading" class="rounded-xl px-4 py-8 text-center"
      style="background:rgba(255,255,255,0.02); border:1px solid rgba(255,255,255,0.07)">
      <p class="text-xs text-gray-400">
        {{ hasFilter ? '当前筛选条件下没有变更记录' : `近 ${hours} 小时没有任何变更记录` }}
      </p>
      <p class="text-[11px] text-gray-600 mt-1.5 leading-relaxed">
        <template v-if="hasFilter">把时间窗放长，或清空实例 / 来源筛选再试。</template>
        <template v-else>
          平台只自动记录经过本系统的动作。发版、扩容、配置中心改参、手工主从切换这类
          不经平台的操作，需要点右上角「登记变更」，否则故障复盘时这段事实是缺失的。
        </template>
      </p>
      <p v-if="showAlerts && alerts.length" class="text-[11px] mt-2" style="color:#f0883e">
        但同窗口内有 {{ alerts.length }} 条告警 —— 变更记录缺失，不代表没发生事情。
      </p>
    </div>

    <!-- 登记变更 -->
    <div v-if="createOpen" class="fixed inset-0 z-50 flex items-center justify-center"
      style="background:rgba(0,0,0,0.6)" @click.self="createOpen = false">
      <div class="w-[560px] max-w-[92vw] rounded-xl overflow-hidden"
        style="background:#161b22; border:1px solid rgba(255,255,255,0.1)">
        <div class="px-4 py-3 flex items-center justify-between"
          style="border-bottom:1px solid rgba(255,255,255,0.07)">
          <div>
            <h2 class="text-sm font-semibold text-white">登记一条变更</h2>
            <p class="text-[11px] text-gray-600 mt-0.5">
              只登记平台外的动作。工单、处置、备份已有自动埋点，再手工登记会造成重复计数。
            </p>
          </div>
          <button class="text-gray-500 hover:text-gray-300 text-lg leading-none" @click="createOpen = false">×</button>
        </div>

        <div class="px-4 py-3 space-y-3">
          <div>
            <label class="text-[11px] text-gray-500 block mb-1">变更内容 *</label>
            <input v-model="form.title" maxlength="200" placeholder="例：用户中心 v2.3 发布，连接池上限 50→200"
              class="w-full text-xs px-2.5 py-1.5 rounded outline-none"
              style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
          </div>

          <div class="grid grid-cols-2 gap-3">
            <div>
              <label class="text-[11px] text-gray-500 block mb-1">作用实例</label>
              <select v-model="form.instance_id"
                class="w-full text-xs px-2 py-1.5 rounded outline-none"
                style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9">
                <option :value="null">平台级（不绑定实例）</option>
                <option v-for="i in instances" :key="i.id" :value="i.id">{{ i.name }}</option>
              </select>
            </div>
            <div>
              <label class="text-[11px] text-gray-500 block mb-1">来源</label>
              <select v-model="form.source"
                class="w-full text-xs px-2 py-1.5 rounded outline-none"
                style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9">
                <option v-for="s in manualSources" :key="s.value" :value="s.value">{{ s.label }}</option>
              </select>
            </div>
          </div>

          <div>
            <label class="text-[11px] text-gray-500 block mb-1">
              发生时间（留空＝现在）
            </label>
            <input v-model="form.occurred_at" type="datetime-local"
              class="w-full text-xs px-2.5 py-1.5 rounded outline-none"
              style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9" />
            <p class="text-[11px] text-gray-700 mt-1">
              变更可能发生在发现之前。补录历史动作时填真实时间，否则时间轴会把因果顺序排反。
            </p>
          </div>

          <div>
            <label class="text-[11px] text-gray-500 block mb-1">明细（JSON，可选）</label>
            <textarea v-model="form.detail" rows="3" placeholder='{"旧值": "max_connections=500", "新值": "max_connections=1000"}'
              class="w-full text-[11px] font-mono px-2.5 py-1.5 rounded outline-none resize-none"
              style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1); color:#c9d1d9"></textarea>
          </div>

          <p v-if="createMsg" class="text-[11px]" :style="`color:${createOk ? '#3fb950' : '#f85149'}`">
            {{ createMsg }}
          </p>
        </div>

        <div class="px-4 py-3 flex justify-end gap-2"
          style="border-top:1px solid rgba(255,255,255,0.07)">
          <button class="px-3 py-1.5 text-xs rounded-lg"
            style="background:rgba(255,255,255,0.05); color:#c9d1d9; border:1px solid rgba(255,255,255,0.1)"
            @click="createOpen = false">取消</button>
          <button class="px-3 py-1.5 text-xs rounded-lg font-medium"
            style="background:rgba(63,185,80,0.14); color:#3fb950; border:1px solid rgba(63,185,80,0.3)"
            :disabled="creating" @click="submitCreate">
            {{ creating ? '提交中…' : '登记' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { changesApi, sourceColor, alertLevelColor, ALERT_LEVEL_LABELS } from '../../api/changes'
import type { ChangeAlert, ChangeEvent, ChangeSource, ChangeSourceOption } from '../../api/changes'
import { instanceApi } from '../../api/instance'

/**
 * 时间轴上的一个节点：变更或告警。
 *
 * 两类事件共用一条线，`at` 统一是「事件发生时间」（变更用 occurred_at，
 * 告警用 fired_at）。不用 created_at —— 补录的变更 created_at 是今天，
 * 拿它排序会把三个月前的动作画在最新位置。
 */
interface TimelineItem {
  kind: 'change' | 'alert'
  key: string
  at: string | null
  change?: ChangeEvent
  alert?: ChangeAlert
  /** 是否整条时间轴的最后一项：决定竖线是否继续往下画 */
  last: boolean
}

const windows = [
  { label: '6 小时', value: 6 },
  { label: '24 小时', value: 24 },
  { label: '3 天', value: 72 },
  { label: '7 天', value: 168 },
]

// 人工登记只开放「平台不会自动埋点」的来源。
// workflow / remediation / backup 都有系统埋点，放开会让同一次操作在时间轴上出现两次，
// 而那两次的 operator 与 detail 往往不一致 —— 排查时反而更难判断发生了什么。
const manualSources: ChangeSourceOption[] = [
  { value: 'manual', label: '人工登记' },
  { value: 'config', label: '参数变更' },
  { value: 'scale', label: '扩容调整' },
  { value: 'replication', label: '主从变更' },
]

const instances = ref<Array<{ id: number; name: string; db_type: string; port: number }>>([])
const sourceOptions = ref<ChangeSourceOption[]>([])

const hours = ref(24)
const instanceId = ref<number | null>(null)
const source = ref('')
const page = ref(1)
const pageSize = 20

const events = ref<ChangeEvent[]>([])
const alerts = ref<ChangeAlert[]>([])
const total = ref(0)
const loading = ref(false)
const error = ref('')
const expanded = ref(new Set<number>())

/** 叠加告警开关。默认开 —— 单独看变更列表，等于只看了一半事实 */
const showAlerts = ref(true)
/** 因果观察窗（分钟），与后端默认值一致；由接口回填，不在这里写死 */
const alertWindow = ref(30)
const alertsTruncated = ref(false)

/**
 * 变更与告警合并成一条时间轴。
 *
 * 直接按字符串比较 ISO 时间：后端统一返回 `YYYY-MM-DDTHH:MM:SS`（本地朴素时间），
 * 定长格式下字典序等价于时间序，不需要 new Date 解析。
 */
const timeline = computed<TimelineItem[]>(() => {
  const merged: TimelineItem[] = []
  for (const c of events.value) {
    merged.push({ kind: 'change', key: `c-${c.id}`, at: c.occurred_at, change: c, last: false })
  }
  if (showAlerts.value) {
    for (const a of alerts.value) {
      merged.push({ kind: 'alert', key: `a-${a.id}`, at: a.fired_at, alert: a, last: false })
    }
  }
  merged.sort((x, y) => (y.at || '').localeCompare(x.at || ''))
  if (merged.length) merged[merged.length - 1].last = true
  return merged
})

/**
 * 按「天」分组只做视觉分隔，不额外发请求：合并后的数组已按时间倒序，
 * 时序分组只需顺序切段。
 */
const groups = computed(() => {
  const out: Array<{
    key: string
    label: string
    changes: number
    alerts: number
    items: TimelineItem[]
  }> = []
  for (const it of timeline.value) {
    const key = dayKey(it.at)
    let g = out.find((x) => x.key === key)
    if (!g) {
      g = { key, label: dayLabel(it.at), changes: 0, alerts: 0, items: [] }
      out.push(g)
    }
    if (it.kind === 'change') g.changes += 1
    else g.alerts += 1
    g.items.push(it)
  }
  return out
})

const latest = computed(() => events.value[0] || null)
const hasFilter = computed(() => instanceId.value !== null || !!source.value)

/** 关联告警的悬浮说明：列出指标与时间，让「有没有可能是它」由人判断 */
function relatedTitle(c: ChangeEvent): string {
  if (!c.related_alerts.length) return ''
  const lines = c.related_alerts.map((a) => `${hhmm(a.fired_at)} ${a.metric}`)
  const more = c.related_alert_count > c.related_alerts.length
    ? `\n…共 ${c.related_alert_count} 条`
    : ''
  return `变更后 ${alertWindow.value} 分钟内同实例告警：\n${lines.join('\n')}${more}`
}

function dayKey(iso: string | null): string {
  if (!iso) return 'unknown'
  return iso.slice(0, 10)
}

function dayLabel(iso: string | null): string {
  if (!iso) return '时间未知'
  const d = new Date(iso)
  const today = new Date()
  const t0 = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime()
  const d0 = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  const diff = Math.round((t0 - d0) / 86400000)
  if (diff === 0) return '今天'
  if (diff === 1) return '昨天'
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日`
}

function hhmm(iso: string | null): string {
  if (!iso) return '--:--'
  const d = new Date(iso)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}`
}

function agoText(iso: string | null): string {
  if (!iso) return '时间未知'
  const diff = Date.now() - new Date(iso).getTime()
  if (diff < 0) return '未来时间（填写有误）'
  const m = Math.floor(diff / 60000)
  if (m < 1) return '刚刚'
  if (m < 60) return `${m} 分钟前`
  const h = Math.floor(m / 60)
  if (h < 24) return `${h} 小时前`
  return `${Math.floor(h / 24)} 天前`
}

function detailRows(detail: unknown): Array<{ k: string; v: string }> {
  if (detail === null || detail === undefined) return []
  if (typeof detail === 'object' && !Array.isArray(detail)) {
    return Object.entries(detail as Record<string, unknown>).map(([k, v]) => ({
      k,
      v: typeof v === 'string' ? v : JSON.stringify(v),
    }))
  }
  return [{ k: 'detail', v: typeof detail === 'string' ? detail : JSON.stringify(detail) }]
}

function toggle(id: number) {
  const next = new Set(expanded.value)
  if (next.has(id)) {
    next.delete(id)
  } else {
    next.add(id)
  }
  expanded.value = next
}

function setWindow(v: number) {
  if (hours.value === v) return
  hours.value = v
  load(true)
}

function errText(e: any): string {
  return e?.detail || e?.message || '请求失败'
}

async function load(reset = false) {
  if (reset) {
    page.value = 1
    expanded.value = new Set()
  }
  loading.value = true
  error.value = ''
  try {
    const res = await changesApi.list({
      instance_id: instanceId.value ?? undefined,
      source: source.value || undefined,
      hours: hours.value,
      page: page.value,
      page_size: pageSize,
      include_alerts: showAlerts.value,
      alert_window_minutes: alertWindow.value,
    })
    total.value = res.total
    events.value = reset ? res.items : [...events.value, ...res.items]
    // 告警随窗口一次取全（不分页）：告警本来就该整段看，翻页翻出来的「部分告警」
    // 会让关联计数看起来时多时少。后端超过 500 条会截断并置 alerts_truncated。
    alerts.value = res.alerts || []
    alertWindow.value = res.alert_window_minutes || alertWindow.value
    alertsTruncated.value = !!res.alerts_truncated
  } catch (e) {
    error.value = errText(e)
  } finally {
    loading.value = false
  }
}

function loadMore() {
  page.value += 1
  load(false)
}

/** 载入实例下拉。失败不阻断时间轴本身 —— 没有实例列表也能看全部变更 */
async function loadInstances() {
  try {
    const res = await instanceApi.list() as unknown as Array<{ id: number; name: string; db_type: string; port: number }>
    instances.value = res || []
  } catch {
    instances.value = []
  }
}

async function loadSources() {
  try {
    sourceOptions.value = await changesApi.sources()
  } catch {
    // 来源枚举拉不到就退化成「只按默认来源展示」，不弹错
    sourceOptions.value = []
  }
}

// ---------- 登记变更 ----------
const createOpen = ref(false)
const creating = ref(false)
const createMsg = ref('')
const createOk = ref(false)
const form = reactive({
  title: '',
  instance_id: null as number | null,
  source: 'manual' as ChangeSource,
  occurred_at: '',
  detail: '',
})

function openCreate() {
  createMsg.value = ''
  createOpen.value = true
}

async function submitCreate() {
  createMsg.value = ''
  if (!form.title.trim()) {
    createOk.value = false
    createMsg.value = '变更内容不能为空'
    return
  }

  let detail: Record<string, unknown> | null = null
  if (form.detail.trim()) {
    try {
      const parsed = JSON.parse(form.detail)
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
        throw new Error('must be object')
      }
      detail = parsed as Record<string, unknown>
    } catch {
      createOk.value = false
      createMsg.value = '明细必须是 JSON 对象，例如 {"旧值": "500", "新值": "1000"}'
      return
    }
  }

  creating.value = true
  try {
    await changesApi.create({
      title: form.title.trim(),
      instance_id: form.instance_id,
      source: form.source,
      detail,
      // datetime-local 给的是本地朴素时间，后端按本地朴素时间存，直接透传不用转 UTC
      occurred_at: form.occurred_at || null,
    })
    createOk.value = true
    createMsg.value = '已登记'
    form.title = ''
    form.detail = ''
    form.occurred_at = ''
    await load(true)
    setTimeout(() => { createOpen.value = false }, 600)
  } catch (e) {
    createOk.value = false
    createMsg.value = errText(e)
  } finally {
    creating.value = false
  }
}

onMounted(() => {
  loadInstances()
  loadSources()
  load(true)
})
</script>
