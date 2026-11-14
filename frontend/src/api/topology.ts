import http from './http'

// 拓扑相关接口：http 拦截器已解包 response.data，调用方拿到的就是数据本身

export interface TopologyNode {
  instance_id: number
  name: string
  db_type: string
  host?: string
  port?: number
  relation_type?: string | null
  relation_label?: string | null
  app_name?: string | null
  depth: number
  children: TopologyNode[]
}

export interface TopologyForest {
  groups: TopologyNode[]
  total_instances: number
  groups_with_children: number
  relations: number
}

export interface TopologyRelation {
  id: number
  instance_id: number
  parent_instance_id: number
  relation_type: string
  relation_label: string
  app_name?: string | null
  note?: string | null
  enabled: boolean
  updated_at?: string | null
}

export const topologyApi = {
  /** 拓扑森林（按主从/集群分组） */
  forest: () => http.get<any, TopologyForest>('/topology'),

  /** 关系类型枚举 */
  relationTypes: () => http.get<any, { value: string; label: string }[]>('/topology/relation-types'),

  /** 单实例拓扑（含父链与爆炸半径） */
  detail: (instanceId: number) => http.get<any, any>(`/topology/${instanceId}`),

  /** 建立/更新关系（仅 admin） */
  upsert: (instanceId: number, body: {
    parent_instance_id: number
    relation_type?: string
    app_name?: string
    note?: string
    enabled?: boolean
  }) => http.put<any, TopologyRelation>(`/topology/${instanceId}`, body),

  /** 解除关系（仅 admin） */
  remove: (instanceId: number) => http.delete<any, { deleted: boolean }>(`/topology/${instanceId}`),
}
