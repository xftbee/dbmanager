import { defineStore } from 'pinia'
import { ref, watch } from 'vue'
import type { QueryTab, QueryResult } from '../types'

const STORAGE_KEY = 'dbmanager_query_tabs'
const ACTIVE_TAB_KEY = 'dbmanager_active_tab'

function generateId() {
  return `tab_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`
}

function loadTabsFromStorage(): QueryTab[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (raw) {
      const tabs = JSON.parse(raw) as QueryTab[]
      // Clear runtime states
      return tabs.map(t => ({ ...t, isExecuting: false, error: undefined }))
    }
  } catch { }
  return []
}

export const useTabStore = defineStore('tabs', () => {
  const tabs = ref<QueryTab[]>(loadTabsFromStorage())
  const activeTabId = ref<string>(localStorage.getItem(ACTIVE_TAB_KEY) || '')

  // Ensure at least one tab
  if (tabs.value.length === 0) {
    const defaultTab: QueryTab = {
      id: generateId(), title: '查询 1',
      sql: '', connectionId: undefined
    }
    tabs.value.push(defaultTab)
    activeTabId.value = defaultTab.id
  } else if (!tabs.value.find(t => t.id === activeTabId.value)) {
    activeTabId.value = tabs.value[0].id
  }

  // Persist to localStorage on change
  watch(tabs, (val) => {
    const toSave = val.map(t => ({
      ...t,
      result: undefined,  // don't persist large results
      isExecuting: false,
      error: undefined,
      savedAt: Date.now()
    }))
    localStorage.setItem(STORAGE_KEY, JSON.stringify(toSave))
  }, { deep: true })

  watch(activeTabId, (val) => {
    localStorage.setItem(ACTIVE_TAB_KEY, val)
  })

  function addTab(partial?: Partial<QueryTab>) {
    const tab: QueryTab = {
      id: generateId(),
      title: `查询 ${tabs.value.length + 1}`,
      sql: '',
      ...partial,
    }
    tabs.value.push(tab)
    activeTabId.value = tab.id
    return tab
  }

  function closeTab(id: string) {
    const idx = tabs.value.findIndex(t => t.id === id)
    if (idx === -1) return
    tabs.value.splice(idx, 1)
    if (tabs.value.length === 0) {
      addTab()
    } else if (activeTabId.value === id) {
      activeTabId.value = tabs.value[Math.max(0, idx - 1)].id
    }
  }

  function updateTab(id: string, changes: Partial<QueryTab>) {
    const tab = tabs.value.find(t => t.id === id)
    if (tab) Object.assign(tab, changes)
  }

  function setResult(id: string, result: QueryResult | undefined, error?: string) {
    const tab = tabs.value.find(t => t.id === id)
    if (tab) {
      tab.result = result
      tab.error = error
      tab.isExecuting = false
    }
  }

  function getActiveTab() {
    return tabs.value.find(t => t.id === activeTabId.value) || null
  }

  return {
    tabs, activeTabId, addTab, closeTab, updateTab, setResult, getActiveTab
  }
})
