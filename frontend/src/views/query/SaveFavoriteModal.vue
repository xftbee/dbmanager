<template>
  <div class="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center z-50">
    <div class="w-full max-w-md bg-bg-card border border-border rounded-2xl shadow-2xl p-6 animate-fade-in">
      <div class="flex items-center justify-between mb-5">
        <h2 class="text-base font-semibold text-white flex items-center gap-2">
          <Star class="w-4 h-4 text-yellow-400" /> 收藏 SQL
        </h2>
        <button @click="$emit('close')"><X class="w-5 h-5 text-text-secondary hover:text-white" /></button>
      </div>

      <div class="space-y-3">
        <div>
          <label class="text-text-secondary text-sm block mb-1.5">标题 <span class="text-error">*</span></label>
          <input v-model="form.title" type="text" placeholder="为此 SQL 起个名字" class="input-field" required />
        </div>
        <div>
          <label class="text-text-secondary text-sm block mb-1.5">SQL 预览</label>
          <pre class="bg-bg-secondary rounded-lg px-3 py-2 text-xs text-text-secondary font-mono max-h-24 overflow-auto border border-border">{{ sql }}</pre>
        </div>
        <div>
          <label class="text-text-secondary text-sm block mb-1.5">标签</label>
          <input v-model="form.tags" type="text" placeholder="用逗号分隔，如：查询,用户" class="input-field" />
        </div>
        <div>
          <label class="text-text-secondary text-sm block mb-1.5">描述</label>
          <textarea v-model="form.description" placeholder="可选描述" class="input-field h-16 resize-none"></textarea>
        </div>
        <label class="flex items-center gap-2 cursor-pointer">
          <input v-model="form.is_public" type="checkbox" class="w-4 h-4 rounded" />
          <span class="text-sm text-text-secondary">公开给团队成员</span>
        </label>
      </div>

      <div class="flex justify-end gap-2 mt-5">
        <button @click="$emit('close')" class="btn-secondary text-sm">取消</button>
        <button @click="save" :disabled="saving" class="btn-primary flex items-center gap-1.5 text-sm">
          <Loader2 v-if="saving" class="w-4 h-4 animate-spin" />
          保存收藏
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive } from 'vue'
import { Star, X, Loader2 } from 'lucide-vue-next'
import { queryApi } from '../../api'

const props = defineProps<{
  sql: string
  connectionId?: number
  dbType?: string
  database?: string
}>()
const emit = defineEmits<{ close: []; saved: [] }>()

const form = reactive({
  title: '',
  description: '',
  tags: '',
  is_public: false,
})
const saving = ref(false)

async function save() {
  if (!form.title) return
  saving.value = true
  try {
    await queryApi.createFavorite({
      title: form.title,
      description: form.description || undefined,
      sql_text: props.sql,
      connection_id: props.connectionId,
      db_type: props.dbType,
      database_name: props.database,
      tags: form.tags || undefined,
      is_public: form.is_public,
    })
    emit('saved')
  } catch (e: any) {
    console.error('保存收藏失败', e)
    alert('保存失败：' + (e?.response?.data?.detail || e.message || '未知错误'))
  } finally {
    saving.value = false
  }
}
</script>
