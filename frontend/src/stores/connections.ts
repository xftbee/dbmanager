import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import type { DbConnection } from '../types'
import { connectionApi } from '../api'

export const useConnectionStore = defineStore('connections', () => {
  const connections = ref<DbConnection[]>([])
  const loading = ref(false)
  const activeConnectionId = ref<number | null>(null)

  const groupedConnections = computed(() => {
    const groups: Record<string, DbConnection[]> = {}
    connections.value.forEach(c => {
      const group = c.group_name || '未分组'
      if (!groups[group]) groups[group] = []
      groups[group].push(c)
    })
    return groups
  })

  const activeConnection = computed(() =>
    connections.value.find(c => c.id === activeConnectionId.value) || null
  )

  async function fetchConnections() {
    loading.value = true
    try {
      const res: any = await connectionApi.list()
      connections.value = res
    } finally {
      loading.value = false
    }
  }

  async function createConnection(data: any) {
    const res: any = await connectionApi.create(data)
    connections.value.push(res)
    return res
  }

  async function updateConnection(id: number, data: any) {
    const res: any = await connectionApi.update(id, data)
    const idx = connections.value.findIndex(c => c.id === id)
    if (idx !== -1) connections.value[idx] = res
    return res
  }

  async function deleteConnection(id: number) {
    await connectionApi.delete(id)
    connections.value = connections.value.filter(c => c.id !== id)
  }

  function setActiveConnection(id: number | null) {
    activeConnectionId.value = id
  }

  return {
    connections, loading, activeConnectionId, activeConnection,
    groupedConnections, fetchConnections, createConnection, updateConnection,
    deleteConnection, setActiveConnection
  }
})
