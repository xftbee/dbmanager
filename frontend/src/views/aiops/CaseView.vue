<template>
  <div class="p-5 space-y-4" style="color:#c9d1d9">
    <!-- 头部 -->
    <div class="flex items-start justify-between gap-4 flex-wrap">
      <div>
        <h1 class="text-lg font-semibold text-white">故障案例库</h1>
        <p class="text-[11px] text-gray-500 mt-1 leading-relaxed max-w-3xl">
          RCA 每次都是现算，算完就忘。案例库把「现象签名 → 根因 → 处置 → 是否有效」固化下来，
          下次遇到相似故障先召回历史结论再推理。<b class="text-gray-300">置信度由处置验证回写</b>，
          从没被验证过的案例初始只有 0.5 分，不会被当成金科玉律。
        </p>
      </div>
      <div class="flex items-center gap-2">
        <button class="px-3 py-1.5 text-xs rounded-lg transition"
          style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1)"
          @click="load" :disabled="loading">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
        <button class="px-3 py-1.5 text-xs rounded-lg transition"
          style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1)"
          @click="toggleProbe">
          {{ probeOpen ? '收起召回' : '相似召回' }}
        </button>
        <button class="px-3 py-1.5 text-xs rounded-lg font-medium transition"
          style="background:#1f6feb; color:#fff" @click="openCreate">
          + 录入案例
        </button>
      </div>
    </div>

    <!-- 概览 -->
    <div class="grid grid-cols-2 md:grid-cols-4 gap-3">
      <div v-for="k in kpis" :key="k.label" class="rounded-xl p-3"
        style="background:#0d1117; border:1px solid rgba(255,255,255,0.07)">
        <div class="text-[10px] text-gray-500">{{ k.label }}</div>
        <div class="text-xl font-semibold mt-1" :style="`color:${k.color}`">{{ k.value }}</div>
        <div class="text-[10px] text-gray-600 mt-0.5">{{ k.hint }}</div>
      </div>
    </div>

    <!-- 召回预览 -->
    <div v-if="probeOpen" class="rounded-xl overflow-hidden"
      style="background:#0d1117; border:1px solid rgba(255,255,255,0.07)">
      <div class="px-4 py-2.5 flex items-center gap-2 flex-wrap"
        style="border-bottom:1px solid rgba(255,255,255,0.07)">
        <span class="text-xs font-medium text-gray-300">召回预览</span>
        <select v-model.number="probe.instance_id" class="text-[11px] px-2 py-1 rounded"
          style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9">
          <option v-for="i in instances" :key="i.id" :value="i.id">{{ i.name }}</option>
        </select>
        <span class="text-[11px] text-gray-500">窗口</span>
        <input v-model.number="probe.window_minutes" type="number" min="5" max="1440"
          class="w-16 text-[11px] px-2 py-1 rounded"
          style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9" />
        <span class="text-[11px] text-gray-500">分钟</span>
        <button class="px-2.5 py-1 text-[11px] rounded font-medium"
          style="background:#238636; color:#fff" @click="runProbe" :disabled="probing">
          {{ probing ? '分析中…' : '开始召回' }}
        </button>
        <span class="text-[11px] text-gray-600">不填特征时会现跑一次 RCA 取真实异常指标</span>
      </div>
      <div class="px-4 py-3 space-y-2">
        <p v-if="probeMsg" class="text-[11px] text-gray-500">{{ probeMsg }}</p>
        <div v-for="c in probeItems" :key="c.id" class="rounded-lg px-3 py-2"
          style="background:#161b22; border:1px solid rgba(255,255,255,0.06)">
          <div class="flex items-center gap-2 flex-wrap">
            <span class="text-[10px] px-1.5 py-0.5 rounded font-mono"
              :style="`color:${simColor(c.similarity || 0)}; background:${simColor(c.similarity || 0)}1a`">
              相似 {{ ((c.similarity || 0) * 100).toFixed(0) }}%
            </span>
            <span class="text-xs text-gray-200 font-medium">{{ c.title }}</span>
            <span class="text-[10px] text-gray-500">排序分 {{ c.rank_score }} · 置信 {{ c.confidence }}</span>
            <span v-if="c.same_instance" class="text-[10px] px-1.5 py-0.5 rounded"
              style="color:#58a6ff; background:rgba(88,166,255,0.12)">同实例</span>
          </div>
          <p v-if="c.root_cause" class="text-[11px] text-gray-400 mt-1">根因：{{ c.root_cause }}</p>
          <p v-if="c.resolution" class="text-[11px] text-gray-500 mt-0.5">处置：{{ c.resolution }}</p>
        </div>
      </div>
    </div>

    <!-- 筛选 -->
    <div class="flex items-center gap-2 flex-wrap">
      <select v-model="filter.instance_id" class="text-[11px] px-2 py-1.5 rounded-lg"
        style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9"
        @change="reload">
        <option :value="0">全部实例</option>
        <option v-for="i in instances" :key="i.id" :value="i.id">{{ i.name }}</option>
      </select>
      <select v-model="filter.status" class="text-[11px] px-2 py-1.5 rounded-lg"
        style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9"
        @change="reload">
        <option value="active">生效中</option>
        <option value="archived">已归档</option>
        <option value="all">全部</option>
      </select>
      <input v-model="filter.keyword" placeholder="搜索标题 / 现象 / 根因"
        class="text-[11px] px-2 py-1.5 rounded-lg w-56"
        style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9"
        @keyup.enter="reload" />
      <span class="text-[11px] text-gray-600">共 {{ total }} 条</span>
      <span v-if="err" class="text-[11px] text-red-400">{{ err }}</span>
    </div>

    <!-- 空态 -->
    <div v-if="!loading && !items.length" class="rounded-xl py-14 text-center"
      style="background:#0d1117; border:1px dashed rgba(255,255,255,0.12)">
      <p class="text-sm text-gray-400">还没有沉淀任何案例</p>
      <p class="text-[11px] text-gray-600 mt-1">
        在「AI 运维诊断」跑一次 RCA，把结论存成案例；或者直接手工录入已知故障的处置经验
      </p>
      <button class="mt-3 px-3 py-1.5 text-xs rounded-lg" style="background:#1f6feb; color:#fff"
        @click="openCreate">录入第一条</button>
    </div>

    <!-- 案例卡片 -->
    <div class="grid grid-cols-1 xl:grid-cols-2 gap-3">
      <div v-for="c in items" :key="c.id" class="rounded-xl overflow-hidden"
        style="background:#0d1117; border:1px solid rgba(255,255,255,0.07)">
        <div class="px-4 py-2.5 flex items-start justify-between gap-2"
          style="border-bottom:1px solid rgba(255,255,255,0.07)">
          <div class="min-w-0">
            <div class="flex items-center gap-2 flex-wrap">
              <span class="text-[10px] px-1.5 py-0.5 rounded"
                :style="`color:${c.source === 'rca' ? '#58a6ff' : '#8b949e'}; background:rgba(255,255,255,0.06)`">
                {{ c.source === 'rca' ? 'RCA 沉淀' : '手工录入' }}
              </span>
              <span v-if="c.status === 'archived'" class="text-[10px] px-1.5 py-0.5 rounded"
                style="color:#8b949e; background:rgba(255,255,255,0.06)">已归档</span>
              <span class="text-sm font-medium text-gray-200">{{ c.title }}</span>
            </div>
            <div class="flex items-center gap-3 mt-1 text-[10px] text-gray-500">
              <span>实例 #{{ c.instance_id }} · {{ c.db_type || '未知类型' }}</span>
              <span>命中 {{ c.hit_count }}</span>
              <span>验证 {{ c.effective_count }}✓ / {{ c.ineffective_count }}✗</span>
              <span v-if="c.created_at">{{ c.created_at }}</span>
            </div>
          </div>
          <div class="text-right shrink-0">
            <div class="text-[10px] text-gray-500">置信度</div>
            <div class="text-sm font-mono" :style="`color:${confColor(c.confidence)}`">
              {{ (c.confidence * 100).toFixed(0) }}%
            </div>
          </div>
        </div>

        <div class="px-4 py-2.5 space-y-1.5">
          <div v-if="c.symptom" class="text-[11px] text-gray-400">
            <span class="text-gray-600">现象 </span>{{ c.symptom }}
          </div>
          <div v-if="c.root_cause" class="text-[11px] text-gray-300">
            <span class="text-gray-600">根因 </span>{{ c.root_cause }}
          </div>
          <div v-if="c.resolution" class="text-[11px] text-green-400/80">
            <span class="text-gray-600">处置 </span>{{ c.resolution }}
          </div>

          <div class="flex items-center gap-1.5 flex-wrap pt-1">
            <span v-for="m in c.signature?.metrics || []" :key="'m' + m"
              class="text-[10px] px-1.5 py-0.5 rounded font-mono"
              style="color:#58a6ff; background:rgba(88,166,255,0.1)">{{ m }}</span>
            <span v-for="a in c.signature?.alerts || []" :key="'a' + a"
              class="text-[10px] px-1.5 py-0.5 rounded font-mono"
              style="color:#f85149; background:rgba(248,81,73,0.1)">{{ a }}</span>
            <span v-for="r in c.signature?.roles || []" :key="'r' + r"
              class="text-[10px] px-1.5 py-0.5 rounded font-mono"
              style="color:#bc8cff; background:rgba(188,140,255,0.1)">{{ r }}</span>
            <span v-for="t in c.tags || []" :key="'t' + t"
              class="text-[10px] px-1.5 py-0.5 rounded"
              style="color:#8b949e; background:rgba(255,255,255,0.05)">#{{ t }}</span>
          </div>
        </div>

        <div class="px-4 py-2 flex items-center gap-2"
          style="border-top:1px solid rgba(255,255,255,0.05); background:rgba(255,255,255,0.01)">
          <button class="text-[11px] px-2 py-1 rounded"
            style="color:#3fb950; background:rgba(63,185,80,0.1)" @click="vote(c, true)">
            这次有效
          </button>
          <button class="text-[11px] px-2 py-1 rounded"
            style="color:#f85149; background:rgba(248,81,73,0.1)" @click="vote(c, false)">
            没解决问题
          </button>
          <div class="flex-1"></div>
          <button class="text-[11px] text-gray-500 hover:text-blue-400" @click="openEdit(c)">编辑</button>
          <button class="text-[11px] text-gray-500 hover:text-red-400" @click="remove(c)">删除</button>
        </div>
      </div>
    </div>

    <!-- 分页 -->
    <div v-if="total > pageSize" class="flex items-center justify-center gap-3 text-[11px] text-gray-500">
      <button :disabled="page <= 1" class="px-2 py-1 rounded disabled:opacity-40"
        style="background:rgba(255,255,255,0.06)" @click="goto(page - 1)">上一页</button>
      <span>{{ page }} / {{ Math.max(1, Math.ceil(total / pageSize)) }}</span>
      <button :disabled="page * pageSize >= total" class="px-2 py-1 rounded disabled:opacity-40"
        style="background:rgba(255,255,255,0.06)" @click="goto(page + 1)">下一页</button>
    </div>

    <!-- 弹窗 -->
    <div v-if="modal" class="fixed inset-0 z-50 flex items-center justify-center p-4"
      style="background:rgba(0,0,0,0.6)" @click.self="modal = false">
      <div class="rounded-xl w-full max-w-2xl overflow-hidden max-h-[90vh] flex flex-col"
        style="background:#0d1117; border:1px solid rgba(255,255,255,0.12)">
        <div class="px-4 py-3 flex items-center justify-between"
          style="border-bottom:1px solid rgba(255,255,255,0.08)">
          <span class="text-sm font-medium text-white">{{ form.id ? '编辑案例' : '录入案例' }}</span>
          <button class="text-gray-500 hover:text-white text-lg leading-none" @click="modal = false">×</button>
        </div>

        <div class="p-4 space-y-3 overflow-y-auto">
          <div>
            <label class="text-[11px] text-gray-500">实例</label>
            <select v-model.number="form.instance_id" :disabled="!!form.id"
              class="w-full mt-1 text-xs px-2 py-1.5 rounded-lg disabled:opacity-60"
              style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9">
              <option v-for="i in instances" :key="i.id" :value="i.id">{{ i.name }}（{{ i.db_type }}）</option>
            </select>
          </div>
          <div>
            <label class="text-[11px] text-gray-500">标题</label>
            <input v-model="form.title" placeholder="一句话概括，如「主从延迟突增至 300s」"
              class="w-full mt-1 text-xs px-2 py-1.5 rounded-lg"
              style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9" />
          </div>
          <div>
            <label class="text-[11px] text-gray-500">现象</label>
            <textarea v-model="form.symptom" rows="2" placeholder="监控上看到了什么：哪个指标、什么时候、业务什么表现"
              class="w-full mt-1 text-xs px-2 py-1.5 rounded-lg"
              style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9"></textarea>
          </div>
          <div>
            <label class="text-[11px] text-gray-500">根因</label>
            <textarea v-model="form.root_cause" rows="2" placeholder="为什么会发生"
              class="w-full mt-1 text-xs px-2 py-1.5 rounded-lg"
              style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9"></textarea>
          </div>
          <div>
            <label class="text-[11px] text-gray-500">处置</label>
            <textarea v-model="form.resolution" rows="2" placeholder="怎么修好的，下次遇到照着做"
              class="w-full mt-1 text-xs px-2 py-1.5 rounded-lg"
              style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9"></textarea>
          </div>
          <div class="grid grid-cols-3 gap-2">
            <div>
              <label class="text-[11px] text-gray-500">异常指标</label>
              <input v-model="form.metrics" placeholder="lock_waits,qps"
                class="w-full mt-1 text-xs px-2 py-1.5 rounded-lg font-mono"
                style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9" />
            </div>
            <div>
              <label class="text-[11px] text-gray-500">告警</label>
              <input v-model="form.alerts" placeholder="critical:lock_waits"
                class="w-full mt-1 text-xs px-2 py-1.5 rounded-lg font-mono"
                style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9" />
            </div>
            <div>
              <label class="text-[11px] text-gray-500">拓扑角色</label>
              <input v-model="form.roles" placeholder="replica_of"
                class="w-full mt-1 text-xs px-2 py-1.5 rounded-lg font-mono"
                style="background:#161b22; border:1px solid rgba(255,255,255,0.12); color:#c9d1d9" />
            </div>
          </div>
          <p class="text-[10px] text-gray-600">
            三组合集决定「指纹」：同实例同指纹只存一条，重复录入会更新叙述而不是新增。
            只有同实例的案例才需要填满，跨实例召回靠 db_type + 指标集合。
          </p>
          <p v-if="formErr" class="text-[11px] text-red-400">{{ formErr }}</p>
        </div>

        <div class="px-4 py-3 flex justify-end gap-2"
          style="border-top:1px solid rgba(255,255,255,0.08)">
          <button class="px-3 py-1.5 text-xs rounded-lg"
            style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.1)"
            @click="modal = false">取消</button>
          <button class="px-3 py-1.5 text-xs rounded-lg font-medium disabled:opacity-50"
            style="background:#1f6feb; color:#fff" :disabled="saving" @click="save">
            {{ saving ? '保存中…' : '保存' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { instanceApi } from '../../api/instance'
import { casesApi, type IncidentCase } from '../../api/cases'

const instances = ref<any[]>([])
const items = ref<IncidentCase[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const loading = ref(false)
const saving = ref(false)
const err = ref('')
const modal = ref(false)
const formErr = ref('')

const filter = ref<{ instance_id: number; status: string; keyword: string }>({
  instance_id: 0,
  status: 'active',
  keyword: '',
})

const blankForm = () => ({
  id: 0,
  instance_id: instances.value[0]?.id ?? 0,
  title: '',
  symptom: '',
  root_cause: '',
  resolution: '',
  metrics: '',
  alerts: '',
  roles: '',
})
const form = ref(blankForm())

const probeOpen = ref(false)
const probing = ref(false)
const probeMsg = ref('')
const probeItems = ref<IncidentCase[]>([])
const probe = ref({ instance_id: 0, window_minutes: 60 })

const kpis = computed(() => {
  const list = items.value
  const verified = list.filter((c) => c.effective_count + c.ineffective_count > 0).length
  const avgConf = list.length
    ? list.reduce((sum, c) => sum + c.confidence, 0) / list.length
    : 0
  const hits = list.reduce((sum, c) => sum + c.hit_count, 0)
  const raw = list.filter((c) => c.source === 'rca').length
  return [
    { label: '案例总数', value: total.value, color: '#58a6ff', hint: '同实例同指纹只存一条' },
    { label: '已被验证', value: verified, color: '#3fb950', hint: '有实际处置反馈的案例' },
    { label: '平均置信度', value: (avgConf * 100).toFixed(0) + '%', color: '#d29922', hint: '贝叶斯平滑，无反馈=50%' },
    { label: '累计召回', value: hits, color: '#bc8cff', hint: `其中 RCA 沉淀 ${raw} 条` },
  ]
})

const confColor = (v: number) => (v >= 0.75 ? '#3fb950' : v >= 0.5 ? '#d29922' : '#8b949e')
const simColor = (v: number) => (v >= 0.75 ? '#3fb950' : v >= 0.55 ? '#d29922' : '#8b949e')

const splitList = (s: string) =>
  s.split(/[,，\s]+/).map((x) => x.trim()).filter(Boolean)

async function load() {
  loading.value = true
  err.value = ''
  try {
    const params: Record<string, unknown> = { status: filter.value.status, page: page.value, page_size: pageSize }
    if (filter.value.instance_id) params.instance_id = filter.value.instance_id
    if (filter.value.keyword.trim()) params.keyword = filter.value.keyword.trim()
    const res = await casesApi.list(params as any)
    items.value = res.items || []
    total.value = res.total || 0
  } catch (e: any) {
    err.value = e?.response?.data?.detail || e?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

function reload() {
  page.value = 1
  load()
}

function goto(p: number) {
  page.value = p
  load()
}

function openCreate() {
  formErr.value = ''
  form.value = blankForm()
  modal.value = true
}

function openEdit(c: IncidentCase) {
  formErr.value = ''
  form.value = {
    id: c.id,
    instance_id: c.instance_id,
    title: c.title,
    symptom: c.symptom || '',
    root_cause: c.root_cause || '',
    resolution: c.resolution || '',
    metrics: (c.signature?.metrics || []).join(','),
    alerts: (c.signature?.alerts || []).join(','),
    roles: (c.signature?.roles || []).join(','),
  }
  modal.value = true
}

async function save() {
  if (!form.value.title.trim()) {
    formErr.value = '标题不能为空'
    return
  }
  saving.value = true
  formErr.value = ''
  const signature = {
    metrics: splitList(form.value.metrics),
    alerts: splitList(form.value.alerts),
    roles: splitList(form.value.roles),
  }
  try {
    if (form.value.id) {
      await casesApi.update(form.value.id, {
        title: form.value.title,
        symptom: form.value.symptom,
        root_cause: form.value.root_cause,
        resolution: form.value.resolution,
        signature,
      })
    } else {
      await casesApi.create({
        instance_id: form.value.instance_id,
        title: form.value.title,
        symptom: form.value.symptom,
        root_cause: form.value.root_cause,
        resolution: form.value.resolution,
        signature,
      })
    }
    modal.value = false
    await load()
  } catch (e: any) {
    formErr.value = e?.response?.data?.detail || e?.message || '保存失败'
  } finally {
    saving.value = false
  }
}

async function vote(c: IncidentCase, effective: boolean) {
  try {
    const updated = await casesApi.feedback(c.id, effective)
    const idx = items.value.findIndex((x) => x.id === c.id)
    if (idx >= 0) items.value[idx] = updated
  } catch (e: any) {
    err.value = e?.response?.data?.detail || '回写失败'
  }
}

async function remove(c: IncidentCase) {
  if (!window.confirm(`确定删除案例「${c.title}」？`)) return
  try {
    await casesApi.remove(c.id)
    await load()
  } catch (e: any) {
    err.value = e?.response?.data?.detail || e?.message || '删除失败'
  }
}

function toggleProbe() {
  probeOpen.value = !probeOpen.value
  if (probeOpen.value && !probe.value.instance_id) {
    probe.value.instance_id = filter.value.instance_id || instances.value[0]?.id || 0
  }
}

async function runProbe() {
  if (!probe.value.instance_id) {
    probeMsg.value = '先选一个实例'
    return
  }
  probing.value = true
  probeMsg.value = '正在拉取窗口指标并比对历史案例…'
  probeItems.value = []
  try {
    const res = await casesApi.match({
      instance_id: probe.value.instance_id,
      window_minutes: probe.value.window_minutes,
      limit: 5,
    })
    probeItems.value = res.items || []
    probeMsg.value = res.matched
      ? `扫描 ${res.total_scanned} 条候选，命中 ${probeItems.value.length} 条（阈值 ${res.min_score}）`
      : res.reason || `扫描 ${res.total_scanned} 条候选，没有达到阈值的案例`
  } catch (e: any) {
    probeMsg.value = e?.response?.data?.detail || e?.message || '召回失败'
  } finally {
    probing.value = false
  }
}

onMounted(async () => {
  try {
    const list = await instanceApi.list()
    instances.value = Array.isArray(list) ? list : ((list as any)?.data ?? [])
  } catch {
    instances.value = []
  }
  probe.value.instance_id = instances.value[0]?.id ?? 0
  await load()
})
</script>
