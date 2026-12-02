<template>
  <div class="h-full overflow-y-auto" style="background: #0d1117">
    <div class="p-5 max-w-7xl mx-auto">

      <!-- Header -->
      <div class="flex items-center justify-between mb-5">
        <div>
          <h2 class="text-base font-bold text-white">表空间分析</h2>
          <p class="text-[11px] text-gray-600">表大小 · 碎片率 · 索引分析</p>
        </div>
        <button @click="loadData" :disabled="loading"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-300
                 hover:bg-white/5 transition-all disabled:opacity-40"
          style="border: 1px solid rgba(255,255,255,0.08)">
          <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" />
          刷新
        </button>
      </div>

      <!-- Database Filter -->
      <div class="flex items-center gap-3 mb-4">
        <select v-model="selectedDb"
          class="px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
          style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
          <option value="">全部数据库</option>
          <option v-for="db in dbList" :key="db" :value="db">{{ db }}</option>
        </select>
        <select v-model="topN"
          class="px-3 py-1.5 text-xs rounded-lg text-gray-300 focus:outline-none appearance-none"
          style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)">
          <option :value="10">Top 10</option>
          <option :value="20">Top 20</option>
          <option :value="50">Top 50</option>
        </select>
        <button @click="loadData" :disabled="loading"
          class="px-3 py-1.5 rounded-lg text-xs text-white"
          style="background: linear-gradient(135deg, #1E90FF, #6366f1)">
          分析
        </button>
      </div>

      <!-- Tabs -->
      <div class="flex items-center gap-1 mb-4 p-1 rounded-lg w-fit"
        style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
        <button v-for="t in tabs" :key="t.key" @click="switchTab(t.key)"
          class="px-3 py-1 rounded-md text-xs transition-all"
          :class="tab === t.key ? 'text-white' : 'text-gray-500 hover:text-gray-300'"
          :style="tab === t.key ? 'background: rgba(30,144,255,0.18)' : ''">
          {{ t.label }}
        </button>
      </div>

      <!-- Suggestions -->
      <div v-if="tab === 'size' && result?.suggestions?.length" class="mb-4 space-y-2">
        <div v-for="(s, i) in result.suggestions" :key="i"
          class="p-3 rounded-lg text-xs"
          :style="s.includes('⚠') || s.includes('严重')
            ? 'background: rgba(255,71,87,0.1); border: 1px solid rgba(255,71,87,0.2); color: #ff4757'
            : s.includes('建议') || s.includes('可')
              ? 'background: rgba(255,165,0,0.1); border: 1px solid rgba(255,165,0,0.2); color: #ffa500'
              : 'background: rgba(0,200,83,0.1); border: 1px solid rgba(0,200,83,0.2); color: #00c853'">
          {{ s }}
        </div>
      </div>

      <!-- Summary Cards -->
      <div v-if="tab === 'size' && result" class="grid grid-cols-4 gap-3 mb-5">
        <div class="p-3 rounded-xl" style="background: rgba(30,144,255,0.08); border: 1px solid rgba(30,144,255,0.15)">
          <p class="text-[10px] text-gray-500 mb-1">总表数</p>
          <p class="text-lg font-bold text-white">{{ result.summary?.total_tables || 0 }}</p>
        </div>
        <div class="p-3 rounded-xl" style="background: rgba(0,200,83,0.08); border: 1px solid rgba(0,200,83,0.15)">
          <p class="text-[10px] text-gray-500 mb-1">总大小</p>
          <p class="text-lg font-bold text-white">{{ formatSize(result.summary?.total_size || 0) }}</p>
        </div>
        <div class="p-3 rounded-xl" style="background: rgba(255,165,0,0.08); border: 1px solid rgba(255,165,0,0.15)">
          <p class="text-[10px] text-gray-500 mb-1">碎片空间</p>
          <p class="text-lg font-bold" :class="result.summary?.total_free > 0 ? 'text-orange-400' : 'text-white'">
            {{ formatSize(result.summary?.total_free || 0) }}
          </p>
        </div>
        <div class="p-3 rounded-xl" style="background: rgba(255,71,87,0.08); border: 1px solid rgba(255,71,87,0.15)">
          <p class="text-[10px] text-gray-500 mb-1">整体碎片率</p>
          <p class="text-lg font-bold" :class="fragColor(result.summary?.overall_fragmentation_rate)">
            {{ (result.summary?.overall_fragmentation_rate || 0).toFixed(1) }}%
          </p>
        </div>
      </div>

      <!-- Tables Table -->
      <div v-if="tab === 'size' && result?.tables?.length" class="rounded-xl overflow-hidden mb-5"
        style="border: 1px solid rgba(255,255,255,0.07)">
        <div class="px-4 py-2" style="background: rgba(255,255,255,0.03); border-bottom: 1px solid rgba(255,255,255,0.07)">
          <span class="text-xs font-semibold text-gray-300">表大小排行</span>
        </div>
        <table class="w-full text-xs">
          <thead>
            <tr style="background: rgba(255,255,255,0.02)">
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">库名</th>
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">表名</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">行数</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">数据大小</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">索引大小</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">碎片</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">碎片率</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">总大小</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="t in result.tables" :key="t.schema+t.table"
              class="transition-colors hover:bg-white/[0.02]"
              style="border-bottom: 1px solid rgba(255,255,255,0.04)">
              <td class="px-3 py-2 text-gray-400 font-mono">{{ t.schema }}</td>
              <td class="px-3 py-2 text-gray-300 font-mono">{{ t.table }}</td>
              <td class="px-3 py-2 text-right text-gray-500">{{ t.rows?.toLocaleString() }}</td>
              <td class="px-3 py-2 text-right text-gray-300">{{ formatSize(t.data_length) }}</td>
              <td class="px-3 py-2 text-right text-blue-400">{{ formatSize(t.index_length) }}</td>
              <td class="px-3 py-2 text-right text-orange-400">{{ formatSize(t.data_free) }}</td>
              <td class="px-3 py-2 text-right">
                <span :class="fragColor(t.fragmentation_rate)">{{ t.fragmentation_rate?.toFixed(1) }}%</span>
              </td>
              <td class="px-3 py-2 text-right text-white font-semibold">{{ formatSize(t.total_size) }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- ── 增长预测 ─────────────────────────────────────────── -->
      <template v-if="tab === 'trend'">
        <div class="rounded-xl p-3 mb-4 text-[11px] leading-relaxed"
          style="background: rgba(30,144,255,0.06); border: 1px solid rgba(30,144,255,0.15)">
          <div class="flex items-start justify-between gap-3">
            <div class="text-gray-400">
              <p>
                按历史快照算日增速；<b class="text-gray-300">写满天数的分母是实例磁盘余量</b>，不是表配额 ——
                表没有上限，写满的是盘。
              </p>
              <p class="mt-1 text-gray-500">
                余量来源：{{ trend?.free_source || '—' }}
                <span v-if="trend">
                  · 策略：至少 {{ trend.policy.min_samples }} 个采样日期且跨
                  {{ trend.policy.min_span_days }} 天，采样缺失不插值
                </span>
              </p>
            </div>
            <button @click="captureSnapshot" :disabled="capturing || !instanceId"
              class="shrink-0 px-3 py-1.5 rounded-lg text-xs text-white disabled:opacity-40"
              style="background: linear-gradient(135deg, #1E90FF, #6366f1)">
              {{ capturing ? '采集中…' : '立即采集一次' }}
            </button>
          </div>
          <p v-if="captureMsg" class="mt-2 text-green-400">{{ captureMsg }}</p>
          <p v-if="trendError" class="mt-2 text-red-400">{{ trendError }}</p>
        </div>

        <div v-if="trend" class="grid grid-cols-4 gap-3 mb-5">
          <div class="p-3 rounded-xl" style="background: rgba(255,71,87,0.08); border: 1px solid rgba(255,71,87,0.15)">
            <p class="text-[10px] text-gray-500 mb-1">7 天内写满</p>
            <p class="text-lg font-bold" :class="trend.summary.critical ? 'text-red-400' : 'text-white'">
              {{ trend.summary.critical }}
            </p>
          </div>
          <div class="p-3 rounded-xl" style="background: rgba(255,165,0,0.08); border: 1px solid rgba(255,165,0,0.15)">
            <p class="text-[10px] text-gray-500 mb-1">30 天内写满</p>
            <p class="text-lg font-bold" :class="trend.summary.warning ? 'text-orange-400' : 'text-white'">
              {{ trend.summary.warning }}
            </p>
          </div>
          <div class="p-3 rounded-xl" style="background: rgba(0,200,83,0.08); border: 1px solid rgba(0,200,83,0.15)">
            <p class="text-[10px] text-gray-500 mb-1">磁盘余量</p>
            <p class="text-lg font-bold text-white">
              {{ trend.free_bytes === null ? '未知' : formatSize(trend.free_bytes) }}
            </p>
          </div>
          <div class="p-3 rounded-xl" style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)">
            <p class="text-[10px] text-gray-500 mb-1">无法预测</p>
            <p class="text-lg font-bold text-gray-300">{{ trend.summary.unknown }}</p>
          </div>
        </div>

        <div v-if="trend?.items?.length" class="rounded-xl overflow-hidden mb-5"
          style="border: 1px solid rgba(255,255,255,0.07)">
          <div class="px-4 py-2 flex items-center justify-between"
            style="background: rgba(255,255,255,0.03); border-bottom: 1px solid rgba(255,255,255,0.07)">
            <span class="text-xs font-semibold text-gray-300">增长排行（按写满时间升序）</span>
            <span class="text-[10px] text-gray-600">共 {{ trend.items_total }} 张表有快照</span>
          </div>
          <table class="w-full text-xs">
            <thead>
              <tr style="background: rgba(255,255,255,0.02)">
                <th class="px-3 py-2 text-left text-gray-500 font-semibold">库名</th>
                <th class="px-3 py-2 text-left text-gray-500 font-semibold">表名</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">当前大小</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">日增速</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">预计写满</th>
                <th class="px-3 py-2 text-left text-gray-500 font-semibold">判定</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="t in trend.items" :key="t.schema + t.table"
                class="transition-colors hover:bg-white/[0.02]"
                style="border-bottom: 1px solid rgba(255,255,255,0.04)">
                <td class="px-3 py-2 text-gray-400 font-mono">{{ t.schema }}</td>
                <td class="px-3 py-2 text-gray-300 font-mono">{{ t.table }}</td>
                <td class="px-3 py-2 text-right text-white font-semibold">{{ formatSize(t.current_bytes) }}</td>
                <td class="px-3 py-2 text-right"
                  :class="t.growth_bytes_per_day && t.growth_bytes_per_day > 0 ? 'text-orange-400' : 'text-gray-500'">
                  {{ t.growth_bytes_per_day === null ? '—'
                    : (t.growth_bytes_per_day > 0 ? '+' : '') + formatSize(t.growth_bytes_per_day) + '/天' }}
                </td>
                <td class="px-3 py-2 text-right" :class="levelColor(t.level)">
                  {{ t.days_to_full === null ? '—' : t.days_to_full + ' 天' }}
                </td>
                <td class="px-3 py-2">
                  <span class="px-1.5 py-0.5 rounded text-[10px]" :style="levelStyle(t.level)"
                    :title="t.note || t.level_label">{{ t.level_label }}</span>
                  <span v-if="t.note" class="ml-1.5 text-[10px] text-gray-600">
                    {{ t.samples }} 点/{{ t.span_days }} 天
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-else-if="!loadingTrend" class="flex flex-col items-center justify-center h-40 text-gray-700">
          <TrendingUp class="w-8 h-8 mb-2 text-gray-800" />
          <p class="text-xs">还没有任何快照，点「立即采集一次」开始积累历史</p>
        </div>
      </template>

      <!-- ── 库表汇总（快照合并视图，跨实例） ──────────────────── -->
      <template v-if="tab === 'summary'">
        <div class="rounded-xl p-3 mb-4 text-[11px] leading-relaxed"
          style="background: rgba(30,144,255,0.06); border: 1px solid rgba(30,144,255,0.15)">
          <div class="flex items-start justify-between gap-3">
            <div class="text-gray-400">
              <p>
                把已落库的表空间快照按 <b class="text-gray-300">库 + 表</b> 合并成一张表，
                每张表一行；同一张表在多个实例上的快照<b class="text-gray-300">相加</b>。
              </p>
              <p class="mt-1 text-gray-500">
                采样截至 {{ summary?.captured_through || '—' }}
                <span v-if="summary"> · {{ summary.totals.instances }} 个实例 / {{ summary.totals.schemas }} 个库</span>
                <span v-if="summary"> · {{ summary.duplicate_tables }} 张表出现在多个实例上（看规模别看精确值）</span>
              </p>
              <p class="mt-1 text-gray-600">
                与「表大小 / 碎片」的区别：那个是此刻去目标库现查、按单实例；这里是历史快照的合并视图。
              </p>
            </div>
            <div class="shrink-0 flex items-center gap-2">
              <button @click="exportSummary" :disabled="!summary?.items?.length"
                class="px-3 py-1.5 rounded-lg text-xs text-gray-300 disabled:opacity-40 hover:bg-white/5"
                style="border: 1px solid rgba(255,255,255,0.1)">
                导出 CSV
              </button>
              <button @click="loadSummary" :disabled="loadingSummary"
                class="px-3 py-1.5 rounded-lg text-xs text-white disabled:opacity-40"
                style="background: linear-gradient(135deg, #1E90FF, #6366f1)">
                {{ loadingSummary ? '汇总中…' : '重新汇总' }}
              </button>
            </div>
          </div>
          <p v-if="summaryError" class="mt-2 text-red-400">{{ summaryError }}</p>
        </div>

        <div v-if="summary" class="grid grid-cols-4 gap-3 mb-5">
          <div class="p-3 rounded-xl" style="background: rgba(30,144,255,0.08); border: 1px solid rgba(30,144,255,0.15)">
            <p class="text-[10px] text-gray-500 mb-1">表数（合并后）</p>
            <p class="text-lg font-bold text-white">{{ summary.totals.tables }}</p>
          </div>
          <div class="p-3 rounded-xl" style="background: rgba(0,200,83,0.08); border: 1px solid rgba(0,200,83,0.15)">
            <p class="text-[10px] text-gray-500 mb-1">总大小</p>
            <p class="text-lg font-bold text-white">{{ formatSize(summary.totals.total_bytes) }}</p>
            <p class="text-[10px] text-gray-600 mt-0.5">
              数据 {{ formatSize(summary.totals.data_bytes) }} · 索引 {{ formatSize(summary.totals.index_bytes) }}
            </p>
          </div>
          <div class="p-3 rounded-xl" style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)">
            <p class="text-[10px] text-gray-500 mb-1">总行数</p>
            <p class="text-lg font-bold text-white">{{ summary.totals.row_count?.toLocaleString() }}</p>
            <p class="text-[10px] text-gray-600 mt-0.5">多实例相加，含重复</p>
          </div>
          <div class="p-3 rounded-xl" style="background: rgba(255,165,0,0.08); border: 1px solid rgba(255,165,0,0.15)">
            <p class="text-[10px] text-gray-500 mb-1">碎片空间</p>
            <p class="text-lg font-bold" :class="summary.totals.data_free_bytes > 0 ? 'text-orange-400' : 'text-white'">
              {{ formatSize(summary.totals.data_free_bytes) }}
            </p>
            <p class="text-[10px] text-gray-600 mt-0.5">整体碎片率 {{ summary.totals.fragmentation_rate }}%</p>
          </div>
        </div>

        <!-- 库级汇总 -->
        <div v-if="summary?.schemas?.length" class="rounded-xl overflow-hidden mb-5"
          style="border: 1px solid rgba(255,255,255,0.07)">
          <div class="px-4 py-2 flex items-center justify-between"
            style="background: rgba(255,255,255,0.03); border-bottom: 1px solid rgba(255,255,255,0.07)">
            <span class="text-xs font-semibold text-gray-300">按库汇总</span>
            <span class="text-[10px] text-gray-600">点库名可筛选下方明细</span>
          </div>
          <table class="w-full text-xs">
            <thead>
              <tr style="background: rgba(255,255,255,0.02)">
                <th class="px-3 py-2 text-left text-gray-500 font-semibold">库名</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">表数</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">总大小</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">占比</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">行数</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">碎片率</th>
                <th class="px-3 py-2 text-right text-gray-500 font-semibold">实例数</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="s in summary.schemas" :key="s.schema"
                class="cursor-pointer transition-colors hover:bg-white/[0.03]"
                :style="(onlySchema === s.schema ? 'background: rgba(30,144,255,0.08); ' : '') + 'border-bottom: 1px solid rgba(255,255,255,0.04)'"
                @click="onlySchema = onlySchema === s.schema ? '' : s.schema">
                <td class="px-3 py-2 text-gray-300 font-mono">{{ s.schema }}</td>
                <td class="px-3 py-2 text-right text-gray-400">{{ s.tables }}</td>
                <td class="px-3 py-2 text-right text-white font-semibold">{{ formatSize(s.total_bytes) }}</td>
                <td class="px-3 py-2 text-right text-blue-400">{{ s.share_pct }}%</td>
                <td class="px-3 py-2 text-right text-gray-500">{{ s.row_count?.toLocaleString() }}</td>
                <td class="px-3 py-2 text-right" :class="fragColor(s.fragmentation_rate)">{{ s.fragmentation_rate }}%</td>
                <td class="px-3 py-2 text-right text-gray-500">{{ s.instance_count }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- 明细：一张扁平表 -->
        <div v-if="summary?.items?.length" class="rounded-xl overflow-hidden mb-5"
          style="border: 1px solid rgba(255,255,255,0.07)">
          <div class="px-4 py-2 flex items-center justify-between gap-3"
            style="background: rgba(255,255,255,0.03); border-bottom: 1px solid rgba(255,255,255,0.07)">
            <span class="text-xs font-semibold text-gray-300">
              表级明细
              <span class="ml-2 text-[10px] text-gray-600 font-normal">
                {{ filteredItems.length }} / {{ summary.items.length }} 行
                <span v-if="onlySchema"> · 库：{{ onlySchema }}</span>
              </span>
            </span>
            <div class="flex items-center gap-2">
              <input v-model="q" placeholder="搜表名 / 库名"
                class="px-2.5 py-1 text-[11px] rounded-md text-gray-300 focus:outline-none w-40"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1)" />
              <button v-if="onlySchema" @click="onlySchema = ''"
                class="px-2 py-1 text-[10px] rounded text-gray-400 hover:text-gray-200"
                style="border: 1px solid rgba(255,255,255,0.1)">清除库筛选</button>
            </div>
          </div>
          <div class="max-h-[560px] overflow-y-auto">
            <table class="w-full text-xs">
              <thead class="sticky top-0" style="background: #11161d">
                <tr>
                  <th class="px-3 py-2 text-left text-gray-500 font-semibold">库名</th>
                  <th class="px-3 py-2 text-left text-gray-500 font-semibold">表名</th>
                  <th class="px-3 py-2 text-right text-gray-500 font-semibold cursor-pointer select-none"
                    @click="toggleSort('instance_count')">实例数</th>
                  <th class="px-3 py-2 text-right text-gray-500 font-semibold cursor-pointer select-none"
                    @click="toggleSort('data_bytes')">数据大小 {{ sortMark('data_bytes') }}</th>
                  <th class="px-3 py-2 text-right text-gray-500 font-semibold cursor-pointer select-none"
                    @click="toggleSort('index_bytes')">索引大小 {{ sortMark('index_bytes') }}</th>
                  <th class="px-3 py-2 text-right text-gray-500 font-semibold cursor-pointer select-none"
                    @click="toggleSort('data_free_bytes')">碎片 {{ sortMark('data_free_bytes') }}</th>
                  <th class="px-3 py-2 text-right text-gray-500 font-semibold cursor-pointer select-none"
                    @click="toggleSort('row_count')">行数 {{ sortMark('row_count') }}</th>
                  <th class="px-3 py-2 text-right text-gray-500 font-semibold cursor-pointer select-none"
                    @click="toggleSort('total_bytes')">总大小 {{ sortMark('total_bytes') }}</th>
                  <th class="px-3 py-2 text-right text-gray-500 font-semibold cursor-pointer select-none"
                    @click="toggleSort('share_pct')">占比 {{ sortMark('share_pct') }}</th>
                  <th class="px-3 py-2 text-right text-gray-500 font-semibold whitespace-nowrap" title="采样日期（当年，MM-DD）">采样日</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="t in filteredItems" :key="t.schema + '.' + t.table"
                  class="transition-colors hover:bg-white/[0.02]"
                  style="border-bottom: 1px solid rgba(255,255,255,0.04)">
                  <td class="px-3 py-1.5 text-gray-400 font-mono">{{ t.schema }}</td>
                  <td class="px-3 py-1.5 text-gray-300 font-mono">{{ t.table }}</td>
                  <td class="px-3 py-1.5 text-right">
                    <span :class="t.instance_count > 1 ? 'text-orange-400' : 'text-gray-600'"
                      :title="instanceNames(t)">
                      {{ t.instance_count }}
                    </span>
                  </td>
                  <td class="px-3 py-1.5 text-right text-gray-300">{{ formatSize(t.data_bytes) }}</td>
                  <td class="px-3 py-1.5 text-right text-blue-400">{{ formatSize(t.index_bytes) }}</td>
                  <td class="px-3 py-1.5 text-right" :class="t.data_free_bytes > 0 ? 'text-orange-400' : 'text-gray-600'">
                    {{ formatSize(t.data_free_bytes) }}
                  </td>
                  <td class="px-3 py-1.5 text-right text-gray-500">{{ t.row_count?.toLocaleString() }}</td>
                  <td class="px-3 py-1.5 text-right text-white font-semibold">{{ formatSize(t.total_bytes) }}</td>
                  <td class="px-3 py-1.5 text-right text-gray-500">{{ t.share_pct }}%</td>
                  <td class="px-3 py-1.5 text-right text-gray-600 whitespace-nowrap">{{ t.last_captured_on ? t.last_captured_on.slice(5) : '—' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <div v-else-if="!loadingSummary" class="flex flex-col items-center justify-center h-40 text-gray-700">
          <Layers class="w-8 h-8 mb-2 text-gray-800" />
          <p class="text-xs">还没有任何快照，先去「增长预测」页采集一次</p>
        </div>
      </template>

      <!-- Empty -->
      <div v-if="tab === 'size' && !loading && !result" class="flex flex-col items-center justify-center h-40 text-gray-700">
        <Database class="w-8 h-8 mb-2 text-gray-800" />
        <p class="text-xs">选择数据库并点击"分析"</p>
      </div>

    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, inject, onMounted } from 'vue'
import { RefreshCw, Database, TrendingUp, Layers } from 'lucide-vue-next'
import {
  tablespaceApi,
  type TrendResult,
  type TablespaceSummaryResult,
  type SummaryTableRow,
} from '@/api/tablespace'

const instanceId = ref<number>(0)
const selectedDb = ref('')
const topN = ref(20)
const loading = ref(false)
const result = ref<any>(null)
const dbList = ref<string[]>([])

const tabs = [
  { key: 'size', label: '表大小 / 碎片' },
  { key: 'trend', label: '增长预测' },
  { key: 'summary', label: '库表汇总' },
] as const
const tab = ref<'size' | 'trend' | 'summary'>('size')

const trend = ref<TrendResult | null>(null)
const loadingTrend = ref(false)
const trendError = ref('')
const capturing = ref(false)
const captureMsg = ref('')

// ── 库表汇总（跨实例快照合并）──────────────────────────────────
const summary = ref<TablespaceSummaryResult | null>(null)
const loadingSummary = ref(false)
const summaryError = ref('')
const q = ref('')
const onlySchema = ref('')
type SortKey = 'total_bytes' | 'data_bytes' | 'index_bytes' | 'data_free_bytes'
  | 'row_count' | 'share_pct' | 'instance_count'
const sortKey = ref<SortKey>('total_bytes')
const sortDir = ref<'asc' | 'desc'>('desc')

const filteredItems = computed<SummaryTableRow[]>(() => {
  const rows = summary.value?.items ?? []
  const kw = q.value.trim().toLowerCase()
  const scoped = rows.filter(r => {
    if (onlySchema.value && r.schema !== onlySchema.value) return false
    if (!kw) return true
    return `${r.schema}.${r.table}`.toLowerCase().includes(kw)
  })
  const k = sortKey.value
  const dir = sortDir.value === 'asc' ? 1 : -1
  // 用 slice() 复制再排：直接排 computed 里的原数组会改到 summary.items 的顺序，
  // 切回其它排序时就成了「在已排序结果上再排」，看起来像是丢行。
  return scoped.slice().sort((a, b) => {
    const d = (Number(a[k]) - Number(b[k])) * dir
    return d !== 0 ? d : a.schema.localeCompare(b.schema) || a.table.localeCompare(b.table)
  })
})

// 注入契约不统一：OpsLayout 给的是 ref，这里原本按「取数函数」调用，
// setup 直接抛 `selectedInstanceId is not a function`，整个页签变空白。
// 两种形态都接住，谁提供都不至于整页挂掉。
const injectedInstance = inject<any>('selectedInstanceId')
if (injectedInstance) {
  instanceId.value = typeof injectedInstance === 'function'
    ? Number(injectedInstance()) || 0
    : Number(injectedInstance.value) || 0
}

function formatSize(bytes: number): string {
  if (!bytes || bytes === 0) return '0 B'
  const sign = bytes < 0 ? '-' : ''
  const abs = Math.abs(bytes)
  if (abs >= 1024 ** 3) return sign + (abs / 1024 ** 3).toFixed(1) + ' GB'
  if (abs >= 1024 ** 2) return sign + (abs / 1024 ** 2).toFixed(1) + ' MB'
  if (abs >= 1024) return sign + (abs / 1024).toFixed(1) + ' KB'
  return sign + abs + ' B'
}

function fragColor(rate?: number): string {
  if (!rate) return 'text-gray-400'
  if (rate > 30) return 'text-red-400 font-semibold'
  if (rate > 10) return 'text-orange-400'
  return 'text-green-400'
}

function levelColor(level: string): string {
  if (level === 'critical') return 'text-red-400 font-semibold'
  if (level === 'warning') return 'text-orange-400'
  if (level === 'notice') return 'text-blue-400'
  if (level === 'ok') return 'text-green-400'
  return 'text-gray-500'
}

function levelStyle(level: string): string {
  if (level === 'critical') return 'background: rgba(255,71,87,0.15); color: #ff4757'
  if (level === 'warning') return 'background: rgba(255,165,0,0.15); color: #ffa500'
  if (level === 'notice') return 'background: rgba(30,144,255,0.15); color: #4da3ff'
  if (level === 'ok') return 'background: rgba(0,200,83,0.15); color: #00c853'
  return 'background: rgba(255,255,255,0.06); color: #9aa4b2'
}

async function loadData() {
  if (!instanceId.value) return
  loading.value = true
  try {
    const res: any = await tablespaceApi.analyze(instanceId.value, selectedDb.value || undefined, topN.value)
    result.value = res
    // extract db list from summary
    if (result.value?.summary?.db_summary) {
      dbList.value = Object.keys(result.value.summary.db_summary)
    }
  } catch (e: any) {
    console.error('表空间分析失败', e)
  } finally {
    loading.value = false
  }
}

async function loadTrend() {
  if (!instanceId.value) return
  loadingTrend.value = true
  trendError.value = ''
  try {
    trend.value = await tablespaceApi.trend(
      instanceId.value, selectedDb.value || undefined, 30, 20,
    )
  } catch (e: any) {
    // 权限不足（普通用户必须指定库）与后端异常都走这里，把原文给出来而不是吞掉
    trendError.value = e?.response?.data?.detail || e?.message || '加载增长预测失败'
  } finally {
    loadingTrend.value = false
  }
}

async function captureSnapshot() {
  if (!instanceId.value) return
  capturing.value = true
  captureMsg.value = ''
  trendError.value = ''
  try {
    const r = await tablespaceApi.snapshot(instanceId.value, selectedDb.value || undefined, 500)
    captureMsg.value = r?.saved
      ? `已记录 ${r.saved} 张表的当日快照（${r.captured_on}），同日重复采集会覆盖`
      : (r?.note || '未取到任何表')
    await loadTrend()
  } catch (e: any) {
    trendError.value = e?.response?.data?.detail || e?.message || '采集失败'
  } finally {
    capturing.value = false
  }
}

function switchTab(key: 'size' | 'trend' | 'summary') {
  tab.value = key
  if (key === 'trend' && !trend.value) loadTrend()
  if (key === 'summary' && !summary.value) loadSummary()
}

// ── 库表汇总 ──────────────────────────────────────────────────
async function loadSummary() {
  loadingSummary.value = true
  summaryError.value = ''
  try {
    // 这个视图是全局口径（跨实例），不吃页面上的实例选择器
    summary.value = await tablespaceApi.summary()
  } catch (e: any) {
    summaryError.value = e?.response?.data?.detail || e?.message || '汇总失败'
  } finally {
    loadingSummary.value = false
  }
}

function toggleSort(key: SortKey) {
  if (sortKey.value === key) {
    sortDir.value = sortDir.value === 'desc' ? 'asc' : 'desc'
  } else {
    sortKey.value = key
    sortDir.value = 'desc'
  }
}

function sortMark(key: SortKey): string {
  if (sortKey.value !== key) return ''
  return sortDir.value === 'desc' ? '↓' : '↑'
}

function instanceNames(t: SummaryTableRow): string {
  const map = summary.value?.instances || {}
  return t.instance_ids
    .map(id => map[String(id)]?.name || `#${id}`)
    .join('、')
}

function exportSummary() {
  const rows = filteredItems.value
  if (!rows.length) return
  const header = ['库名', '表名', '实例数', '数据大小(字节)', '索引大小(字节)',
    '碎片(字节)', '行数', '总大小(字节)', '占比(%)', '采样日', '实例']
  const csv = [
    header.join(','),
    ...rows.map(r => [
      r.schema, r.table, r.instance_count, r.data_bytes, r.index_bytes,
      r.data_free_bytes, r.row_count, r.total_bytes, r.share_pct,
      r.last_captured_on || '',
      `"${instanceNames(r)}"`,
    ].join(',')),
  ].join('\n')
  // 带 BOM：Excel 直接双击打开不乱码
  const blob = new Blob(['\ufeff' + csv], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `tablespace-summary-${summary.value?.captured_through || 'export'}.csv`
  a.click()
  URL.revokeObjectURL(url)
}

onMounted(() => {
  if (instanceId.value) loadData()
})
</script>
