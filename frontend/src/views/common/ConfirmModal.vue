<template>
  <div class="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center z-[100]">
    <div class="bg-bg-card border border-border rounded-xl shadow-2xl p-6 w-full max-w-sm animate-fade-in">
      <div class="flex items-center gap-3 mb-4">
        <div class="w-10 h-10 rounded-full bg-error/15 flex items-center justify-center">
          <AlertTriangle class="w-5 h-5 text-error" />
        </div>
        <h3 class="text-base font-semibold text-white">{{ title }}</h3>
      </div>
      <p class="text-text-secondary text-sm mb-6">{{ message }}</p>
      <div class="flex items-center gap-3 justify-end">
        <button @click="$emit('cancel')" class="btn-secondary text-sm">取消</button>
        <button @click="$emit('confirm')" class="btn-danger text-sm">确认删除</button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { AlertTriangle } from 'lucide-vue-next'
defineProps<{ title: string; message: string }>()
defineEmits<{ confirm: []; cancel: [] }>()
</script>
