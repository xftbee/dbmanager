import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import type { Instance } from '../api/instance'
import { instanceApi } from '../api/instance'

export const useInstanceStore = defineStore('instances', () => {
  const instances = ref<Instance[]>([])
  const loading = ref(false)
  const activeInstanceId = ref<number | null>(null)

  const groupedInstances = computed(() => {
    const groups: Record<string, Instance[]> = {}
    instances.value.forEach((c: any) => {
      const group = c.group_name || '未分组'
      if (!groups[group]) groups[group] = []
      groups[group].push(c)
    })
    return groups
  })

  const activeInstance = computed(() =>
    instances.value.find((c: any) => c.id === activeInstanceId.value) || null
  )

  async function fetchInstances() {
    loading.value = true
    try {
      const data: any = await instanceApi.list()
      instances.value = Array.isArray(data) ? data : (data?.data ?? [])
    } finally {
      loading.value = false
    }
  }

  async function createInstance(data: any) {
    const res: any = await instanceApi.create(data)
    instances.value.push(res)
    return res
  }

  async function updateInstance(id: number, data: any) {
    const res: any = await instanceApi.update(id, data)
    const idx = instances.value.findIndex((c: any) => c.id === id)
    if (idx !== -1) instances.value[idx] = res
    return res
  }

  async function deleteInstance(id: number) {
    await instanceApi.delete(id)
    instances.value = instances.value.filter((c: any) => c.id !== id)
  }

  function setActiveInstance(id: number | null) {
    activeInstanceId.value = id
  }

  return {
    instances, loading, activeInstanceId, activeInstance,
    groupedInstances, fetchInstances, createInstance, updateInstance,
    deleteInstance, setActiveInstance
  }
})
