<template>
  <div class="h-full overflow-y-auto" style="background: #111827">
    <div class="px-5 py-4 max-w-7xl mx-auto">

      <!-- Header -->
      <div class="flex items-center justify-between mb-5">
        <div class="flex items-center gap-2">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center"
            style="background: rgba(239,68,68,0.12); border: 1px solid rgba(239,68,68,0.25)">
            <Bell class="w-4 h-4 text-red-400" />
          </div>
          <div>
            <h1 class="text-base font-bold text-white">告警管理</h1>
            <p class="text-[11px] text-gray-600">监控指标 · 触发规则 · 通知渠道</p>
          </div>
        </div>
        <div class="flex items-center gap-2">
          <button @click="loadAll" :disabled="loading"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white transition"
            style="border: 1px solid rgba(255,255,255,0.08)">
            <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
          </button>
        </div>
      </div>

      <!-- Tabs -->
      <div class="flex gap-1 mb-4">
        <button v-for="tab in tabs" :key="tab.key"
          @click="activeTab = tab.key"
          class="px-4 py-2 rounded-lg text-xs font-medium transition"
          :class="activeTab === tab.key
            ? 'bg-red-500/20 text-red-400 border border-red-500/30'
            : 'text-gray-500 hover:text-gray-300 border border-transparent hover:border-gray-700'">
          {{ tab.label }}
        </button>
      </div>

      <!-- Tab: 告警规则 -->
      <div v-if="activeTab === 'rules'">
        <div class="flex items-end gap-3 mb-4 p-4 rounded-xl"
          style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)">
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">实例筛选</label>
            <select v-model="filterInstanceId" @change="loadRules"
              class="px-3 py-2 rounded-lg text-xs text-gray-300 border"
              style="background:#1f2937; border-color:rgba(255,255,255,0.1); min-width:150px">
              <option value="">全部实例</option>
              <option v-for="inst in instances" :key="inst.id" :value="inst.id">
                {{ inst.name }}
              </option>
            </select>
          </div>
          <button @click="showRuleModal = true"
            class="flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-medium text-white"
            style="background:#ef4444">
            <Plus class="w-3.5 h-3.5" /> 新建规则
          </button>
        </div>

        <!-- Rules Table -->
        <div class="rounded-xl overflow-hidden" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)">
          <table class="w-full text-xs">
            <thead>
              <tr class="text-gray-500 border-b" style="border-color: rgba(255,255,255,0.06)">
                <th class="text-left px-4 py-3 font-medium">规则名称</th>
                <th class="text-left px-4 py-3 font-medium">实例</th>
                <th class="text-left px-4 py-3 font-medium">指标</th>
                <th class="text-left px-4 py-3 font-medium">条件</th>
                <th class="text-left px-4 py-3 font-medium">告警级别</th>
                <th class="text-left px-4 py-3 font-medium">状态</th>
                <th class="text-left px-4 py-3 font-medium">冷却时间</th>
                <th class="text-left px-4 py-3 font-medium">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="rule in rules" :key="rule.id"
                class="border-b last:border-0 text-gray-300 hover:bg-white/5"
                style="border-color: rgba(255,255,255,0.04)">
                <td class="px-4 py-3 font-medium">{{ rule.name }}</td>
                <td class="px-4 py-3">{{ rule.instance_name || rule.instance_id }}</td>
                <td class="px-4 py-3">
                  <span class="px-2 py-0.5 rounded text-white text-[10px]"
                    style="background: rgba(99,102,241,0.3)">
                    {{ metricLabels[rule.metric] || rule.metric }}
                  </span>
                </td>
                <td class="px-4 py-3 font-mono">
                  {{ operatorLabels[rule.operator] }} {{ rule.threshold }}
                </td>
                <td class="px-4 py-3">
                  <span v-if="rule.severity === 'critical'"
                    class="px-2 py-0.5 rounded text-white text-[10px] bg-red-500">严重</span>
                  <span v-else-if="rule.severity === 'warning'"
                    class="px-2 py-0.5 rounded text-white text-[10px] bg-amber-500">警告</span>
                  <span v-else
                    class="px-2 py-0.5 rounded text-white text-[10px] bg-blue-500">提示</span>
                </td>
                <td class="px-4 py-3">
                  <button @click="toggleRule(rule)"
                    class="px-2 py-0.5 rounded text-[10px] cursor-pointer transition"
                    :class="rule.enabled ? 'bg-green-500/20 text-green-400' : 'bg-gray-500/20 text-gray-400'">
                    {{ rule.enabled ? '启用' : '禁用' }}
                  </button>
                </td>
                <td class="px-4 py-3">{{ rule.cooldown_minutes }}分钟</td>
                <td class="px-4 py-3">
                  <button @click="editRule(rule)" class="text-indigo-400 hover:text-indigo-300 mr-3">编辑</button>
                  <button @click="deleteRule(rule.id)" class="text-red-400 hover:text-red-300">删除</button>
                </td>
              </tr>
              <tr v-if="rules.length === 0">
                <td colspan="8" class="px-4 py-8 text-center text-gray-500">
                  暂无告警规则，点击"新建规则"创建
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Tab: 通知渠道 -->
      <div v-if="activeTab === 'channels'">
        <div class="flex items-end gap-3 mb-4 p-4 rounded-xl"
          style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)">
          <button @click="showChannelModal = true"
            class="flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-medium text-white"
            style="background:#ef4444">
            <Plus class="w-3.5 h-3.5" /> 新建渠道
          </button>
        </div>

        <!-- Channels Table -->
        <div class="rounded-xl overflow-hidden" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)">
          <table class="w-full text-xs">
            <thead>
              <tr class="text-gray-500 border-b" style="border-color: rgba(255,255,255,0.06)">
                <th class="text-left px-4 py-3 font-medium">渠道名称</th>
                <th class="text-left px-4 py-3 font-medium">类型</th>
                <th class="text-left px-4 py-3 font-medium">配置</th>
                <th class="text-left px-4 py-3 font-medium">状态</th>
                <th class="text-left px-4 py-3 font-medium">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="ch in channels" :key="ch.id"
                class="border-b last:border-0 text-gray-300 hover:bg-white/5"
                style="border-color: rgba(255,255,255,0.04)">
                <td class="px-4 py-3 font-medium">{{ ch.name }}</td>
                <td class="px-4 py-3">
                  <span class="px-2 py-0.5 rounded text-white text-[10px]"
                    :style="channelTypeStyle(ch.channel_type)">
                    {{ channelTypeLabels[ch.channel_type] || ch.channel_type }}
                  </span>
                </td>
                <td class="px-4 py-3 font-mono text-[10px] text-gray-500 max-w-xs truncate">
                  {{ formatChannelConfig(ch) }}
                </td>
                <td class="px-4 py-3">
                  <span class="px-2 py-0.5 rounded text-[10px]"
                    :class="ch.enabled ? 'bg-green-500/20 text-green-400' : 'bg-gray-500/20 text-gray-400'">
                    {{ ch.enabled ? '启用' : '禁用' }}
                  </span>
                </td>
                <td class="px-4 py-3">
                  <button @click="deleteChannel(ch.id)" class="text-red-400 hover:text-red-300">删除</button>
                </td>
              </tr>
              <tr v-if="channels.length === 0">
                <td colspan="5" class="px-4 py-8 text-center text-gray-500">
                  暂无通知渠道，点击"新建渠道"创建
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Tab: 告警历史 -->
      <div v-if="activeTab === 'history'">
        <!-- History Table -->
        <div class="rounded-xl overflow-hidden" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)">
          <table class="w-full text-xs">
            <thead>
              <tr class="text-gray-500 border-b" style="border-color: rgba(255,255,255,0.06)">
                <th class="text-left px-4 py-3 font-medium">规则名称</th>
                <th class="text-left px-4 py-3 font-medium">实例</th>
                <th class="text-left px-4 py-3 font-medium">指标</th>
                <th class="text-left px-4 py-3 font-medium">当前值</th>
                <th class="text-left px-4 py-3 font-medium">阈值</th>
                <th class="text-left px-4 py-3 font-medium">级别</th>
                <th class="text-left px-4 py-3 font-medium">状态</th>
                <th class="text-left px-4 py-3 font-medium">触发时间</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="h in history" :key="h.id"
                class="border-b last:border-0 text-gray-300 hover:bg-white/5"
                style="border-color: rgba(255,255,255,0.04)">
                <td class="px-4 py-3 font-medium">{{ h.rule_name }}</td>
                <td class="px-4 py-3">{{ h.instance_name || h.instance_id }}</td>
                <td class="px-4 py-3">{{ metricLabels[h.metric] || h.metric }}</td>
                <td class="px-4 py-3 font-mono">{{ h.current_value }}</td>
                <td class="px-4 py-3 font-mono">{{ h.threshold }}</td>
                <td class="px-4 py-3">
                  <span v-if="h.severity === 'critical'"
                    class="px-2 py-0.5 rounded text-white text-[10px] bg-red-500">严重</span>
                  <span v-else-if="h.severity === 'warning'"
                    class="px-2 py-0.5 rounded text-white text-[10px] bg-amber-500">警告</span>
                  <span v-else
                    class="px-2 py-0.5 rounded text-white text-[10px] bg-blue-500">提示</span>
                </td>
                <td class="px-4 py-3">
                  <span class="px-2 py-0.5 rounded text-[10px]"
                    :class="h.status === 'firing' ? 'bg-red-500/20 text-red-400' : 'bg-green-500/20 text-green-400'">
                    {{ h.status === 'firing' ? '触发中' : '已恢复' }}
                  </span>
                </td>
                <td class="px-4 py-3">{{ h.fired_at }}</td>
              </tr>
              <tr v-if="history.length === 0">
                <td colspan="8" class="px-4 py-8 text-center text-gray-500">
                  暂无告警历史记录
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

    </div>

    <!-- Rule Modal -->
    <div v-if="showRuleModal" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50"
      @click.self="showRuleModal = false">
      <div class="rounded-xl p-6 w-full max-w-md" style="background: #1f2937; border: 1px solid rgba(255,255,255,0.1)">
        <h3 class="text-base font-bold text-white mb-4">{{ editingRule ? '编辑规则' : '新建告警规则' }}</h3>
        <div class="space-y-4">
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">规则名称</label>
            <input v-model="ruleForm.name" type="text"
              class="w-full px-3 py-2 rounded-lg text-xs text-white border"
              style="background:#111827; border-color:rgba(255,255,255,0.1)"
              placeholder="例如: 连接数过高告警" />
          </div>
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">实例</label>
            <select v-model="ruleForm.instance_id"
              class="w-full px-3 py-2 rounded-lg text-xs text-white border"
              style="background:#111827; border-color:rgba(255,255,255,0.1)">
              <option value="">选择实例</option>
              <option v-for="inst in instances" :key="inst.id" :value="inst.id">
                {{ inst.name }}
              </option>
            </select>
          </div>
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">监控指标</label>
            <select v-model="ruleForm.metric"
              class="w-full px-3 py-2 rounded-lg text-xs text-white border"
              style="background:#111827; border-color:rgba(255,255,255,0.1)">
              <option v-for="(label, key) in metricLabels" :key="key" :value="key">{{ label }}</option>
            </select>
          </div>
          <div class="flex gap-3">
            <div class="flex-1">
              <label class="block text-[11px] text-gray-400 mb-1.5">条件</label>
              <select v-model="ruleForm.operator"
                class="w-full px-3 py-2 rounded-lg text-xs text-white border"
                style="background:#111827; border-color:rgba(255,255,255,0.1)">
                <option value="gt">大于 (>)</option>
                <option value="gte">大于等于 (>=)</option>
                <option value="lt">小于 (<)</option>
                <option value="lte">小于等于 (<=)</option>
                <option value="eq">等于 (=)</option>
              </select>
            </div>
            <div class="flex-1">
              <label class="block text-[11px] text-gray-400 mb-1.5">阈值</label>
              <input v-model="ruleForm.threshold" type="text"
                class="w-full px-3 py-2 rounded-lg text-xs text-white border"
                style="background:#111827; border-color:rgba(255,255,255,0.1)"
                placeholder="例如: 80" />
            </div>
          </div>
          <div class="flex gap-3">
            <div class="flex-1">
              <label class="block text-[11px] text-gray-400 mb-1.5">告警级别</label>
              <select v-model="ruleForm.severity"
                class="w-full px-3 py-2 rounded-lg text-xs text-white border"
                style="background:#111827; border-color:rgba(255,255,255,0.1)">
                <option value="critical">严重 (Critical)</option>
                <option value="warning">警告 (Warning)</option>
                <option value="info">提示 (Info)</option>
              </select>
            </div>
            <div class="flex-1">
              <label class="block text-[11px] text-gray-400 mb-1.5">冷却时间(分钟)</label>
              <input v-model.number="ruleForm.cooldown_minutes" type="number" min="1"
                class="w-full px-3 py-2 rounded-lg text-xs text-white border"
                style="background:#111827; border-color:rgba(255,255,255,0.1)" />
            </div>
          </div>
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">通知渠道</label>
            <div class="flex gap-2 flex-wrap">
              <label v-for="ch in channels.filter(c => c.enabled)" :key="ch.id" class="flex items-center gap-1.5 cursor-pointer">
                <input type="checkbox" :value="ch.channel_type"
                  v-model="ruleForm.channels"
                  class="rounded" />
                <span class="text-xs text-gray-300">{{ ch.name }}</span>
              </label>
              <span v-if="channels.filter(c => c.enabled).length === 0" class="text-xs text-gray-500">
                暂无可用渠道，请先创建
              </span>
            </div>
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button @click="showRuleModal = false"
            class="px-4 py-2 rounded-lg text-xs text-gray-400 hover:text-white"
            style="border: 1px solid rgba(255,255,255,0.1)">取消</button>
          <button @click="saveRule"
            class="px-4 py-2 rounded-lg text-xs font-medium text-white"
            style="background:#ef4444">
            {{ editingRule ? '保存' : '创建' }}
          </button>
        </div>
      </div>
    </div>

    <!-- Channel Modal -->
    <div v-if="showChannelModal" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50"
      @click.self="showChannelModal = false">
      <div class="rounded-xl p-6 w-full max-w-md" style="background: #1f2937; border: 1px solid rgba(255,255,255,0.1)">
        <h3 class="text-base font-bold text-white mb-4">新建通知渠道</h3>
        <div class="space-y-4">
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">渠道名称</label>
            <input v-model="channelForm.name" type="text"
              class="w-full px-3 py-2 rounded-lg text-xs text-white border"
              style="background:#111827; border-color:rgba(255,255,255,0.1)"
              placeholder="例如: 飞书群机器人" />
          </div>
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">渠道类型</label>
            <select v-model="channelForm.channel_type"
              class="w-full px-3 py-2 rounded-lg text-xs text-white border"
              style="background:#111827; border-color:rgba(255,255,255,0.1)">
              <option value="feishu">飞书群机器人</option>
              <option value="webhook">Webhook</option>
              <option value="email">邮件</option>
            </select>
          </div>
          <div>
            <label class="block text-[11px] text-gray-400 mb-1.5">配置 (JSON)</label>
            <textarea v-model="channelForm.config" rows="4"
              class="w-full px-3 py-2 rounded-lg text-xs text-white border font-mono"
              style="background:#111827; border-color:rgba(255,255,255,0.1)"
              :placeholder="channelConfigPlaceholder"></textarea>
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button @click="showChannelModal = false"
            class="px-4 py-2 rounded-lg text-xs text-gray-400 hover:text-white"
            style="border: 1px solid rgba(255,255,255,0.1)">取消</button>
          <button @click="saveChannel"
            class="px-4 py-2 rounded-lg text-xs font-medium text-white"
            style="background:#ef4444">创建</button>
        </div>
      </div>
    </div>

  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onMounted, computed } from 'vue'
import { RefreshCw, Plus, Bell } from 'lucide-vue-next'
import { alertApi, type AlertRule, type AlertChannel, type AlertHistory } from '@/api/alert'
import { instanceApi } from '@/api/instance'

// Props
const props = defineProps<{
  instanceId?: number
}>()

// State
const loading = ref(false)
const activeTab = ref('rules')
const tabs = [
  { key: 'rules', label: '告警规则' },
  { key: 'channels', label: '通知渠道' },
  { key: 'history', label: '告警历史' }
]

const instances = ref<any[]>([])
const filterInstanceId = ref<number | ''>('')
const rules = ref<AlertRule[]>([])
const channels = ref<AlertChannel[]>([])
const history = ref<AlertHistory[]>([])

const showRuleModal = ref(false)
const showChannelModal = ref(false)
const editingRule = ref<AlertRule | null>(null)

const ruleForm = reactive({
  name: '',
  instance_id: '' as number | '',
  metric: 'threads_connected_rate',
  operator: 'gt',
  threshold: '80',
  severity: 'warning',
  cooldown_minutes: 30,
  channels: [] as string[]
})

const channelForm = reactive({
  name: '',
  channel_type: 'feishu',
  config: ''
})

// Labels
const metricLabels: Record<string, string> = {
  'threads_connected_rate': '连接数使用率',
  'slow_queries': '慢查询数量',
  'lock_waits': '锁等待数量',
  'disk_usage': '磁盘使用率',
  'innodb_buffer_pool_hitrate': '缓冲池命中率',
  'connection_usage': '连接数使用率',
  'slow_query_count': '慢查询数',
  'lock_wait_count': '锁等待数',
  'disk_usage_rate': '磁盘使用率'
}

const operatorLabels: Record<string, string> = {
  'gt': '>',
  'gte': '>=',
  'lt': '<',
  'lte': '<=',
  'eq': '='
}

const channelTypeLabels: Record<string, string> = {
  'feishu': '飞书群机器人',
  'webhook': 'Webhook',
  'email': '邮件'
}

const channelTypeStyle = (type: string) => {
  const styles: Record<string, string> = {
    'feishu': 'background: rgba(36,164,101,0.3)',
    'webhook': 'background: rgba(99,102,241,0.3)',
    'email': 'background: rgba(59,130,246,0.3)'
  }
  return styles[type] || 'background: rgba(107,114,128,0.3)'
}

const channelConfigPlaceholder = computed(() => {
  if (channelForm.channel_type === 'feishu') {
    return '{"webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/xxx"}'
  } else if (channelForm.channel_type === 'webhook') {
    return '{"webhook_url": "https://example.com/webhook", "method": "POST"}'
  } else {
    return '{"smtp_host": "smtp.example.com", "from": "alert@example.com", "to": ["admin@example.com"]}'
  }
})

// Methods
async function loadInstances() {
  try {
    const res: any = await instanceApi.list()
    instances.value = res || []
  } catch (e) {
    console.error('加载实例失败', e)
  }
}

async function loadRules() {
  try {
    const instanceId = filterInstanceId.value || undefined
    const res: any = await alertApi.listRules(instanceId)
    rules.value = res || []
  } catch (e) {
    console.error('加载告警规则失败', e)
  }
}

async function loadChannels() {
  try {
    const res: any = await alertApi.listChannels()
    channels.value = res || []
  } catch (e) {
    console.error('加载通知渠道失败', e)
  }
}

async function loadHistory() {
  try {
    const res: any = await alertApi.listHistory(1, 100)
    history.value = res?.items || res || []
  } catch (e) {
    console.error('加载告警历史失败', e)
  }
}

async function loadAll() {
  loading.value = true
  try {
    await Promise.all([
      loadRules(),
      loadChannels(),
      loadHistory()
    ])
  } finally {
    loading.value = false
  }
}

function editRule(rule: AlertRule) {
  editingRule.value = rule
  ruleForm.name = rule.name
  ruleForm.instance_id = rule.instance_id
  ruleForm.metric = rule.metric
  ruleForm.operator = rule.operator
  ruleForm.threshold = rule.threshold
  ruleForm.severity = rule.severity
  ruleForm.cooldown_minutes = rule.cooldown_minutes
  ruleForm.channels = rule.channels ? rule.channels.split(',') : []
  showRuleModal.value = true
}

async function saveRule() {
  if (!ruleForm.name || !ruleForm.instance_id) {
    alert('请填写规则名称和选择实例')
    return
  }
  try {
    const data = {
      ...ruleForm,
      instance_id: Number(ruleForm.instance_id),
      channels: ruleForm.channels.join(',')
    }
    if (editingRule.value) {
      await alertApi.updateRule(editingRule.value.id, data)
    } else {
      await alertApi.createRule(data)
    }
    showRuleModal.value = false
    editingRule.value = null
    resetRuleForm()
    await loadRules()
  } catch (e: any) {
    alert('保存失败: ' + (e?.detail || e?.message || '未知错误'))
  }
}

async function toggleRule(rule: AlertRule) {
  try {
    await alertApi.updateRule(rule.id, { enabled: rule.enabled ? 0 : 1 })
    await loadRules()
  } catch (e) {
    console.error('切换规则状态失败', e)
  }
}

async function deleteRule(id: number) {
  if (!confirm('确定要删除这条告警规则吗？')) return
  try {
    await alertApi.deleteRule(id)
    await loadRules()
  } catch (e: any) {
    alert('删除失败: ' + (e?.detail || e?.message || '未知错误'))
  }
}

async function saveChannel() {
  if (!channelForm.name) {
    alert('请填写渠道名称')
    return
  }
  try {
    // Parse config if it's JSON string
    let config = channelForm.config
    if (config && !config.startsWith('{')) {
      try {
        JSON.parse(config)
      } catch {
        // wrap as JSON
        if (channelForm.channel_type === 'feishu') {
          config = JSON.stringify({ webhook_url: config })
        } else {
          config = JSON.stringify({ webhook_url: config })
        }
      }
    }
    await alertApi.createChannel({
      name: channelForm.name,
      channel_type: channelForm.channel_type,
      config: config || '{}'
    })
    showChannelModal.value = false
    resetChannelForm()
    await loadChannels()
  } catch (e: any) {
    alert('创建失败: ' + (e?.detail || e?.message || '未知错误'))
  }
}

async function deleteChannel(id: number) {
  if (!confirm('确定要删除这个通知渠道吗？')) return
  try {
    await alertApi.deleteChannel(id)
    await loadChannels()
  } catch (e: any) {
    alert('删除失败: ' + (e?.detail || e?.message || '未知错误'))
  }
}

function resetRuleForm() {
  ruleForm.name = ''
  ruleForm.instance_id = ''
  ruleForm.metric = 'threads_connected_rate'
  ruleForm.operator = 'gt'
  ruleForm.threshold = '80'
  ruleForm.severity = 'warning'
  ruleForm.cooldown_minutes = 30
  ruleForm.channels = []
}

function resetChannelForm() {
  channelForm.name = ''
  channelForm.channel_type = 'feishu'
  channelForm.config = ''
}

function formatChannelConfig(ch: AlertChannel): string {
  try {
    const cfg = JSON.parse(ch.config)
    if (ch.channel_type === 'feishu' || ch.channel_type === 'webhook') {
      return cfg.webhook_url || ch.config
    }
    return ch.config
  } catch {
    return ch.config
  }
}

// Init
onMounted(async () => {
  await loadInstances()
  await loadAll()
})
</script>
