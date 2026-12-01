<template>
  <div class="h-full overflow-y-auto" style="background: #111827">
    <div class="px-5 py-4 max-w-7xl mx-auto">

      <!-- Page Header -->
      <div class="flex items-center justify-between mb-5">
        <div class="flex items-center gap-2">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center"
            style="background: rgba(30,144,255,0.12); border: 1px solid rgba(30,144,255,0.25)">
            <Activity class="w-4 h-4 text-primary" />
          </div>
          <div>
            <h1 class="text-base font-bold text-white">数据库监控</h1>
            <p class="text-[11px] text-gray-600">实时进程、会话、锁、慢查询监控</p>
          </div>
        </div>
        <div class="flex items-center gap-2">
          <!-- Instance Selector -->
          <select v-model="selectedInstanceId"
            @change="onInstanceChange"
            class="px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
            <option v-for="inst in instances" :key="inst.id" :value="inst.id" style="background: #1a2744">
              {{ inst.name }} ({{ inst.host }})
            </option>
          </select>
          <button @click="refreshAll"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-400
                   hover:text-gray-200 hover:bg-white/5 transition-all"
            style="border: 1px solid rgba(255,255,255,0.08)">
            <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
          </button>
        </div>
      </div>

      <!-- Stats Cards -->
      <div v-if="stats" class="grid grid-cols-5 gap-3 mb-5">
        <div v-for="card in statCards" :key="card.label"
          class="rounded-xl px-4 py-3 flex items-center gap-3 cursor-pointer transition-all hover:scale-[1.01]"
          :class="card.clickable ? 'hover:opacity-90' : ''"
          :style="`background: ${card.bg}; border: 1px solid ${card.border}`"
          @click="card.clickable && switchTab(card.tab)">
          <div class="w-8 h-8 rounded-lg flex items-center justify-center flex-shrink-0"
            :style="`background: ${card.iconBg}`">
            <component :is="card.icon" class="w-4 h-4" :style="`color: ${card.color}`" />
          </div>
          <div>
            <p class="text-lg font-bold text-white font-mono">{{ card.value }}</p>
            <p class="text-[11px] text-gray-500">{{ card.label }}</p>
          </div>
        </div>
      </div>

      <!-- MySQL Version Badge -->
      <div v-if="stats?.mysql_version" class="mb-4 flex items-center gap-2">
        <span class="tag text-[10px]"
          style="background: rgba(0,217,165,0.1); border: 1px solid rgba(0,217,165,0.25); color: #00D9A5">
          MySQL {{ stats.mysql_version }}
        </span>
        <span v-if="stats.uptime_seconds" class="tag text-[10px]"
          style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1); color: #9ca3af">
          在线 {{ formatUptime(stats.uptime_seconds) }}
        </span>
        <span class="tag text-[10px]"
          :style="stats.connection_usage_pct > 80
            ? 'background: rgba(255,71,87,0.1); border: 1px solid rgba(255,71,87,0.25); color: #FF4757'
            : 'background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1); color: #9ca3af'">
          连接使用率 {{ stats.connection_usage_pct }}%
        </span>
      </div>

      <!-- Tabs -->
      <div class="flex mb-4" style="border-bottom: 1px solid rgba(255,255,255,0.07)">
        <button v-for="tab in tabs" :key="tab.key"
          @click="activeTab = tab.key; loadTabData()"
          class="flex items-center gap-1.5 px-4 py-2 text-sm transition-all relative"
          :class="activeTab === tab.key ? 'text-white' : 'text-gray-500 hover:text-gray-300'">
          <component :is="tab.icon" class="w-3.5 h-3.5" />
          <span>{{ tab.label }}</span>
          <span v-if="tab.count !== undefined" class="ml-1 px-1.5 py-0.5 rounded-full text-[10px] font-bold"
            :style="tab.count > 0
              ? 'background: rgba(255,71,87,0.2); color: #FF4757'
              : 'background: rgba(0,217,165,0.2); color: #00D9A5'">
            {{ tab.count }}
          </span>
          <div v-if="activeTab === tab.key"
            class="absolute bottom-0 left-0 right-0 h-[2px]"
            style="background: #1E90FF"></div>
        </button>
      </div>

      <!-- Loading -->
      <div v-if="loading" class="flex items-center justify-center h-48">
        <Loader2 class="w-6 h-6 text-primary animate-spin" />
      </div>

      <!-- ===================== 指标趋势 ===================== -->
      <div v-else-if="activeTab === 'trend'">
        <div class="flex items-center gap-2 mb-3 flex-wrap">
          <select v-model="trendMetric"
            class="px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
            <optgroup v-for="g in trendMetricGroups" :key="g.label" :label="g.label"
              style="background: #1a2744; color: #8b9bb4">
              <option v-for="m in g.items" :key="m.key" :value="m.key" style="background: #1a2744">
                {{ m.label }}{{ m.host_only ? '（仅本机实例）' : '' }}
              </option>
            </optgroup>
          </select>
          <div class="flex rounded-lg overflow-hidden"
            style="border: 1px solid rgba(255,255,255,0.1)">
            <button v-for="r in trendRangeOptions" :key="r.key" @click="trendRange = r.key"
              class="px-3 py-1.5 text-xs transition-all"
              :class="trendRange === r.key ? 'text-white' : 'text-gray-500 hover:text-gray-300'"
              :style="trendRange === r.key ? 'background: rgba(30,144,255,0.2)' : 'background: rgba(255,255,255,0.03)'">
              {{ r.label }}
            </button>
          </div>
          <span v-if="trendData && !trendData.degraded" class="ml-auto text-xs text-gray-600 font-mono">
            {{ trendData.title }} · 共 {{ trendData.points.length }} 个数据点
          </span>
          <span v-else-if="trendData?.degraded"
            class="ml-auto tag text-[10px]"
            style="background: rgba(255,193,7,0.1); border: 1px solid rgba(255,193,7,0.25); color: #ffc107">
            采集服务未连接，暂无趋势数据
          </span>
        </div>
        <div v-if="trendLoading" class="flex items-center justify-center h-80">
          <Loader2 class="w-5 h-5 text-primary animate-spin" />
        </div>
        <div v-else-if="trendData && trendData.points.length"
          ref="trendChartEl" class="rounded-xl w-full"
          style="height: 380px; background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)" />
        <div v-else class="rounded-xl flex items-center justify-center"
          style="height: 380px; background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
          <div class="text-center text-gray-700 text-xs">
            <LineChart class="w-8 h-8 mx-auto mb-2 opacity-20" />
            <p>暂无趋势数据</p>
            <p class="text-[11px] mt-1">指标由 VictoriaMetrics 采集（15s 间隔），请确认采集服务已启动</p>
          </div>
        </div>
      </div>

      <!-- ===================== 进程列表 ===================== -->
      <div v-else-if="activeTab === 'processes'">
        <div class="flex items-center gap-2 mb-3">
          <input v-model="keyword" @input="debouncedLoad"
            placeholder="过滤关键字 (用户名/主机/SQL)..."
            class="px-3 py-1.5 text-xs rounded-lg text-gray-300 placeholder-gray-600 focus:outline-none w-56"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
          <span class="ml-auto text-xs text-gray-600 font-mono">共 {{ processes.length }} 条</span>
        </div>
        <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
          <table class="w-full border-collapse text-xs">
            <thead>
              <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                <th v-for="h in ['ID', 'User', 'Host', 'DB', 'Command', 'State', 'Time(s)', 'Rows']" :key="h"
                  class="px-3 py-2.5 text-left text-gray-500 font-semibold whitespace-nowrap"
                  style="border-right: 1px solid rgba(255,255,255,0.05)">{{ h }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="p in processes" :key="p.id"
                style="border-bottom: 1px solid rgba(255,255,255,0.04)"
                class="transition-colors hover:bg-white/[0.02]"
                @mouseenter="(e) => (e.currentTarget as HTMLElement).style.background='rgba(255,255,255,0.025)'"
                @mouseleave="(e) => (e.currentTarget as HTMLElement).style.background=''">
                <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ p.id }}</td>
                <td class="px-3 py-2 text-gray-300" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ p.user }}</td>
                <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ p.host }}</td>
                <td class="px-3 py-2 text-gray-600" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ p.database || '-' }}</td>
                <td class="px-3 py-2" style="border-right: 1px solid rgba(255,255,255,0.04)">
                  <span class="tag text-[10px]">{{ p.command }}</span>
                </td>
                <td class="px-3 py-2 text-gray-500 max-w-xs truncate" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ p.state || '-' }}</td>
                <td class="px-3 py-2 font-mono"
                  :class="(p.time || 0) > 60 ? 'text-red-400' : (p.time || 0) > 10 ? 'text-yellow-400' : 'text-gray-500'"
                  style="border-right: 1px solid rgba(255,255,255,0.04)">{{ p.time }}</td>
                <td class="px-3 py-2 text-gray-600" style="border-right: 1px solid rgba(255,255,255,0.04)">
                  {{ p.rows_sent || 0 }} / {{ p.rows_examined || 0 }}
                </td>
              </tr>
            </tbody>
          </table>
          <div v-if="!processes.length" class="flex items-center justify-center py-10 text-gray-700 text-xs">
            <div class="text-center">
              <Cpu class="w-8 h-8 mx-auto mb-2 opacity-20" />
              <p>暂无进程数据</p>
            </div>
          </div>
        </div>
      </div>

      <!-- ===================== 活跃会话 ===================== -->
      <div v-else-if="activeTab === 'sessions'">
        <div class="flex items-center gap-2 mb-3">
          <input v-model="sessionKeyword" @input="loadSessions"
            placeholder="过滤关键字..."
            class="px-3 py-1.5 text-xs rounded-lg text-gray-300 placeholder-gray-600 focus:outline-none w-44"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
          <select v-model="stateFilter" @change="loadSessions"
            class="px-2.5 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
            <option value="" style="background: #1a2744">所有状态</option>
            <option value="Query" style="background: #1a2744">Query</option>
            <option value="Sleep" style="background: #1a2744">Sleep</option>
            <option value="Connect" style="background: #1a2744">Connect</option>
          </select>
          <span class="ml-auto text-xs text-gray-600 font-mono">共 {{ sessions.length }} 条</span>
        </div>
        <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
          <table class="w-full border-collapse text-xs">
            <thead>
              <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                <th v-for="h in ['ID', 'User', 'Host', 'DB', '状态', 'Time(s)', 'SQL']" :key="h"
                  class="px-3 py-2.5 text-left text-gray-500 font-semibold whitespace-nowrap"
                  style="border-right: 1px solid rgba(255,255,255,0.05)">{{ h }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="s in sessions" :key="s.id"
                style="border-bottom: 1px solid rgba(255,255,255,0.04)"
                class="transition-colors hover:bg-white/[0.02]"
                @mouseenter="(e) => (e.currentTarget as HTMLElement).style.background='rgba(255,255,255,0.025)'"
                @mouseleave="(e) => (e.currentTarget as HTMLElement).style.background=''">
                <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ s.id }}</td>
                <td class="px-3 py-2 text-gray-300" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ s.user }}</td>
                <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ s.host }}</td>
                <td class="px-3 py-2 text-gray-600" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ s.database || '-' }}</td>
                <td class="px-3 py-2" style="border-right: 1px solid rgba(255,255,255,0.04)">
                  <span class="tag text-[10px]"
                    :style="s.state === 'executing' || s.state === 'query'
                      ? 'background: rgba(30,144,255,0.1); border: 1px solid rgba(30,144,255,0.25); color: #60a5fa'
                      : 'background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1); color: #9ca3af'">
                    {{ s.state || s.command || '-' }}
                  </span>
                </td>
                <td class="px-3 py-2 font-mono text-gray-500" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ s.time }}</td>
                <td class="px-3 py-2 max-w-md">
                  <code class="text-gray-500 font-mono text-[11px] truncate block">{{ s.current_sql || '-' }}</code>
                </td>
              </tr>
            </tbody>
          </table>
          <div v-if="!sessions.length" class="flex items-center justify-center py-10 text-gray-700 text-xs">
            <div class="text-center">
              <Users class="w-8 h-8 mx-auto mb-2 opacity-20" />
              <p>暂无活跃会话</p>
            </div>
          </div>
        </div>
      </div>

      <!-- ===================== 慢查询 ===================== -->
      <div v-else-if="activeTab === 'slow-queries'">
        <div class="flex items-center gap-2 mb-3">
          <span class="text-xs text-gray-500">最小耗时</span>
          <input v-model.number="slowMinTime" @change="loadSlowQueries" type="number" min="0.1" step="0.1"
            class="px-2.5 py-1 text-xs rounded-lg text-gray-300 focus:outline-none w-20 font-mono"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
          <span class="text-xs text-gray-500">秒</span>
          <span class="ml-auto text-xs text-gray-600 font-mono">共 {{ slowQueries.length }} 条</span>
        </div>

        <!-- Doris / StarRocks：说明这批数据是「历史」还是「正在跑」 -->
        <div v-if="slowMeta" class="mb-3 p-2.5 rounded-lg text-[11px] leading-relaxed"
          :style="slowMeta.available
            ? 'background: rgba(30,144,255,0.07); border: 1px solid rgba(30,144,255,0.18); color: #9aa4b2'
            : 'background: rgba(255,165,0,0.08); border: 1px solid rgba(255,165,0,0.2); color: #ffa500'">
          <p>
            数据来源：<b class="text-gray-300">{{ slowSourceLabel(slowMeta.source) }}</b>
            <span v-if="slowMeta.note"> · {{ slowMeta.note }}</span>
          </p>
          <p v-if="slowMeta.history_reason" class="mt-1 text-gray-500">
            为什么没有历史慢查询：{{ slowMeta.history_reason }}
          </p>
        </div>
        <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
          <table class="w-full border-collapse text-xs">
            <thead>
              <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                <th v-for="h in ['数据库', '耗时(s)', '锁时间(s)', 'Rows sent', 'Rows scanned', 'SQL']" :key="h"
                  class="px-3 py-2.5 text-left text-gray-500 font-semibold whitespace-nowrap"
                  style="border-right: 1px solid rgba(255,255,255,0.05)">{{ h }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(sq, idx) in slowQueries" :key="idx"
                style="border-bottom: 1px solid rgba(255,255,255,0.04)"
                class="transition-colors hover:bg-white/[0.02]"
                @mouseenter="(e) => (e.currentTarget as HTMLElement).style.background='rgba(255,255,255,0.025)'"
                @mouseleave="(e) => (e.currentTarget as HTMLElement).style.background=''">
                <td class="px-3 py-2 text-gray-600" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ sq.db_name || '-' }}</td>
                <td class="px-3 py-2 font-mono text-yellow-400 font-bold" style="border-right: 1px solid rgba(255,255,255,0.04)">
                  {{ sq.query_time_sec?.toFixed(3) || '0.000' }}
                </td>
                <td class="px-3 py-2 font-mono text-gray-500" style="border-right: 1px solid rgba(255,255,255,0.04)">
                  {{ sq.lock_time_sec?.toFixed(3) || '0.000' }}
                </td>
                <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ sq.rows_sent ?? '-' }}</td>
                <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ sq.rows_examined ?? '-' }}</td>
                <td class="px-3 py-2 max-w-md">
                  <code class="text-gray-500 font-mono text-[11px] truncate block">{{ sq.sql_text || sq.sample_sql || '-' }}</code>
                </td>
              </tr>
            </tbody>
          </table>
          <div v-if="!slowQueries.length" class="flex items-center justify-center py-10 text-gray-700 text-xs">
            <div class="text-center">
              <TrendingDown class="w-8 h-8 mx-auto mb-2 opacity-20" />
              <p>{{ slowMeta ? '当前没有超过阈值的长查询' : '暂无慢查询记录' }}</p>
              <p class="text-[11px] mt-1">
                {{ slowMeta ? '这只是「此刻没有」，不代表历史上没有 —— 见上方来源说明' : '（慢查询表可能未开启）' }}
              </p>
            </div>
          </div>
        </div>
      </div>

      <!-- ===================== 长事务 ===================== -->
      <div v-else-if="activeTab === 'transactions'">
        <div class="flex items-center gap-2 mb-3">
          <span class="text-xs text-gray-500">最小持续时间</span>
          <input v-model.number="transMinDuration" @change="loadTransactions" type="number" min="1" step="1"
            class="px-2.5 py-1 text-xs rounded-lg text-gray-300 focus:outline-none w-20 font-mono"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
          <span class="text-xs text-gray-500">秒</span>
          <span class="ml-auto text-xs text-gray-600 font-mono">共 {{ transactions.length }} 条</span>
        </div>
        <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
          <table class="w-full border-collapse text-xs">
            <thead>
              <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                <th v-for="h in ['事务ID', 'Thread ID', '状态', '开始时间', '持续(s)', '锁定行', '修改行']" :key="h"
                  class="px-3 py-2.5 text-left text-gray-500 font-semibold whitespace-nowrap"
                  style="border-right: 1px solid rgba(255,255,255,0.05)">{{ h }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="t in transactions" :key="t.trx_id"
                style="border-bottom: 1px solid rgba(255,255,255,0.04)"
                class="transition-colors hover:bg-white/[0.02]"
                @mouseenter="(e) => (e.currentTarget as HTMLElement).style.background='rgba(255,255,255,0.025)'"
                @mouseleave="(e) => (e.currentTarget as HTMLElement).style.background=''">
                <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ t.trx_id }}</td>
                <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ t.trx_mysql_thread_id || t.thread_id }}</td>
                <td class="px-3 py-2" style="border-right: 1px solid rgba(255,255,255,0.04)">
                  <span class="tag text-[10px]"
                    :style="t.trx_state === 'LOCK WAIT'
                      ? 'background: rgba(255,71,87,0.1); border: 1px solid rgba(255,71,87,0.25); color: #FF4757'
                      : 'background: rgba(255,71,87,0.1); border: 1px solid rgba(255,71,87,0.2); color: #ffa502'">
                    {{ t.trx_state || '-' }}
                  </span>
                </td>
                <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ formatTime(t.trx_started) }}</td>
                <td class="px-3 py-2 font-mono font-bold text-red-400" style="border-right: 1px solid rgba(255,255,255,0.04)">
                  {{ t.duration_sec?.toFixed(0) || '-' }}
                </td>
                <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ t.trx_rows_locked ?? '-' }}</td>
                <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ t.trx_rows_modified ?? '-' }}</td>
              </tr>
            </tbody>
          </table>
          <div v-if="!transactions.length" class="flex items-center justify-center py-10 text-gray-700 text-xs">
            <div class="text-center">
              <Clock class="w-8 h-8 mx-auto mb-2 opacity-20" />
              <p>暂无长事务</p>
            </div>
          </div>
        </div>
      </div>

      <!-- ===================== 锁信息 ===================== -->
      <div v-else-if="activeTab === 'locks'">
        <!-- Doris / StarRocks：有没有锁视图这件事本身要说清楚 -->
        <div v-if="lockMeta && lockMeta.available === false" class="mb-4 p-2.5 rounded-lg text-[11px]"
          style="background: rgba(255,165,0,0.08); border: 1px solid rgba(255,165,0,0.2); color: #ffa500">
          该库没有可用的锁视图，锁面板不适用 —— {{ lockMeta.note }}
        </div>
        <div v-else-if="lockMeta && lockMeta.note" class="mb-4 p-2.5 rounded-lg text-[11px] text-gray-500"
          style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
          {{ lockMeta.note }}
        </div>
        <!-- Lock Waits -->
        <div v-if="lockWaits.length" class="mb-5">
          <div class="flex items-center gap-2 mb-2">
            <AlertTriangle class="w-3.5 h-3.5 text-red-400" />
            <h3 class="text-xs font-semibold text-red-400">锁等待 (共 {{ lockWaits.length }} 条)</h3>
          </div>
          <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,71,87,0.2)">
            <table class="w-full border-collapse text-xs">
              <thead>
                <tr style="background: rgba(255,71,87,0.08); border-bottom: 1px solid rgba(255,71,87,0.15)">
                  <th v-for="h in ['等待事务', '阻塞事务', '等待锁', '阻塞锁', '锁模式']" :key="h"
                    class="px-3 py-2 text-left text-red-300 font-semibold whitespace-nowrap"
                    style="border-right: 1px solid rgba(255,71,87,0.15)">{{ h }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="w in lockWaits" :key="w.requesting_lock_id"
                  style="border-bottom: 1px solid rgba(255,71,87,0.08)"
                  class="hover:bg-white/[0.02]">
                  <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,71,87,0.08)">{{ w.requesting_trx_id }}</td>
                  <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,71,87,0.08)">{{ w.blocking_trx_id }}</td>
                  <td class="px-3 py-2 text-gray-500 font-mono max-w-xs truncate" style="border-right: 1px solid rgba(255,71,87,0.08)">{{ w.requesting_lock_id }}</td>
                  <td class="px-3 py-2 text-gray-500 font-mono max-w-xs truncate" style="border-right: 1px solid rgba(255,71,87,0.08)">{{ w.blocking_lock_id }}</td>
                  <td class="px-3 py-2" style="border-right: 1px solid rgba(255,71,87,0.08)">
                    <span class="tag text-[10px]"
                      style="background: rgba(255,71,87,0.1); border: 1px solid rgba(255,71,87,0.25); color: #FF4757">
                      {{ w.lock_mode || 'X' }}
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- All Locks -->
        <div>
          <h3 class="text-xs font-semibold text-gray-500 mb-2">所有锁 (共 {{ locks.length }} 条)</h3>
          <div class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
            <table class="w-full border-collapse text-xs">
              <thead>
                <tr style="background: #0d1117; border-bottom: 1px solid rgba(255,255,255,0.07)">
                  <th v-for="h in ['锁ID', '事务ID', '锁模式', '锁类型', '表/库', '索引', '锁数据(主键)']" :key="h"
                    class="px-3 py-2.5 text-left text-gray-500 font-semibold whitespace-nowrap"
                    style="border-right: 1px solid rgba(255,255,255,0.05)">{{ h }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="l in locks" :key="l.lock_id"
                  style="border-bottom: 1px solid rgba(255,255,255,0.04)"
                  class="hover:bg-white/[0.02]">
                  <td class="px-3 py-2 text-gray-500 font-mono max-w-xs truncate" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ l.lock_id || l.index_name }}</td>
                  <td class="px-3 py-2 text-gray-500 font-mono" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ l.lock_trx_id || l.thread_id }}</td>
                  <td class="px-3 py-2" style="border-right: 1px solid rgba(255,255,255,0.04)">
                    <span class="tag text-[10px]">{{ l.lock_mode }}</span>
                  </td>
                  <td class="px-3 py-2 text-gray-500" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ l.lock_type }}</td>
                  <td class="px-3 py-2 text-gray-500 max-w-xs truncate" style="border-right: 1px solid rgba(255,255,255,0.04)">
                    {{ l.object_schema || l.lock_table || '-' }}
                  </td>
                  <td class="px-3 py-2 text-gray-500" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ l.index_name || '-' }}</td>
                  <td class="px-3 py-2 text-gray-500 font-mono max-w-xs truncate" style="border-right: 1px solid rgba(255,255,255,0.04)">{{ l.lock_data || '-' }}</td>
                </tr>
              </tbody>
            </table>
            <div v-if="!locks.length" class="flex items-center justify-center py-10 text-gray-700 text-xs">
              <div class="text-center">
                <Lock class="w-8 h-8 mx-auto mb-2 opacity-20" />
                <p>暂无锁信息</p>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- ===================== 死锁 ===================== -->
      <div v-else-if="activeTab === 'deadlocks'">
        <div v-if="deadlocks.length" class="space-y-4">
          <div v-for="(dl, idx) in deadlocks" :key="idx"
            class="rounded-xl overflow-hidden"
            style="border: 1px solid rgba(255,71,87,0.25); background: rgba(255,71,87,0.03)">
            <div class="px-4 py-3 flex items-center gap-2"
              style="background: rgba(255,71,87,0.08); border-bottom: 1px solid rgba(255,71,87,0.15)">
              <AlertTriangle class="w-4 h-4 text-red-400" />
              <span class="text-xs font-semibold text-red-300">死锁 #{{ idx + 1 }}</span>
              <span v-if="dl.victim_transaction" class="ml-2 tag text-[10px]"
                style="background: rgba(255,71,87,0.1); border: 1px solid rgba(255,71,87,0.25); color: #FF4757">
                {{ dl.victim_transaction }}
              </span>
            </div>
            <div class="p-4 space-y-3 text-xs">
              <div v-if="dl.transaction_1">
                <p class="text-gray-500 mb-1 font-semibold">事务 1:</p>
                <pre class="text-gray-400 font-mono whitespace-pre-wrap break-all leading-relaxed">{{ dl.transaction_1 }}</pre>
              </div>
              <div v-if="dl.transaction_2">
                <p class="text-gray-500 mb-1 font-semibold">事务 2:</p>
                <pre class="text-gray-400 font-mono whitespace-pre-wrap break-all leading-relaxed">{{ dl.transaction_2 }}</pre>
              </div>
              <div v-if="dl.wait_graph">
                <p class="text-gray-500 mb-1 font-semibold">等待图:</p>
                <pre class="text-gray-600 font-mono whitespace-pre-wrap break-all leading-relaxed text-[11px]">{{ dl.wait_graph }}</pre>
              </div>
            </div>
          </div>
        </div>
        <div v-else class="flex items-center justify-center py-16 text-gray-700 text-xs">
          <div class="text-center">
            <ShieldCheck class="w-12 h-12 mx-auto mb-3 opacity-20 text-success" />
            <p class="text-lg font-semibold text-gray-400 mb-1">无死锁记录</p>
            <p class="text-[11px]">恭喜，当前实例运行健康，没有检测到死锁</p>
          </div>
        </div>
      </div>

    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted, onUnmounted, watch, nextTick } from 'vue'
import {
  Activity, RefreshCw, Loader2, Cpu, Users, TrendingDown,
  Clock, Lock, AlertTriangle, ShieldCheck, Search, LineChart
} from 'lucide-vue-next'
import { monitorApi } from '../../api/monitor'
import type {
  ProcessInfo, SessionInfo, TransactionInfo, LockInfo,
  LockWaitInfo, DeadlockInfo, SlowQueryInfo, MonitorStats,
  MonitorOverviewResponse, TrendResponse
} from '../../api/monitor'
import { instanceApi } from '../../api/instance'

// State
const selectedInstanceId = ref<number | null>(null)
const instances = ref<any[]>([])
const activeTab = ref('trend')
const loading = ref(false)

const keyword = ref('')
const sessionKeyword = ref('')
const stateFilter = ref('')
const slowMinTime = ref(1.0)
const transMinDuration = ref(10)

// Data
const stats = ref<MonitorStats | null>(null)
const processes = ref<ProcessInfo[]>([])
const sessions = ref<SessionInfo[]>([])
const slowQueries = ref<SlowQueryInfo[]>([])
const transactions = ref<TransactionInfo[]>([])
const locks = ref<LockInfo[]>([])
const lockWaits = ref<LockWaitInfo[]>([])
const deadlocks = ref<DeadlockInfo[]>([])

// Doris / StarRocks 返回的「数据来源」说明（MySQL/PG 没有这些字段，值为 null）
const slowMeta = ref<any>(null)
const lockMeta = ref<any>(null)

function slowSourceLabel(source?: string): string {
  if (source === 'audit_log') return 'Doris 审计表（历史慢查询）'
  if (source === 'audit_loader') return 'StarRocks 审计表（历史慢查询）'
  if (source === 'current_queries') return '运行中查询（不是历史记录）'
  return source || '未知'
}

// 趋势 Tab
let echarts: any = null
const trendChartEl = ref<HTMLElement | null>(null)
let trendChart: any = null
const trendMetric = ref('qps')
const trendRange = ref('1h')
const trendData = ref<TrendResponse | null>(null)
const trendLoading = ref(false)

// Tabs
const tabs = computed(() => [
  { key: 'trend', label: '趋势', icon: LineChart, count: undefined },
  { key: 'processes', label: '进程列表', icon: Cpu, count: processes.value.length },
  { key: 'sessions', label: '活跃会话', icon: Users, count: sessions.value.length },
  { key: 'slow-queries', label: '慢查询', icon: TrendingDown, count: slowQueries.value.length },
  { key: 'transactions', label: '长事务', icon: Clock, count: transactions.value.length },
  { key: 'locks', label: '锁信息', icon: Lock, count: lockWaits.value.length > 0 ? lockWaits.value.length : undefined },
  { key: 'deadlock', label: '死锁', icon: ShieldCheck, count: deadlocks.value.length },
])

// Stat cards
const statCards = computed(() => {
  if (!stats.value) return []
  const s = stats.value
  return [
    {
      label: '活跃连接',
      value: `${s.threads_connected}/${s.max_connections}`,
      icon: Cpu,
      bg: 'rgba(30,144,255,0.08)',
      border: 'rgba(30,144,255,0.2)',
      iconBg: 'rgba(30,144,255,0.15)',
      color: '#60a5fa',
      tab: 'processes',
      clickable: true,
    },
    {
      label: '运行线程',
      value: s.threads_running,
      icon: Users,
      bg: 'rgba(0,217,165,0.08)',
      border: 'rgba(0,217,165,0.2)',
      iconBg: 'rgba(0,217,165,0.15)',
      color: '#00D9A5',
      tab: 'sessions',
      clickable: true,
    },
    {
      label: '长事务',
      value: s.long_transaction_count,
      icon: Clock,
      bg: s.long_transaction_count > 0 ? 'rgba(255,71,87,0.08)' : 'rgba(255,255,255,0.05)',
      border: s.long_transaction_count > 0 ? 'rgba(255,71,87,0.2)' : 'rgba(255,255,255,0.1)',
      iconBg: s.long_transaction_count > 0 ? 'rgba(255,71,87,0.15)' : 'rgba(255,255,255,0.1)',
      color: s.long_transaction_count > 0 ? '#FF4757' : '#9ca3af',
      tab: 'transactions',
      clickable: true,
    },
    {
      label: '当前锁',
      value: s.lock_count,
      icon: Lock,
      bg: 'rgba(255,193,7,0.08)',
      border: 'rgba(255,193,7,0.2)',
      iconBg: 'rgba(255,193,7,0.15)',
      color: '#ffc107',
      tab: 'locks',
      clickable: true,
    },
    {
      label: '死锁',
      value: s.deadlock_count,
      icon: ShieldCheck,
      bg: s.deadlock_count > 0 ? 'rgba(255,71,87,0.08)' : 'rgba(0,217,165,0.08)',
      border: s.deadlock_count > 0 ? 'rgba(255,71,87,0.2)' : 'rgba(0,217,165,0.2)',
      iconBg: s.deadlock_count > 0 ? 'rgba(255,71,87,0.15)' : 'rgba(0,217,165,0.15)',
      color: s.deadlock_count > 0 ? '#FF4757' : '#00D9A5',
      tab: 'deadlock',
      clickable: true,
    },
  ]
})

// Methods
const loadInstances = async () => {
  try {
    const res: any = await instanceApi.list()
    instances.value = Array.isArray(res) ? res : (res?.data ?? [])
    if (instances.value.length > 0 && !selectedInstanceId.value) {
      selectedInstanceId.value = instances.value[0].id
    }
  } catch (e) {
    console.error('加载实例失败', e)
  }
}

const onInstanceChange = async () => {
  // 指标清单跟库类型绑定：换实例必须重拉，否则 PG 实例的下拉里还留着 InnoDB 项
  await loadTrendMetrics()
  refreshAll()
}

const refreshAll = async () => {
  if (!selectedInstanceId.value) return
  loading.value = true
  try {
    const res: any = await monitorApi.getOverview(selectedInstanceId.value)
    stats.value = res?.stats ?? null
    await loadTabData()
  } catch (e: any) {
    console.error('加载监控数据失败', e)
  } finally {
    loading.value = false
  }
}

const loadTabData = async () => {
  if (!selectedInstanceId.value) return
  const id = selectedInstanceId.value
  try {
    if (activeTab.value === 'trend') {
      await loadTrend()
    } else if (activeTab.value === 'processes') {
      const res: any = await monitorApi.getProcesses(id, keyword.value || undefined)
      processes.value = res?.items ?? []
    } else if (activeTab.value === 'sessions') {
      const res: any = await monitorApi.getSessions(id, sessionKeyword.value || undefined, stateFilter.value || undefined)
      sessions.value = res?.items ?? []
    } else if (activeTab.value === 'slow-queries') {
      const res: any = await monitorApi.getSlowQueries(id, slowMinTime.value, 200)
      slowQueries.value = res?.items ?? []
      slowMeta.value = res?.source ? res : null
    } else if (activeTab.value === 'transactions') {
      const res: any = await monitorApi.getTransactions(id, transMinDuration.value)
      transactions.value = res?.items ?? []
    } else if (activeTab.value === 'locks') {
      const res: any = await monitorApi.getLocks(id)
      locks.value = res?.locks ?? []
      lockWaits.value = res?.lock_waits ?? []
      lockMeta.value = res && 'available' in res
        ? { available: res.available, note: res.note }
        : null
    } else if (activeTab.value === 'deadlock') {
      const res: any = await monitorApi.getDeadlocks(id, 20)
      deadlocks.value = res?.items ?? []
    }
  } catch (e: any) {
    console.error(`加载 ${activeTab.value} 数据失败`, e)
  }
}

const loadProcesses = async () => {
  if (!selectedInstanceId.value || activeTab.value !== 'processes') return
  try {
    const res: any = await monitorApi.getProcesses(selectedInstanceId.value, keyword.value || undefined)
    processes.value = res?.items ?? []
  } catch (e) {
    console.error('加载进程失败', e)
  }
}

const loadSessions = async () => {
  if (!selectedInstanceId.value || activeTab.value !== 'sessions') return
  try {
    const res: any = await monitorApi.getSessions(selectedInstanceId.value, sessionKeyword.value || undefined, stateFilter.value || undefined)
    sessions.value = res.items || []
  } catch (e) {
    console.error('加载会话失败', e)
  }
}

const loadSlowQueries = async () => {
  if (!selectedInstanceId.value || activeTab.value !== 'slow-queries') return
  try {
    const res: any = await monitorApi.getSlowQueries(selectedInstanceId.value, slowMinTime.value, 200)
    slowQueries.value = res.items || []
    slowMeta.value = res?.source ? res : null
  } catch (e) {
    console.error('加载慢查询失败', e)
  }
}

const loadTransactions = async () => {
  if (!selectedInstanceId.value || activeTab.value !== 'transactions') return
  try {
    const res: any = await monitorApi.getTransactions(selectedInstanceId.value, transMinDuration.value)
    transactions.value = res.items || []
  } catch (e) {
    console.error('加载长事务失败', e)
  }
}

// ── 趋势 Tab ──────────────────────────────────────────────
// 指标清单由后端 /metrics/trends 按库类型下发（PG 实例不该出现「缓冲池脏页」）。
// 下面这份硬编码只在接口不可用时兜底 —— 它一定会过时，所以不作为主数据源。
const FALLBACK_TREND_GROUPS = [
  {
    label: '数据库指标',
    items: [
      { key: 'qps', label: 'QPS' },
      { key: 'connections', label: '连接数' },
      { key: 'threads_running', label: '活跃线程' },
      { key: 'slow_queries_rate', label: '慢查询速率' },
      { key: 'up', label: '连通性' },
    ],
  },
]
const trendMetricGroups = ref<any[]>(FALLBACK_TREND_GROUPS)

const currentInstanceDbType = computed(() => {
  const hit = instances.value.find((i: any) => i.id === selectedInstanceId.value)
  return hit?.db_type as string | undefined
})

const loadTrendMetrics = async () => {
  try {
    const res: any = await monitorApi.getTrendMetrics(currentInstanceDbType.value)
    const groups = res?.groups ?? []
    trendMetricGroups.value = groups.length ? groups : FALLBACK_TREND_GROUPS
  } catch (e) {
    // 接口挂了也要能画图：退回最小可用集合，而不是让下拉空掉
    console.warn('趋势指标清单加载失败，使用内置兜底', e)
    trendMetricGroups.value = FALLBACK_TREND_GROUPS
  }
  // 切实例后当前选中的指标可能不适用（MySQL → PG 时 lock_waits 仍在，但
  // cache_dirty_pct 会消失）。不纠正的话会请求一个该库没有的指标，然后画一条空线。
  const keys = new Set<string>(
    trendMetricGroups.value.flatMap((g: any) => g.items.map((i: any) => i.key))
  )
  if (!keys.has(trendMetric.value)) {
    trendMetric.value = trendMetricGroups.value[0]?.items?.[0]?.key ?? 'qps'
  }
}

const trendRangeOptions = [
  { key: '1h', label: '1 小时' },
  { key: '24h', label: '24 小时' },
  { key: '7d', label: '7 天' },
]

const loadTrend = async () => {
  if (!selectedInstanceId.value) return
  trendLoading.value = true
  try {
    const res: any = await monitorApi.getTrend(
      selectedInstanceId.value, trendMetric.value, trendRange.value
    )
    trendData.value = res as TrendResponse
    await nextTick()
    await renderTrendChart()
  } catch (e) {
    console.error('加载趋势数据失败', e)
    trendData.value = null
  } finally {
    trendLoading.value = false
  }
}

const renderTrendChart = async () => {
  if (!trendChartEl.value) return
  if (!echarts) echarts = await import('echarts')
  if (!trendChart) trendChart = echarts.init(trendChartEl.value)

  const d = trendData.value
  const pts = d?.points ?? []
  const xAxis = pts.map(p => new Date(p.timestamp * 1000).toLocaleString('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false
  }))
  const yAxis = pts.map(p => p.value)

  trendChart.setOption({
    backgroundColor: 'transparent',
    grid: { left: 56, right: 24, top: 32, bottom: 48 },
    tooltip: {
      trigger: 'axis',
      backgroundColor: '#1a2744',
      borderColor: 'rgba(255,255,255,0.1)',
      textStyle: { color: '#d1d5db', fontSize: 11 },
      valueFormatter: (v: number) => `${v} ${d?.unit ?? ''}`,
    },
    xAxis: {
      type: 'category', data: xAxis,
      axisLine: { lineStyle: { color: 'rgba(255,255,255,0.1)' } },
      axisLabel: { color: '#6b7280', fontSize: 10 },
    },
    yAxis: {
      type: 'value',
      axisLabel: { color: '#6b7280', fontSize: 10 },
      splitLine: { lineStyle: { color: 'rgba(255,255,255,0.05)' } },
    },
    series: [{
      name: d?.title ?? '', type: 'line', data: yAxis,
      smooth: true, symbol: 'none',
      lineStyle: { color: '#1E90FF', width: 1.5 },
      areaStyle: {
        color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
          { offset: 0, color: 'rgba(30,144,255,0.25)' },
          { offset: 1, color: 'rgba(30,144,255,0.02)' },
        ]),
      },
    }],
  }, true)
}

// Debounce
let debounceTimer: any = null
const debouncedLoad = () => {
  clearTimeout(debounceTimer)
  debounceTimer = setTimeout(() => {
    if (activeTab.value === 'processes') loadProcesses()
  }, 400)
}

const switchTab = (tab: string) => {
  activeTab.value = tab
  loadTabData()
}

// Utils
const formatTime = (time: string | undefined) => {
  if (!time) return '-'
  try {
    const d = new Date(time)
    return d.toLocaleString('zh-CN', { hour12: false })
  } catch {
    return time
  }
}

const formatUptime = (seconds: number) => {
  if (seconds < 60) return `${seconds}秒`
  if (seconds < 3600) return `${Math.floor(seconds / 60)}分`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}小时`
  return `${Math.floor(seconds / 86400)}天${Math.floor((seconds % 86400) / 3600)}小时`
}

watch(activeTab, loadTabData)
watch([trendMetric, trendRange], () => {
  if (activeTab.value === 'trend') loadTrend()
})

// Lifecycle
onMounted(async () => {
  await loadInstances()
  await loadTrendMetrics()
  if (selectedInstanceId.value) {
    await refreshAll()
  }
})

onUnmounted(() => {
  trendChart?.dispose?.()
  trendChart = null
})
</script>
