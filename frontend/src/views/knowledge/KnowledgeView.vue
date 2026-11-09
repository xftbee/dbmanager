<template>
  <div class="h-full flex overflow-hidden" style="background: #111827">
    <!-- Left Sidebar: Category + Section Tree -->
    <aside class="w-64 flex-shrink-0 flex flex-col border-r border-white/5" style="background: #0d1117">
      <!-- Search -->
      <div class="p-3 border-b border-white/5">
        <div class="relative">
          <Search class="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-gray-500" />
          <input
            v-model="searchQuery"
            @keyup.enter="doSearch"
            placeholder="搜索知识库..."
            class="w-full pl-8 pr-3 py-1.5 text-xs rounded-lg text-gray-300 placeholder-gray-600 focus:outline-none"
            style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08)"
          />
        </div>
      </div>

      <!-- Category List -->
      <div class="flex-1 overflow-y-auto py-2">
        <div
          v-for="cat in categories"
          :key="cat.id"
          class="mb-1"
        >
          <!-- Category Header -->
          <button
            @click="toggleCategory(cat.id)"
            class="w-full flex items-center gap-2 px-3 py-2 text-xs font-medium transition-colors"
            :class="activeCategoryId === cat.id ? 'text-white bg-white/5' : 'text-gray-400 hover:text-gray-200 hover:bg-white/[0.02]'"
          >
            <span class="text-base">{{ cat.icon }}</span>
            <span class="flex-1 text-left">{{ cat.display_name }}</span>
            <ChevronRight
              class="w-3 h-3 transition-transform"
              :class="expandedCategories.has(cat.id) ? 'rotate-90' : ''"
            />
          </button>

          <!-- Sections -->
          <div v-if="expandedCategories.has(cat.id)" class="ml-2">
            <div
              v-for="sec in sectionsByCategory[cat.id] || []"
              :key="sec.id"
              class="mb-0.5"
            >
              <!-- Section Header -->
              <button
                @click="toggleSection(sec.id)"
                class="w-full flex items-center gap-2 px-3 py-1.5 text-[11px] transition-colors rounded-md mx-1"
                :class="activeSectionId === sec.id ? 'text-white bg-white/5' : 'text-gray-500 hover:text-gray-300 hover:bg-white/[0.02]'"
              >
                <span>{{ sec.icon }}</span>
                <span class="flex-1 text-left">{{ sec.title }}</span>
                <ChevronRight
                  class="w-2.5 h-2.5 transition-transform"
                  :class="expandedSections.has(sec.id) ? 'rotate-90' : ''"
                />
              </button>

              <!-- Articles -->
              <div v-if="expandedSections.has(sec.id)" class="ml-4">
                <button
                  v-for="art in articlesBySection[sec.id] || []"
                  :key="art.id"
                  @click="loadArticle(art.id)"
                  class="w-full text-left px-2 py-1 text-[11px] rounded transition-colors truncate"
                  :class="activeArticleId === art.id
                    ? 'text-primary bg-primary/10'
                    : 'text-gray-600 hover:text-gray-300 hover:bg-white/[0.02]'"
                  :title="art.title"
                >
                  {{ art.title }}
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </aside>

    <!-- Right Content Area -->
    <main ref="contentRef" class="flex-1 overflow-y-auto">
      <!-- Search Results -->
      <div v-if="searchMode" class="px-6 py-5 max-w-4xl mx-auto">
        <div class="flex items-center gap-2 mb-4">
          <Search class="w-4 h-4 text-gray-500" />
          <h2 class="text-sm font-semibold text-white">
            "{{ searchQuery }}" 的搜索结果
          </h2>
          <span class="text-xs text-gray-500">({{ searchResults.length }} 条)</span>
          <button
            @click="clearSearch"
            class="ml-auto text-xs text-gray-500 hover:text-gray-300"
          >
            清除搜索
          </button>
        </div>

        <div v-if="searchResults.length === 0" class="text-center py-20">
          <FileSearch class="w-10 h-10 text-gray-700 mx-auto mb-3" />
          <p class="text-sm text-gray-500">未找到相关文档</p>
        </div>

        <div class="space-y-2">
          <button
            v-for="r in searchResults"
            :key="r.id"
            @click="loadArticle(r.id); clearSearch()"
            class="w-full text-left p-3 rounded-lg transition-colors hover:bg-white/5"
            style="border: 1px solid rgba(255,255,255,0.05)"
          >
            <div class="flex items-center gap-2 mb-1">
              <span class="text-xs font-medium text-primary">{{ r.category_name }}</span>
              <span class="text-[10px] text-gray-600">{{ r.section_title }}</span>
            </div>
            <h3 class="text-sm font-medium text-white mb-1">{{ r.title }}</h3>
            <p v-if="r.summary" class="text-xs text-gray-500 line-clamp-2">{{ r.summary }}</p>
            <div v-if="r.tags" class="flex gap-1 mt-1.5">
              <span
                v-for="tag in r.tags.split(',')"
                :key="tag"
                class="text-[10px] px-1.5 py-0.5 rounded text-gray-500"
                style="background: rgba(255,255,255,0.05)"
              >
                {{ tag.trim() }}
              </span>
            </div>
          </button>
        </div>
      </div>

      <!-- Article Content -->
      <div v-else-if="currentArticle" class="px-6 py-5 max-w-4xl mx-auto">
        <!-- Article Header -->
        <div class="mb-5 pb-4 border-b border-white/5">
          <div class="flex items-center gap-2 mb-2">
            <span
              class="text-[10px] px-2 py-0.5 rounded font-medium"
              :style="categoryBadgeStyle"
            >
              {{ currentCategory?.display_name }}
            </span>
            <span class="text-[10px] text-gray-500">{{ currentSection?.title }}</span>
            <span v-if="currentArticle.is_builtin" class="text-[10px] px-1.5 py-0.5 rounded text-gray-500" style="background: rgba(255,255,255,0.05)">内置</span>
          </div>
          <h1 class="text-xl font-bold text-white mb-2">{{ currentArticle.title }}</h1>
          <div class="flex items-center gap-3 text-[11px] text-gray-500">
            <span class="flex items-center gap-1">
              <Eye class="w-3 h-3" /> {{ currentArticle.view_count }} 次阅读
            </span>
            <span v-if="currentArticle.tags" class="flex items-center gap-1">
              <Tag class="w-3 h-3" /> {{ currentArticle.tags }}
            </span>
          </div>
        </div>

        <!-- Markdown Content -->
        <article
          class="kb-article text-sm text-gray-300 leading-relaxed"
          v-html="renderedContent"
        />
      </div>

      <!-- Empty State -->
      <div v-else class="flex items-center justify-center h-full">
        <div class="text-center">
          <BookOpen class="w-12 h-12 text-gray-700 mx-auto mb-3" />
          <p class="text-sm text-gray-500 mb-1">数据库知识库</p>
          <p class="text-xs text-gray-600">选择左侧分类浏览文档，或使用搜索查找内容</p>
        </div>
      </div>
    </main>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, watch, nextTick } from 'vue'

// ── Ref ────────────────────────────────────────────────────────────────────
const contentRef = ref<HTMLElement | null>(null)
import { Search, ChevronRight, Eye, Tag, FileSearch, BookOpen } from 'lucide-vue-next'
import { knowledgeApi, type KbCategory, type KbSection, type KbArticle, type KbArticleDetail, type SearchResult } from '../../api/knowledge'
import { marked } from 'marked'
import { sanitizeHtml } from '../../utils/sanitize'
import hljs from 'highlight.js'
import 'highlight.js/styles/github-dark.css'

// Configure marked with highlight.js
const highlightFn = (code: string, lang: string): string => {
  if (lang && hljs.getLanguage(lang)) {
    return hljs.highlight(code, { language: lang }).value
  }
  return hljs.highlightAuto(code).value
}
;(marked.setOptions as any)({
  gfm: true,
  breaks: true,
  highlight: highlightFn,
})

// ── State ───────────────────────────────────────────────────────────────────
const categories = ref<KbCategory[]>([])
const sectionsByCategory = ref<Record<number, KbSection[]>>({})
const articlesBySection = ref<Record<number, KbArticle[]>>({})
const currentArticle = ref<KbArticleDetail | null>(null)

const expandedCategories = ref<Set<number>>(new Set())
const expandedSections = ref<Set<number>>(new Set())
const activeCategoryId = ref<number | null>(null)
const activeSectionId = ref<number | null>(null)
const activeArticleId = ref<number | null>(null)

const searchQuery = ref('')
const searchMode = ref(false)
const searchResults = ref<SearchResult[]>([])

// ── Computed ────────────────────────────────────────────────────────────────
const currentCategory = computed(() =>
  categories.value.find(c => c.id === currentArticle.value?.category_id)
)

const currentSection = computed(() => {
  for (const secs of Object.values(sectionsByCategory.value)) {
    const sec = secs.find(s => s.id === currentArticle.value?.section_id)
    if (sec) return sec
  }
  return null
})

const categoryBadgeStyle = computed(() => {
  const cat = currentCategory.value
  if (!cat) return {}
  return {
    background: cat.color + '20',
    color: cat.color,
    border: `1px solid ${cat.color}40`,
  }
})

const renderedContent = computed(() => {
  if (!currentArticle.value?.content) return ''
  // 消毒后再渲染：知识库内容由服务的种子脚本/管理员维护，但仍按不可信处理
  return sanitizeHtml(marked.parse(currentArticle.value.content) as string)
})

// ── Methods ─────────────────────────────────────────────────────────────────
async function loadCategories() {
  const data = await knowledgeApi.getCategories()
  categories.value = data
}

async function toggleCategory(catId: number) {
  activeCategoryId.value = catId
  if (expandedCategories.value.has(catId)) {
    expandedCategories.value.delete(catId)
  } else {
    // 手风琴模式：展开当前时自动收起其他分类
    expandedCategories.value.forEach(id => expandedCategories.value.delete(id))
    expandedCategories.value.add(catId)
    if (!sectionsByCategory.value[catId]) {
      const data = await knowledgeApi.getSections(catId)
      sectionsByCategory.value[catId] = data
    }
  }
}

async function toggleSection(secId: number) {
  activeSectionId.value = secId
  if (expandedSections.value.has(secId)) {
    expandedSections.value.delete(secId)
  } else {
    // 手风琴模式：展开当前时自动收起同分类下其他章节
    const catId = activeCategoryId.value
    if (catId) {
      const categorySections = sectionsByCategory.value[catId] || []
      categorySections.forEach(sec => {
        if (sec.id !== secId) {
          expandedSections.value.delete(sec.id)
        }
      })
    }
    expandedSections.value.add(secId)
    if (!articlesBySection.value[secId]) {
      const data = await knowledgeApi.getArticles(secId)
      articlesBySection.value[secId] = data
    }
  }
}

async function loadArticle(articleId: number) {
  const data = await knowledgeApi.getArticle(articleId)
  currentArticle.value = data
  activeArticleId.value = articleId
  searchMode.value = false

  // 滚动到顶部
  await nextTick()
  if (contentRef.value) {
    contentRef.value.scrollTop = 0
  }

  // Auto-expand category and section
  await nextTick()
  if (data.category_id) {
    expandedCategories.value.add(data.category_id)
    if (!sectionsByCategory.value[data.category_id]) {
      const secs = await knowledgeApi.getSections(data.category_id)
      sectionsByCategory.value[data.category_id] = secs
    }
  }
  if (data.section_id) {
    expandedSections.value.add(data.section_id)
    if (!articlesBySection.value[data.section_id]) {
      const arts = await knowledgeApi.getArticles(data.section_id)
      articlesBySection.value[data.section_id] = arts
    }
  }
}

async function doSearch() {
  if (!searchQuery.value.trim()) return
  const data = await knowledgeApi.search(searchQuery.value.trim())
  searchResults.value = data
  searchMode.value = true
}

function clearSearch() {
  searchMode.value = false
  searchQuery.value = ''
  searchResults.value = []
}

// ── Lifecycle ───────────────────────────────────────────────────────────────
onMounted(() => {
  loadCategories()
})
</script>

<style scoped>
:deep(.kb-article h1) {
  font-size: 1.25rem;
  font-weight: 700;
  color: #fff;
  margin: 1.5rem 0 0.75rem;
  padding-bottom: 0.5rem;
  border-bottom: 1px solid rgba(255,255,255,0.08);
}
:deep(.kb-article h2) {
  font-size: 1.1rem;
  font-weight: 600;
  color: #e5e7eb;
  margin: 1.25rem 0 0.5rem;
}
:deep(.kb-article h3) {
  font-size: 1rem;
  font-weight: 600;
  color: #d1d5db;
  margin: 1rem 0 0.5rem;
}
:deep(.kb-article p) {
  margin: 0.5rem 0;
  line-height: 1.7;
}
:deep(.kb-article pre) {
  background: #0d1117;
  border: 1px solid rgba(255,255,255,0.08);
  border-radius: 0.5rem;
  padding: 1rem;
  margin: 0.75rem 0;
  overflow-x: auto;
}
:deep(.kb-article pre code) {
  background: transparent;
  padding: 0;
  font-size: 0.8rem;
  line-height: 1.6;
}
:deep(.kb-article code:not(pre code)) {
  background: rgba(255,255,255,0.08);
  padding: 0.15rem 0.35rem;
  border-radius: 0.25rem;
  font-size: 0.8rem;
  color: #fbbf24;
}
:deep(.kb-article ul, .kb-article ol) {
  margin: 0.5rem 0;
  padding-left: 1.5rem;
}
:deep(.kb-article li) {
  margin: 0.25rem 0;
}
:deep(.kb-article table) {
  width: 100%;
  border-collapse: collapse;
  margin: 0.75rem 0;
  font-size: 0.8rem;
}
:deep(.kb-article th) {
  background: rgba(255,255,255,0.05);
  padding: 0.5rem 0.75rem;
  text-align: left;
  font-weight: 600;
  color: #e5e7eb;
  border-bottom: 1px solid rgba(255,255,255,0.1);
}
:deep(.kb-article td) {
  padding: 0.5rem 0.75rem;
  border-bottom: 1px solid rgba(255,255,255,0.05);
  color: #d1d5db;
}
:deep(.kb-article tr:hover td) {
  background: rgba(255,255,255,0.02);
}
:deep(.kb-article blockquote) {
  border-left: 3px solid rgba(30,144,255,0.5);
  padding-left: 1rem;
  margin: 0.75rem 0;
  color: #9ca3af;
}
:deep(.kb-article hr) {
  border: none;
  border-top: 1px solid rgba(255,255,255,0.08);
  margin: 1.5rem 0;
}
:deep(.kb-article a) {
  color: #60a5fa;
  text-decoration: none;
}
:deep(.kb-article a:hover) {
  text-decoration: underline;
}
</style>
