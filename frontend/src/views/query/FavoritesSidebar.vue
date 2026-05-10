<template>
  <div class="w-64 flex flex-col overflow-hidden flex-shrink-0"
    style="background: #0d1117; border-left: 1px solid rgba(255,255,255,0.07)">

    <!-- Header -->
    <div class="flex items-center justify-between px-3 py-2.5 flex-shrink-0"
      style="border-bottom: 1px solid rgba(255,255,255,0.07)">
      <div class="flex items-center gap-1.5">
        <Star class="w-3.5 h-3.5 text-yellow-400" />
        <span class="text-xs font-semibold text-gray-300">SQL 收藏夹</span>
        <span v-if="favorites.length" class="text-[10px] text-gray-600 font-mono">({{ favorites.length }})</span>
      </div>
      <button @click="$emit('close')"
        class="w-5 h-5 flex items-center justify-center rounded text-gray-600 hover:text-gray-300 hover:bg-white/5 transition-all">
        <X class="w-3.5 h-3.5" />
      </button>
    </div>

    <!-- Search -->
    <div class="px-2 py-2 flex-shrink-0" style="border-bottom: 1px solid rgba(255,255,255,0.05)">
      <div class="relative">
        <Search class="absolute left-2 top-1/2 -translate-y-1/2 w-3 h-3 text-gray-600" />
        <input v-model="keyword" @input="loadFavorites" type="text" placeholder="搜索收藏..."
          class="w-full pl-6 pr-2 py-1.5 text-xs rounded text-gray-300 placeholder-gray-600
                 focus:outline-none transition-all"
          style="background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.07)" />
      </div>
    </div>

    <!-- List -->
    <div class="flex-1 overflow-y-auto">
      <div v-if="loading" class="flex items-center justify-center h-20">
        <Loader2 class="w-4 h-4 text-primary animate-spin" />
      </div>

      <template v-else-if="favorites.length">
        <div v-for="fav in favorites" :key="fav.id"
          class="group/fav px-3 py-2.5 cursor-pointer transition-colors animate-fade-in"
          style="border-bottom: 1px solid rgba(255,255,255,0.04)"
          @click="$emit('insert', fav.sql_text)"
          :style="hoveredFav === fav.id ? 'background: rgba(30,144,255,0.06)' : ''"
          @mouseenter="hoveredFav = fav.id" @mouseleave="hoveredFav = null">

          <!-- Title Row -->
          <div class="flex items-center justify-between gap-1 mb-1">
            <p class="text-xs font-medium text-gray-200 truncate flex-1">{{ fav.title }}</p>
            <button @click.stop="deleteFavorite(fav.id)"
              class="opacity-0 group-hover/fav:opacity-100 w-4 h-4 flex items-center justify-center
                     rounded text-gray-600 hover:text-red-400 hover:bg-red-500/10 transition-all flex-shrink-0">
              <Trash2 class="w-2.5 h-2.5" />
            </button>
          </div>

          <!-- SQL Preview -->
          <pre class="text-[10px] text-gray-600 line-clamp-2 font-mono leading-relaxed overflow-hidden">{{ fav.sql_text }}</pre>

          <!-- Metadata -->
          <div class="flex items-center gap-1.5 mt-1.5 flex-wrap">
            <span v-if="fav.db_type" :class="`db-badge-${fav.db_type}`" class="text-[9px]">{{ fav.db_type }}</span>
            <span v-if="fav.database_name" class="tag text-[9px] bg-gray-500/10 text-gray-500">{{ fav.database_name }}</span>
            <span v-if="fav.tags" class="text-[9px] text-gray-700">{{ fav.tags }}</span>
            <span v-if="fav.is_public" class="ml-auto text-[9px] text-green-600">● 公开</span>
          </div>
        </div>
      </template>

      <!-- Empty -->
      <div v-else class="flex flex-col items-center justify-center h-32 text-gray-700 select-none">
        <BookMarked class="w-7 h-7 mb-2 opacity-20" />
        <p class="text-xs">{{ keyword ? '无匹配结果' : '暂无收藏' }}</p>
        <p class="text-[11px] mt-1 opacity-60">在工具栏点击"收藏"保存 SQL</p>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { X, Loader2, Star, Trash2, Search, BookMarked } from 'lucide-vue-next'
import { queryApi } from '../../api'
import type { QueryFavorite } from '../../types'

defineEmits<{ insert: [sql: string]; close: [] }>()

const favorites = ref<QueryFavorite[]>([])
const loading = ref(false)
const keyword = ref('')
const hoveredFav = ref<number | null>(null)

async function loadFavorites() {
  loading.value = true
  const res: any = await queryApi.getFavorites(keyword.value || undefined).catch(() => ({ items: [] }))
  favorites.value = res.items || []
  loading.value = false
}

async function deleteFavorite(id: number) {
  await queryApi.deleteFavorite(id).catch(e => console.error(e))
  await loadFavorites()
}

onMounted(loadFavorites)
</script>
