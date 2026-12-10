<template>
  <div>
    <!-- 当前值班人 -->
    <div class="rounded-xl mb-3 px-4 py-3 flex items-center gap-4 flex-wrap"
      style="background: linear-gradient(90deg, rgba(30,144,255,0.10), rgba(30,144,255,0.02)); border: 1px solid rgba(30,144,255,0.18)">
      <div class="flex items-center gap-2">
        <UserCheck class="w-4 h-4 text-primary" />
        <span class="text-xs text-gray-400">当前值班</span>
      </div>
      <div class="flex items-baseline gap-2">
        <span class="text-base font-semibold" :style="`color: ${current?.user_id ? '#fff' : '#6b7280'}`">
          {{ current?.full_name || current?.username || '—' }}
        </span>
        <span v-if="current?.source === 'override'"
          class="px-1.5 py-0.5 rounded text-[10px] font-bold"
          style="background: rgba(255,165,2,0.15); color: #FFA502">顶班中</span>
        <span v-else-if="current?.user_id"
          class="px-1.5 py-0.5 rounded text-[10px]"
          style="background: rgba(255,255,255,0.06); color: #9ca3af">轮转</span>
      </div>
      <span v-if="current?.schedule_name" class="text-[11px] text-gray-500">
        {{ current.schedule_name }}
      </span>
      <span v-if="current?.note" class="text-[11px]" style="color: #FFA502">{{ current.note }}</span>
      <span v-if="!current?.user_id && currentNote" class="text-[11px] text-gray-500">{{ currentNote }}</span>
      <div class="ml-auto flex items-center gap-3">
        <span v-if="current?.next_handoff" class="text-[11px] text-gray-500 font-mono">
          下次交接 {{ fmtTime(current.next_handoff) }}
        </span>
        <select v-model.number="scopeInstance" @change="loadCurrent"
          class="px-2 py-1 text-[11px] rounded-lg text-gray-300 focus:outline-none max-w-[180px]"
          style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
          <option :value="0" style="background: #1a2744">全部实例（全局排班）</option>
          <option v-for="i in instances" :key="i.id" :value="i.id" style="background: #1a2744">
            {{ i.name }}
          </option>
        </select>
      </div>
    </div>

    <!-- 排班 -->
    <div class="flex items-center gap-2 mb-2">
      <h3 class="text-xs font-semibold text-gray-300">值班排班</h3>
      <span class="text-[11px] text-gray-600">轮转只存顺序，班次按起始时刻推算</span>
      <div class="ml-auto flex items-center gap-2">
        <button @click="load" class="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white"
          style="border: 1px solid rgba(255,255,255,0.08)">
          <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
        </button>
        <button v-if="isAdmin" @click="openSchedule()"
          class="flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs text-white"
          style="background: rgba(30,144,255,0.22); border: 1px solid rgba(30,144,255,0.3)">
          <Plus class="w-3.5 h-3.5" /> 新建排班
        </button>
      </div>
    </div>

    <div v-if="loading && !schedules.length" class="flex items-center justify-center h-32">
      <Loader2 class="w-5 h-5 text-primary animate-spin" />
    </div>

    <div v-else-if="!schedules.length" class="rounded-xl p-6 text-center text-xs text-gray-600"
      style="border: 1px dashed rgba(255,255,255,0.1)">
      还没有排班。没有排班时，升级策略里选「当前值班人」的步骤会解析为空并留痕，不会瞎猜一个人。
    </div>

    <div v-else class="space-y-2">
      <div v-for="s in schedules" :key="s.id" class="rounded-xl overflow-hidden"
        style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
        <div class="px-4 py-3">
          <div class="flex items-center gap-2 flex-wrap">
            <span class="w-1.5 h-1.5 rounded-full"
              :style="`background: ${s.current ? '#2ED573' : '#6b7280'}`"></span>
            <span class="text-sm font-semibold text-gray-200">{{ s.name }}</span>
            <span class="px-1.5 py-0.5 rounded text-[10px]"
              style="background: rgba(255,255,255,0.06); color: #9ca3af">
              {{ s.rotation === 'weekly' ? '每周轮转' : '每日轮转' }}
            </span>
            <span class="px-1.5 py-0.5 rounded text-[10px]"
              style="background: rgba(255,255,255,0.04); color: #6b7280">
              {{ s.instance_ids.length ? `${s.instance_ids.length} 个实例` : '全部实例' }}
            </span>
            <span v-if="!s.enabled" class="px-1.5 py-0.5 rounded text-[10px]"
              style="background: rgba(107,114,128,0.15); color: #9ca3af">已停用</span>
            <div class="ml-auto flex items-center gap-1.5">
              <button v-if="isAdmin" @click="openOverride(s)"
                class="px-2 py-1 rounded text-[11px] text-gray-400 hover:text-white"
                style="border: 1px solid rgba(255,255,255,0.08)">顶班</button>
              <button v-if="isAdmin" @click="openSchedule(s)"
                class="px-2 py-1 rounded text-[11px] text-gray-400 hover:text-white"
                style="border: 1px solid rgba(255,255,255,0.08)">编辑</button>
              <button v-if="isAdmin" @click="removeSchedule(s)"
                class="px-2 py-1 rounded text-[11px] hover:text-white"
                style="border: 1px solid rgba(255,80,80,0.25); color: #FF4757">删除</button>
            </div>
          </div>

          <div class="mt-2 flex items-center gap-2 flex-wrap text-[11px]">
            <span class="text-gray-600">成员顺序</span>
            <span v-for="(m, idx) in s.members_detail" :key="m.user_id"
              class="px-1.5 py-0.5 rounded font-mono"
              :style="isCurrentMember(s, m.user_id)
                ? 'background: rgba(30,144,255,0.18); color: #6CB4FF; border: 1px solid rgba(30,144,255,0.35)'
                : 'background: rgba(255,255,255,0.04); color: #9ca3af'">
              {{ idx + 1 }}. {{ m.full_name || m.username || ('#' + m.user_id) }}
              <span v-if="!m.active" class="ml-1" style="color:#FF4757">已停用</span>
            </span>
            <span v-if="s.current_note" class="text-[11px]" style="color: #FFA502">{{ s.current_note }}</span>
            <span class="ml-auto text-gray-600">
              起始 {{ fmtTime(s.anchor_at) }} · 下次交接 {{ fmtTime(s.next_handoff) }}
            </span>
          </div>

          <!-- 未来班次 -->
          <div v-if="s.preview.length" class="mt-2 flex items-stretch gap-1 overflow-x-auto">
            <div v-for="(p, pi) in s.preview" :key="p.start || ('slot-' + pi)"
              class="px-2 py-1 rounded text-[10px] whitespace-nowrap"
              :style="p.state === 'current'
                ? 'background: rgba(46,213,115,0.12); border: 1px solid rgba(46,213,115,0.3); color: #2ED573'
                : 'background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.06); color: #6b7280'">
              <span class="font-mono">{{ fmtDay(p.start) }}</span>
              <span class="mx-1">·</span>
              {{ p.full_name || p.username || ('#' + p.user_id) }}
              <span v-if="p.source === 'override'" class="ml-1" style="color:#FFA502">顶</span>
            </div>
          </div>

          <!-- 顶班记录 -->
          <div v-if="overrides[s.id]?.length" class="mt-2 space-y-1">
            <div v-for="o in overrides[s.id]" :key="o.id"
              class="flex items-center gap-2 text-[11px] text-gray-500">
              <span class="w-1 h-1 rounded-full" style="background:#FFA502"></span>
              <span style="color: #FFA502">顶班</span>
              <span class="font-mono">{{ fmtTime(o.start_at) }} → {{ fmtTime(o.end_at) }}</span>
              <span class="text-gray-300">{{ o.username }}</span>
              <span v-if="o.reason" class="text-gray-600">{{ o.reason }}</span>
              <span v-if="o.active_now" class="px-1 rounded text-[10px]"
                style="background: rgba(46,213,115,0.15); color:#2ED573">生效中</span>
              <button v-if="isAdmin" @click="removeOverride(s.id, o.id)"
                class="ml-auto text-[10px] hover:opacity-80" style="color:#FF4757">删除</button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 升级策略 -->
    <div class="flex items-center gap-2 mt-4 mb-2">
      <h3 class="text-xs font-semibold text-gray-300">升级策略</h3>
      <span class="text-[11px] text-gray-600">没人确认就按延迟逐级往上叫；确认或恢复即停</span>
      <button v-if="isAdmin" @click="openPolicy()"
        class="ml-auto flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs text-white"
        style="background: rgba(30,144,255,0.22); border: 1px solid rgba(30,144,255,0.3)">
        <Plus class="w-3.5 h-3.5" /> 新建策略
      </button>
    </div>

    <div v-if="!policies.length" class="rounded-xl p-6 text-center text-xs text-gray-600"
      style="border: 1px dashed rgba(255,255,255,0.1)">
      还没有升级策略。策略需要在「告警规则」里显式绑定，不会自动套到所有规则上。
    </div>

    <div v-else class="space-y-2">
      <div v-for="p in policies" :key="p.id" class="rounded-xl px-4 py-3"
        style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.07)">
        <div class="flex items-center gap-2 flex-wrap">
          <span class="text-sm font-semibold text-gray-200">{{ p.name }}</span>
          <span v-if="!p.enabled" class="px-1.5 py-0.5 rounded text-[10px]"
            style="background: rgba(107,114,128,0.15); color:#9ca3af">已停用</span>
          <span class="px-1.5 py-0.5 rounded text-[10px]"
            :style="p.rule_count
              ? 'background: rgba(30,144,255,0.15); color:#6CB4FF'
              : 'background: rgba(255,165,2,0.12); color:#FFA502'">
            {{ p.rule_count ? `${p.rule_count} 条规则在用` : '未被任何规则绑定' }}
          </span>
          <span v-if="p.description" class="text-[11px] text-gray-600">{{ p.description }}</span>
          <div class="ml-auto flex items-center gap-1.5">
            <button v-if="isAdmin" @click="openPolicy(p)"
              class="px-2 py-1 rounded text-[11px] text-gray-400 hover:text-white"
              style="border: 1px solid rgba(255,255,255,0.08)">编辑</button>
            <button v-if="isAdmin" @click="removePolicy(p)"
              class="px-2 py-1 rounded text-[11px] hover:text-white"
              style="border: 1px solid rgba(255,80,80,0.25); color: #FF4757">删除</button>
          </div>
        </div>
        <div class="mt-2 flex items-center gap-1 flex-wrap">
          <template v-for="(st, i) in p.steps" :key="i">
            <div class="px-2 py-1 rounded text-[11px]"
              style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
              <span class="font-mono" style="color:#6CB4FF">T+{{ st.delay_minutes }}m</span>
              <span class="mx-1.5 text-gray-600">→</span>
              <span class="text-gray-300">{{ targetText(st) }}</span>
              <span v-if="st.note" class="ml-1 text-gray-600">{{ st.note }}</span>
            </div>
            <ChevronRight v-if="i < p.steps.length - 1" class="w-3 h-3 text-gray-700" />
          </template>
          <span v-if="!p.steps.length" class="text-[11px]" style="color: #FF4757">没有步骤，不会升级</span>
        </div>
      </div>
    </div>

    <p class="mt-3 text-[10px] text-gray-700 leading-relaxed">
      口径：每级到期时刻 = 事件开始时刻 + 该级延迟（绝对时刻，不累加，所以一轮扫描慢 30 秒不会让后面每级都漂移）；
      服务停机跨过多级时只发「现在该处的那一级」，中间记「停机期间错过」而不补发 —— 一次收到 4 条同一故障的重复内容，
      只会让人把升级通知静音。排班算不出人（未开始/成员停用）时该级留痕为空并继续往下走，不会卡住整条链路。
    </p>

    <!-- 排班弹窗 -->
    <div v-if="editingSchedule" class="fixed inset-0 z-50 flex items-center justify-center p-4"
      style="background: rgba(0,0,0,0.6)" @click.self="editingSchedule = null">
      <div class="w-full max-w-2xl rounded-xl overflow-hidden max-h-[90vh] flex flex-col"
        style="background: #131a24; border: 1px solid rgba(255,255,255,0.1)">
        <div class="px-4 py-3 flex items-center gap-2" style="border-bottom: 1px solid rgba(255,255,255,0.07)">
          <span class="text-sm font-semibold text-gray-200">{{ editingSchedule.id ? '编辑排班' : '新建排班' }}</span>
          <button @click="editingSchedule = null" class="ml-auto text-gray-500 hover:text-white">✕</button>
        </div>
        <div class="p-4 space-y-3 overflow-y-auto">
          <div class="grid grid-cols-2 gap-3">
            <label class="block">
              <span class="text-[11px] text-gray-500">名称</span>
              <input v-model="editingSchedule.name" class="mt-1 w-full px-2.5 py-1.5 rounded-lg text-xs text-gray-200 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
            </label>
            <label class="block">
              <span class="text-[11px] text-gray-500">轮转周期</span>
              <select v-model="editingSchedule.rotation" class="mt-1 w-full px-2.5 py-1.5 rounded-lg text-xs text-gray-200 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
                <option value="daily" style="background:#1a2744">每日交接</option>
                <option value="weekly" style="background:#1a2744">每周交接</option>
              </select>
            </label>
          </div>
          <label class="block">
            <span class="text-[11px] text-gray-500">第一班开始时刻（交接时刻本身属于新班次）</span>
            <input v-model="editingSchedule.anchor_local" type="datetime-local"
              class="mt-1 w-full px-2.5 py-1.5 rounded-lg text-xs text-gray-200 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
          </label>
          <label class="block">
            <span class="text-[11px] text-gray-500">描述</span>
            <input v-model="editingSchedule.description" class="mt-1 w-full px-2.5 py-1.5 rounded-lg text-xs text-gray-200 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
          </label>

          <div>
            <span class="text-[11px] text-gray-500">成员（点击添加，顺序即轮转顺序）</span>
            <div class="mt-1.5 flex items-center gap-1.5 flex-wrap min-h-[28px]">
              <span v-for="(uid, idx) in editingSchedule.members" :key="uid"
                class="px-2 py-0.5 rounded text-[11px] font-mono flex items-center gap-1"
                style="background: rgba(30,144,255,0.15); color:#6CB4FF; border: 1px solid rgba(30,144,255,0.3)">
                {{ idx + 1 }}. {{ userName(uid) }}
                <button @click="editingSchedule.members.splice(idx, 1)" class="hover:opacity-70">✕</button>
              </span>
              <span v-if="!editingSchedule.members.length" class="text-[11px]" style="color:#FFA502">至少选一人</span>
            </div>
            <div class="mt-1.5 flex items-center gap-1.5 flex-wrap">
              <button v-for="u in users.filter(x => !editingSchedule!.members.includes(x.id))" :key="u.id"
                @click="editingSchedule.members.push(u.id)"
                class="px-2 py-0.5 rounded text-[11px] text-gray-400 hover:text-white"
                style="border: 1px dashed rgba(255,255,255,0.12)">
                + {{ u.full_name || u.username }}
              </button>
            </div>
          </div>

          <div>
            <span class="text-[11px] text-gray-500">生效实例（不选 = 全部实例）</span>
            <div class="mt-1.5 flex items-center gap-1.5 flex-wrap max-h-24 overflow-y-auto">
              <button v-for="i in instances" :key="i.id"
                @click="toggleScheduleInstance(i.id)"
                class="px-2 py-0.5 rounded text-[11px]"
                :style="editingSchedule.instance_ids.includes(i.id)
                  ? 'background: rgba(46,213,115,0.15); color:#2ED573; border:1px solid rgba(46,213,115,0.3)'
                  : 'background: rgba(255,255,255,0.03); color:#9ca3af; border:1px solid rgba(255,255,255,0.08)'">
                {{ i.name }}
              </button>
            </div>
          </div>

          <label class="flex items-center gap-2 text-[11px] text-gray-400">
            <input type="checkbox" v-model="editingSchedule.enabled" /> 启用
          </label>
        </div>
        <div class="px-4 py-3 flex items-center gap-2" style="border-top: 1px solid rgba(255,255,255,0.07)">
          <span class="text-[11px]" style="color:#FF4757">{{ scheduleError }}</span>
          <button @click="editingSchedule = null" class="ml-auto px-3 py-1.5 rounded-lg text-xs text-gray-400"
            style="border: 1px solid rgba(255,255,255,0.08)">取消</button>
          <button @click="saveSchedule" :disabled="saving"
            class="px-3 py-1.5 rounded-lg text-xs text-white disabled:opacity-50"
            style="background: rgba(30,144,255,0.25); border: 1px solid rgba(30,144,255,0.35)">
            {{ saving ? '保存中…' : '保存' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 顶班弹窗 -->
    <div v-if="editingOverride" class="fixed inset-0 z-50 flex items-center justify-center p-4"
      style="background: rgba(0,0,0,0.6)" @click.self="editingOverride = null">
      <div class="w-full max-w-lg rounded-xl overflow-hidden"
        style="background: #131a24; border: 1px solid rgba(255,255,255,0.1)">
        <div class="px-4 py-3 flex items-center gap-2" style="border-bottom: 1px solid rgba(255,255,255,0.07)">
          <span class="text-sm font-semibold text-gray-200">设置顶班 · {{ editingOverride.scheduleName }}</span>
          <button @click="editingOverride = null" class="ml-auto text-gray-500 hover:text-white">✕</button>
        </div>
        <div class="p-4 space-y-3">
          <label class="block">
            <span class="text-[11px] text-gray-500">顶班人</span>
            <select v-model.number="editingOverride.user_id" class="mt-1 w-full px-2.5 py-1.5 rounded-lg text-xs text-gray-200 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)">
              <option v-for="u in users" :key="u.id" :value="u.id" style="background:#1a2744">
                {{ u.full_name || u.username }}
              </option>
            </select>
          </label>
          <div class="grid grid-cols-2 gap-3">
            <label class="block">
              <span class="text-[11px] text-gray-500">开始</span>
              <input v-model="editingOverride.start_local" type="datetime-local"
                class="mt-1 w-full px-2.5 py-1.5 rounded-lg text-xs text-gray-200 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
            </label>
            <label class="block">
              <span class="text-[11px] text-gray-500">结束</span>
              <input v-model="editingOverride.end_local" type="datetime-local"
                class="mt-1 w-full px-2.5 py-1.5 rounded-lg text-xs text-gray-200 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
            </label>
          </div>
          <label class="block">
            <span class="text-[11px] text-gray-500">原因（出差 / 请假，事后复盘靠它）</span>
            <input v-model="editingOverride.reason" class="mt-1 w-full px-2.5 py-1.5 rounded-lg text-xs text-gray-200 focus:outline-none"
              style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
          </label>
        </div>
        <div class="px-4 py-3 flex items-center gap-2" style="border-top: 1px solid rgba(255,255,255,0.07)">
          <span class="text-[11px]" style="color:#FF4757">{{ overrideError }}</span>
          <button @click="editingOverride = null" class="ml-auto px-3 py-1.5 rounded-lg text-xs text-gray-400"
            style="border: 1px solid rgba(255,255,255,0.08)">取消</button>
          <button @click="saveOverride" :disabled="saving"
            class="px-3 py-1.5 rounded-lg text-xs text-white disabled:opacity-50"
            style="background: rgba(30,144,255,0.25); border: 1px solid rgba(30,144,255,0.35)">
            {{ saving ? '保存中…' : '保存' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 策略弹窗 -->
    <div v-if="editingPolicy" class="fixed inset-0 z-50 flex items-center justify-center p-4"
      style="background: rgba(0,0,0,0.6)" @click.self="editingPolicy = null">
      <div class="w-full max-w-3xl rounded-xl overflow-hidden max-h-[90vh] flex flex-col"
        style="background: #131a24; border: 1px solid rgba(255,255,255,0.1)">
        <div class="px-4 py-3 flex items-center gap-2" style="border-bottom: 1px solid rgba(255,255,255,0.07)">
          <span class="text-sm font-semibold text-gray-200">{{ editingPolicy.id ? '编辑策略' : '新建策略' }}</span>
          <button @click="editingPolicy = null" class="ml-auto text-gray-500 hover:text-white">✕</button>
        </div>
        <div class="p-4 space-y-3 overflow-y-auto">
          <div class="grid grid-cols-2 gap-3">
            <label class="block">
              <span class="text-[11px] text-gray-500">名称</span>
              <input v-model="editingPolicy.name" class="mt-1 w-full px-2.5 py-1.5 rounded-lg text-xs text-gray-200 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
            </label>
            <label class="block">
              <span class="text-[11px] text-gray-500">描述</span>
              <input v-model="editingPolicy.description" class="mt-1 w-full px-2.5 py-1.5 rounded-lg text-xs text-gray-200 focus:outline-none"
                style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)" />
            </label>
          </div>

          <div class="space-y-2">
            <div v-for="(st, idx) in editingPolicy.steps" :key="idx" class="rounded-lg p-2.5"
              style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
              <div class="flex items-center gap-2 flex-wrap">
                <span class="text-[11px] font-mono" style="color:#6CB4FF">第 {{ idx + 1 }} 级</span>
                <label class="flex items-center gap-1 text-[11px] text-gray-500">
                  延迟
                  <input v-model.number="st.delay_minutes" type="number" min="0" max="1440"
                    class="w-16 px-1.5 py-0.5 rounded text-[11px] text-gray-200 font-mono focus:outline-none"
                    style="background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.1)" />
                  分钟
                </label>
                <select v-model="st.target_type" @change="onTargetTypeChange(st)"
                  class="px-1.5 py-0.5 rounded text-[11px] text-gray-200 focus:outline-none"
                  style="background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.1)">
                  <option value="oncall" style="background:#1a2744">当前值班人</option>
                  <option value="users" style="background:#1a2744">指定人员</option>
                  <option value="channel" style="background:#1a2744">仅指定渠道</option>
                </select>
                <button @click="editingPolicy.steps.splice(idx, 1)"
                  class="ml-auto text-[11px] hover:opacity-80" style="color:#FF4757">删除</button>
              </div>
              <div class="mt-1.5 flex items-center gap-1.5 flex-wrap">
                <template v-if="st.target_type === 'users'">
                  <button v-for="u in users" :key="u.id" @click="toggleStepUser(st, u.id)"
                    class="px-1.5 py-0.5 rounded text-[10px]"
                    :style="st.user_ids.includes(u.id)
                      ? 'background: rgba(30,144,255,0.18); color:#6CB4FF; border:1px solid rgba(30,144,255,0.3)'
                      : 'background: rgba(255,255,255,0.03); color:#9ca3af; border:1px solid rgba(255,255,255,0.08)'">
                    {{ u.full_name || u.username }}
                  </button>
                </template>
                <template v-else-if="st.target_type === 'oncall'">
                  <span class="text-[10px] text-gray-600">
                    按实例解析排班（全局排班或该实例专属排班），算不出人时该级留痕并继续下一级
                  </span>
                </template>
                <template v-else>
                  <span class="text-[10px] text-gray-600">不发给人，只发到下面选的渠道</span>
                </template>
              </div>
              <div class="mt-1.5 flex items-center gap-1.5 flex-wrap">
                <span class="text-[10px] text-gray-600">渠道</span>
                <button v-for="c in channels" :key="c.id" @click="toggleStepChannel(st, c.id)"
                  class="px-1.5 py-0.5 rounded text-[10px]"
                  :style="st.channel_ids.includes(c.id)
                    ? 'background: rgba(46,213,115,0.15); color:#2ED573; border:1px solid rgba(46,213,115,0.3)'
                    : 'background: rgba(255,255,255,0.03); color:#9ca3af; border:1px solid rgba(255,255,255,0.08)'">
                  {{ c.name }}
                </button>
                <span v-if="!channels.length" class="text-[10px] text-gray-600">还没有通知渠道（规则上的渠道会兜底）</span>
                <input v-model="st.note" placeholder="备注（会写进通知正文）"
                  class="ml-auto w-44 px-1.5 py-0.5 rounded text-[10px] text-gray-300 focus:outline-none"
                  style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)" />
              </div>
            </div>
            <button @click="addStep()"
              class="w-full py-1.5 rounded-lg text-[11px] text-gray-400 hover:text-white"
              style="border: 1px dashed rgba(255,255,255,0.12)">+ 添加一级</button>
          </div>

          <label class="flex items-center gap-2 text-[11px] text-gray-400">
            <input type="checkbox" v-model="editingPolicy.enabled" /> 启用
          </label>
          <p class="text-[10px] text-gray-700">
            延迟必须严格递增。递减会让「第 2 级比第 1 级先到」；相等则两级同时到期、执行器分不出先后，只能发最后一级，看起来配了两级实际只有一级生效。
          </p>
        </div>
        <div class="px-4 py-3 flex items-center gap-2" style="border-top: 1px solid rgba(255,255,255,0.07)">
          <span class="text-[11px]" style="color:#FF4757">{{ policyError }}</span>
          <button @click="editingPolicy = null" class="ml-auto px-3 py-1.5 rounded-lg text-xs text-gray-400"
            style="border: 1px solid rgba(255,255,255,0.08)">取消</button>
          <button @click="savePolicy" :disabled="saving"
            class="px-3 py-1.5 rounded-lg text-xs text-white disabled:opacity-50"
            style="background: rgba(30,144,255,0.25); border: 1px solid rgba(30,144,255,0.35)">
            {{ saving ? '保存中…' : '保存' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted } from 'vue'
import { RefreshCw, Loader2, Plus, UserCheck, ChevronRight } from 'lucide-vue-next'
import {
  oncallApi, TARGET_TYPE_TEXT,
  type CurrentOncall, type EscalationPolicy, type EscalationStep,
  type OncallOverride, type OncallSchedule,
} from '../../api/oncall'
import { instanceApi } from '../../api/instance'
import { userApi } from '../../api'
import { alertApi } from '../../api/alert'
import { useAuthStore } from '../../stores/auth'

const emit = defineEmits<{ changed: [] }>()

const auth = useAuthStore()
const isAdmin = computed(() => auth.user?.role === 'admin')

const loading = ref(false)
const saving = ref(false)
const schedules = ref<OncallSchedule[]>([])
const policies = ref<EscalationPolicy[]>([])
const overrides = reactive<Record<number, OncallOverride[]>>({})
const instances = ref<any[]>([])
const users = ref<any[]>([])
const channels = ref<any[]>([])
const current = ref<CurrentOncall | null>(null)
const scopeInstance = ref(0)

const scheduleError = ref('')
const overrideError = ref('')
const policyError = ref('')

// ── 加载 ──────────────────────────────────────────

const load = async () => {
  loading.value = true
  try {
    const [s, p] = await Promise.all([
      oncallApi.listSchedules() as unknown as Promise<OncallSchedule[]>,
      oncallApi.listPolicies() as unknown as Promise<EscalationPolicy[]>,
    ])
    schedules.value = s || []
    policies.value = p || []
    // 顶班记录随排班一起拉，避免每张卡点开才请求
    await Promise.all(schedules.value.map(async (item) => {
      overrides[item.id] = (await oncallApi.listOverrides(item.id)) as unknown as OncallOverride[]
    }))
  } catch (e: any) {
    console.error('加载排班失败', e)
  } finally {
    loading.value = false
  }
}

const loadCurrent = async () => {
  try {
    current.value = (await oncallApi.current(scopeInstance.value || undefined)) as unknown as CurrentOncall
  } catch (e) {
    current.value = null
  }
}

const loadBaseData = async () => {
  try {
    const [inst, usr, ch] = await Promise.all([
      instanceApi.list(),
      userApi.list(),
      alertApi.listChannels(),
    ])
    instances.value = (inst as any)?.data || []
    users.value = (usr as unknown as any[]) || []
    channels.value = (ch as unknown as any[]) || []
  } catch (e) {
    console.error('加载基础数据失败', e)
  }
}

onMounted(async () => {
  await loadBaseData()
  await Promise.all([load(), loadCurrent()])
})

// ── 展示辅助 ──────────────────────────────────────

const currentNote = computed(() =>
  current.value?.note && !current.value?.user_id ? current.value.note : '')

const fmtTime = (v?: string | null) => (v ? v.replace('T', ' ').slice(0, 16) : '—')
const fmtDay = (v?: string | null) => (v ? v.slice(5, 10) : '—')
const userName = (id: number) => {
  const u = users.value.find((x) => x.id === id)
  return u ? (u.full_name || u.username) : `#${id}`
}
const isCurrentMember = (s: OncallSchedule, uid: number) =>
  s.current?.user_id === uid && s.current?.source === 'rotation'

const targetText = (st: EscalationStep) => {
  if (st.target_type === 'users') {
    return st.user_ids.length ? st.user_ids.map(userName).join('、') : '（未选人）'
  }
  if (st.target_type === 'channel') {
    return '仅渠道' + (st.channel_ids.length ? '' : '（未选）')
  }
  return TARGET_TYPE_TEXT.oncall
}

// ── 排班编辑 ──────────────────────────────────────

const editingSchedule = ref<any>(null)

const toLocalInput = (v?: string | null) => (v ? v.replace('T', ' ').slice(0, 16) : '')
const nowLocal = () => {
  const d = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

const openSchedule = (s?: OncallSchedule) => {
  scheduleError.value = ''
  editingSchedule.value = s
    ? {
        id: s.id, name: s.name, description: s.description || '',
        rotation: s.rotation, anchor_local: toLocalInput(s.anchor_at),
        members: [...s.members], instance_ids: [...s.instance_ids], enabled: s.enabled,
      }
    : {
        id: 0, name: '', description: '', rotation: 'daily',
        anchor_local: nowLocal(), members: [], instance_ids: [], enabled: true,
      }
}

const toggleScheduleInstance = (id: number) => {
  const arr = editingSchedule.value.instance_ids as number[]
  const i = arr.indexOf(id)
  if (i >= 0) arr.splice(i, 1)
  else arr.push(id)
}

const saveSchedule = async () => {
  scheduleError.value = ''
  const f = editingSchedule.value
  if (!f.name.trim()) { scheduleError.value = '名称不能为空'; return }
  if (!f.members.length) { scheduleError.value = '至少选择一名值班成员'; return }
  if (!f.anchor_local) { scheduleError.value = '请设置第一班开始时刻'; return }
  saving.value = true
  try {
    const payload = {
      name: f.name.trim(),
      description: f.description || null,
      rotation: f.rotation,
      anchor_at: `${f.anchor_local}:00`,
      members: f.members,
      instance_ids: f.instance_ids,
      enabled: f.enabled,
    }
    if (f.id) await oncallApi.updateSchedule(f.id, payload as any)
    else await oncallApi.createSchedule(payload as any)
    editingSchedule.value = null
    await Promise.all([load(), loadCurrent()])
    emit('changed')
  } catch (e: any) {
    scheduleError.value = e?.detail || e?.message || '保存失败'
  } finally {
    saving.value = false
  }
}

const removeSchedule = async (s: OncallSchedule) => {
  if (!confirm(`删除排班「${s.name}」？顶班记录会一并删除，历史升级记录保留。`)) return
  try {
    await oncallApi.deleteSchedule(s.id)
    await Promise.all([load(), loadCurrent()])
    emit('changed')
  } catch (e: any) {
    alert('删除失败: ' + (e?.detail || e?.message))
  }
}

// ── 顶班 ──────────────────────────────────────────

const editingOverride = ref<any>(null)

const openOverride = (s: OncallSchedule) => {
  overrideError.value = ''
  const end = new Date(Date.now() + 24 * 3600 * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  editingOverride.value = {
    scheduleId: s.id,
    scheduleName: s.name,
    user_id: s.current?.user_id || users.value[0]?.id || 0,
    start_local: nowLocal(),
    end_local: `${end.getFullYear()}-${pad(end.getMonth() + 1)}-${pad(end.getDate())}T${pad(end.getHours())}:${pad(end.getMinutes())}`,
    reason: '',
  }
}

const saveOverride = async () => {
  overrideError.value = ''
  const f = editingOverride.value
  if (!f.user_id) { overrideError.value = '请选择顶班人'; return }
  if (f.end_local <= f.start_local) { overrideError.value = '结束时间必须晚于开始时间'; return }
  saving.value = true
  try {
    await oncallApi.createOverride(f.scheduleId, {
      user_id: f.user_id,
      start_at: `${f.start_local}:00`,
      end_at: `${f.end_local}:00`,
      reason: f.reason || null,
    })
    editingOverride.value = null
    await Promise.all([load(), loadCurrent()])
    emit('changed')
  } catch (e: any) {
    overrideError.value = e?.detail || e?.message || '保存失败'
  } finally {
    saving.value = false
  }
}

const removeOverride = async (scheduleId: number, overrideId: number) => {
  if (!confirm('删除这条顶班记录？该时段回到原轮转。')) return
  try {
    await oncallApi.deleteOverride(scheduleId, overrideId)
    await Promise.all([load(), loadCurrent()])
  } catch (e: any) {
    alert('删除失败: ' + (e?.detail || e?.message))
  }
}

// ── 策略编辑 ──────────────────────────────────────

const editingPolicy = ref<any>(null)

const blankStep = (): EscalationStep => ({
  delay_minutes: 0, target_type: 'oncall', schedule_id: null,
  user_ids: [], channel_ids: [], note: '',
})

const openPolicy = (p?: EscalationPolicy) => {
  policyError.value = ''
  editingPolicy.value = p
    ? {
        id: p.id, name: p.name, description: p.description || '', enabled: p.enabled,
        steps: p.steps.map((s) => ({ ...s, user_ids: [...s.user_ids], channel_ids: [...s.channel_ids] })),
      }
    : { id: 0, name: '', description: '', enabled: true, steps: [blankStep()] }
}

const addStep = () => {
  const steps = editingPolicy.value.steps as EscalationStep[]
  const last = steps[steps.length - 1]
  const next = blankStep()
  // 默认比上一级晚 15 分钟：绝大多数人的「等一下」是分钟级，0 分钟并列通常是误配
  next.delay_minutes = last ? last.delay_minutes + 15 : 0
  steps.push(next)
}

const onTargetTypeChange = (st: EscalationStep) => {
  if (st.target_type !== 'users') st.user_ids = []
}

const toggleStepUser = (st: EscalationStep, uid: number) => {
  const i = st.user_ids.indexOf(uid)
  if (i >= 0) st.user_ids.splice(i, 1)
  else st.user_ids.push(uid)
}

const toggleStepChannel = (st: EscalationStep, cid: number) => {
  const i = st.channel_ids.indexOf(cid)
  if (i >= 0) st.channel_ids.splice(i, 1)
  else st.channel_ids.push(cid)
}

const savePolicy = async () => {
  policyError.value = ''
  const f = editingPolicy.value
  if (!f.name.trim()) { policyError.value = '名称不能为空'; return }
  if (!f.steps.length) { policyError.value = '至少配置一个升级步骤'; return }
  // 前端先挡一道：延迟必须严格递增（后端也校验，这里是为了让提示出现在弹窗里）
  // 相等也不行：两级同时到期时执行器分不出先后，只能发最后一级
  for (let i = 1; i < f.steps.length; i++) {
    if (Number(f.steps[i].delay_minutes) <= Number(f.steps[i - 1].delay_minutes)) {
      policyError.value = `第 ${i + 1} 级的延迟必须大于第 ${i} 级（相等会导致跳级）`
      return
    }
  }
  saving.value = true
  try {
    const payload = {
      name: f.name.trim(),
      description: f.description || null,
      enabled: f.enabled,
      steps: f.steps.map((s: EscalationStep) => ({
        delay_minutes: Number(s.delay_minutes) || 0,
        target_type: s.target_type,
        schedule_id: s.schedule_id || null,
        user_ids: s.user_ids,
        channel_ids: s.channel_ids,
        note: s.note || '',
      })),
    }
    if (f.id) await oncallApi.updatePolicy(f.id, payload as any)
    else await oncallApi.createPolicy(payload as any)
    editingPolicy.value = null
    await load()
    emit('changed')
  } catch (e: any) {
    policyError.value = e?.detail || e?.message || '保存失败'
  } finally {
    saving.value = false
  }
}

const removePolicy = async (p: EscalationPolicy) => {
  const hint = p.rule_count
    ? `策略「${p.name}」正被 ${p.rule_count} 条规则使用，删除后这些规则将不再升级。`
    : `删除策略「${p.name}」？`
  if (!confirm(hint)) return
  try {
    await oncallApi.deletePolicy(p.id)
    await load()
    emit('changed')
  } catch (e: any) {
    alert('删除失败: ' + (e?.detail || e?.message))
  }
}
</script>
