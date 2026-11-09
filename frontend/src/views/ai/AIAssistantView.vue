<template>
  <div class="flex flex-col h-full overflow-hidden" style="background: #0D1117">

    <!-- Top Bar -->
    <div class="flex items-center gap-3 px-4 py-2.5 flex-shrink-0"
      style="background: #111827; border-bottom: 1px solid rgba(255,255,255,0.06)">
      <Sparkles class="w-4 h-4 text-purple-400" />
      <span class="text-sm font-medium text-gray-200">AI 辅助 SQL</span>
      <div class="flex-1"></div>

      <!-- DB Selector -->
      <div class="flex items-center gap-2">
        <select v-model="selectedInstanceId"
          class="px-2 py-1.5 rounded text-xs text-gray-300 border"
          style="background:#1f2937;border-color:rgba(255,255,255,0.1)">
          <option value="">选择实例</option>
          <option v-for="inst in instances" :key="inst.id" :value="inst.id">
            {{ inst.name }} ({{ inst.db_type }})
          </option>
        </select>
        <select v-model="selectedDatabase"
          :disabled="!selectedInstanceId || loadingDatabases"
          class="px-2 py-1.5 rounded text-xs text-gray-300 border"
          style="background:#1f2937;border-color:rgba(255,255,255,0.1);min-width:120px">
          <option value="">{{ loadingDatabases ? '加载中...' : '选择数据库' }}</option>
          <option v-for="db in databases" :key="db" :value="db">{{ db }}</option>
        </select>
      </div>

      <!-- Settings Button -->
      <button @click="showSettings = !showSettings"
        class="flex items-center gap-1 px-2.5 py-1.5 rounded text-xs text-gray-400 hover:text-gray-200 transition-colors"
        style="border:1px solid rgba(255,255,255,0.1)">
        <Settings class="w-3.5 h-3.5" />
        配置
      </button>

      <!-- Clear Button -->
      <button @click="clearHistory"
        class="flex items-center gap-1 px-2.5 py-1.5 rounded text-xs text-gray-400 hover:text-red-400 transition-colors"
        style="border:1px solid rgba(255,255,255,0.1)">
        <Trash2 class="w-3.5 h-3.5" />
        清空
      </button>
    </div>

    <!-- Settings Panel -->
    <div v-if="showSettings" class="flex-shrink-0 p-4 border-b"
      style="background:#111827;border-color:rgba(255,255,255,0.06)">
      <div class="grid grid-cols-4 gap-3 max-w-3xl">
        <div>
          <label class="block text-xs text-gray-400 mb-1">AI 提供商</label>
          <select v-model="aiConfig.provider"
            class="w-full px-2 py-1.5 rounded text-xs text-gray-200"
            style="background:#1f2937;border:1px solid rgba(255,255,255,0.1)">
            <option value="ollama">Ollama（本地）</option>
            <option value="openai">OpenAI</option>
            <option value="deepseek">DeepSeek</option>
            <option value="zhipu">智谱 AI</option>
            <option value="custom">自定义</option>
          </select>
        </div>
        <div>
          <label class="block text-xs text-gray-400 mb-1">模型名称</label>
          <div class="flex gap-1">
            <input v-model="aiConfig.model" placeholder="llama3 / gpt-3.5-turbo"
              class="flex-1 px-2 py-1.5 rounded text-xs text-gray-200"
              style="background:#1f2937;border:1px solid rgba(255,255,255,0.1)" />
            <button v-if="aiConfig.provider === 'ollama'"
              @click="fetchOllamaModels"
              class="px-2 py-1.5 rounded text-xs text-blue-400 hover:bg-blue-500/10 transition-colors"
              style="border:1px solid rgba(59,130,246,0.3)" title="加载Ollama模型列表">
              <RefreshCw class="w-3 h-3" />
            </button>
          </div>
          <!-- Ollama 模型快选 -->
          <div v-if="ollamaModels.length" class="flex flex-wrap gap-1 mt-1">
            <button v-for="m in ollamaModels" :key="m"
              @click="aiConfig.model = m"
              class="px-1.5 py-0.5 rounded text-[10px] transition-colors"
              :class="aiConfig.model === m ? 'bg-purple-500/30 text-purple-300' : 'bg-gray-700 text-gray-400 hover:text-gray-200'">
              {{ m }}
            </button>
          </div>
        </div>
        <div>
          <label class="block text-xs text-gray-400 mb-1">Base URL</label>
          <input v-model="aiConfig.base_url" placeholder="http://localhost:11434"
            class="w-full px-2 py-1.5 rounded text-xs text-gray-200"
            style="background:#1f2937;border:1px solid rgba(255,255,255,0.1)" />
        </div>
        <div>
          <label class="block text-xs text-gray-400 mb-1">API Key</label>
          <div class="flex gap-1">
            <input v-model="aiConfig.api_key" type="password" placeholder="sk-xxx（Ollama不需要）"
              class="flex-1 px-2 py-1.5 rounded text-xs text-gray-200"
              style="background:#1f2937;border:1px solid rgba(255,255,255,0.1)" />
            <button @click="testConnection"
              :disabled="testingConn"
              class="px-2 py-1.5 rounded text-xs transition-colors whitespace-nowrap"
              :class="connStatus === 'ok' ? 'text-green-400' : connStatus === 'fail' ? 'text-red-400' : 'text-gray-400 hover:text-gray-200'"
              style="border:1px solid rgba(255,255,255,0.1)">
              {{ testingConn ? '...' : connStatus === 'ok' ? '✓ 已连接' : connStatus === 'fail' ? '✗ 失败' : '测试' }}
            </button>
          </div>
        </div>
      </div>
      <!-- 模板提示词 -->
      <div class="mt-3">
        <label class="block text-xs text-gray-400 mb-1">快捷模板</label>
        <div class="flex flex-wrap gap-2">
          <button v-for="tpl in templates" :key="tpl.label"
            @click="inputMessage = tpl.prompt"
            class="px-2 py-1 rounded text-xs text-gray-300 hover:text-white transition-colors"
            style="background:rgba(255,255,255,0.05);border:1px solid rgba(255,255,255,0.08)">
            {{ tpl.label }}
          </button>
        </div>
      </div>
    </div>

    <!-- Chat Messages -->
    <div ref="chatContainer" class="flex-1 overflow-y-auto p-4 space-y-4">

      <!-- Empty State -->
      <div v-if="messages.length === 0"
        class="flex flex-col items-center justify-center h-full text-center">
        <Sparkles class="w-12 h-12 text-purple-400/50 mb-4" />
        <p class="text-gray-400 text-sm font-medium mb-1">AI 辅助 SQL 生成</p>
        <p class="text-gray-600 text-xs mb-6">用自然语言描述你的需求，AI 帮你写 SQL</p>
        <div class="grid grid-cols-2 gap-2 max-w-sm">
          <button v-for="tpl in templates.slice(0, 4)" :key="tpl.label"
            @click="inputMessage = tpl.prompt; sendMessage()"
            class="px-3 py-2 rounded-lg text-xs text-gray-400 hover:text-gray-200 text-left transition-colors"
            style="background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.08)">
            {{ tpl.label }}
          </button>
        </div>
      </div>

      <!-- Message List -->
      <template v-for="(msg, idx) in messages" :key="idx">

        <!-- User Message -->
        <div v-if="msg.role === 'user'" class="flex justify-end">
          <div class="max-w-lg px-4 py-2.5 rounded-xl text-sm text-gray-200"
            style="background: rgba(99,102,241,0.2); border:1px solid rgba(99,102,241,0.3)">
            {{ msg.content }}
          </div>
        </div>

        <!-- Assistant Message -->
        <div v-else class="flex gap-3">
          <div class="w-7 h-7 rounded-full flex items-center justify-center flex-shrink-0"
            style="background: linear-gradient(135deg, #7c3aed, #1e90ff)">
            <Sparkles class="w-3.5 h-3.5 text-white" />
          </div>
          <div class="flex-1 min-w-0">
            <!-- Error -->
            <div v-if="msg.error"
              class="px-4 py-2.5 rounded-xl text-sm text-red-400"
              style="background:rgba(239,68,68,0.1);border:1px solid rgba(239,68,68,0.2)">
              {{ msg.content }}
            </div>
            <!-- Normal Response -->
            <div v-else class="space-y-2">
              <!-- SQL block -->
              <template v-for="(block, bi) in parseBlocks(msg.content)" :key="bi">
                <div v-if="block.type === 'sql'" class="relative rounded-lg overflow-hidden"
                  style="background:#0d1117;border:1px solid rgba(255,255,255,0.1)">
                  <div class="flex items-center justify-between px-3 py-1.5"
                    style="background:rgba(255,255,255,0.04);border-bottom:1px solid rgba(255,255,255,0.06)">
                    <span class="text-xs text-gray-500">SQL</span>
                    <div class="flex gap-2">
                      <button @click="copySQL(block.content)"
                        class="text-xs text-gray-400 hover:text-gray-200 transition-colors">
                        <Copy class="w-3.5 h-3.5" />
                      </button>
                      <button @click="openInEditor(block.content)"
                        class="text-xs text-blue-400 hover:text-blue-300 transition-colors flex items-center gap-1">
                        <Terminal class="w-3 h-3" /> 在编辑器中打开
                      </button>
                    </div>
                  </div>
                  <pre class="p-3 text-xs text-green-300 font-mono overflow-x-auto whitespace-pre-wrap leading-relaxed">{{ block.content }}</pre>
                </div>
                <div v-else class="text-sm text-gray-300 leading-relaxed whitespace-pre-wrap">{{ block.content }}</div>
              </template>
            </div>
            <!-- Timestamp -->
            <div class="mt-1.5 text-[10px] text-gray-600">{{ msg.time }}</div>
          </div>
        </div>

      </template>

      <!-- Loading -->
      <div v-if="loading" class="flex gap-3">
        <div class="w-7 h-7 rounded-full flex items-center justify-center flex-shrink-0"
          style="background: linear-gradient(135deg, #7c3aed, #1e90ff)">
          <Sparkles class="w-3.5 h-3.5 text-white" />
        </div>
        <div class="flex items-center gap-2 px-4 py-2.5 rounded-xl"
          style="background:rgba(255,255,255,0.05);border:1px solid rgba(255,255,255,0.08)">
          <div v-for="i in 3" :key="i"
            class="w-1.5 h-1.5 rounded-full bg-purple-400 animate-bounce"
            :style="`animation-delay:${(i-1)*0.15}s`"></div>
          <span class="text-xs text-gray-500">{{ loadingElapsed < 60 ? '思考中...' : `等待中 (${loadingElapsed}s)` }}</span>
        </div>
      </div>

    </div>

    <!-- Input Area -->
    <div class="flex-shrink-0 p-3"
      style="background:#111827;border-top:1px solid rgba(255,255,255,0.06)">
      <div class="flex gap-2">
        <textarea
          v-model="inputMessage"
          @keydown.enter.exact.prevent="sendMessage"
          @keydown.shift.enter.exact="inputMessage += '\n'"
          placeholder="描述你的需求...（Enter 发送，Shift+Enter 换行）"
          rows="2"
          class="flex-1 px-3 py-2 rounded-lg text-sm text-gray-200 resize-none focus:outline-none"
          style="background:#1f2937;border:1px solid rgba(255,255,255,0.1);line-height:1.6"
        ></textarea>
        <button @click="sendMessage" :disabled="loading || !inputMessage.trim()"
          class="px-4 rounded-lg text-sm font-medium transition-all flex items-center gap-1.5 flex-shrink-0"
          :class="loading || !inputMessage.trim()
            ? 'text-gray-500 cursor-not-allowed'
            : 'text-white hover:opacity-90'"
          :style="loading || !inputMessage.trim() ? 'background:#2d3748' : 'background:linear-gradient(135deg,#7c3aed,#1e90ff)'">
          <Send class="w-4 h-4" />
          发送
        </button>
      </div>
      <div class="flex items-center gap-2 mt-1.5">
        <span class="text-[10px] text-gray-600">
          当前模型：{{ aiConfig.provider }} / {{ aiConfig.model || '未配置' }}
        </span>
        <div class="flex-1"></div>
        <span v-if="selectedInstanceId && selectedDatabase" class="text-[10px] text-gray-600">
          上下文：{{ selectedDatabase }}
        </span>
      </div>
    </div>

  </div>
</template>

<script setup lang="ts">
import { ref, nextTick, onMounted, watch } from 'vue'
import { Sparkles, Settings, Trash2, Send, Copy, Terminal, RefreshCw } from 'lucide-vue-next'
import http from '@/api/http'
import { instanceApi } from '@/api/instance'

// ── 状态 ────────────────────────────────────────────────────────────
interface Message {
  role: 'user' | 'assistant'
  content: string
  time: string
  error?: boolean
}

const messages = ref<Message[]>([])
const inputMessage = ref('')
const loading = ref(false)
const loadingElapsed = ref(0)
const chatContainer = ref<HTMLElement | null>(null)
const showSettings = ref(false)

// 实例选择
const instances = ref<any[]>([])
const selectedInstanceId = ref<number | ''>('')
const databases = ref<string[]>([])
const selectedDatabase = ref('')
const loadingDatabases = ref(false)

// AI 配置
const aiConfig = ref({
  provider: 'ollama',
  model: 'llama3',
  base_url: 'http://localhost:11434',
  api_key: '',
})
const ollamaModels = ref<string[]>([])
const testingConn = ref(false)
const connStatus = ref<'idle' | 'ok' | 'fail'>('idle')

// 快捷模板
const templates = [
  { label: '查询最近10条记录', prompt: '查询表中最近10条记录，按创建时间倒序' },
  { label: '统计各状态数量', prompt: '按状态分组统计每种状态的记录数量' },
  { label: '查找重复数据', prompt: '查找表中某个字段有重复值的所有记录' },
  { label: '关联两表查询', prompt: '关联查询用户表和订单表，查出每个用户的订单数量' },
  { label: '删除N天前的数据', prompt: '删除30天前的历史记录，要加 WHERE 条件' },
  { label: '创建带索引的表', prompt: '创建一张用户信息表，包含 id/name/phone/email/created_at，并给 phone 加唯一索引' },
]

// ── 生命周期 ─────────────────────────────────────────────────────────
onMounted(async () => {
  // 加载历史配置
  const saved = localStorage.getItem('ai_config')
  if (saved) {
    try { Object.assign(aiConfig.value, JSON.parse(saved)) } catch {}
  }
  // 加载实例列表
  try {
    const res: any = await instanceApi.list()
    instances.value = res || []
  } catch {}
})

// ── 数据库加载 ─────────────────────────────────────────────────────
async function loadDatabases(instanceId: number) {
  if (!instanceId) { databases.value = []; return }
  loadingDatabases.value = true
  try {
    const res: any = await instanceApi.getDatabases(instanceId)
    databases.value = Array.isArray(res) ? res.map((db: any) => db.name) : []
  } catch { databases.value = [] }
  finally { loadingDatabases.value = false }
}

watch(selectedInstanceId, (newId) => {
  selectedDatabase.value = ''
  if (newId) loadDatabases(newId as number)
  else databases.value = []
})

// ── 方法 ─────────────────────────────────────────────────────────────
function now() {
  return new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

async function sendMessage() {
  const msg = inputMessage.value.trim()
  if (!msg || loading.value) return

  messages.value.push({ role: 'user', content: msg, time: now() })
  inputMessage.value = ''
  loading.value = true
  loadingElapsed.value = 0

  // 启动计时器
  const timer = setInterval(() => { loadingElapsed.value++ }, 1000)
  await scrollToBottom()

  // 构建历史（最近8轮）
  const history = messages.value.slice(-16).map(m => ({ role: m.role, content: m.content }))
  history.pop() // 移除刚添加的用户消息

  try {
    // 前端超时：90秒（比后端60秒多30秒缓冲，给排队留余量）
    const controller = new AbortController()
    const timeoutId = setTimeout(() => controller.abort(), 90000)

    const res: any = await http.post('/ai/chat', {
      message: msg,
      history,
      instance_id: selectedInstanceId.value || undefined,
      database: selectedDatabase.value || undefined,
      db_type: getDbType(),
      config: buildConfig(),
    }, { signal: controller.signal })

    clearTimeout(timeoutId)
    messages.value.push({
      role: 'assistant',
      content: res.response || '（无返回内容）',
      time: now(),
    })
  } catch (e: any) {
    const errMsg = e?.name === 'AbortError'
      ? '请求超时（90秒无响应），请稍后重试或检查 AI 服务状态'
      : (e?.response?.data?.detail || e?.message || '请求失败')
    messages.value.push({
      role: 'assistant',
      content: `AI 服务调用失败：${errMsg}\n\n请检查 AI 配置（提供商/模型/Base URL/API Key）是否正确。`,
      time: now(),
      error: true,
    })
  } finally {
    clearInterval(timer)
    loading.value = false
    loadingElapsed.value = 0
    await scrollToBottom()
  }
}

function buildConfig() {
  const cfg: any = {
    provider: aiConfig.value.provider,
    model: aiConfig.value.model,
    base_url: aiConfig.value.base_url,
  }
  if (aiConfig.value.api_key) cfg.api_key = aiConfig.value.api_key
  // 保存到本地
  localStorage.setItem('ai_config', JSON.stringify(aiConfig.value))
  return cfg
}

function getDbType() {
  if (!selectedInstanceId.value) return 'MySQL'
  const inst = instances.value.find(i => i.id === selectedInstanceId.value)
  return inst?.db_type || 'MySQL'
}

async function scrollToBottom() {
  await nextTick()
  if (chatContainer.value) {
    chatContainer.value.scrollTop = chatContainer.value.scrollHeight
  }
}

function clearHistory() {
  if (messages.value.length === 0) return
  if (!confirm('确定清空所有对话历史？')) return
  messages.value = []
}

async function testConnection() {
  testingConn.value = true
  connStatus.value = 'idle'
  try {
    const res: any = await http.post('/ai/test-connection', buildConfig())
    connStatus.value = res.ok ? 'ok' : 'fail'
    if (res.models?.length) ollamaModels.value = res.models
  } catch {
    connStatus.value = 'fail'
  } finally {
    testingConn.value = false
  }
}

async function fetchOllamaModels() {
  try {
    const res: any = await http.get('/ai/ollama/models', {
      params: { base_url: aiConfig.value.base_url }
    })
    ollamaModels.value = res.models || []
  } catch {}
}

function copySQL(sql: string) {
  navigator.clipboard.writeText(sql).catch(() => {})
}

function openInEditor(sql: string) {
  // 存到 localStorage，QueryView 读取后填入编辑器
  localStorage.setItem('ai_pending_sql', sql)
  window.open('/query', '_self')
}

// 解析 AI 返回内容，分割 SQL 代码块和普通文本
function parseBlocks(content: string): Array<{ type: 'text' | 'sql'; content: string }> {
  const blocks: Array<{ type: 'text' | 'sql'; content: string }> = []
  const codeReg = /```(?:sql|SQL)?\n?([\s\S]*?)```/g
  let lastIndex = 0
  let match
  while ((match = codeReg.exec(content)) !== null) {
    if (match.index > lastIndex) {
      const text = content.slice(lastIndex, match.index).trim()
      if (text) blocks.push({ type: 'text', content: text })
    }
    const sql = match[1].trim()
    if (sql) blocks.push({ type: 'sql', content: sql })
    lastIndex = codeReg.lastIndex
  }
  if (lastIndex < content.length) {
    const text = content.slice(lastIndex).trim()
    if (text) blocks.push({ type: 'text', content: text })
  }
  // 如果没有找到代码块，整体作为文本返回
  if (blocks.length === 0) blocks.push({ type: 'text', content: content })
  return blocks
}
</script>
