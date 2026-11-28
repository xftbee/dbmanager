<template>
  <div class="h-full flex flex-col overflow-hidden" style="background: #111827">
    <!-- 页头 -->
    <div class="px-5 py-4 flex items-center justify-between shrink-0"
      style="border-bottom: 1px solid rgba(255,255,255,0.06)">
      <div class="flex items-center gap-2">
        <div class="w-8 h-8 rounded-lg flex items-center justify-center"
          style="background: rgba(239,68,68,0.12); border: 1px solid rgba(239,68,68,0.25)">
          <ShieldAlert class="w-4 h-4 text-red-400" />
        </div>
        <div>
          <h1 class="text-base font-bold text-white">SQL 审核规则</h1>
          <p class="text-[11px] text-gray-600">
            执行前拦截口径 · 共 {{ rules.length }} 条 · 生效 {{ snapshot.rule_count }} 条
          </p>
        </div>
      </div>
      <div class="flex items-center gap-2">
        <button @click="doReload"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white transition-colors"
          style="border: 1px solid rgba(255,255,255,0.1)">
          <RefreshCw class="w-3.5 h-3.5" :class="{ 'animate-spin': reloading }" /> 重新加载
        </button>
        <button v-if="isAdmin" @click="doReset"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white transition-colors"
          style="border: 1px solid rgba(255,255,255,0.1)">
          <RotateCcw class="w-3.5 h-3.5" /> 恢复默认
        </button>
        <button v-if="isAdmin" @click="openCreate"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium text-white transition-all"
          style="background: rgba(239,68,68,0.2); border: 1px solid rgba(239,68,68,0.4)">
          <Plus class="w-3.5 h-3.5" /> 新建规则
        </button>
      </div>
    </div>

    <!-- 兜底提示：规则库为空时最危险，必须显式可见 -->
    <div v-if="snapshot.fallback_used" class="mx-5 mt-3 rounded-lg px-3 py-2 flex items-start gap-2 shrink-0"
      style="background: rgba(245,158,11,0.1); border: 1px solid rgba(245,158,11,0.3)">
      <AlertTriangle class="w-3.5 h-3.5 text-amber-400 mt-0.5 shrink-0" />
      <p class="text-[11px] text-amber-300 leading-relaxed">
        规则库中没有启用的规则，当前判定使用<strong>内置兜底规则集</strong>（DROP / TRUNCATE / 无 WHERE 的 DELETE / 破坏性 ALTER 仍会被拦）。
        想放宽请逐条把动作改为「放行」，不要清空规则。
      </p>
    </div>
    <div v-if="snapshot.compile_errors.length" class="mx-5 mt-3 rounded-lg px-3 py-2 shrink-0"
      style="background: rgba(239,68,68,0.08); border: 1px solid rgba(239,68,68,0.25)">
      <p class="text-[11px] text-red-300 font-medium mb-1">
        {{ snapshot.compile_errors.length }} 条规则无效，评估时被跳过：
      </p>
      <p v-for="(e, i) in snapshot.compile_errors" :key="i" class="text-[11px] text-red-400/80 font-mono">{{ e }}</p>
    </div>

    <!-- 主体：左表格 / 右试跑 -->
    <div class="flex-1 flex gap-4 px-5 py-3 overflow-hidden">
      <!-- 规则列表 -->
      <div class="flex-1 overflow-y-auto rounded-xl"
        style="border: 1px solid rgba(255,255,255,0.08)">
        <table class="w-full text-xs">
          <thead class="sticky top-0 z-10">
            <tr style="background: #16213a; border-bottom: 1px solid rgba(255,255,255,0.08)">
              <th class="px-3 py-2.5 text-left text-gray-400 font-medium w-12">序</th>
              <th class="px-3 py-2.5 text-left text-gray-400 font-medium">规则</th>
              <th class="px-3 py-2.5 text-left text-gray-400 font-medium w-28">匹配</th>
              <th class="px-3 py-2.5 text-left text-gray-400 font-medium w-28">动作</th>
              <th class="px-3 py-2.5 text-left text-gray-400 font-medium w-20">等级</th>
              <th class="px-3 py-2.5 text-left text-gray-400 font-medium w-32">作用域</th>
              <th class="px-3 py-2.5 text-left text-gray-400 font-medium w-16">命中</th>
              <th class="px-3 py-2.5 text-left text-gray-400 font-medium w-32">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="loading">
              <td colspan="8" class="px-4 py-14 text-center text-gray-500">
                <RefreshCw class="w-5 h-5 animate-spin mx-auto mb-2 text-gray-600" /> 加载中...
              </td>
            </tr>
            <tr v-else-if="!rules.length">
              <td colspan="8" class="px-4 py-14 text-center text-gray-500">
                <ShieldOff class="w-8 h-8 mx-auto mb-2 text-gray-700" /> 暂无规则
              </td>
            </tr>
            <tr v-for="rule in rules" :key="rule.id"
              class="border-b border-white/5 hover:bg-white/3 transition-colors align-top"
              :class="{ 'opacity-40': !rule.enabled }">
              <td class="px-3 py-2.5 text-gray-500 font-mono">{{ rule.priority }}</td>
              <td class="px-3 py-2.5">
                <div class="flex items-center gap-1.5 flex-wrap">
                  <span class="text-gray-200 font-medium">{{ rule.name }}</span>
                  <span v-if="rule.is_builtin"
                    class="px-1 py-0.5 rounded text-[10px] bg-blue-500/15 text-blue-400">内置</span>
                  <span v-if="rule.applies_to_type"
                    class="px-1 py-0.5 rounded text-[10px] font-mono"
                    style="background: rgba(168,85,247,0.15); color: #c084fc">
                    仅 {{ rule.applies_to_type }}
                  </span>
                </div>
                <p v-if="rule.pattern" class="text-[10px] font-mono text-gray-500 mt-0.5 break-all">{{ rule.pattern }}</p>
                <p v-else-if="rule.match_type === 'no_where'" class="text-[10px] text-gray-500 mt-0.5">结构化判定（无需表达式）</p>
                <p v-if="rule.description" class="text-[10px] text-gray-600 mt-0.5">{{ rule.description }}</p>
              </td>
              <td class="px-3 py-2.5">
                <span class="text-[11px] text-gray-400">{{ MATCH_LABELS[rule.match_type] || rule.match_type }}</span>
              </td>
              <td class="px-3 py-2.5">
                <span class="px-1.5 py-0.5 rounded text-[10px] font-medium"
                  :style="actionStyle(rule.action)">{{ ACTION_LABELS[rule.action] || rule.action }}</span>
              </td>
              <td class="px-3 py-2.5">
                <span class="text-[10px] font-mono" :style="{ color: severityColor(rule.severity) }">{{ rule.severity }}</span>
              </td>
              <td class="px-3 py-2.5 text-[11px] text-gray-400">
                <template v-if="rule.scope_type === 'global'">全局</template>
                <template v-else-if="rule.scope_type === 'db_type'">
                  <span class="font-mono text-gray-300">{{ rule.scope_value }}</span> 库
                </template>
                <template v-else>
                  实例 <span class="font-mono text-gray-300">#{{ rule.scope_value }}</span>
                </template>
              </td>
              <td class="px-3 py-2.5">
                <span class="text-[11px]" :class="rule.hit_count ? 'text-gray-300' : 'text-gray-600'">
                  {{ rule.hit_count }}
                </span>
              </td>
              <td class="px-3 py-2.5">
                <div class="flex items-center gap-1 flex-wrap">
                  <button @click="toggleEnabled(rule)" :disabled="!isAdmin"
                    class="px-1.5 py-0.5 rounded text-[10px] transition-colors disabled:opacity-40"
                    :class="rule.enabled ? 'text-green-400 hover:bg-green-500/10' : 'text-gray-500 hover:bg-white/5'">
                    {{ rule.enabled ? '已启用' : '已禁用' }}
                  </button>
                  <button @click="testWithRule(rule)" :disabled="!rule.enabled"
                    class="px-1.5 py-0.5 rounded text-[10px] text-blue-400 hover:bg-blue-500/10 transition-colors disabled:opacity-40">
                    试跑
                  </button>
                  <template v-if="isAdmin">
                    <button @click="openEdit(rule)"
                      class="px-1.5 py-0.5 rounded text-[10px] text-gray-400 hover:text-white hover:bg-white/5 transition-colors">
                      编辑
                    </button>
                    <button v-if="!rule.is_builtin" @click="removeRule(rule)"
                      class="px-1.5 py-0.5 rounded text-[10px] text-red-400 hover:bg-red-500/10 transition-colors">
                      删除
                    </button>
                  </template>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 试跑面板 -->
      <div class="w-[380px] shrink-0 flex flex-col gap-3 overflow-hidden">
        <div class="rounded-xl p-3 shrink-0" style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)">
          <div class="flex items-center justify-between mb-2">
            <p class="text-xs font-semibold text-gray-300 flex items-center gap-1.5">
              <FlaskConical class="w-3.5 h-3.5 text-blue-400" /> 规则试跑
            </p>
            <span v-if="draftMode" class="text-[10px] px-1.5 py-0.5 rounded"
              style="background: rgba(168,85,247,0.15); color: #c084fc">含未保存草稿</span>
          </div>
          <textarea v-model="testSql" rows="5"
            class="w-full px-2.5 py-2 rounded-lg text-[11px] font-mono text-gray-200 bg-black/40 border border-white/10 focus:outline-none focus:border-blue-500/50 resize-none"
            placeholder="输入要验证的 SQL，例如：DROP TABLE users"></textarea>
          <div class="flex items-center gap-2 mt-2">
            <select v-model="testDbType"
              class="flex-1 px-2 py-1.5 rounded-lg text-[11px] text-gray-300 bg-white/5 border border-white/10 focus:outline-none [&>option]:bg-gray-900">
              <option value="">不限库类型</option>
              <option v-for="t in dbTypes" :key="t" :value="t">{{ t }}</option>
            </select>
            <button @click="runTest()" :disabled="testing || !testSql.trim()"
              class="px-3 py-1.5 rounded-lg text-[11px] font-medium text-white transition-all disabled:opacity-40"
              style="background: rgba(59,130,246,0.2); border: 1px solid rgba(59,130,246,0.4)">
              {{ testing ? '评估中...' : '执行评估' }}
            </button>
          </div>
        </div>

        <div class="flex-1 overflow-y-auto rounded-xl p-3"
          style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08)">
          <div v-if="!result" class="text-center py-10 text-gray-600">
            <FlaskConical class="w-7 h-7 mx-auto mb-2 text-gray-700" />
            <p class="text-[11px]">输入 SQL 后执行评估，查看命中链路</p>
          </div>
          <template v-else>
            <div class="flex items-center gap-2 mb-3">
              <span class="px-2 py-0.5 rounded text-[11px] font-medium" :style="actionStyle(result.action)">
                {{ ACTION_LABELS[result.action] }}
              </span>
              <span class="text-[11px] text-gray-500">类型</span>
              <span class="text-[11px] font-mono text-gray-300">{{ result.sql_type }}</span>
              <span class="text-[11px] text-gray-500">等级</span>
              <span class="text-[11px] font-mono" :style="{ color: severityColor(result.risk_level) }">{{ result.risk_level }}</span>
            </div>
            <p v-if="result.statement_count > 1" class="text-[10px] text-amber-400 mb-2">
              检测到 {{ result.statement_count }} 条语句，任一命中即按最高动作处理
            </p>
            <p class="text-[10px] text-gray-600 mb-2 font-mono break-all">规范化：{{ result.normalized }}</p>

            <p class="text-[11px] text-gray-400 mb-1.5">命中链路（{{ result.hits.length }} 条）</p>
            <div v-if="!result.hits.length" class="text-[11px] text-gray-600 py-2">没有规则命中，放行</div>
            <div v-for="(h, i) in result.hits" :key="i" class="rounded-lg px-2.5 py-2 mb-1.5"
              :style="hitCardStyle(h)">
              <div class="flex items-center gap-1.5 flex-wrap">
                <span class="text-[11px] font-medium text-gray-200">{{ h.name }}</span>
                <span class="px-1 py-0.5 rounded text-[10px]" :style="actionStyle(h.action)">{{ ACTION_LABELS[h.action] }}</span>
                <span v-if="h.is_draft" class="px-1 py-0.5 rounded text-[10px]"
                  style="background: rgba(168,85,247,0.2); color: #c084fc">草稿</span>
                <span v-if="h.statement_index > 0" class="text-[10px] text-gray-500">第 {{ h.statement_index + 1 }} 句</span>
              </div>
              <p v-if="h.description" class="text-[10px] text-gray-400 mt-1">{{ h.description }}</p>
              <p v-if="h.suggestion" class="text-[10px] text-blue-300/80 mt-1">建议：{{ h.suggestion }}</p>
            </div>
          </template>
        </div>
      </div>
    </div>

    <!-- 新建/编辑弹窗 -->
    <Transition name="modal">
      <div v-if="showModal" class="fixed inset-0 z-50 flex items-center justify-center p-4"
        style="background: rgba(0,0,0,0.65)" @click.self="showModal = false">
        <div class="w-full max-w-2xl max-h-[88vh] rounded-2xl overflow-hidden shadow-2xl flex flex-col"
          style="background: #1a2744; border: 1px solid rgba(255,255,255,0.1)">
          <div class="flex items-center justify-between px-5 py-3.5 shrink-0"
            style="border-bottom: 1px solid rgba(255,255,255,0.08)">
            <div>
              <h3 class="text-sm font-bold text-white">{{ editing ? '编辑规则' : '新建规则' }}</h3>
              <p v-if="editing?.code" class="text-[10px] text-gray-500 font-mono mt-0.5">{{ editing.code }}</p>
            </div>
            <button @click="showModal = false"><X class="w-4 h-4 text-gray-400" /></button>
          </div>

          <div class="p-5 space-y-3 overflow-y-auto">
            <div class="grid grid-cols-3 gap-3">
              <div class="col-span-2">
                <label class="text-[11px] text-gray-400 mb-1 block">规则名称 *</label>
                <input v-model="form.name"
                  class="w-full px-2.5 py-1.5 rounded-lg text-xs text-white bg-white/5 border border-white/10 focus:outline-none focus:border-red-500/50"
                  placeholder="如：禁止删除分区表" />
              </div>
              <div>
                <label class="text-[11px] text-gray-400 mb-1 block">优先级（小=先评估）</label>
                <input v-model.number="form.priority" type="number"
                  class="w-full px-2.5 py-1.5 rounded-lg text-xs text-white bg-white/5 border border-white/10 focus:outline-none focus:border-red-500/50" />
              </div>
            </div>

            <div class="grid grid-cols-2 gap-3">
              <div>
                <label class="text-[11px] text-gray-400 mb-1 block">匹配方式 *</label>
                <select v-model="form.match_type"
                  class="w-full px-2.5 py-1.5 rounded-lg text-xs text-white bg-white/5 border border-white/10 focus:outline-none [&>option]:bg-gray-900">
                  <option v-for="m in meta.match_types" :key="m" :value="m">{{ MATCH_LABELS[m] }}</option>
                </select>
              </div>
              <div>
                <label class="text-[11px] text-gray-400 mb-1 block">
                  限定语句类型
                  <span class="text-gray-600">（逗号分隔，空=不限）</span>
                </label>
                <input v-model="form.applies_to_type"
                  class="w-full px-2.5 py-1.5 rounded-lg text-xs text-white bg-white/5 border border-white/10 focus:outline-none focus:border-red-500/50 font-mono"
                  placeholder="DELETE,UPDATE" />
              </div>
            </div>

            <div v-if="form.match_type === 'regex' || form.match_type === 'keyword'">
              <label class="text-[11px] text-gray-400 mb-1 block">
                {{ form.match_type === 'regex' ? '正则表达式 *（不区分大小写，可写 ^ 锚定开头）' : '关键词 *（按词边界匹配，空格视为任意空白）' }}
              </label>
              <input v-model="form.pattern"
                class="w-full px-2.5 py-1.5 rounded-lg text-xs text-white bg-white/5 border border-white/10 focus:outline-none focus:border-red-500/50 font-mono"
                placeholder="^\s*DROP\s+TABLE" />
              <p class="text-[10px] text-gray-600 mt-1">
                匹配的是去注释、合并空白并转大写后的 SQL；不必写 \\b 之外的空白处理。
              </p>
            </div>
            <p v-else class="text-[10px] text-gray-500 px-1">
              {{ form.match_type === 'no_where'
                ? '结构化判定：语句为 UPDATE / DELETE 且整句没有 WHERE 时命中（字符串里的 "WHERE" 不算）。'
                : '无条件命中：对任何语句都生效。通常只用于「记录等级」这类兜底规则。' }}
            </p>

            <div class="grid grid-cols-3 gap-3">
              <div>
                <label class="text-[11px] text-gray-400 mb-1 block">动作 *</label>
                <select v-model="form.action"
                  class="w-full px-2.5 py-1.5 rounded-lg text-xs text-white bg-white/5 border border-white/10 focus:outline-none [&>option]:bg-gray-900">
                  <option v-for="a in meta.actions" :key="a" :value="a">{{ ACTION_LABELS[a] }}</option>
                </select>
              </div>
              <div>
                <label class="text-[11px] text-gray-400 mb-1 block">严重度 *</label>
                <select v-model="form.severity"
                  class="w-full px-2.5 py-1.5 rounded-lg text-xs text-white bg-white/5 border border-white/10 focus:outline-none [&>option]:bg-gray-900">
                  <option v-for="s in meta.severities" :key="s" :value="s">{{ s }}</option>
                </select>
              </div>
              <div>
                <label class="text-[11px] text-gray-400 mb-1 block">语句类型</label>
                <select v-model="form.statement_type"
                  class="w-full px-2.5 py-1.5 rounded-lg text-xs text-white bg-white/5 border border-white/10 focus:outline-none [&>option]:bg-gray-900">
                  <option value="">沿用代码分类</option>
                  <option v-for="t in meta.statement_types" :key="t" :value="t">{{ t }}</option>
                </select>
              </div>
            </div>

            <div class="grid grid-cols-2 gap-3">
              <div>
                <label class="text-[11px] text-gray-400 mb-1 block">作用域</label>
                <select v-model="form.scope_type"
                  class="w-full px-2.5 py-1.5 rounded-lg text-xs text-white bg-white/5 border border-white/10 focus:outline-none [&>option]:bg-gray-900">
                  <option value="global">全局（所有实例）</option>
                  <option value="db_type">按库类型</option>
                  <option value="instance">按实例</option>
                </select>
              </div>
              <div v-if="form.scope_type !== 'global'">
                <label class="text-[11px] text-gray-400 mb-1 block">
                  {{ form.scope_type === 'db_type' ? '库类型（逗号分隔）' : '实例 ID（逗号分隔）' }}
                </label>
                <input v-model="form.scope_value"
                  class="w-full px-2.5 py-1.5 rounded-lg text-xs text-white bg-white/5 border border-white/10 focus:outline-none focus:border-red-500/50 font-mono"
                  :placeholder="form.scope_type === 'db_type' ? 'mysql,tidb' : '1,357'" />
              </div>
            </div>

            <div>
              <label class="text-[11px] text-gray-400 mb-1 block">违反了什么（会展示给被拦的人）</label>
              <input v-model="form.description"
                class="w-full px-2.5 py-1.5 rounded-lg text-xs text-white bg-white/5 border border-white/10 focus:outline-none focus:border-red-500/50"
                placeholder="如：删除分区会导致历史数据不可恢复" />
            </div>
            <div>
              <label class="text-[11px] text-gray-400 mb-1 block">整改建议</label>
              <input v-model="form.suggestion"
                class="w-full px-2.5 py-1.5 rounded-lg text-xs text-white bg-white/5 border border-white/10 focus:outline-none focus:border-red-500/50"
                placeholder="如：先 RENAME 观察一周，再执行 DROP" />
            </div>

            <div v-if="formError" class="rounded-lg px-3 py-2"
              style="background: rgba(239,68,68,0.1); border: 1px solid rgba(239,68,68,0.3)">
              <p class="text-[11px] text-red-300">{{ formError }}</p>
            </div>
          </div>

          <div class="flex items-center justify-between px-5 py-3.5 shrink-0"
            style="border-top: 1px solid rgba(255,255,255,0.08)">
            <button @click="testDraft"
              class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-blue-400 hover:bg-blue-500/10 transition-colors">
              <FlaskConical class="w-3.5 h-3.5" /> 用当前草稿试跑
            </button>
            <div class="flex items-center gap-2">
              <button @click="showModal = false"
                class="px-4 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white hover:bg-white/5 transition-colors">
                取消
              </button>
              <button @click="saveRule" :disabled="saving"
                class="px-4 py-1.5 rounded-lg text-xs font-medium text-white transition-all disabled:opacity-50"
                style="background: rgba(239,68,68,0.2); border: 1px solid rgba(239,68,68,0.4)">
                {{ saving ? '保存中...' : '保存' }}
              </button>
            </div>
          </div>
        </div>
      </div>
    </Transition>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import {
  ShieldAlert, ShieldOff, Plus, RefreshCw, RotateCcw, X, FlaskConical, AlertTriangle,
} from 'lucide-vue-next'
import { sqlRulesApi, type SqlAuditRule, type RuleEvaluation, type RulesMeta, type RuleDraft } from '../../api/sqlRules'
import { useAuthStore } from '../../stores/auth'

const auth = useAuthStore()
const isAdmin = computed(() => auth.isAdmin)

const ACTION_LABELS: Record<string, string> = {
  pass: '放行',
  warn: '仅警告',
  require_approval: '需工单审批',
  block: '直接拒绝',
}
const MATCH_LABELS: Record<string, string> = {
  regex: '正则',
  keyword: '关键词',
  no_where: '无 WHERE',
  any: '全部',
}
// 动作配色：红=拒绝，橙=工单，蓝=警告，灰=放行。级别通胀会让值班人对所有拦截
// 一视同仁，所以四档必须视觉可分。
const ACTION_STYLES: Record<string, string> = {
  block: 'background: rgba(239,68,68,0.18); color: #f87171',
  require_approval: 'background: rgba(245,158,11,0.18); color: #fbbf24',
  warn: 'background: rgba(59,130,246,0.18); color: #60a5fa',
  pass: 'background: rgba(255,255,255,0.07); color: #9ca3af',
}

const dbTypes = ['mysql', 'tidb', 'oceanbase', 'starrocks', 'doris', 'postgresql',
  'opengauss', 'greenplum', 'oracle', 'dm8', 'clickhouse', 'mongodb', 'redis']

const rules = ref<SqlAuditRule[]>([])
const loading = ref(false)
const saving = ref(false)
const reloading = ref(false)
const testing = ref(false)
const showModal = ref(false)
const editing = ref<SqlAuditRule | null>(null)
const formError = ref('')

const testSql = ref('')
const testDbType = ref('')
const result = ref<RuleEvaluation | null>(null)
const draftMode = ref(false)

const meta = ref<RulesMeta>({
  actions: ['pass', 'warn', 'require_approval', 'block'],
  severities: ['LOW', 'MEDIUM', 'HIGH', 'CRITICAL'],
  statement_types: [],
  scope_types: ['global', 'db_type', 'instance'],
  match_types: ['regex', 'keyword', 'no_where', 'any'],
  action_rank: {},
  snapshot: { loaded: false, loaded_at: 0, rule_count: 0, fallback_used: false, total_rows: 0, compile_errors: [], ttl_seconds: 60 },
  builtin_codes: [],
})
const snapshot = computed(() => meta.value.snapshot)

function emptyForm(): RuleDraft {
  return {
    name: '',
    match_type: 'regex',
    pattern: '',
    applies_to_type: '',
    action: 'warn',
    severity: 'MEDIUM',
    statement_type: '',
    scope_type: 'global',
    scope_value: '',
    description: '',
    suggestion: '',
    priority: 100,
    enabled: 1,
  }
}
const form = ref<RuleDraft>(emptyForm())

function actionStyle(action: string) {
  return ACTION_STYLES[action] || ACTION_STYLES.pass
}
function severityColor(s: string) {
  return s === 'CRITICAL' ? '#f87171' : s === 'HIGH' ? '#fb923c' : s === 'MEDIUM' ? '#fbbf24' : '#6b7280'
}
function hitCardStyle(h: { action: string }) {
  if (h.action === 'block') return 'background: rgba(239,68,68,0.07); border: 1px solid rgba(239,68,68,0.2)'
  if (h.action === 'require_approval') return 'background: rgba(245,158,11,0.07); border: 1px solid rgba(245,158,11,0.2)'
  return 'background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)'
}

async function loadAll() {
  loading.value = true
  try {
    const [list, m] = await Promise.all([sqlRulesApi.list(), sqlRulesApi.meta()])
    rules.value = Array.isArray(list) ? list : []
    meta.value = m
  } catch (e: any) {
    console.error('加载规则失败', e)
  } finally {
    loading.value = false
  }
}

function openCreate() {
  editing.value = null
  form.value = emptyForm()
  formError.value = ''
  showModal.value = true
}

function openEdit(rule: SqlAuditRule) {
  editing.value = rule
  form.value = {
    name: rule.name,
    match_type: rule.match_type,
    pattern: rule.pattern || '',
    applies_to_type: rule.applies_to_type || '',
    action: rule.action,
    severity: rule.severity,
    statement_type: rule.statement_type || '',
    scope_type: rule.scope_type,
    scope_value: rule.scope_value || '',
    description: rule.description || '',
    suggestion: rule.suggestion || '',
    priority: rule.priority,
    enabled: rule.enabled,
  }
  formError.value = ''
  showModal.value = true
}

async function saveRule() {
  if (!form.value.name?.trim()) {
    formError.value = '规则名称不能为空'
    return
  }
  saving.value = true
  formError.value = ''
  try {
    const payload = { ...form.value }
    // 空串在后端会被当作「有值」写进库，导致 no_where 规则被误判成「表达式为空」
    if (!payload.pattern) delete (payload as any).pattern
    if (!payload.scope_value) delete (payload as any).scope_value
    if (editing.value) {
      await sqlRulesApi.update(editing.value.id, payload)
    } else {
      await sqlRulesApi.create(payload as RuleDraft)
    }
    showModal.value = false
    await loadAll()
  } catch (e: any) {
    formError.value = e?.detail || '保存失败'
  } finally {
    saving.value = false
  }
}

async function toggleEnabled(rule: SqlAuditRule) {
  try {
    await sqlRulesApi.update(rule.id, { enabled: rule.enabled ? 0 : 1 })
    await loadAll()
  } catch (e: any) {
    alert(e?.detail || '操作失败')
  }
}

async function removeRule(rule: SqlAuditRule) {
  if (!confirm(`确认删除规则「${rule.name}」？`)) return
  try {
    await sqlRulesApi.remove(rule.id)
    await loadAll()
  } catch (e: any) {
    alert(e?.detail || '删除失败')
  }
}

async function doReload() {
  reloading.value = true
  try {
    await sqlRulesApi.reload()
    await loadAll()
  } catch (e: any) {
    alert(e?.detail || '重载失败')
  } finally {
    reloading.value = false
  }
}

async function doReset() {
  if (!confirm('把内置规则恢复为默认口径？自定义规则不受影响。')) return
  try {
    const r = await sqlRulesApi.reset()
    await loadAll()
    alert(`已恢复 ${r.restored} 条内置规则`)
  } catch (e: any) {
    alert(e?.detail || '恢复失败')
  }
}

async function runTest(draft?: RuleDraft) {
  if (!testSql.value.trim()) return
  testing.value = true
  try {
    result.value = await sqlRulesApi.test({
      sql: testSql.value,
      db_type: testDbType.value || undefined,
      draft,
    })
    draftMode.value = !!draft
  } catch (e: any) {
    result.value = null
    alert(e?.detail || '评估失败')
  } finally {
    testing.value = false
  }
}

/** 用列表里某条规则的当前配置作为草稿试跑：改之前先看看「这条规则到底会命中什么」 */
function testWithRule(rule: SqlAuditRule) {
  if (!testSql.value.trim()) {
    alert('请先在右侧试跑面板输入一条 SQL')
    return
  }
  runTest({
    name: rule.name,
    match_type: rule.match_type,
    pattern: rule.pattern || undefined,
    applies_to_type: rule.applies_to_type || undefined,
    action: rule.action,
    severity: rule.severity,
    statement_type: rule.statement_type || undefined,
    scope_type: rule.scope_type,
    scope_value: rule.scope_value || undefined,
    priority: rule.priority,
    enabled: 1,
  })
}

function testDraft() {
  if (!testSql.value.trim()) {
    alert('请先在右侧试跑面板输入一条 SQL')
    return
  }
  // 草稿用固定优先级 0 覆盖，确保无论原规则优先级如何都能看到它的判定
  runTest({ ...form.value, priority: form.value.priority ?? 100 })
}

onMounted(loadAll)
</script>
