<template>
  <div class="h-full overflow-y-auto" style="background: #0d1117">
    <div class="p-5 max-w-7xl mx-auto">

      <!-- Header -->
      <div class="flex items-center justify-between mb-4">
        <div>
          <h2 class="text-base font-bold text-white">锁分析</h2>
          <p class="text-[11px] text-gray-600">锁等待 · 事务 · 会话 · 死锁</p>
        </div>
        <div class="flex items-center gap-2">
          <span v-if="result?.total_locks > 0"
            class="px-2 py-0.5 rounded-full text-[10px] font-semibold"
            style="background: rgba(255,71,87,0.15); color: #ff4757; border: 1px solid rgba(255,71,87,0.3)">
            {{ result.total_locks }} 个锁等待
          </span>
          <button @click="loadData" :disabled="loading"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-300
                   hover:bg-white/5 transition-all disabled:opacity-40"
            style="border: 1px solid rgba(255,255,255,0.08)">
            <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" />
            刷新
          </button>
        </div>
      </div>

      <!-- Stats Row -->
      <div v-if="result" class="grid grid-cols-3 gap-3 mb-4">
        <div class="p-3 rounded-xl" style="background: rgba(30,144,255,0.08); border: 1px solid rgba(30,144,255,0.15)">
          <p class="text-[10px] text-gray-500">锁等待</p>
          <p class="text-lg font-bold text-white">{{ result.total_locks }}</p>
        </div>
        <div class="p-3 rounded-xl" style="background: rgba(255,165,0,0.08); border: 1px solid rgba(255,165,0,0.15)">
          <p class="text-[10px] text-gray-500">等待中的事务</p>
          <p class="text-lg font-bold" :class="result.waiting_transactions > 0 ? 'text-orange-400' : 'text-white'">
            {{ result.waiting_transactions }}
          </p>
        </div>
        <div class="p-3 rounded-xl" style="background: rgba(0,200,83,0.08); border: 1px solid rgba(0,200,83,0.15)">
          <p class="text-[10px] text-gray-500">分析时间</p>
          <p class="text-xs text-gray-300 mt-1">{{ result.analyzed_at || '—' }}</p>
        </div>
      </div>

      <!-- Deadlock Info -->
      <div v-if="result?.deadlock_info" class="mb-4 p-4 rounded-xl"
        style="background: rgba(255,71,87,0.08); border: 1px solid rgba(255,71,87,0.25)">
        <div class="flex items-center gap-2 mb-2">
          <AlertTriangle class="w-4 h-4 text-red-400" />
          <span class="text-xs font-bold text-red-400">死锁检测</span>
        </div>
        <pre class="text-[10px] text-red-300 font-mono whitespace-pre-wrap overflow-x-auto">{{ result.deadlock_info }}</pre>
      </div>

      <!-- Tabs -->
      <div v-if="result" class="flex gap-1 mb-3">
        <button v-for="t in subTabs" :key="t.key" @click="activeSub = t.key"
          class="px-3 py-1.5 rounded-md text-xs transition-all"
          :class="activeSub === t.key ? 'text-white' : 'text-gray-500 hover:text-gray-300'">
          {{ t.label }} <span v-if="t.count > 0" class="ml-1 px-1.5 py-0.5 rounded-full text-[10px]"
            :style="activeSub === t.key ? 'background: rgba(30,144,255,0.3)' : 'background: rgba(255,255,255,0.08)'">
            {{ t.count }}
          </span>
        </button>
      </div>

      <!-- Transactions Table -->
      <div v-if="result && activeSub === 'transactions'"
        class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
        <div class="px-4 py-2" style="background: rgba(255,255,255,0.03)">
          <span class="text-xs text-gray-300">InnoDB 事务</span>
        </div>
        <table class="w-full text-xs">
          <thead>
            <tr style="background: rgba(255,255,255,0.02)">
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">事务ID</th>
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">线程</th>
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">查询</th>
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">状态</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">行锁</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">已修改</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">用户/主机</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(tx, i) in result.transactions" :key="i"
              class="transition-colors hover:bg-white/[0.02]"
              style="border-bottom: 1px solid rgba(255,255,255,0.04)">
              <td class="px-3 py-2 text-gray-400 font-mono">{{ tx.trx_id || '—' }}</td>
              <td class="px-3 py-2 text-gray-400 font-mono">{{ tx.thread_id }}</td>
              <td class="px-3 py-2 text-gray-300 font-mono max-w-xs truncate">{{ tx.query || '(in transaction)' }}</td>
              <td class="px-3 py-2">
                <span v-if="tx.wait_started" class="px-1.5 py-0.5 rounded text-[10px] text-orange-400"
                  style="background: rgba(255,165,0,0.15)">等待中</span>
                <span v-else class="px-1.5 py-0.5 rounded text-[10px] text-green-400"
                  style="background: rgba(0,200,83,0.1)">运行中</span>
              </td>
              <td class="px-3 py-2 text-right text-gray-400">{{ tx.rows_locked?.toLocaleString() }}</td>
              <td class="px-3 py-2 text-right text-gray-400">{{ tx.rows_modified?.toLocaleString() }}</td>
              <td class="px-3 py-2 text-gray-500 text-right">{{ tx.user }}@{{ tx.host }}</td>
            </tr>
            <tr v-if="!result.transactions?.length">
              <td colspan="7" class="px-3 py-6 text-center text-gray-700 text-xs">暂无活跃事务</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- Lock Waits Table -->
      <div v-if="result && activeSub === 'locks'"
        class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
        <div class="px-4 py-2" style="background: rgba(255,255,255,0.03)">
          <span class="text-xs text-gray-300">锁等待</span>
        </div>
        <table class="w-full text-xs">
          <thead>
            <tr style="background: rgba(255,255,255,0.02)">
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">等待线程</th>
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">阻塞线程</th>
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">等待时长</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(lk, i) in result.lock_waits" :key="i"
              class="transition-colors hover:bg-white/[0.02]"
              style="border-bottom: 1px solid rgba(255,255,255,0.04)">
              <td class="px-3 py-2 text-gray-400 font-mono">{{ lk.waiting_thread }}</td>
              <td class="px-3 py-2 text-gray-400 font-mono">{{ lk.blocking_thread }}</td>
              <td class="px-3 py-2 text-orange-400">{{ lk.wait_age || '—' }}</td>
              <td class="px-3 py-2 text-right">
                <button v-if="lk.blocking_thread" @click="killSession(lk.blocking_thread)"
                  class="px-2 py-0.5 rounded text-[10px] text-red-400 hover:bg-red-500/10 transition-all"
                  style="border: 1px solid rgba(255,71,87,0.2)">
                  KILL {{ lk.blocking_thread }}
                </button>
              </td>
            </tr>
            <tr v-if="!result.lock_waits?.length">
              <td colspan="4" class="px-3 py-6 text-center text-gray-700 text-xs">无锁等待</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- Processlist -->
      <div v-if="result && activeSub === 'processlist'"
        class="rounded-xl overflow-hidden" style="border: 1px solid rgba(255,255,255,0.07)">
        <div class="px-4 py-2" style="background: rgba(255,255,255,0.03)">
          <span class="text-xs text-gray-300">PROCESSLIST</span>
        </div>
        <table class="w-full text-xs">
          <thead>
            <tr style="background: rgba(255,255,255,0.02)">
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">ID</th>
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">用户</th>
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">主机</th>
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">DB</th>
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">命令</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">时间(s)</th>
              <th class="px-3 py-2 text-left text-gray-500 font-semibold">状态</th>
              <th class="px-3 py-2 text-right text-gray-500 font-semibold">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(p, i) in result.processlist" :key="i"
              class="transition-colors hover:bg-white/[0.02]"
              :class="p.time_sec > 60 ? 'bg-red-500/5' : ''"
              style="border-bottom: 1px solid rgba(255,255,255,0.04)">
              <td class="px-3 py-2 text-gray-400 font-mono">{{ p.id }}</td>
              <td class="px-3 py-2 text-gray-400">{{ p.user }}</td>
              <td class="px-3 py-2 text-gray-500 font-mono">{{ p.host }}</td>
              <td class="px-3 py-2 text-gray-500">{{ p.db }}</td>
              <td class="px-3 py-2">
                <span class="px-1.5 py-0.5 rounded text-[10px]" :class="cmdColor(p.command)"
                  style="background: rgba(255,255,255,0.06)">{{ p.command }}</span>
              </td>
              <td class="px-3 py-2 text-right" :class="p.time_sec > 60 ? 'text-red-400 font-semibold' : 'text-gray-400'">
                {{ p.time_sec }}s
              </td>
              <td class="px-3 py-2 text-gray-500 max-w-xs truncate">{{ p.state }}</td>
              <td class="px-3 py-2 text-right">
                <button @click="killSession(p.id)"
                  class="px-2 py-0.5 rounded text-[10px] text-red-400 hover:bg-red-500/10 transition-all"
                  style="border: 1px solid rgba(255,71,87,0.2)">
                  KILL
                </button>
              </td>
            </tr>
            <tr v-if="!result.processlist?.length">
              <td colspan="8" class="px-3 py-6 text-center text-gray-700 text-xs">无活跃会话</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- Empty -->
      <div v-if="!loading && !result" class="flex flex-col items-center justify-center h-40 text-gray-700">
        <Lock class="w-8 h-8 mb-2 text-gray-800" />
        <p class="text-xs">点击刷新加载锁分析数据</p>
      </div>

    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, inject, onMounted, computed } from 'vue'
import { RefreshCw, Lock, AlertTriangle } from 'lucide-vue-next'
import http from '@/api/http'

const instanceId = ref<number>(0)
const loading = ref(false)
const result = ref<any>(null)
const activeSub = ref('transactions')

// 注入契约不统一：OpsLayout 给的是 ref，这里原本按「取数函数」调用，
// setup 直接抛 `selectedInstanceId is not a function`，整个页签变空白。
// 两种形态都接住，谁提供都不至于整页挂掉。
const injectedInstance = inject<any>('selectedInstanceId')
if (injectedInstance) {
  instanceId.value = typeof injectedInstance === 'function'
    ? Number(injectedInstance()) || 0
    : Number(injectedInstance.value) || 0
}

const subTabs = computed(() => [
  { key: 'transactions', label: '事务', count: result.value?.transactions?.length || 0 },
  { key: 'locks', label: '锁等待', count: result.value?.lock_waits?.length || 0 },
  { key: 'processlist', label: '会话', count: result.value?.processlist?.length || 0 },
])

function cmdColor(cmd?: string): string {
  const m: Record<string, string> = {
    Query: 'text-blue-400', Sleep: 'text-green-400',
    Binlog: 'text-yellow-400', Connect: 'text-purple-400',
  }
  return m[cmd || ''] || 'text-gray-400'
}

async function loadData() {
  if (!instanceId.value) return
  loading.value = true
  try {
    const res: any = await http.get('/lock/analyze', {
      params: { instance_id: instanceId.value },
    })
    result.value = res
  } catch (e: any) {
    console.error('锁分析失败', e)
  } finally {
    loading.value = false
  }
}

async function killSession(threadId: number) {
  if (!confirm(`确定终止会话 ${threadId}？`)) return
  try {
    await http.post('/lock/kill', {
      instance_id: instanceId.value,
      process_id: threadId,
    })
    await loadData()
  } catch (e: any) {
    alert('终止失败: ' + (e?.response?.data?.detail || e?.message))
  }
}

onMounted(() => {
  if (instanceId.value) loadData()
})
</script>
