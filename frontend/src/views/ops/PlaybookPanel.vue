<template>
  <div>
    <!-- 顶部：说明 + 执行入口 -->
    <div class="rounded-xl mb-3 px-4 py-3 flex items-center gap-4 flex-wrap"
      style="background: linear-gradient(90deg, rgba(91,75,138,0.16), rgba(91,75,138,0.03)); border: 1px solid rgba(91,75,138,0.32)">
      <div class="flex items-center gap-2">
        <BookOpen class="w-4 h-4" style="color:#A78BFA" />
        <span class="text-xs text-gray-400">剧本编排</span>
      </div>
      <span class="text-[11px] text-gray-500">
        诊断 → 处置 → 等待 → 验证 → 通知，人工触发，每步留痕；<span style="color:#FFA502">处置只提交审批，不自动执行</span>
      </span>
      <div class="ml-auto flex items-center gap-2">
        <input v-model.number="execEventId" type="number" placeholder="事件 ID"
          class="px-2 py-1 text-[11px] rounded-lg text-gray-300 w-[92px] focus:outline-none"
          style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
        <button @click="load" class="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white"
          style="border: 1px solid rgba(255,255,255,0.08)">
          <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
        </button>
        <button v-if="isAdmin" @click="openForm()"
          class="flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs text-white"
          style="background: rgba(91,75,138,0.36); border: 1px solid rgba(167,139,250,0.4)">
          <Plus class="w-3.5 h-3.5" /> 新建剧本
        </button>
      </div>
    </div>

    <div class="grid grid-cols-1 xl:grid-cols-2 gap-3">
      <!-- ══════ 剧本列表 ══════ -->
      <div>
        <div class="flex items-center gap-2 mb-2">
          <h3 class="text-xs font-semibold text-gray-300">剧本</h3>
          <span class="text-[11px] text-gray-600">{{ playbooks.length }} 个</span>
        </div>

        <div v-if="loading && !playbooks.length" class="flex items-center justify-center h-32">
          <Loader2 class="w-5 h-5 text-primary animate-spin" />
        </div>
        <div v-else-if="!playbooks.length" class="rounded-xl p-6 text-center text-xs text-gray-600"
          style="border: 1px dashed rgba(255,255,255,0.1)">
          还没有剧本。一个剧本就是一条「遇到这类故障先做什么、再做什么」的固定路径。
        </div>

        <div v-else class="space-y-2">
          <div v-for="b in playbooks" :key="b.id" class="rounded-xl px-4 py-3"
            style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
            <div class="flex items-center gap-2 flex-wrap">
              <span class="w-1.5 h-1.5 rounded-full" :style="`background: ${b.enabled ? '#2ED573' : '#6b7280'}`"></span>
              <span class="text-sm font-semibold text-gray-200">{{ b.name }}</span>
              <span class="px-1.5 py-0.5 rounded text-[10px]"
                style="background: rgba(255,255,255,0.05); color:#9ca3af">{{ b.steps.length }} 步</span>
              <span v-if="!b.enabled" class="px-1.5 py-0.5 rounded text-[10px]"
                style="background: rgba(107,114,128,0.16); color:#9ca3af">已停用</span>
              <div class="ml-auto flex items-center gap-1.5">
                <button @click="previewBook(b)" class="px-2 py-1 rounded text-[11px] text-gray-400 hover:text-white"
                  style="border: 1px solid rgba(255,255,255,0.08)">干跑</button>
                <button v-if="isAdmin" @click="runBook(b)"
                  class="px-2 py-1 rounded text-[11px] text-white"
                  style="background: rgba(46,213,115,0.18); border: 1px solid rgba(46,213,115,0.3)">执行</button>
                <button v-if="isAdmin" @click="openForm(b)" class="px-2 py-1 rounded text-[11px] text-gray-400 hover:text-white"
                  style="border: 1px solid rgba(255,255,255,0.08)">编辑</button>
                <button v-if="isAdmin" @click="removeBook(b)" class="px-2 py-1 rounded text-[11px]"
                  style="border: 1px solid rgba(255,71,87,0.25); color:#FF4757">删除</button>
              </div>
            </div>
            <div v-if="b.description" class="text-[11px] text-gray-500 mt-1">{{ b.description }}</div>

            <!-- 步骤条 -->
            <div class="mt-2 flex items-stretch gap-1 flex-wrap">
              <template v-for="(s, si) in b.steps" :key="`${b.id}-${si}`">
                <div class="px-2 py-1 rounded text-[10px] flex items-center gap-1"
                  style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.07); color:#c7cdd6">
                  <span class="font-mono text-gray-500">{{ si + 1 }}</span>
                  <span :style="`color:${typeColor(s.type)}`">{{ STEP_TYPE_TEXT[s.type] || s.type }}</span>
                  <span v-if="stepBrief(s)" class="text-gray-500">{{ stepBrief(s) }}</span>
                  <span v-if="s.on_fail && s.on_fail !== 'stop'" class="text-[9px]"
                    :style="`color:${s.on_fail === 'abort' ? '#FF4757' : '#FFA502'}`">
                    {{ s.on_fail === 'abort' ? '终止' : '继续' }}
                  </span>
                </div>
                <span v-if="si < b.steps.length - 1" class="text-gray-700 text-[10px] flex items-center">→</span>
              </template>
            </div>
          </div>
        </div>
      </div>

      <!-- ══════ 运行记录 ══════ -->
      <div>
        <div class="flex items-center gap-2 mb-2">
          <h3 class="text-xs font-semibold text-gray-300">运行记录</h3>
          <span class="text-[11px] text-gray-600">{{ runs.length }} 条</span>
          <span v-if="!isAdmin" class="text-[11px] text-gray-600">（仅显示自己触发的）</span>
        </div>

        <div v-if="!runs.length" class="rounded-xl p-6 text-center text-xs text-gray-600"
          style="border: 1px dashed rgba(255,255,255,0.1)">
          还没有运行记录。填好事件 ID 后点某个剧本的「执行」即可。
        </div>

        <div v-else class="space-y-2">
          <div v-for="r in runs" :key="r.id" class="rounded-xl"
            style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
            <div class="px-4 py-2.5 flex items-center gap-2 flex-wrap cursor-pointer" @click="toggleRun(r)">
              <span class="w-1.5 h-1.5 rounded-full" :style="`background: ${RUN_STATUS_COLOR[r.status] || '#6b7280'}`"></span>
              <span class="text-xs font-semibold text-gray-200">{{ r.playbook_name || '（剧本已删除）' }}</span>
              <span class="px-1.5 py-0.5 rounded text-[10px]"
                :style="`background: ${RUN_STATUS_COLOR[r.status]}1f; color:${RUN_STATUS_COLOR[r.status] || '#9ca3af'}`">
                {{ RUN_STATUS_TEXT[r.status] || r.status }}
              </span>
              <span class="text-[11px] text-gray-500 font-mono">#{{ r.id }}</span>
              <span v-if="r.event_id" class="text-[11px] text-gray-500">事件 #{{ r.event_id }}</span>
              <span class="text-[11px] text-gray-500 font-mono">
                第 {{ Math.min(r.current_step + 1, r.total_steps) }}/{{ r.total_steps }} 步
              </span>
              <span v-if="r.next_due_at" class="text-[11px]" style="color:#FFA502">
                {{ fmtTime(r.next_due_at) }} 继续
              </span>
              <div class="ml-auto flex items-center gap-1.5">
                <button v-if="isAdmin && canResume(r)" @click.stop="resumeRun(r)"
                  class="px-2 py-0.5 rounded text-[10px] text-white"
                  style="background: rgba(30,144,255,0.22); border: 1px solid rgba(30,144,255,0.3)">续跑</button>
                <button v-if="isAdmin && isActive(r)" @click.stop="cancelRun(r)"
                  class="px-2 py-0.5 rounded text-[10px]"
                  style="border: 1px solid rgba(255,71,87,0.25); color:#FF4757">取消</button>
                <ChevronRight class="w-3.5 h-3.5 text-gray-600 transition-transform"
                  :class="expanded[r.id] ? 'rotate-90' : ''" />
              </div>
            </div>

            <div v-if="r.error" class="px-4 pb-2 text-[11px]" style="color:#FF4757">{{ r.error }}</div>

            <div v-if="expanded[r.id]" class="px-4 pb-3 space-y-1">
              <div v-if="runDetail[r.id]?.steps?.length">
                <div v-for="st in runDetail[r.id].steps" :key="st.id"
                  class="flex items-start gap-2 py-1" style="border-top: 1px solid rgba(255,255,255,0.04)">
                  <span class="font-mono text-[10px] text-gray-600 mt-0.5 w-4">{{ st.step_index + 1 }}</span>
                  <span class="px-1.5 py-0.5 rounded text-[10px]"
                    :style="`background:${stepStatusColor(st.status)}1f; color:${stepStatusColor(st.status)}`">
                    {{ STEP_STATUS_TEXT[st.status] || st.status }}
                  </span>
                  <div class="min-w-0 flex-1">
                    <div class="text-[11px] text-gray-300 flex items-center gap-1.5">
                      <span :style="`color:${typeColor(st.step_type)}`">{{ STEP_TYPE_TEXT[st.step_type] || st.step_type }}</span>
                      <span class="truncate">{{ st.title }}</span>
                    </div>
                    <div v-if="stepDetailText(st)" class="text-[10px] text-gray-500 truncate">{{ stepDetailText(st) }}</div>
                    <div v-if="st.error" class="text-[10px]" style="color:#FF4757">{{ st.error }}</div>
                  </div>
                  <span class="text-[10px] text-gray-600 font-mono ml-auto">{{ shortTime(st.finished_at || st.started_at) }}</span>
                </div>
              </div>
              <div v-else class="text-[11px] text-gray-600">加载中…</div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- ══════ 新建/编辑弹层 ══════ -->
    <div v-if="formOpen" class="fixed inset-0 z-50 flex items-center justify-center p-4"
      style="background: rgba(0,0,0,0.62)" @click.self="formOpen = false">
      <div class="rounded-2xl w-full max-w-3xl max-h-[88vh] overflow-y-auto"
        style="background:#141d33; border: 1px solid rgba(255,255,255,0.1)">
        <div class="px-5 py-3 flex items-center gap-2 sticky top-0 z-10"
          style="background:#141d33; border-bottom: 1px solid rgba(255,255,255,0.07)">
          <h3 class="text-sm font-semibold text-gray-200">{{ form.id ? '编辑剧本' : '新建剧本' }}</h3>
          <button @click="formOpen = false" class="ml-auto text-gray-500 hover:text-white text-xs">关闭</button>
        </div>

        <div class="px-5 py-4 space-y-3">
          <div class="grid grid-cols-2 gap-3">
            <div>
              <label class="text-[11px] text-gray-500">名称</label>
              <input v-model="form.name" class="w-full mt-1 px-2.5 py-1.5 text-xs rounded-lg text-gray-200 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.09)" />
            </div>
            <div>
              <label class="text-[11px] text-gray-500">实例范围（逗号分隔，空=不限）</label>
              <input v-model="form.instanceText" placeholder="留空表示全部实例"
                class="w-full mt-1 px-2.5 py-1.5 text-xs rounded-lg text-gray-200 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.09)" />
            </div>
          </div>
          <div>
            <label class="text-[11px] text-gray-500">描述</label>
            <input v-model="form.description" class="w-full mt-1 px-2.5 py-1.5 text-xs rounded-lg text-gray-200 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.09)" />
          </div>

          <!-- 步骤编辑 -->
          <div>
            <div class="flex items-center gap-2 mb-1.5">
              <label class="text-[11px] text-gray-500">步骤（最多 {{ maxSteps }} 步）</label>
              <button @click="addStep" class="ml-auto px-2 py-0.5 rounded text-[10px] text-white"
                style="background: rgba(30,144,255,0.2); border: 1px solid rgba(30,144,255,0.3)">+ 加一步</button>
            </div>

            <div v-if="!form.steps.length" class="rounded-lg p-3 text-center text-[11px] text-gray-600"
              style="border: 1px dashed rgba(255,255,255,0.1)">还没有步骤</div>

            <div v-else class="space-y-2">
              <div v-for="(s, si) in form.steps" :key="si" class="rounded-lg px-3 py-2"
                style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
                <div class="flex items-center gap-2">
                  <span class="font-mono text-[10px] text-gray-600 w-4">{{ si + 1 }}</span>
                  <select v-model="s.type" @change="onTypeChange(s)"
                    class="px-1.5 py-1 text-[11px] rounded text-gray-300 focus:outline-none"
                    style="background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.09)">
                    <option v-for="t in stepTypeOptions" :key="t.value" :value="t.value" style="background:#1a2744">
                      {{ t.label }}
                    </option>
                  </select>
                  <input v-model="s.title" placeholder="步骤标题（可选）"
                    class="px-1.5 py-1 text-[11px] rounded text-gray-300 focus:outline-none flex-1 min-w-0"
                    style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
                  <select v-model="s.on_fail"
                    class="px-1.5 py-1 text-[11px] rounded text-gray-300 focus:outline-none"
                    style="background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.09)">
                    <option v-for="o in onFailOptions" :key="o.value" :value="o.value" style="background:#1a2744">
                      {{ o.label }}
                    </option>
                  </select>
                  <button @click="moveStep(si, -1)" :disabled="si === 0"
                    class="px-1 text-[11px] text-gray-500 hover:text-white disabled:opacity-30">↑</button>
                  <button @click="moveStep(si, 1)" :disabled="si === form.steps.length - 1"
                    class="px-1 text-[11px] text-gray-500 hover:text-white disabled:opacity-30">↓</button>
                  <button @click="form.steps.splice(si, 1)"
                    class="px-1 text-[11px]" style="color:#FF4757">✕</button>
                </div>

                <div class="text-[10px] text-gray-600 mt-1 ml-6">{{ STEP_TYPE_HINT[s.type] || '' }}</div>

                <!-- 类型参数 -->
                <div class="mt-1.5 ml-6 flex items-center gap-3 flex-wrap">
                  <template v-if="s.type === 'wait'">
                    <label class="text-[10px] text-gray-500">等待秒数</label>
                    <input v-model.number="s.seconds" type="number" min="1" max="3600"
                      class="px-1.5 py-0.5 text-[11px] rounded text-gray-300 w-[76px] focus:outline-none"
                      style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
                  </template>

                  <template v-else-if="s.type === 'remediate'">
                    <label class="text-[10px] text-gray-500">取第几条建议</label>
                    <select v-model.number="s.action_index"
                      class="px-1.5 py-0.5 text-[11px] rounded text-gray-300 focus:outline-none"
                      style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
                      <option :value="0" style="background:#1a2744">第 1 条</option>
                      <option :value="1" style="background:#1a2744">第 2 条</option>
                      <option :value="2" style="background:#1a2744">第 3 条</option>
                    </select>
                    <label class="flex items-center gap-1 text-[10px] text-gray-500">
                      <input type="checkbox" v-model="s.auto_submit" /> 自动提交审批
                    </label>
                  </template>

                  <template v-else-if="s.type === 'verify'">
                    <label class="flex items-center gap-1 text-[10px] text-gray-500">
                      <input type="checkbox" v-model="s.wait_for_execution" /> 动作未执行时等待
                    </label>
                    <label class="text-[10px] text-gray-500">最长等(分)</label>
                    <input v-model.number="s.max_wait_minutes" type="number" min="1" max="1440"
                      class="px-1.5 py-0.5 text-[11px] rounded text-gray-300 w-[68px] focus:outline-none"
                      style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
                    <label class="text-[10px] text-gray-500">执行后回采(分)</label>
                    <input v-model.number="s.after_minutes" type="number" min="0"
                      class="px-1.5 py-0.5 text-[11px] rounded text-gray-300 w-[68px] focus:outline-none"
                      style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
                  </template>

                  <template v-else-if="s.type === 'notify'">
                    <label class="text-[10px] text-gray-500">渠道</label>
                    <select multiple v-model="s.channel_ids"
                      class="px-1.5 py-0.5 text-[11px] rounded text-gray-300 focus:outline-none min-w-[120px]"
                      style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
                      <option v-for="c in channels" :key="c.id" :value="c.id" style="background:#1a2744">{{ c.name }}</option>
                    </select>
                    <input v-model="s.note" placeholder="附加文案（可选）"
                      class="px-1.5 py-0.5 text-[11px] rounded text-gray-300 focus:outline-none flex-1 min-w-[120px]"
                      style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
                  </template>
                </div>
              </div>
            </div>
          </div>

          <div v-if="formError" class="text-[11px]" style="color:#FF4757">{{ formError }}</div>

          <div class="flex items-center gap-2 pt-1">
            <label class="flex items-center gap-1 text-[11px] text-gray-500">
              <input type="checkbox" v-model="form.enabled" /> 启用
            </label>
            <div class="ml-auto flex items-center gap-2">
              <button @click="validateForm" class="px-3 py-1.5 rounded-lg text-xs text-gray-300"
                style="border: 1px solid rgba(255,255,255,0.1)">校验</button>
              <button @click="saveForm" :disabled="saving"
                class="px-3 py-1.5 rounded-lg text-xs text-white disabled:opacity-50"
                style="background: rgba(30,144,255,0.28); border: 1px solid rgba(30,144,255,0.4)">
                {{ saving ? '保存中…' : '保存' }}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- ══════ 干跑弹层 ══════ -->
    <div v-if="dryOpen" class="fixed inset-0 z-50 flex items-center justify-center p-4"
      style="background: rgba(0,0,0,0.62)" @click.self="dryOpen = false">
      <div class="rounded-2xl w-full max-w-xl" style="background:#141d33; border: 1px solid rgba(255,255,255,0.1)">
        <div class="px-5 py-3 flex items-center gap-2" style="border-bottom: 1px solid rgba(255,255,255,0.07)">
          <h3 class="text-sm font-semibold text-gray-200">干跑预览 · {{ dry?.name }}</h3>
          <span class="text-[11px] text-gray-600">只展开会做什么，不执行</span>
          <button @click="dryOpen = false" class="ml-auto text-gray-500 hover:text-white text-xs">关闭</button>
        </div>
        <div class="px-5 py-4 space-y-2">
          <div v-if="dry?.needs_event" class="text-[11px]" style="color:#FFA502">
            该剧本含需要告警事件的步骤，执行时必须指定事件 ID
          </div>
          <div v-for="s in dry?.steps || []" :key="s.index" class="flex items-start gap-2">
            <span class="font-mono text-[10px] text-gray-600 mt-0.5 w-4">{{ s.index + 1 }}</span>
            <span class="px-1.5 py-0.5 rounded text-[10px]" :style="`background:${typeColor(s.type)}1f; color:${typeColor(s.type)}`">
              {{ s.type_label }}
            </span>
            <div class="min-w-0 flex-1">
              <div class="text-[11px] text-gray-300">{{ s.title }}</div>
              <div v-if="s.note" class="text-[10px] text-gray-500">{{ s.note }}</div>
            </div>
            <span class="text-[10px] text-gray-600">{{ ON_FAIL_TEXT[s.on_fail] || s.on_fail }}</span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted, watch } from 'vue'
import { RefreshCw, Loader2, Plus, BookOpen, ChevronRight } from 'lucide-vue-next'
import {
  playbookApi, STEP_TYPE_TEXT, STEP_TYPE_HINT, ON_FAIL_TEXT,
  RUN_STATUS_TEXT, RUN_STATUS_COLOR, STEP_STATUS_TEXT,
  type Playbook, type PlaybookRun, type PlaybookStep, type DryRunResult, type StepRun,
} from '../../api/playbook'
import { alertApi } from '../../api/alert'
import { useAuthStore } from '../../stores/auth'

const props = defineProps<{ eventId?: number | null }>()
const emit = defineEmits<{ changed: [] }>()

const auth = useAuthStore()
const isAdmin = computed(() => auth.user?.role === 'admin')

const loading = ref(false)
const saving = ref(false)
const playbooks = ref<Playbook[]>([])
const runs = ref<PlaybookRun[]>([])
const channels = ref<any[]>([])
const execEventId = ref<number | null>(null)
const expanded = reactive<Record<number, boolean>>({})
const runDetail = reactive<Record<number, PlaybookRun>>({})

const formOpen = ref(false)
const formError = ref('')
const maxSteps = ref(20)
const stepTypeOptions = ref<{ value: string; label: string }[]>([
  { value: 'diagnose', label: '诊断' },
  { value: 'remediate', label: '处置' },
  { value: 'wait', label: '等待' },
  { value: 'verify', label: '验证' },
  { value: 'notify', label: '通知' },
])
const onFailOptions = ref<{ value: string; label: string }[]>([
  { value: 'stop', label: '失败即停' },
  { value: 'continue', label: '记失败继续' },
  { value: 'abort', label: '终止并跳过' },
])

const form = reactive<{
  id: number | null
  name: string
  description: string
  instanceText: string
  enabled: boolean
  steps: PlaybookStep[]
}>({ id: null, name: '', description: '', instanceText: '', enabled: true, steps: [] })

const dryOpen = ref(false)
const dry = ref<DryRunResult | null>(null)

const TYPE_COLOR: Record<string, string> = {
  diagnose: '#1E90FF',
  remediate: '#FFA502',
  wait: '#8b95a5',
  verify: '#2ED573',
  notify: '#A78BFA',
}

function typeColor(t: string) {
  return TYPE_COLOR[t] || '#9ca3af'
}

function stepStatusColor(st: string) {
  return ({ done: '#2ED573', failed: '#FF4757', waiting: '#FFA502', running: '#1E90FF', skipped: '#6b7280' } as Record<string, string>)[st] || '#6b7280'
}

function fmtTime(v?: string | null) {
  return v ? v.slice(5, 16) : '—'
}

function shortTime(v?: string | null) {
  return v ? v.slice(11, 16) : ''
}

function stepBrief(s: PlaybookStep): string {
  if (s.type === 'wait') return `${s.seconds || 0}s`
  if (s.type === 'remediate') return `第${(s.action_index ?? 0) + 1}条建议`
  if (s.type === 'verify') return s.wait_for_execution ? '等待执行' : ''
  if (s.type === 'notify') return `渠道${(s.channel_ids || []).length}`
  return ''
}

function stepDetailText(st: StepRun): string {
  const d = st.detail || {}
  const parts: string[] = []
  if (d.report_id) parts.push(`报告 #${d.report_id}`)
  if (d.action_id) parts.push(`动作 #${d.action_id}（${d.status || ''}）`)
  if (d.verification_id) parts.push(`验证 #${d.verification_id}`)
  if (d.notified_channels) parts.push(`发送 ${d.notified_channels} 个渠道`)
  if (d.waited_seconds) parts.push(`等待 ${d.waited_seconds}s`)
  if (d.waiting_for) parts.push(`等待${d.waiting_for}`)
  if (d.note) parts.push(String(d.note))
  return parts.join(' · ')
}

function isActive(r: PlaybookRun) {
  return ['pending', 'running', 'waiting'].includes(r.status)
}

function canResume(r: PlaybookRun) {
  return ['failed', 'aborted', 'cancelled'].includes(r.status)
}

async function load() {
  loading.value = true
  try {
    const [books, runList] = await Promise.all([
      playbookApi.list(),
      playbookApi.listRuns({ page_size: 30 }),
    ])
    playbooks.value = (books as any) || []
    runs.value = (runList as any)?.items || []
  } catch (e: any) {
    formError.value = e?.response?.data?.detail || e?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

async function loadMeta() {
  try {
    const [st, ch] = await Promise.all([
      playbookApi.stepTypes(),
      alertApi.listChannels(),
    ])
    const s = st as any
    if (s?.step_types?.length) {
      stepTypeOptions.value = s.step_types
      maxSteps.value = s.max_steps || 20
    }
    if (s?.on_fail?.length) onFailOptions.value = s.on_fail
    channels.value = (ch as any) || []
  } catch {
    /* 枚举取不到时用本地兜底文案，不阻断编辑 */
  }
}

function openForm(b?: Playbook) {
  formError.value = ''
  form.id = b?.id ?? null
  form.name = b?.name || ''
  form.description = b?.description || ''
  form.instanceText = (b?.instance_ids || []).join(',')
  form.enabled = b?.enabled ?? true
  form.steps = b ? JSON.parse(JSON.stringify(b.steps)) : [{ type: 'diagnose', on_fail: 'stop' }]
  formOpen.value = true
}

function addStep() {
  if (form.steps.length >= maxSteps.value) return
  form.steps.push({ type: 'wait', seconds: 60, on_fail: 'stop' })
}

function moveStep(si: number, delta: number) {
  const to = si + delta
  if (to < 0 || to >= form.steps.length) return
  const [item] = form.steps.splice(si, 1)
  form.steps.splice(to, 0, item)
}

function onTypeChange(s: PlaybookStep) {
  // 切类型时补齐该类型的默认参数：留着一堆不相关字段会被后端校验挑出来，
  // 但真正跑的时候又只读本类型的键，属于「看起来配了其实没用」。
  const type = s.type
  s.seconds = type === 'wait' ? (s.seconds || 60) : null
  s.action_index = type === 'remediate' ? (s.action_index ?? 0) : null
  s.auto_submit = type === 'remediate' ? (s.auto_submit ?? true) : null
  s.wait_for_execution = type === 'verify' ? (s.wait_for_execution ?? false) : null
  s.max_wait_minutes = type === 'verify' ? (s.max_wait_minutes || 30) : null
  s.after_minutes = type === 'verify' ? (s.after_minutes ?? 0) : null
  s.channel_ids = type === 'notify' ? (s.channel_ids || []) : null
}

function parsedInstances(): number[] {
  return form.instanceText.split(',').map(x => x.trim()).filter(Boolean).map(Number).filter(n => !isNaN(n))
}

async function validateForm() {
  formError.value = ''
  try {
    const res: any = await playbookApi.validate(form.steps)
    if (res?.ok) {
      formError.value = ''
      return true
    }
    formError.value = (res?.errors || []).join('；')
    return false
  } catch (e: any) {
    formError.value = e?.response?.data?.detail || '校验请求失败'
    return false
  }
}

async function saveForm() {
  if (!form.name.trim()) { formError.value = '剧本名不能为空'; return }
  if (!(await validateForm())) return
  saving.value = true
  try {
    const payload = {
      name: form.name.trim(),
      description: form.description || null,
      steps: form.steps,
      instance_ids: parsedInstances(),
      enabled: form.enabled,
    }
    if (form.id) await playbookApi.update(form.id, payload)
    else await playbookApi.create(payload)
    formOpen.value = false
    await load()
    emit('changed')
  } catch (e: any) {
    formError.value = e?.response?.data?.detail || e?.message || '保存失败'
  } finally {
    saving.value = false
  }
}

async function removeBook(b: Playbook) {
  if (!confirm(`删除剧本「${b.name}」？历史运行记录会保留，但无法再续跑。`)) return
  try {
    await playbookApi.remove(b.id)
    await load()
  } catch (e: any) {
    formError.value = e?.response?.data?.detail || '删除失败'
  }
}

async function previewBook(b: Playbook) {
  try {
    dry.value = (await playbookApi.dryRun(b.id, execEventId.value || undefined)) as any
    dryOpen.value = true
  } catch (e: any) {
    formError.value = e?.response?.data?.detail || '干跑失败'
  }
}

async function runBook(b: Playbook) {
  const eid = execEventId.value || props.eventId || null
  if (!eid) {
    formError.value = '请先在上方填写事件 ID（含诊断/通知步骤的剧本必须绑定告警事件）'
    return
  }
  if (!confirm(`对事件 #${eid} 执行剧本「${b.name}」？含处置步骤时会生成待审批动作，不会自动执行 SQL。`)) return
  try {
    const run: any = await playbookApi.start(b.id, eid)
    expanded[run.id] = true
    runDetail[run.id] = run
    await load()
    await fetchRun(run.id)
    emit('changed')
  } catch (e: any) {
    formError.value = e?.response?.data?.detail || e?.message || '执行失败'
  }
}

async function fetchRun(runId: number) {
  try {
    runDetail[runId] = (await playbookApi.getRun(runId)) as any
  } catch {
    /* 详情取不到时保留列表里的摘要 */
  }
}

async function toggleRun(r: PlaybookRun) {
  expanded[r.id] = !expanded[r.id]
  if (expanded[r.id]) await fetchRun(r.id)
}

async function resumeRun(r: PlaybookRun) {
  try {
    const out: any = await playbookApi.resume(r.id)
    runDetail[r.id] = out
    await load()
  } catch (e: any) {
    formError.value = e?.response?.data?.detail || '续跑失败'
  }
}

async function cancelRun(r: PlaybookRun) {
  if (!confirm(`取消剧本运行 #${r.id}？未执行的步骤会标记跳过。`)) return
  try {
    await playbookApi.cancel(r.id)
    await load()
    await fetchRun(r.id)
  } catch (e: any) {
    formError.value = e?.response?.data?.detail || '取消失败'
  }
}

onMounted(async () => {
  if (props.eventId) execEventId.value = props.eventId
  await loadMeta()
  await load()
})

// 已在「剧本编排」页时再从事件流点另一条事件：面板不会重新挂载，
// 只靠 onMounted 会停在旧事件上，这里补一个跟随。
watch(() => props.eventId, (v) => {
  if (v) execEventId.value = v
})
</script>
