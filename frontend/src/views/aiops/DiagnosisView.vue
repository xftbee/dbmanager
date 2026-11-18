<template>
  <div class="p-5 h-full overflow-y-auto" style="background: #111827">
    <!-- Header -->
    <div class="flex items-center justify-between mb-4">
      <div class="flex items-center gap-2">
        <Stethoscope class="w-5 h-5 text-primary" />
        <h1 class="text-xl font-bold text-white">AI 运维诊断</h1>
        <span class="text-[10px] px-1.5 py-0.5 rounded"
          :style="status?.llm.available ? 'background:rgba(0,217,165,0.12);color:#00d9a5' : 'background:rgba(255,77,79,0.12);color:#ff4d4f'">
          {{ status?.llm.available ? `模型 ${status?.llm.model}` : '模型不可用' }}
        </span>
        <span class="text-[10px] px-1.5 py-0.5 rounded"
          :style="status?.metrics_store.available ? 'background:rgba(0,217,165,0.12);color:#00d9a5' : 'background:rgba(240,180,41,0.12);color:#f0b429'">
          {{ status?.metrics_store.available ? '指标库在线' : '指标库离线' }}
        </span>
      </div>
      <select v-model="instanceId"
        class="px-3 py-1.5 text-xs rounded-lg text-gray-300 appearance-none focus:outline-none"
        style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1); min-width: 190px">
        <option :value="0" style="background:#1a2744">未指定实例</option>
        <option v-for="ins in instances" :key="ins.id" :value="ins.id" style="background:#1a2744">
          {{ ins.name }}（{{ ins.db_type }}）
        </option>
      </select>
    </div>

    <!-- Tabs -->
    <div class="flex items-center gap-1 mb-4 border-b" style="border-color: rgba(255,255,255,0.07)">
      <button v-for="t in tabs" :key="t.key" @click="switchTab(t.key)"
        class="px-3 py-2 text-xs font-medium -mb-px transition-colors"
        :style="tab === t.key
          ? 'color:#fff; border-bottom:2px solid #1e90ff'
          : 'color:#6b7280; border-bottom:2px solid transparent'">
        {{ t.label }}
      </button>
    </div>

    <!-- ═══════════ 智能诊断 ═══════════ -->
    <div v-show="tab === 'diagnose'" class="grid grid-cols-3 gap-4">
      <div class="col-span-2 space-y-4">
        <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
          <textarea v-model="question" rows="3" placeholder="描述现象，例如：实例1 从 14 点开始变慢，连接数飙高，帮我定位原因"
            class="w-full bg-transparent text-xs text-gray-200 placeholder-gray-600 resize-none focus:outline-none" />
          <div class="flex items-center justify-between mt-2">
            <div class="flex flex-wrap gap-1.5">
              <button v-for="q in quickQuestions" :key="q" @click="question = q"
                class="px-2 py-1 text-[11px] rounded text-gray-400 hover:text-white transition-colors"
                style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.07)">
                {{ q }}
              </button>
            </div>
            <button @click="runDiagnose" :disabled="diagnosing || !question.trim()"
              class="ml-3 flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-xs font-semibold text-white flex-shrink-0 disabled:opacity-40"
              style="background: linear-gradient(135deg,#1e90ff,#0b6fd4)">
              <Loader2 v-if="diagnosing" class="w-3.5 h-3.5 animate-spin" />
              <Sparkles v-else class="w-3.5 h-3.5" />
              {{ diagnosing ? '诊断中…' : '开始诊断' }}
            </button>
          </div>
          <p v-if="diagnosing" class="text-[11px] text-gray-500 mt-2">
            Agent 正在按需调用只读工具取数（健康分 → 指标 → 会话 → 锁 → 慢查询），通常 20–90 秒。
            本次已用时 {{ elapsed }}s
          </p>
        </div>

        <!-- 结果 -->
        <div v-if="result" class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
          <div class="px-4 py-3 flex items-center justify-between"
            :style="`background:${levelBg(result.level)}; border-bottom:1px solid rgba(255,255,255,0.07)`">
            <div class="flex items-center gap-2">
              <span class="text-xs font-bold" :style="{ color: levelColor(result.level) }">
                {{ levelText(result.level) }}
              </span>
              <span class="text-[10px] text-gray-400">
                置信度 {{ (result.confidence * 100).toFixed(0) }}% · 工具 {{ result.tool_calls.length }} 次 · {{ (result.duration_ms / 1000).toFixed(1) }}s
              </span>
              <span v-if="result.status !== 'completed'" class="text-[10px] px-1.5 py-0.5 rounded"
                style="background: rgba(240,180,41,0.15); color:#f0b429">
                {{ result.status === 'partial' ? '工具轮数用尽' : '降级结果' }}
              </span>
            </div>
            <span class="text-[10px] text-gray-500">#{{ result.report_id }} · {{ result.model }}</span>
          </div>
          <div class="p-4 space-y-4">
            <p class="text-sm text-gray-100 leading-relaxed">{{ result.summary }}</p>

            <div v-if="result.root_causes.length">
              <p class="text-[11px] text-gray-500 font-semibold mb-1.5">疑似根因</p>
              <div v-for="(c, i) in result.root_causes" :key="i"
                class="rounded-lg px-3 py-2 mb-1.5" style="background: rgba(255,255,255,0.03)">
                <div class="flex items-center justify-between">
                  <span class="text-xs text-gray-200">{{ c.cause }}</span>
                  <span class="text-[10px] font-mono" :style="{ color: levelColor(c.confidence > 0.7 ? 'critical' : c.confidence > 0.4 ? 'warning' : 'info') }">
                    {{ (c.confidence * 100).toFixed(0) }}%
                  </span>
                </div>
                <ul v-if="c.evidence.length" class="mt-1 space-y-0.5">
                  <li v-for="(e, j) in c.evidence" :key="j" class="text-[11px] text-gray-500">· {{ e }}</li>
                </ul>
              </div>
            </div>

            <div v-if="result.actions.length">
              <p class="text-[11px] text-gray-500 font-semibold mb-1.5">建议动作（需人工审批后执行）</p>
              <div v-for="(a, i) in result.actions" :key="i"
                class="flex items-start gap-2 rounded-lg px-3 py-2 mb-1.5" style="background: rgba(255,255,255,0.03)">
                <span class="text-[10px] px-1.5 py-0.5 rounded flex-shrink-0 mt-0.5"
                  :style="`background:${riskBg(a.risk_level)}; color:${riskColor(a.risk_level)}`">
                  {{ a.risk_level }}
                </span>
                <div class="min-w-0">
                  <p class="text-xs text-gray-200">{{ a.title }}</p>
                  <p class="text-[11px] text-gray-500">{{ a.rationale }}</p>
                  <pre v-if="a.command" class="mt-1 text-[10px] text-gray-400 whitespace-pre-wrap break-all">{{ a.command }}</pre>
                </div>
              </div>
              <button @click="generateActions" :disabled="creatingActions"
                class="mt-1 text-[11px] px-2.5 py-1 rounded text-primary hover:bg-white/5 disabled:opacity-40"
                style="border: 1px solid rgba(30,144,255,0.35)">
                {{ creatingActions ? '生成中…' : '生成处置动作 → 处置中心' }}
              </button>
            </div>

            <div v-if="result.tool_calls.length">
              <p class="text-[11px] text-gray-500 font-semibold mb-1.5">工具调用轨迹</p>
              <div class="flex flex-wrap gap-1.5">
                <span v-for="(tc, i) in result.tool_calls" :key="i"
                  class="text-[10px] px-2 py-1 rounded font-mono"
                  :style="tc.error ? 'background:rgba(255,77,79,0.12);color:#ff8c8c' : 'background:rgba(30,144,255,0.12);color:#7db8ff'">
                  {{ tc.tool }} · {{ tc.ms }}ms
                </span>
              </div>
            </div>

            <details v-if="result.evidence.length" class="text-[11px] text-gray-500">
              <summary class="cursor-pointer hover:text-gray-300">查看全部证据（{{ result.evidence.length }}）</summary>
              <ul class="mt-1.5 space-y-1">
                <li v-for="(e, i) in result.evidence" :key="i">· [{{ e.source }}] {{ e.detail }}</li>
              </ul>
            </details>
          </div>
        </div>

        <div v-else-if="!diagnosing" class="rounded-xl p-8 text-center text-xs text-gray-600"
          style="border: 1px dashed rgba(255,255,255,0.08)">
          输入现象后点「开始诊断」。Agent 只会读取数据，不会变更任何配置。
        </div>
      </div>

      <!-- 历史报告 -->
      <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
        <div class="px-3 py-2.5 flex items-center justify-between" style="background:#0d1117; border-bottom:1px solid rgba(255,255,255,0.07)">
          <span class="text-xs font-semibold text-gray-300">历史诊断</span>
          <button @click="loadReports" class="text-[10px] text-gray-500 hover:text-gray-300">刷新</button>
        </div>
        <div class="divide-y max-h-[560px] overflow-y-auto" style="border-color: rgba(255,255,255,0.05)">
          <button v-for="r in reports" :key="r.id" @click="openReport(r.id)"
            class="w-full text-left px-3 py-2.5 hover:bg-white/5 transition-colors">
            <div class="flex items-center gap-1.5 mb-0.5">
              <span class="w-1.5 h-1.5 rounded-full flex-shrink-0" :style="{ background: levelColor(r.level) }" />
              <span class="text-[11px] text-gray-300 truncate flex-1">{{ r.question }}</span>
            </div>
            <p class="text-[10px] text-gray-600 truncate">{{ r.summary }}</p>
            <p class="text-[10px] text-gray-700 mt-0.5">{{ r.created_at }} · {{ r.tool_calls_count }} 次工具</p>
          </button>
          <p v-if="!reports.length" class="px-3 py-6 text-center text-[11px] text-gray-600">暂无诊断记录</p>
        </div>
      </div>
    </div>

    <!-- ═══════════ 根因分析 ═══════════ -->
    <div v-show="tab === 'rca'" class="space-y-4">
      <div class="flex items-center gap-2">
        <span class="text-[11px] text-gray-500">分析窗口</span>
        <button v-for="w in [15, 30, 60, 240]" :key="w" @click="rcaWindow = w; loadRca()"
          class="px-2.5 py-1 text-[11px] rounded transition-colors"
          :style="rcaWindow === w ? 'background:rgba(30,144,255,0.15);color:#7db8ff' : 'background:rgba(255,255,255,0.04);color:#9ca3af'">
          {{ w }} 分钟
        </button>
        <button @click="loadRca" class="ml-auto text-[11px] text-gray-500 hover:text-gray-300">重新分析</button>
      </div>

      <div v-if="rca" class="grid grid-cols-3 gap-4">
        <div class="col-span-2 space-y-3">
          <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
            <p class="text-[11px] text-gray-500 mb-1">分析结论 · {{ rca.window.start }} ~ {{ rca.window.end }}</p>
            <p class="text-sm text-gray-100 leading-relaxed">{{ rca.conclusion }}</p>
            <p v-for="(w, i) in rca.warnings" :key="i" class="text-[11px] text-yellow-500 mt-1">⚠ {{ w }}</p>
          </div>

          <!-- 相似历史故障（案例库召回） -->
          <div v-if="rca.similar_cases?.items?.length" class="rounded-xl overflow-hidden"
            style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
            <div class="px-4 py-2 flex items-center justify-between"
              style="border-bottom: 1px solid rgba(255,255,255,0.06)">
              <p class="text-[11px] text-gray-400">
                历史相似故障 · {{ rca.similar_cases.items.length }} 条
                <span class="text-gray-600">先看上次怎么修的，再决定这次怎么做</span>
              </p>
            </div>
            <div class="p-3 space-y-2">
              <div v-for="c in rca.similar_cases.items" :key="c.id" class="rounded-lg p-2.5"
                style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.05)">
                <div class="flex items-center gap-2 flex-wrap">
                  <span class="text-[10px] px-1.5 py-0.5 rounded font-mono"
                    :style="`color:${simColor(c.similarity || 0)}; background:${simColor(c.similarity || 0)}1a`">
                    相似 {{ ((c.similarity || 0) * 100).toFixed(0) }}%
                  </span>
                  <span class="text-xs font-medium text-gray-200">{{ c.title }}</span>
                  <span v-if="c.same_instance" class="text-[10px] px-1.5 py-0.5 rounded"
                    style="color:#58a6ff; background:rgba(88,166,255,0.12)">同实例</span>
                  <span class="text-[10px] text-gray-600">
                    置信 {{ (c.confidence * 100).toFixed(0) }}% · 验证 {{ c.effective_count }}✓/{{ c.ineffective_count }}✗
                  </span>
                  <div class="flex-1"></div>
                  <button class="text-[10px] px-1.5 py-0.5 rounded"
                    style="color:#3fb950; background:rgba(63,185,80,0.1)" @click="voteCase(c, true)">有效</button>
                  <button class="text-[10px] px-1.5 py-0.5 rounded"
                    style="color:#f85149; background:rgba(248,81,73,0.1)" @click="voteCase(c, false)">无效</button>
                </div>
                <p v-if="c.root_cause" class="text-[11px] text-gray-400 mt-1">
                  <span class="text-gray-600">根因 </span>{{ c.root_cause }}
                </p>
                <p v-if="c.resolution" class="text-[11px] text-green-400/80 mt-0.5">
                  <span class="text-gray-600">上次处置 </span>{{ c.resolution }}
                </p>
              </div>
            </div>
          </div>

          <div v-for="(s, i) in rca.suspects" :key="i"
            class="rounded-xl p-3.5" style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
            <div class="flex items-center justify-between mb-1">
              <div class="flex items-center gap-2">
                <span class="text-[10px] px-1.5 py-0.5 rounded"
                  :style="`background:${kindBg(s.kind)}; color:${kindColor(s.kind)}`">{{ kindText(s.kind) }}</span>
                <span class="text-xs font-semibold text-gray-200">{{ s.title }}</span>
              </div>
              <div class="flex items-center gap-1.5">
                <div class="w-16 h-1 rounded overflow-hidden" style="background: rgba(255,255,255,0.08)">
                  <div class="h-full rounded" :style="`width:${s.score * 100}%; background:${scoreColor(s.score)}`" />
                </div>
                <span class="text-[10px] font-mono text-gray-500">{{ s.score.toFixed(2) }}</span>
              </div>
            </div>
            <p class="text-[11px] text-gray-400 leading-relaxed">{{ s.detail }}</p>
          </div>
          <p v-if="rca && !rca.suspects.length" class="text-xs text-gray-600 text-center py-8">
            该窗口内没有异常指标、告警或变更，实例运行平稳。
          </p>
        </div>

        <!-- 右栏：变更 / 宿主机水位 / 时间线 -->
        <div class="space-y-3">
        <div v-if="rca.changes?.length" class="rounded-xl overflow-hidden"
          style="border: 1px solid rgba(255,255,255,0.07)">
          <div class="px-3 py-2.5 flex items-center justify-between"
            style="background:#0d1117; border-bottom:1px solid rgba(255,255,255,0.07)">
            <span class="text-xs font-semibold text-gray-300">窗口内变更</span>
            <span class="text-[10px] text-gray-600">{{ rca.changes.length }} 条</span>
          </div>
          <div class="p-3 max-h-[220px] overflow-y-auto">
            <div v-for="c in rca.changes" :key="c.id" class="flex items-start gap-2 mb-2">
              <span class="text-[10px] px-1.5 py-0.5 rounded flex-shrink-0"
                style="background: rgba(240,180,41,0.12); color:#f0b429; border: 1px solid rgba(240,180,41,0.25)">
                {{ c.source_label || c.source }}
              </span>
              <div class="min-w-0 flex-1">
                <p class="text-[11px] text-gray-300 leading-snug">{{ c.title }}</p>
                <p class="text-[10px] text-gray-600 mt-0.5">
                  {{ c.occurred_at }}<span v-if="c.operator_name"> · {{ c.operator_name }}</span>
                </p>
              </div>
            </div>
          </div>
        </div>

        <!-- 宿主机水位：只有与采集器同机的实例才有数据 -->
        <div v-if="rca.host?.supported && hostMetricList.length" class="rounded-xl overflow-hidden"
          style="border: 1px solid rgba(255,255,255,0.07)">
          <div class="px-3 py-2.5 flex items-center justify-between"
            style="background:#0d1117; border-bottom:1px solid rgba(255,255,255,0.07)">
            <span class="text-xs font-semibold text-gray-300">宿主机水位</span>
            <span class="text-[10px] text-gray-600">窗口均值 / 峰值</span>
          </div>
          <div class="p-3 space-y-2.5">
            <div v-for="m in hostMetricList" :key="m.key">
              <div class="flex items-center justify-between text-[10px] mb-1">
                <span class="text-gray-500">{{ m.title }}</span>
                <span class="font-mono text-gray-300">{{ fmtHostValue(m) }}</span>
              </div>
              <div class="h-1 rounded overflow-hidden" style="background: rgba(255,255,255,0.08)">
                <div class="h-full rounded transition-all"
                  :style="`width:${hostGaugePct(m)}%; background:${hostGaugeColor(m)}`" />
              </div>
            </div>
          </div>
        </div>
        <p v-else-if="rca.host && !rca.host.supported"
          class="text-[10px] text-gray-600 leading-relaxed px-1">
          {{ rca.host.reason }}
        </p>

        <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
          <div class="px-3 py-2.5 text-xs font-semibold text-gray-300" style="background:#0d1117; border-bottom:1px solid rgba(255,255,255,0.07)">
            时间线
          </div>
          <div class="p-3 max-h-[520px] overflow-y-auto">
            <div v-for="(t, i) in rca.timeline" :key="i" class="flex gap-2 mb-2">
              <span class="text-[10px] font-mono text-gray-600 w-10 flex-shrink-0">{{ t.ts }}</span>
              <span class="w-1.5 h-1.5 rounded-full mt-1 flex-shrink-0" :style="{ background: kindColor(t.type) }" />
              <span class="text-[11px] text-gray-400 leading-snug">{{ t.event }}</span>
            </div>
            <p v-if="!rca.timeline.length" class="text-[11px] text-gray-600 text-center py-4">无事件</p>
          </div>
        </div>
        </div>
      </div>
      <div v-else class="text-center py-10 text-xs text-gray-600">{{ rcaLoading ? '分析中…' : '选择实例后自动分析' }}</div>
    </div>

    <!-- ═══════════ 容量预测 ═══════════ -->
    <div v-show="tab === 'capacity'" class="space-y-4">
      <div v-if="capacity && capacity.available" class="space-y-4">
        <div class="rounded-xl p-3.5" style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
          <p class="text-xs text-gray-200 leading-relaxed">{{ capacity.verdict }}</p>
          <p v-for="(w, i) in capacity.warnings" :key="i" class="text-[11px] text-yellow-500 mt-1">⚠ {{ w }}</p>
        </div>
        <div class="grid grid-cols-2 gap-4">
          <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
            <p class="text-[11px] text-gray-500 mb-2">磁盘占用趋势（MB）</p>
            <div ref="diskChartEl" style="height: 220px" />
            <div class="grid grid-cols-3 gap-2 mt-2">
              <div><p class="text-[10px] text-gray-600">当前</p><p class="text-sm font-mono text-gray-200">{{ capacity.disk?.current ?? '—' }}</p></div>
              <div><p class="text-[10px] text-gray-600">日增</p><p class="text-sm font-mono" :style="{color:'#f0b429'}">{{ capacity.disk?.slope_per_day ?? '—' }}</p></div>
              <div><p class="text-[10px] text-gray-600">R²</p><p class="text-sm font-mono text-gray-400">{{ capacity.disk?.r2 ?? '—' }}</p></div>
            </div>
          </div>
          <div class="rounded-xl p-4" style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
            <p class="text-[11px] text-gray-500 mb-2">连接数峰值趋势</p>
            <div ref="connChartEl" style="height: 220px" />
            <div class="grid grid-cols-3 gap-2 mt-2">
              <div><p class="text-[10px] text-gray-600">峰值</p><p class="text-sm font-mono text-gray-200">{{ capacity.connections?.current ?? '—' }}</p></div>
              <div><p class="text-[10px] text-gray-600">日增</p><p class="text-sm font-mono text-gray-400">{{ capacity.connections?.slope_per_day ?? '—' }}</p></div>
              <div><p class="text-[10px] text-gray-600">上限</p><p class="text-sm font-mono text-gray-400">{{ capacity.connections?.limit ?? '—' }}</p></div>
            </div>
          </div>
        </div>
        <div v-if="capacity.disk?.forecast.length" class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
          <table class="w-full text-xs">
            <thead><tr style="background:#0d1117">
              <th class="px-4 py-2 text-left text-gray-500 font-semibold">预测周期</th>
              <th class="px-4 py-2 text-left text-gray-500 font-semibold">日期</th>
              <th class="px-4 py-2 text-left text-gray-500 font-semibold">预测磁盘占用</th>
              <th class="px-4 py-2 text-left text-gray-500 font-semibold">触碰阈值</th>
            </tr></thead>
            <tbody>
              <tr v-for="f in capacity.disk.forecast" :key="f.days" style="border-top:1px solid rgba(255,255,255,0.04)">
                <td class="px-4 py-2 text-gray-300">+{{ f.days }} 天</td>
                <td class="px-4 py-2 text-gray-500 font-mono">{{ f.date }}</td>
                <td class="px-4 py-2 font-mono" :style="{ color: f.value > (capacity.thresholds?.warn_mb || 1e9) ? '#f0b429' : '#e5e7eb' }">
                  {{ f.value }} MB
                </td>
                <td class="px-4 py-2 text-gray-500">
                  {{ capacity.disk?.eta && capacity.disk.eta.days <= f.days ? `将触及 ${capacity.disk.eta.to}（${capacity.disk.eta.threshold}MB）` : '—' }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <div v-else class="text-center py-10 text-xs text-gray-600">
        {{ capacity?.message || (capacityLoading ? '加载中…' : '选择实例查看容量预测') }}
      </div>
    </div>

    <!-- ═══════════ 慢 SQL 归因 ═══════════ -->
    <div v-show="tab === 'slow'" class="space-y-4">
      <div v-if="slowSql" class="space-y-3">
        <div class="rounded-xl p-3.5" style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
          <p class="text-xs text-gray-200 leading-relaxed">{{ slowSql.conclusion }}</p>
          <p class="text-[10px] text-gray-600 mt-1">数据来源：{{ slowSql.source }}</p>
          <p v-for="(w, i) in slowSql.warnings" :key="i" class="text-[11px] text-yellow-500 mt-1">⚠ {{ w }}</p>
        </div>

        <div class="flex flex-wrap gap-1.5" v-if="slowSql.tables.length">
          <span v-for="t in slowSql.tables" :key="t.table"
            class="text-[10px] px-2 py-1 rounded font-mono"
            style="background: rgba(30,144,255,0.1); color:#7db8ff">
            {{ t.table }} · {{ t.sql_count }} 条 · {{ (t.total_ms / 1000).toFixed(1) }}s
          </span>
        </div>

        <div class="space-y-2">
          <div v-for="(it, i) in slowSql.items" :key="i"
            class="rounded-xl p-3.5" style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
            <div class="flex items-center justify-between mb-1.5">
              <span class="text-[10px] px-1.5 py-0.5 rounded font-mono" style="background:rgba(255,255,255,0.05);color:#9ca3af">
                #{{ i + 1 }} {{ it.database || '—' }}
              </span>
              <div class="flex items-center gap-3 text-[10px] font-mono text-gray-500">
                <span>调用 {{ it.calls }}</span>
                <span>总 {{ (it.total_ms / 1000).toFixed(2) }}s</span>
                <span :style="it.avg_ms > 500 ? 'color:#f0b429' : ''">均 {{ it.avg_ms }}ms</span>
                <span v-if="it.scan_amplification">放大 {{ it.scan_amplification }}x</span>
              </div>
            </div>
            <pre class="text-[11px] text-gray-300 whitespace-pre-wrap break-all leading-relaxed">{{ it.sql_preview }}</pre>
            <ul class="mt-1.5 space-y-0.5">
              <li v-for="(s, j) in it.suggestions" :key="j" class="text-[11px] text-gray-500">→ {{ s }}</li>
            </ul>
          </div>
          <p v-if="!slowSql.items.length" class="text-center py-8 text-xs text-gray-600">未采集到慢 SQL 数据</p>
        </div>
      </div>
      <div v-else class="text-center py-10 text-xs text-gray-600">{{ slowLoading ? '归因分析中…' : '选择实例查看慢 SQL 归因' }}</div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted, watch, nextTick } from 'vue'
import { Stethoscope, Sparkles, Loader2 } from 'lucide-vue-next'
import { aiopsApi, type AiOpsStatus, type DiagnoseResult, type DiagnosisReportBrief, type RcaResult, type RcaHostMetric, type CapacityResult, type SlowSqlResult, type SimilarCase } from '../../api/aiops'
import { casesApi } from '../../api/cases'
import http from '../../api/http'

const tabs = [
  { key: 'diagnose', label: '智能诊断' },
  { key: 'rca', label: '根因分析' },
  { key: 'capacity', label: '容量预测' },
  { key: 'slow', label: '慢 SQL 归因' },
]
const tab = ref('diagnose')

const instances = ref<any[]>([])
const instanceId = ref<number>(0)
const status = ref<AiOpsStatus | null>(null)

const question = ref('')
const diagnosing = ref(false)
const elapsed = ref(0)
let elapsedTimer: any = null
const result = ref<DiagnoseResult | null>(null)
const reports = ref<DiagnosisReportBrief[]>([])
const creatingActions = ref(false)

const quickQuestions = [
  '当前实例健康吗？有哪些扣分项？',
  '有没有慢查询或锁等待？',
  '连接数最近为什么变高？',
  '磁盘增长是否异常？需要扩容吗？',
]

const rca = ref<RcaResult | null>(null)
const rcaWindow = ref(60)
const rcaLoading = ref(false)

const capacity = ref<CapacityResult | null>(null)
const capacityLoading = ref(false)
const diskChartEl = ref<HTMLElement | null>(null)
const connChartEl = ref<HTMLElement | null>(null)
let echarts: any = null
let diskChart: any = null
let connChart: any = null

const slowSql = ref<SlowSqlResult | null>(null)
const slowLoading = ref(false)

// ── 格式化 ──
function levelColor(level: string) {
  return level === 'critical' ? '#ff4d4f' : level === 'warn' || level === 'warning' ? '#f0b429' : level === 'info' ? '#7db8ff' : '#00d9a5'
}
function levelText(level: string) {
  return level === 'critical' ? '严重' : level === 'warning' ? '警告' : level === 'warn' ? '注意' : '正常'
}
function levelBg(level: string) {
  return level === 'critical' ? 'rgba(255,77,79,0.10)' : level === 'warning' ? 'rgba(240,180,41,0.10)' : 'rgba(0,217,165,0.08)'
}
function riskColor(r: string) { return ({ low: '#00d9a5', medium: '#f0b429', high: '#ff8c42', critical: '#ff4d4f' } as any)[r] || '#9ca3af' }
function riskBg(r: string) { return ({ low: 'rgba(0,217,165,0.12)', medium: 'rgba(240,180,41,0.12)', high: 'rgba(255,140,66,0.12)', critical: 'rgba(255,77,79,0.12)' } as any)[r] || 'rgba(255,255,255,0.06)' }
function kindColor(k: string) {
  return k === 'alert' ? '#ff4d4f'
    : k === 'change' ? '#f0b429'
    : k === 'topology' ? '#00d9a5'
    : k === 'host' ? '#c084fc'
    : '#7db8ff'
}
function kindBg(k: string) {
  return k === 'alert' ? 'rgba(255,77,79,0.12)'
    : k === 'change' ? 'rgba(240,180,41,0.12)'
    : k === 'topology' ? 'rgba(0,217,165,0.12)'
    : k === 'host' ? 'rgba(192,132,252,0.12)'
    : 'rgba(30,144,255,0.12)'
}

const simColor = (v: number) => (v >= 0.75 ? '#3fb950' : v >= 0.55 ? '#d29922' : '#8b949e')

// 案例反馈：诊断现场就是最好的验证时机 —— 照着历史处置做完了，顺手告诉系统管不管用
async function voteCase(c: SimilarCase, effective: boolean) {
  try {
    const updated = await casesApi.feedback(c.id, effective)
    const list = rca.value?.similar_cases?.items
    if (list) {
      const idx = list.findIndex((x) => x.id === c.id)
      if (idx >= 0) Object.assign(list[idx], updated)
    }
  } catch (e: any) {
    console.warn('案例反馈失败', e?.response?.data?.detail || e?.message)
  }
}
function kindText(k: string) {
  return k === 'alert' ? '告警'
    : k === 'change' ? '变更'
    : k === 'topology' ? '拓扑'
    : k === 'host' ? '宿主机'
    : '指标'
}
function scoreColor(s: number) { return s >= 0.8 ? '#ff4d4f' : s >= 0.6 ? '#f0b429' : '#7db8ff' }

// ── 宿主机水位卡片 ──
// 只展示百分比类与吞吐类，B/s 归一化到「相对 100MB/s」的条宽
const hostMetricList = computed(() => {
  const m = rca.value?.host?.metrics || {}
  return Object.entries(m).map(([key, v]) => ({ key, ...(v as RcaHostMetric) }))
})

function fmtHostValue(m: any) {
  const max = typeof m.max === 'number' ? m.max : null
  const avg = typeof m.avg === 'number' ? m.avg : null
  if (max === null && avg === null) return '—'
  if (m.unit === 'B/s') {
    const fmt = (v: number) => (v >= 1048576 ? `${(v / 1048576).toFixed(1)} MB/s` : `${(v / 1024).toFixed(0)} KB/s`)
    return max === null ? fmt(avg!) : `${avg === null ? '—' : fmt(avg)} / ${fmt(max)}`
  }
  return max === null ? `${avg}%` : `${avg === null ? '—' : avg}% / ${max}%`
}

function hostGaugePct(m: any) {
  const max = typeof m.max === 'number' ? m.max : 0
  // 吞吐类按 100MB/s 上限折算，百分比类直接用原值
  const pct = m.unit === 'B/s' ? (max / (100 * 1048576)) * 100 : max
  return Math.min(100, Math.max(0, Math.round(pct)))
}

function hostGaugeColor(m: any) {
  const pct = hostGaugePct(m)
  if (pct >= 90) return '#ff4d4f'
  if (pct >= 70) return '#f0b429'
  return '#00d9a5'
}

// ── 数据加载 ──
async function loadBasics() {
  try {
    const res: any = await http.get('/instances', { params: { page: 1, page_size: 100 } })
    instances.value = res.items || res || []
    if (!instanceId.value && instances.value.length) instanceId.value = instances.value[0].id
  } catch { instances.value = [] }
  try { status.value = await aiopsApi.status() } catch { status.value = null }
  await loadReports()
}

async function loadReports() {
  try {
    const res = await aiopsApi.reports({ page: 1, page_size: 30 })
    reports.value = res.items
  } catch { reports.value = [] }
}

async function openReport(id: number) {
  try {
    const r: any = await aiopsApi.report(id)
    result.value = {
      report_id: r.id, instance_id: r.instance_id, question: r.question, summary: r.summary,
      level: r.level, confidence: r.confidence, root_causes: r.root_causes || [],
      evidence: r.evidence || [], actions: r.actions || [], timeline: r.timeline || [],
      tool_calls: [], steps: r.steps, duration_ms: r.duration_ms, status: r.status,
      error: r.error, model: r.model,
    }
    tab.value = 'diagnose'
  } catch (e: any) {
    alert(e?.detail || '加载报告失败')
  }
}

async function runDiagnose() {
  if (!question.value.trim()) return
  diagnosing.value = true
  elapsed.value = 0
  result.value = null
  elapsedTimer = setInterval(() => { elapsed.value++ }, 1000)
  try {
    result.value = await aiopsApi.diagnose({
      question: question.value.trim(),
      instance_id: instanceId.value || null,
    })
    await loadReports()
  } catch (e: any) {
    alert(e?.detail || '诊断失败')
  } finally {
    diagnosing.value = false
    clearInterval(elapsedTimer)
  }
}

async function generateActions() {
  if (!result.value?.report_id) return
  creatingActions.value = true
  try {
    const res = await aiopsApi.createActions(result.value.report_id)
    alert(`已生成 ${res.created} 条处置动作，请到「处置中心」提交审批。`)
  } catch (e: any) {
    alert(e?.detail || '生成失败')
  } finally {
    creatingActions.value = false
  }
}

async function loadRca() {
  if (!instanceId.value) return
  rcaLoading.value = true
  try {
    rca.value = await aiopsApi.rca({ instance_id: instanceId.value, window_minutes: rcaWindow.value })
  } catch (e: any) {
    rca.value = null
    if (e?.detail) alert(e.detail)
  } finally {
    rcaLoading.value = false
  }
}

async function loadCapacity() {
  if (!instanceId.value) return
  capacityLoading.value = true
  try {
    capacity.value = await aiopsApi.capacity(instanceId.value, 7)
    await nextTick()
    renderCapacityChart()
  } catch (e: any) {
    capacity.value = null
    if (e?.detail) alert(e.detail)
  } finally {
    capacityLoading.value = false
  }
}

async function renderCapacityChart() {
  if (!capacity.value?.available) return
  if (!echarts) echarts = await import('echarts')
  const base = {
    grid: { left: 44, right: 12, top: 16, bottom: 28 },
    tooltip: { trigger: 'axis' },
    xAxis: { type: 'category', axisLabel: { color: '#6b7280', fontSize: 10 }, axisLine: { lineStyle: { color: 'rgba(255,255,255,0.1)' } } },
    yAxis: { type: 'value', axisLabel: { color: '#6b7280', fontSize: 10 }, splitLine: { lineStyle: { color: 'rgba(255,255,255,0.05)' } } },
  }

  if (diskChartEl.value && capacity.value.disk) {
    if (!diskChart) diskChart = echarts.init(diskChartEl.value)
    const pts = capacity.value.disk.points || []
    const fc = capacity.value.disk.forecast || []
    diskChart.setOption({
      ...base,
      xAxis: { ...base.xAxis, data: [...pts.map(p => p.date.slice(5)), ...fc.map(f => `+${f.days}d`)] },
      series: [{
        type: 'line', smooth: true, showSymbol: false,
        data: [...pts.map(p => p.value), ...fc.map(() => null)],
        areaStyle: { color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
          { offset: 0, color: 'rgba(30,144,255,0.25)' }, { offset: 1, color: 'rgba(30,144,255,0)' }]) },
        lineStyle: { color: '#1e90ff', width: 2 },
      }, {
        type: 'line', showSymbol: true, symbolSize: 4,
        data: [...pts.map(() => null), ...(pts.length ? [pts[pts.length - 1].value] : []), ...fc.map(f => f.value)].slice(0, pts.length + fc.length),
        lineStyle: { color: '#f0b429', type: 'dashed', width: 1.5 },
        itemStyle: { color: '#f0b429' },
      }],
    }, true)
  }

  if (connChartEl.value && capacity.value.connections) {
    if (!connChart) connChart = echarts.init(connChartEl.value)
    const pts = capacity.value.connections.points || []
    const fc = capacity.value.connections.forecast || []
    connChart.setOption({
      ...base,
      xAxis: { ...base.xAxis, data: [...pts.map(p => p.date.slice(5)), ...fc.map(f => `+${f.days}d`)] },
      series: [{
        type: 'line', smooth: true, showSymbol: false,
        data: [...pts.map(p => p.value), ...(pts.length ? [pts[pts.length - 1].value] : []), ...fc.map(f => f.value)],
        areaStyle: { color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
          { offset: 0, color: 'rgba(0,217,165,0.22)' }, { offset: 1, color: 'rgba(0,217,165,0)' }]) },
        lineStyle: { color: '#00d9a5', width: 2 },
      }],
    }, true)
  }
}

async function loadSlowSql() {
  if (!instanceId.value) return
  slowLoading.value = true
  try {
    slowSql.value = await aiopsApi.slowSql({ instance_id: instanceId.value, limit: 10 })
  } catch (e: any) {
    slowSql.value = null
    if (e?.detail) alert(e.detail)
  } finally {
    slowLoading.value = false
  }
}

function switchTab(key: string) {
  tab.value = key
  if (key === 'rca' && !rca.value) loadRca()
  if (key === 'capacity' && !capacity.value) loadCapacity()
  if (key === 'slow' && !slowSql.value) loadSlowSql()
}

watch(instanceId, () => {
  rca.value = null; capacity.value = null; slowSql.value = null
  if (tab.value === 'rca') loadRca()
  if (tab.value === 'capacity') loadCapacity()
  if (tab.value === 'slow') loadSlowSql()
})

function onResize() {
  diskChart?.resize(); connChart?.resize()
}

onMounted(async () => {
  await loadBasics()
  window.addEventListener('resize', onResize)
})
onUnmounted(() => {
  window.removeEventListener('resize', onResize)
  clearInterval(elapsedTimer)
  diskChart?.dispose(); connChart?.dispose()
})
</script>
