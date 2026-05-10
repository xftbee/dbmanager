import http from './http'

export interface KbCategory {
  id: number
  db_type: string
  display_name: string
  icon: string
  color: string
  sort_order: number
}

export interface KbSection {
  id: number
  category_id: number
  title: string
  slug: string
  icon: string
  sort_order: number
}

export interface KbArticle {
  id: number
  section_id: number
  category_id: number
  title: string
  summary: string | null
  tags: string | null
  view_count: number
  sort_order: number
  is_builtin: boolean
}

export interface KbArticleDetail extends KbArticle {
  content: string
  created_at: string | null
}

export interface SearchResult {
  id: number
  title: string
  summary: string | null
  category_name: string
  section_title: string
  tags: string | null
}

export const knowledgeApi = {
  getCategories: (): Promise<KbCategory[]> => http.get('/knowledge/categories'),
  getSections: (categoryId: number): Promise<KbSection[]> => http.get(`/knowledge/categories/${categoryId}/sections`),
  getArticles: (sectionId: number): Promise<KbArticle[]> => http.get(`/knowledge/sections/${sectionId}/articles`),
  getArticle: (articleId: number): Promise<KbArticleDetail> => http.get(`/knowledge/articles/${articleId}`),
  search: (q: string, categoryId?: number): Promise<SearchResult[]> =>
    http.get('/knowledge/search', { params: { q, category_id: categoryId } }),
}
