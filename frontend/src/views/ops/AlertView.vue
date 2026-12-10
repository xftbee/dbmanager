<template>
  <div class="h-full overflow-y-auto" style="background: #111827">
    <div class="px-5 py-4">

      <!-- Header -->
      <div class="flex items-center justify-between mb-4">
        <div class="flex items-center gap-2">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center"
            style="background: rgba(239,68,68,0.12); border: 1px solid rgba(239,68,68,0.25)">
            <Bell class="w-4 h-4 text-red-400" />
          </div>
          <div>
            <h1 class="text-base font-bold text-white">告警中心</h1>
            <p class="text-[11px] text-gray-600">指标阈值规则 · 告警事件流 · 通知渠道</p>
          </div>
        </div>
        <button @click="reloadAll" :disabled="loading"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white transition"
          style="border: 1px solid rgba(255,255,255,0.08)">
          <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
        </button>
      </div>

      <!-- Stats -->
      <div class="grid grid-cols-5 gap-3 mb-4">
        <div v-for="c in statCards" :key="c.label" class="rounded-xl px-4 py-3"
          :style="`background: ${c.bg}; border: 1px solid ${c.border}`">
          <p class="text-lg font-bold font-mono" :style="`color: ${c.color}`">{{ c.value }}</p>
          <p class="text-[11px] text-gray-500">{{ c.label }}</p>
        </div>
      </div>

      <!-- 维护窗口横幅：静默生效时必须显眼，否则「告警怎么不响」会变成一次排查 -->
      <div v-if="bannerText" class="flex items-center gap-2 px-3 py-2 rounded-xl mb-4"
        style="background: rgba(255,193,7,0.08); border: 1px solid rgba(255,193,7,0.25)">
        <BellOff class="w-3.5 h-3.5 text-amber-400 shrink-0" />
        <span class="text-[11px] text-amber-300 truncate">{{ bannerText }}</span>
        <button @click="switchTab('maintenance')"
          class="ml-auto text-[11px] text-amber-400 hover:text-amber-200 shrink-0">查看</button>
      </div>

      <!-- Tabs -->
      <div class="flex mb-4" style="border-bottom: 1px solid rgba(255,255,255,0.07)">
        <button v-for="t in tabs" :key="t.key" @click="switchTab(t.key)"
          class="px-4 py-2 text-sm transition-all relative"
          :class="activeTab === t.key ? 'text-white' : 'text-gray-500 hover:text-gray-300'">
          {{ t.label }}
          <div v-if="activeTab === t.key" class="absolute bottom-0 left-0 right-0 h-[2px]"
            style="background: #1E90FF" />
        </button>
      </div>

      <!-- 这两个面板自带加载态与错误态，不能套在外层 spinner 下面（否则会一直转）。
           用一个 template 收敛成链头，避免把下面的 v-else-if 链拆散。 -->
      <template v-if="activeTab === 'quality' || activeTab === 'maintenance' || activeTab === 'oncall' || activeTab === 'playbook'">
        <AlertQualityPanel v-if="activeTab === 'quality'" />
        <MaintenanceWindowPanel v-else-if="activeTab === 'maintenance'" @changed="reloadAll" />
        <OncallPanel v-else-if="activeTab === 'oncall'" @changed="reloadAll" />
        <PlaybookPanel v-else :event-id="playbookEventId" @changed="reloadAll" />
      </template>

      <div v-else-if="loading" class="flex items-center justify-center h-40">
        <Loader2 class="w-5 h-5 text-primary animate-spin" />
      </div>

      <!-- ============ 事件流 ============ -->
      <div v-else-if="activeTab === 'events'">
        <div class="flex items-center gap-2 mb-3 flex-wrap">
          <select v-model="eventFilter.status" @change="loadEvents"
            class="px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
            <option value="" style="background: #1a2744">全部状态</option>
            <option value="firing" style="background: #1a2744">触发中</option>
            <option value="pending" style="background: #1a2744">待确认</option>
            <option value="ack" style="background: #1a2744">已确认</option>
            <option value="resolved" style="background: #1a2744">已恢复</option>
          </select>
          <select v-model="eventFilter.level" @change="loadEvents"
            class="px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
            <option value="" style="background: #1a2744">全部级别</option>
            <option value="critical" style="background: #1a2744">严重</option>
            <option value="warning" style="background: #1a2744">警告</option>
            <option value="info" style="background: #1a2744">提示</option>
          </select>
          <span class="ml-auto text-xs text-gray-600 font-mono">共 {{ eventTotal }} 条</span>
        </div>

        <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
          <table class="w-full border-collapse text-xs">
            <thead>
              <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                <th v-for="h in ['级别', '规则/指标', '实例', '当前值', '阈值', '状态', '触发时间', '误报判定', '操作']" :key="h"
                  class="px-3 py-2.5 text-left text-gray-500 font-semibold whitespace-nowrap">{{ h }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="ev in events" :key="ev.id"
                style="border-bottom: 1px solid rgba(255,255,255,0.04)" class="hover:bg-white/[0.02]">
                <td class="px-3 py-2">
                  <span class="px-2 py-0.5 rounded text-[10px] font-bold" :style="levelStyle(ev.level)">
                    {{ levelText(ev.level) }}
                  </span>
                </td>
                <td class="px-3 py-2">
                  <p class="text-gray-300">{{ ev.rule_name || metricLabel(ev.metric) }}</p>
                  <p class="text-[10px] text-gray-600">{{ metricLabel(ev.metric) }}
                    <span v-if="ev.source === 'baseline'" class="ml-1 text-purple-400">· 基线异常</span>
                    <!-- 静默过的事件必须能一眼认出来：否则「这条为什么没收到通知」无从解释 -->
                    <span v-if="ev.silenced" class="ml-1 px-1 rounded text-amber-400"
                      style="background: rgba(255,193,7,0.12)"
                      :title="`发出时被维护窗口「${ev.silence_reason || '维护'}」静默`">· 已静默</span>
                  </p>
                </td>
                <td class="px-3 py-2 text-gray-400">{{ ev.instance_name || ev.instance_id }}</td>
                <td class="px-3 py-2 font-mono text-gray-300">{{ fmtNum(ev.metric_value) }}</td>
                <td class="px-3 py-2 font-mono text-gray-600">{{ fmtNum(ev.threshold) }}</td>
                <td class="px-3 py-2">
                  <span class="px-2 py-0.5 rounded text-[10px]" :style="statusStyle(ev.status)">
                    {{ statusText(ev.status) }}
                  </span>
                  <!-- 升级进度：不说清「叫到第几级了」，值班人无法判断这事有没有人在推 -->
                  <span v-if="ev.escalation_policy_id" class="ml-1 px-1 py-0.5 rounded text-[10px] font-mono"
                    :style="escalationBadgeStyle(ev.escalation_state)"
                    :title="ESCALATION_STATE_TEXT[ev.escalation_state || ''] || '升级'">
                    {{ escalationBadgeText(ev) }}
                  </span>
                </td>
                <td class="px-3 py-2 text-gray-500 font-mono text-[11px]">{{ fmtTime(ev.fired_at) }}</td>
                <td class="px-3 py-2">
                  <select :value="fpValue(ev)" @change="onFeedback(ev, $event)"
                    :disabled="feedbacking === ev.id"
                    class="px-1.5 py-1 text-[11px] rounded text-gray-300 focus:outline-none appearance-none disabled:opacity-40"
                    :style="fpSelectStyle(ev)">
                    <option value="" style="background: #1a2744">未判定</option>
                    <option value="true" style="background: #1a2744">误报</option>
                    <option value="false" style="background: #1a2744">真实</option>
                  </select>
                </td>
                <td class="px-3 py-2">
                  <div class="flex items-center gap-1.5">
                    <button v-if="ev.status === 'firing' || ev.status === 'pending'"
                      @click="ackEvent(ev)" class="text-[11px] px-2 py-0.5 rounded text-yellow-400 hover:bg-yellow-400/10">
                      确认
                    </button>
                    <button v-if="ev.status !== 'resolved'"
                      @click="resolveEvent(ev)" class="text-[11px] px-2 py-0.5 rounded text-emerald-400 hover:bg-emerald-400/10">
                      关闭
                    </button>
                    <!-- 处置剧本只从事件入口触发：没有事件就没有「治什么」的上下文 -->
                    <button v-if="ev.status !== 'resolved'" @click="gotoCrew(ev)"
                      class="text-[11px] px-2 py-0.5 rounded text-primary hover:bg-primary/10">
                      剧本
                    </button>
                    <span v-if="ev.status === 'resolved'" class="text-[11px] text-gray-700">已闭环</span>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
          <div v-if="!events.length" class="flex flex-col items-center justify-center py-12 text-gray-700 text-xs">
            <ShieldCheck class="w-8 h-8 mb-2 opacity-20" />
            <p>暂无告警事件</p>
            <p class="text-[11px] mt-1">规则触发后事件将出现在这里（评估器每 30s 运行一次）</p>
          </div>
        </div>

        <div v-if="eventTotal > eventFilter.page_size" class="flex items-center justify-center gap-2 mt-3">
          <button @click="changePage(-1)" :disabled="eventFilter.page <= 1"
            class="px-2.5 py-1 text-xs rounded text-gray-400 disabled:opacity-30"
            style="border: 1px solid rgba(255,255,255,0.08)">上一页</button>
          <span class="text-xs text-gray-600 font-mono">{{ eventFilter.page }} / {{ totalPages }}</span>
          <button @click="changePage(1)" :disabled="eventFilter.page >= totalPages"
            class="px-2.5 py-1 text-xs rounded text-gray-400 disabled:opacity-30"
            style="border: 1px solid rgba(255,255,255,0.08)">下一页</button>
        </div>
      </div>

      <!-- ============ 规则 ============ -->
      <div v-else-if="activeTab === 'rules'">
        <div class="flex justify-end mb-3">
          <button @click="openRuleModal()"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-white"
            style="background: #1E90FF">
            <Plus class="w-3.5 h-3.5" /> 新建规则
          </button>
        </div>
        <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
          <table class="w-full border-collapse text-xs">
            <thead>
              <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                <th v-for="h in ['规则名', '条件', '持续', '级别', '冷却', '启用', '操作']" :key="h"
                  class="px-3 py-2.5 text-left text-gray-500 font-semibold whitespace-nowrap">{{ h }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in rules" :key="r.id"
                style="border-bottom: 1px solid rgba(255,255,255,0.04)" class="hover:bg-white/[0.02]">
                <td class="px-3 py-2 text-gray-300">
                  {{ r.name }}
                  <!-- 规则有没有绑升级策略，必须在这里能看出来：
                       「半夜没人接电话」最常见的原因就是规则根本没配升级 -->
                  <span v-if="r.escalation_policy_id"
                    class="ml-1.5 px-1 py-0.5 rounded text-[10px]"
                    style="background: rgba(30,144,255,0.12); color: #6CB4FF">
                    ⬆ {{ policyName(r.escalation_policy_id) }}
                  </span>
                  <span v-else class="ml-1.5 px-1 py-0.5 rounded text-[10px]"
                    style="background: rgba(255,255,255,0.04); color: #6b7280">不升级</span>
                </td>
                <td class="px-3 py-2 font-mono text-gray-400">
                  {{ metricLabel(r.metric) }} {{ opLabel(r.operator) }} {{ r.threshold }}
                </td>
                <td class="px-3 py-2 text-gray-500">{{ r.for_seconds }}s</td>
                <td class="px-3 py-2">
                  <span class="px-2 py-0.5 rounded text-[10px]" :style="levelStyle(r.level)">
                    {{ levelText(r.level) }}
                  </span>
                </td>
                <td class="px-3 py-2 text-gray-500">{{ r.cooldown_minutes }}min</td>
                <td class="px-3 py-2">
                  <button @click="toggleRule(r)"
                    class="w-9 h-4 rounded-full transition-all relative"
                    :style="r.enabled ? 'background: #00D9A5' : 'background: rgba(255,255,255,0.15)'">
                    <span class="absolute top-0.5 w-3 h-3 rounded-full bg-white transition-all"
                      :style="r.enabled ? 'left: 22px' : 'left: 2px'" />
                  </button>
                </td>
                <td class="px-3 py-2">
                  <div class="flex items-center gap-1.5">
                    <button @click="openRuleModal(r)" class="text-[11px] px-2 py-0.5 rounded text-blue-400 hover:bg-blue-400/10">编辑</button>
                    <button @click="deleteRule(r)" class="text-[11px] px-2 py-0.5 rounded text-red-400 hover:bg-red-400/10">删除</button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
          <div v-if="!rules.length" class="flex flex-col items-center justify-center py-12 text-gray-700 text-xs">
            <Bell class="w-8 h-8 mb-2 opacity-20" />
            <p>还没有告警规则</p>
            <p class="text-[11px] mt-1">新建规则后，评估器会每 30 秒检查一次是否满足条件</p>
          </div>
        </div>
      </div>

      <!-- ============ 规则模板 ============ -->
      <div v-else-if="activeTab === 'templates'">
        <div class="rounded-xl px-4 py-3 mb-3"
          style="background: rgba(30,144,255,0.05); border: 1px solid rgba(30,144,255,0.18)">
          <p class="text-[11px] leading-relaxed" style="color:#8b949e">
            模板是<b class="text-gray-300">按库类型预置的阈值集</b>（MySQL 18 条，PG / OceanBase / Oracle 各一套）。
            套用只装<b class="text-gray-300">该实例真正能出数</b>的规则 —— 指标还没采集的会被跳过并给出原因，
            避免装进去一堆永不触发的死规则，让人误以为已经在监控。
          </p>
        </div>

        <div class="flex items-center gap-2 mb-3 flex-wrap">
          <select v-model.number="tplInstanceId" @change="loadTemplates"
            class="px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
            <option :value="0" style="background: #1a2744">选择实例</option>
            <option v-for="i in instances" :key="i.id" :value="i.id" style="background: #1a2744">
              {{ i.name }}（{{ i.db_type }}）
            </option>
          </select>
          <label class="flex items-center gap-1.5 text-[11px] text-gray-500">
            <input type="checkbox" v-model="tplOverwrite" /> 覆盖已存在同名规则
          </label>
          <button @click="applyTemplates" :disabled="tplApplying || !tplInstanceId"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-white disabled:opacity-40"
            style="background: #1E90FF">
            <ShieldCheck class="w-3.5 h-3.5" /> {{ tplApplying ? '套用中…' : '套用到该实例' }}
          </button>
          <span v-if="tplStatus" class="text-[11px] text-gray-600">
            模板 {{ tplStatus.template_total }} 条 · 已装
            <b style="color:#00D9A5">{{ tplStatus.installed }}</b> · 可装
            <b style="color:#60a5fa">{{ tplStatus.installable }}</b> · 待接入
            <b style="color:#6b7280">{{ tplStatus.blocked }}</b>
          </span>
        </div>

        <p v-if="tplMsg" class="text-[11px] mb-2" :style="`color:${tplOk ? '#00D9A5' : '#FF4757'}`">{{ tplMsg }}</p>

        <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
          <table class="w-full border-collapse text-xs">
            <thead>
              <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                <th v-for="h in ['规则名', '指标', '条件', '持续', '级别', '说明', '状态']" :key="h"
                  class="px-3 py-2.5 text-left text-gray-500 font-semibold whitespace-nowrap">{{ h }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="t in tplItems" :key="t.id"
                :style="{ borderBottom: '1px solid rgba(255,255,255,0.04)', opacity: t.available ? 1 : 0.45 }">
                <td class="px-3 py-2 text-gray-300">{{ t.name }}</td>
                <td class="px-3 py-2 text-gray-400">{{ t.metric_title }}</td>
                <td class="px-3 py-2 font-mono text-gray-400">{{ opLabel(t.operator) }} {{ t.threshold }}<span class="text-gray-600">{{ t.unit }}</span></td>
                <td class="px-3 py-2 text-gray-500">{{ t.for_seconds }}s</td>
                <td class="px-3 py-2">
                  <span class="px-2 py-0.5 rounded text-[10px]" :style="levelStyle(t.level)">{{ levelText(t.level) }}</span>
                </td>
                <td class="px-3 py-2 text-gray-600 text-[11px] max-w-xs">{{ t.description }}</td>
                <td class="px-3 py-2 whitespace-nowrap">
                  <span v-if="t.installed" class="text-[10px] px-1.5 py-0.5 rounded"
                    :style="t.threshold_changed
                      ? 'background: rgba(255,193,7,0.12); color:#ffc107'
                      : 'background: rgba(0,217,165,0.12); color:#00D9A5'">
                    {{ t.threshold_changed ? '已装（阈值已改）' : '已装' }}
                  </span>
                  <span v-else-if="t.available" class="text-[10px] px-1.5 py-0.5 rounded"
                    style="background: rgba(30,144,255,0.12); color:#60a5fa">可装</span>
                  <span v-else class="text-[10px] text-gray-600" :title="t.unavailable_reason">待接入</span>
                </td>
              </tr>
            </tbody>
          </table>
          <div v-if="!tplItems.length" class="py-12 text-center text-xs text-gray-700">
            {{ tplInstanceId ? '该库类型暂无规则模板' : '先选择一个实例' }}
          </div>
        </div>
      </div>

      <!-- ============ 渠道 ============ -->
      <div v-else-if="activeTab === 'channels'">
        <div class="flex justify-end mb-3">
          <button @click="showChannelModal = true"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-white"
            style="background: #1E90FF">
            <Plus class="w-3.5 h-3.5" /> 新建渠道
          </button>
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div v-for="ch in channels" :key="ch.id" class="rounded-xl px-4 py-3"
            style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
            <div class="flex items-center gap-2 mb-1">
              <span class="text-sm font-semibold text-gray-200">{{ ch.name }}</span>
              <span class="px-1.5 py-0.5 rounded text-[10px] text-gray-400"
                style="background: rgba(255,255,255,0.06)">{{ ch.channel_type }}</span>
              <span class="ml-auto w-1.5 h-1.5 rounded-full"
                :style="{ background: ch.enabled ? '#00D9A5' : '#6b7280' }" />
            </div>
            <p class="text-[11px] text-gray-600 font-mono truncate">{{ ch.url_masked }}</p>
            <div class="flex items-center gap-2 mt-2">
              <button @click="testChannel(ch)" :disabled="testingChannel === ch.id"
                class="text-[11px] px-2 py-0.5 rounded text-blue-400 hover:bg-blue-400/10 disabled:opacity-40">
                {{ testingChannel === ch.id ? '发送中...' : '测试' }}
              </button>
              <button @click="deleteChannel(ch)" class="text-[11px] px-2 py-0.5 rounded text-red-400 hover:bg-red-400/10">删除</button>
            </div>
          </div>
          <div v-if="!channels.length" class="col-span-2 flex flex-col items-center justify-center py-12 text-gray-700 text-xs rounded-xl"
            style="border: 1px dashed rgba(255,255,255,0.08)">
            <Webhook class="w-8 h-8 mb-2 opacity-20" />
            <p>还没有通知渠道</p>
            <p class="text-[11px] mt-1">支持飞书 / 企业微信 / 钉钉 / 通用 Webhook</p>
          </div>
        </div>
      </div>

      <!-- ============ 规则弹窗 ============ -->
      <div v-if="showRuleModal" class="fixed inset-0 z-50 flex items-center justify-center"
        style="background: rgba(0,0,0,0.6)" @click.self="showRuleModal = false">
        <div class="rounded-xl w-[520px] max-h-[85vh] overflow-y-auto p-5"
          style="background: #1a2744; border: 1px solid rgba(255,255,255,0.1)">
          <h3 class="text-sm font-bold text-white mb-4">{{ ruleForm.id ? '编辑规则' : '新建告警规则' }}</h3>

          <div class="space-y-3">
            <div>
              <label class="text-[11px] text-gray-500 block mb-1">规则名称</label>
              <input v-model="ruleForm.name" placeholder="如：连接使用率超过 80%"
                class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
            </div>
            <div>
              <label class="text-[11px] text-gray-500 block mb-1">实例</label>
              <select v-model.number="ruleForm.instance_id" :disabled="!!ruleForm.id"
                class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none disabled:opacity-50"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
                <option v-for="i in instances" :key="i.id" :value="i.id" style="background: #1a2744">
                  {{ i.name }} ({{ i.host }})
                </option>
              </select>
            </div>
            <div class="grid grid-cols-3 gap-2">
              <div class="col-span-2">
                <label class="text-[11px] text-gray-500 block mb-1">指标</label>
                <select v-model="ruleForm.metric"
                  class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
                  style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
                  <option v-for="m in METRIC_OPTIONS" :key="m.key" :value="m.key" style="background: #1a2744">
                    {{ m.label }}{{ m.unit ? ` (${m.unit})` : '' }}
                  </option>
                </select>
              </div>
              <div>
                <label class="text-[11px] text-gray-500 block mb-1">条件</label>
                <select v-model="ruleForm.operator"
                  class="w-full px-2 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
                  style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
                  <option v-for="o in OPERATOR_OPTIONS" :key="o.key" :value="o.key" style="background: #1a2744">
                    {{ o.label }}
                  </option>
                </select>
              </div>
            </div>
            <div class="grid grid-cols-2 gap-2">
              <div>
                <label class="text-[11px] text-gray-500 block mb-1">阈值</label>
                <input v-model.number="ruleForm.threshold" type="number" step="any"
                  class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none font-mono"
                  style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
              </div>
              <div>
                <label class="text-[11px] text-gray-500 block mb-1">持续秒数（0=立即）</label>
                <input v-model.number="ruleForm.for_seconds" type="number" min="0"
                  class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none font-mono"
                  style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
              </div>
            </div>
            <div class="grid grid-cols-2 gap-2">
              <div>
                <label class="text-[11px] text-gray-500 block mb-1">级别</label>
                <select v-model="ruleForm.level"
                  class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
                  style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
                  <option value="critical" style="background: #1a2744">严重</option>
                  <option value="warning" style="background: #1a2744">警告</option>
                  <option value="info" style="background: #1a2744">提示</option>
                </select>
              </div>
              <div>
                <label class="text-[11px] text-gray-500 block mb-1">冷却（分钟）</label>
                <input v-model.number="ruleForm.cooldown_minutes" type="number" min="0"
                  class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none font-mono"
                  style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
              </div>
            </div>
            <div>
              <label class="text-[11px] text-gray-500 block mb-1">通知渠道（可多选）</label>
              <div class="flex flex-wrap gap-2">
                <button v-for="ch in channels" :key="ch.id" @click="toggleChannelSel(ch.id)"
                  class="px-2.5 py-1 text-[11px] rounded-lg transition-all"
                  :style="ruleForm.channel_ids?.includes(ch.id)
                    ? 'background: rgba(30,144,255,0.2); border: 1px solid rgba(30,144,255,0.4); color: #60a5fa'
                    : 'background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.1); color: #9ca3af'">
                  {{ ch.name }}
                </button>
                <span v-if="!channels.length" class="text-[11px] text-gray-600">尚未配置渠道，事件只会留在平台内</span>
              </div>
            </div>
            <div>
              <label class="text-[11px] text-gray-500 block mb-1">
                升级策略
                <span class="text-gray-700">— 没人确认就按策略逐级通知，不选则不升级</span>
              </label>
              <select :value="ruleForm.escalation_policy_id ?? 0"
                @change="ruleForm.escalation_policy_id = Number(($event.target as HTMLSelectElement).value) || null"
                class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
                <option :value="0" style="background: #1a2744">不升级</option>
                <option v-for="p in policies" :key="p.id" :value="p.id" style="background: #1a2744">
                  {{ p.name }}{{ p.steps.length ? '（' + p.steps.length + ' 级）' : '' }}
                </option>
              </select>
              <p v-if="!policies.length" class="text-[10px] mt-1" style="color: #FFA502">
                还没有升级策略，可在「值班升级」页签创建
              </p>
            </div>
          </div>

          <div class="flex justify-end gap-2 mt-5">
            <button @click="showRuleModal = false"
              class="px-3 py-1.5 text-xs rounded-lg text-gray-400"
              style="border: 1px solid rgba(255,255,255,0.1)">取消</button>
            <button @click="saveRule" :disabled="saving"
              class="px-3 py-1.5 text-xs rounded-lg text-white disabled:opacity-50"
              style="background: #1E90FF">{{ saving ? '保存中...' : '保存' }}</button>
          </div>
        </div>
      </div>

      <!-- ============ 渠道弹窗 ============ -->
      <div v-if="showChannelModal" class="fixed inset-0 z-50 flex items-center justify-center"
        style="background: rgba(0,0,0,0.6)" @click.self="showChannelModal = false">
        <div class="rounded-xl w-[460px] p-5"
          style="background: #1a2744; border: 1px solid rgba(255,255,255,0.1)">
          <h3 class="text-sm font-bold text-white mb-4">新建通知渠道</h3>
          <div class="space-y-3">
            <div>
              <label class="text-[11px] text-gray-500 block mb-1">渠道名称</label>
              <input v-model="channelForm.name" placeholder="如：运维飞书群"
                class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
            </div>
            <div>
              <label class="text-[11px] text-gray-500 block mb-1">类型</label>
              <select v-model="channelForm.channel_type"
                class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
                <option value="feishu" style="background: #1a2744">飞书机器人</option>
                <option value="wecom" style="background: #1a2744">企业微信机器人</option>
                <option value="dingtalk" style="background: #1a2744">钉钉机器人</option>
                <option value="generic" style="background: #1a2744">通用 Webhook</option>
              </select>
            </div>
            <div>
              <label class="text-[11px] text-gray-500 block mb-1">Webhook 地址（加密存储，保存后不可查看）</label>
              <input v-model="channelForm.url" placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."
                class="w-full px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none font-mono"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
            </div>
          </div>
          <p v-if="channelError" class="text-[11px] text-red-400 mt-2">{{ channelError }}</p>
          <div class="flex justify-end gap-2 mt-5">
            <button @click="showChannelModal = false"
              class="px-3 py-1.5 text-xs rounded-lg text-gray-400"
              style="border: 1px solid rgba(255,255,255,0.1)">取消</button>
            <button @click="saveChannel" :disabled="saving"
              class="px-3 py-1.5 text-xs rounded-lg text-white disabled:opacity-50"
              style="background: #1E90FF">{{ saving ? '保存中...' : '保存' }}</button>
          </div>
        </div>
      </div>

    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, reactive, onMounted } from 'vue'
import { Bell, RefreshCw, Loader2, Plus, ShieldCheck, Webhook, BellOff } from 'lucide-vue-next'
import {
  alertApi, METRIC_OPTIONS, OPERATOR_OPTIONS, metricLabel,
  type AlertRule, type AlertEvent, type AlertChannel, type AlertStats,
} from '../../api/alert'
import { instanceApi } from '../../api/instance'
import { alertTemplateApi } from '../../api/metrics'
import { maintenanceApi, type ActiveWindow } from '../../api/maintenance'
import AlertQualityPanel from './AlertQualityPanel.vue'
import MaintenanceWindowPanel from './MaintenanceWindowPanel.vue'
import OncallPanel from './OncallPanel.vue'
import PlaybookPanel from './PlaybookPanel.vue'
import { oncallApi, ESCALATION_STATE_TEXT, type EscalationPolicy } from '../../api/oncall'
import { playbookApi, type Playbook } from '../../api/playbook'

const activeTab = ref('events')
const loading = ref(false)
const saving = ref(false)
const testingChannel = ref<number | null>(null)

const instances = ref<any[]>([])
const events = ref<AlertEvent[]>([])
const eventTotal = ref(0)
const rules = ref<AlertRule[]>([])
const channels = ref<AlertChannel[]>([])
const policies = ref<EscalationPolicy[]>([])
const stats = ref<AlertStats>({ pending: 0, firing: 0, ack: 0, resolved: 0, active_rules: 0 })

const eventFilter = reactive({ status: '', level: '', page: 1, page_size: 20 })

const tabs = [
  { key: 'events', label: '事件流' },
  { key: 'rules', label: '告警规则' },
  { key: 'templates', label: '规则模板' },
  { key: 'channels', label: '通知渠道' },
  { key: 'maintenance', label: '维护窗口' },
  { key: 'oncall', label: '值班升级' },
  { key: 'playbook', label: '剧本编排' },
  { key: 'quality', label: '质量看板' },
]

// ── 维护窗口（横幅）──
const activeWindows = ref<ActiveWindow[]>([])
const bannerText = computed(() => {
  if (!activeWindows.value.length) return ''
  const first = activeWindows.value[0]
  const end = (first.end_at || '').replace('T', ' ').slice(5, 16)
  const more = activeWindows.value.length > 1 ? ` 等 ${activeWindows.value.length} 个窗口` : ''
  const lv = first.levels.join('/')
  return `维护中：${first.name}${more} · 至 ${end} · 正在静默 ${lv}`
})

const loadActiveWindows = async () => {
  try {
    const res: any = await maintenanceApi.active()
    activeWindows.value = Array.isArray(res) ? res : (res?.data ?? [])
  } catch (e) {
    // 横幅加载失败不影响告警主流程，静默降级（不弹错）
    activeWindows.value = []
  }
}

// ── 规则模板 ──
const tplInstanceId = ref(0)
const tplStatus = ref<any>(null)
const tplOverwrite = ref(false)
const tplApplying = ref(false)
const tplMsg = ref('')
const tplOk = ref(true)
const tplItems = computed<any[]>(() => tplStatus.value?.items ?? [])

const loadTemplates = async () => {
  if (!tplInstanceId.value) { tplStatus.value = null; return }
  try {
    tplStatus.value = await alertTemplateApi.status(tplInstanceId.value)
  } catch (e: any) {
    tplMsg.value = '加载模板失败：' + (e?.detail || e?.message || e)
    tplOk.value = false
  }
}

const applyTemplates = async () => {
  if (!tplInstanceId.value) return
  tplApplying.value = true
  tplMsg.value = ''
  try {
    const res: any = await alertTemplateApi.apply({
      instance_id: tplInstanceId.value,
      overwrite: tplOverwrite.value,
    })
    tplOk.value = true
    tplMsg.value = res?.message || `已应用 ${res?.created ?? 0} 条规则`
    await Promise.all([loadTemplates(), loadRules(), loadStats()])
  } catch (e: any) {
    tplOk.value = false
    tplMsg.value = '套用失败：' + (e?.detail || e?.message || e)
  } finally {
    tplApplying.value = false
  }
}

const switchTab = (key: string) => {
  activeTab.value = key
  if (key === 'templates' && tplInstanceId.value) loadTemplates()
}

// 从事件流跳「剧本编排」：把事件号带过去，面板挂载时预填到启动表单，
// 免得人工再翻一遍事件 ID（翻错了跑起来是本实例之外的剧本）。
const playbookEventId = ref<number | null>(null)
const gotoCrew = (ev: AlertEvent) => {
  playbookEventId.value = ev.id
  switchTab('playbook')
}

const statCards = computed(() => [
  { label: '触发中', value: stats.value.firing, bg: 'rgba(255,71,87,0.08)', border: 'rgba(255,71,87,0.2)', color: '#FF4757' },
  { label: '待确认', value: stats.value.pending, bg: 'rgba(255,193,7,0.08)', border: 'rgba(255,193,7,0.2)', color: '#ffc107' },
  { label: '已确认', value: stats.value.ack, bg: 'rgba(30,144,255,0.08)', border: 'rgba(30,144,255,0.2)', color: '#60a5fa' },
  { label: '已恢复', value: stats.value.resolved, bg: 'rgba(0,217,165,0.08)', border: 'rgba(0,217,165,0.2)', color: '#00D9A5' },
  { label: '启用规则', value: stats.value.active_rules, bg: 'rgba(255,255,255,0.04)', border: 'rgba(255,255,255,0.1)', color: '#9ca3af' },
])

const totalPages = computed(() => Math.max(1, Math.ceil(eventTotal.value / eventFilter.page_size)))

// ── 样式辅助 ──
const levelStyle = (lv: string) => ({
  critical: 'background: rgba(255,71,87,0.15); color: #FF4757',
  warning: 'background: rgba(255,193,7,0.15); color: #ffc107',
  info: 'background: rgba(30,144,255,0.15); color: #60a5fa',
}[lv] ?? 'background: rgba(255,255,255,0.06); color: #9ca3af')

const levelText = (lv: string) => ({ critical: '严重', warning: '警告', info: '提示' }[lv] ?? lv)

const statusStyle = (st: string) => ({
  firing: 'background: rgba(255,71,87,0.15); color: #FF4757',
  pending: 'background: rgba(255,193,7,0.15); color: #ffc107',
  ack: 'background: rgba(30,144,255,0.15); color: #60a5fa',
  resolved: 'background: rgba(0,217,165,0.15); color: #00D9A5',
}[st] ?? 'background: rgba(255,255,255,0.06); color: #9ca3af')

const statusText = (st: string) =>
  ({ firing: '触发中', pending: '待确认', ack: '已确认', resolved: '已恢复' }[st] ?? st)

// ── 升级徽标 ──
const policyName = (id?: number | null) =>
  (policies.value.find(p => p.id === id)?.name ?? `策略#${id}`)

const escalationBadgeText = (ev: AlertEvent) => {
  const st = ev.escalation_state
  if (st === 'running') return `⬆ ${ev.escalation_step ?? 0}/${escalationTotal(ev)}`
  if (st === 'stopped_ack') return '⬆ 已停(确认)'
  if (st === 'stopped_resolved') return '⬆ 已停(恢复)'
  if (st === 'stopped_silenced') return '⬆ 静默未升级'
  if (st === 'exhausted') return `⬆ 已到末级 ${ev.escalation_step ?? 0}/${escalationTotal(ev)}`
  if (st === 'policy_unavailable') return '⬆ 策略不可用'
  return '⬆ 未开始'
}

const escalationTotal = (ev: AlertEvent) =>
  policies.value.find(p => p.id === ev.escalation_policy_id)?.steps.length ?? 0

const escalationBadgeStyle = (st?: string | null) => {
  if (st === 'running') return 'background: rgba(255,165,2,0.15); color: #FFA502'
  if (st === 'stopped_ack' || st === 'stopped_resolved')
    return 'background: rgba(46,213,115,0.12); color: #2ED573'
  if (st === 'stopped_silenced' || st === 'policy_unavailable')
    return 'background: rgba(255,255,255,0.05); color: #9ca3af'
  if (st === 'exhausted') return 'background: rgba(255,71,87,0.12); color: #FF4757'
  return 'background: rgba(255,255,255,0.05); color: #6b7280'
}

const opLabel = (op: string) => OPERATOR_OPTIONS.find(o => o.key === op)?.label ?? op

const fmtNum = (v: number | null | undefined) =>
  (v === null || v === undefined ? '-' : (Math.round(v * 100) / 100).toString())

const fmtTime = (t: string | null) => {
  if (!t) return '-'
  try { return new Date(t).toLocaleString('zh-CN', { hour12: false }) } catch { return t }
}

// ── 加载 ──
const loadInstances = async () => {
  try {
    const res: any = await instanceApi.list()
    instances.value = Array.isArray(res) ? res : (res?.data ?? [])
  } catch (e) { console.error('加载实例失败', e) }
}

const loadEvents = async () => {
  loading.value = true
  try {
    const res: any = await alertApi.listEvents({
      status: eventFilter.status || undefined,
      level: eventFilter.level || undefined,
      page: eventFilter.page,
      page_size: eventFilter.page_size,
    })
    events.value = res?.items ?? []
    eventTotal.value = res?.total ?? 0
  } catch (e) { console.error('加载事件失败', e) }
  finally { loading.value = false }
}

const loadRules = async () => {
  try {
    const res: any = await alertApi.listRules()
    rules.value = Array.isArray(res) ? res : (res?.data ?? [])
  } catch (e) { console.error('加载规则失败', e) }
}

const loadChannels = async () => {
  try {
    const res: any = await alertApi.listChannels()
    channels.value = Array.isArray(res) ? res : (res?.data ?? [])
  } catch (e) { console.error('加载渠道失败', e) }
}

const loadPolicies = async () => {
  try {
    const res: any = await oncallApi.listPolicies()
    policies.value = Array.isArray(res) ? res : (res?.data ?? [])
  } catch (e) { console.error('加载升级策略失败', e) }
}

const loadStats = async () => {
  try {
    const res: any = await alertApi.getStats()
    if (res) stats.value = res as AlertStats
  } catch (e) { console.error('加载统计失败', e) }
}

const reloadAll = async () => {
  loading.value = true
  await Promise.all([loadInstances(), loadRules(), loadChannels(), loadStats(),
                     loadActiveWindows(), loadPolicies()])
  await loadEvents()
  loading.value = false
}

const changePage = (delta: number) => {
  eventFilter.page = Math.min(totalPages.value, Math.max(1, eventFilter.page + delta))
  loadEvents()
}

// ── 事件操作 ──
const ackEvent = async (ev: AlertEvent) => {
  try {
    await alertApi.ackEvent(ev.id)
    await Promise.all([loadEvents(), loadStats()])
  } catch (e: any) { alert('确认失败: ' + (e?.detail || e?.message)) }
}

const resolveEvent = async (ev: AlertEvent) => {
  try {
    await alertApi.resolveEvent(ev.id)
    await Promise.all([loadEvents(), loadStats()])
  } catch (e: any) { alert('关闭失败: ' + (e?.detail || e?.message)) }
}

// ── 误报判定（三态）──
/**
 * select 的 value 只能是字符串，所以 true/false/null 要自己映射成 "true"/"false"/""。
 * 直接绑 ev.false_positive 会让「未判定(null)」和「误报」在某些浏览器里落到同一项。
 */
const feedbacking = ref<number | null>(null)
const fpValue = (ev: AlertEvent) =>
  ev.false_positive === true ? 'true' : ev.false_positive === false ? 'false' : ''

const fpSelectStyle = (ev: AlertEvent) => {
  const base = 'border: 1px solid '
  if (ev.false_positive === true) {
    return base + 'rgba(255,71,87,0.3); background: rgba(255,71,87,0.12); color: #FF4757'
  }
  if (ev.false_positive === false) {
    return base + 'rgba(0,217,165,0.25); background: rgba(0,217,165,0.10); color: #00D9A5'
  }
  return base + 'rgba(255,255,255,0.08); background: rgba(255,255,255,0.05); color: #6b7280'
}

const onFeedback = async (ev: AlertEvent, e: Event) => {
  const raw = (e.target as HTMLSelectElement).value
  // '' → null（撤销判定）；其余按字符串转布尔
  const next: boolean | null = raw === '' ? null : raw === 'true'
  feedbacking.value = ev.id
  try {
    await alertApi.feedbackEvent(ev.id, { false_positive: next })
    // 就地更新，不重拉列表：重拉会打断正在翻的页/筛选条件
    ev.false_positive = next
  } catch (err: any) {
    alert('判定失败: ' + (err?.detail || err?.message))
    // 失败时把 select 复原到实际值，避免界面显示成功、库里没变
    ;(e.target as HTMLSelectElement).value = fpValue(ev)
  } finally {
    feedbacking.value = null
  }
}

// ── 规则弹窗 ──
const showRuleModal = ref(false)
const ruleForm = reactive<Partial<AlertRule>>({
  name: '', instance_id: 0, metric: 'connection_usage_pct', operator: 'gt',
  threshold: 80, for_seconds: 0, level: 'warning', channel_ids: [], cooldown_minutes: 30,
  escalation_policy_id: null,
})

const openRuleModal = (rule?: AlertRule) => {
  if (rule) {
    Object.assign(ruleForm, { ...rule, channel_ids: [...(rule.channel_ids ?? [])] })
  } else {
    Object.assign(ruleForm, {
      id: undefined, name: '', instance_id: instances.value[0]?.id ?? 0,
      metric: 'connection_usage_pct', operator: 'gt', threshold: 80,
      for_seconds: 0, level: 'warning', channel_ids: [], cooldown_minutes: 30,
      escalation_policy_id: null,
    })
  }
  showRuleModal.value = true
}

const toggleChannelSel = (id: number) => {
  const list = ruleForm.channel_ids ?? []
  ruleForm.channel_ids = list.includes(id) ? list.filter(x => x !== id) : [...list, id]
}

const saveRule = async () => {
  if (!ruleForm.name || !ruleForm.instance_id) {
    alert('请填写规则名称并选择实例')
    return
  }
  saving.value = true
  try {
    if (ruleForm.id) await alertApi.updateRule(ruleForm.id, ruleForm)
    else await alertApi.createRule(ruleForm)
    showRuleModal.value = false
    await Promise.all([loadRules(), loadStats()])
  } catch (e: any) {
    alert('保存失败: ' + (e?.detail || e?.message))
  } finally { saving.value = false }
}

const toggleRule = async (rule: AlertRule) => {
  try {
    await alertApi.updateRule(rule.id, { enabled: !rule.enabled })
    await Promise.all([loadRules(), loadStats()])
  } catch (e: any) { alert('操作失败: ' + (e?.detail || e?.message)) }
}

const deleteRule = async (rule: AlertRule) => {
  if (!confirm(`确认删除规则「${rule.name}」？历史事件会保留。`)) return
  try {
    await alertApi.deleteRule(rule.id)
    await Promise.all([loadRules(), loadStats()])
  } catch (e: any) { alert('删除失败: ' + (e?.detail || e?.message)) }
}

// ── 渠道 ──
const showChannelModal = ref(false)
const channelError = ref('')
const channelForm = reactive({ name: '', channel_type: 'feishu', url: '' })

const saveChannel = async () => {
  channelError.value = ''
  if (!channelForm.name || !channelForm.url) {
    channelError.value = '请填写渠道名称与 Webhook 地址'
    return
  }
  saving.value = true
  try {
    await alertApi.createChannel({ ...channelForm })
    showChannelModal.value = false
    channelForm.name = ''
    channelForm.url = ''
    await loadChannels()
  } catch (e: any) {
    channelError.value = e?.detail || e?.message || '保存失败'
  } finally { saving.value = false }
}

const testChannel = async (ch: AlertChannel) => {
  testingChannel.value = ch.id
  try {
    const res: any = await alertApi.testChannel(ch.id)
    alert(res?.success ? '✅ 测试消息已发送，请检查群消息' : `❌ ${res?.message || '发送失败'}`)
  } catch (e: any) {
    alert('测试失败: ' + (e?.detail || e?.message))
  } finally { testingChannel.value = null }
}

const deleteChannel = async (ch: AlertChannel) => {
  if (!confirm(`确认删除渠道「${ch.name}」？引用它的规则将不再推送。`)) return
  try {
    await alertApi.deleteChannel(ch.id)
    await loadChannels()
  } catch (e: any) { alert('删除失败: ' + (e?.detail || e?.message)) }
}

onMounted(async () => {
  await reloadAll()
  tplInstanceId.value = instances.value[0]?.id ?? 0
})
</script>
