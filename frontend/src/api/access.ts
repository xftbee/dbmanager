import http from './http'

/**
 * SSO 与 API Token API。
 *
 * 约定：http 拦截器已把 axios response 解成 `response.data`，这里直接标类型。
 */

export type SsoType = 'ldap' | 'oidc'

export interface SsoProviderBrief {
  id: number
  name: string
  type: SsoType
}

export interface SsoProvider {
  id: number
  name: string
  type: SsoType
  enabled: boolean
  auto_create_user: boolean
  default_role: string
  group_role_map: Record<string, string>
  config: Record<string, any>
}

export interface SsoPayload {
  name: string
  type: SsoType
  config: Record<string, any>
  enabled?: boolean
  auto_create_user?: boolean
  default_role?: string
  group_role_map?: Record<string, string>
}

export interface ApiTokenInfo {
  id: number
  name: string
  prefix: string
  scopes: Record<string, any>
  expires_at: string | null
  last_used_at: string | null
  revoked_at: string | null
  active: boolean
  created_at: string | null
}

export interface CreatedToken extends ApiTokenInfo {
  token: string
  warning: string
}

export const ssoApi = {
  /** 登录页用：只返回启用的方式，不含任何配置 */
  publicProviders: () =>
    http.get<any, SsoProviderBrief[]>('/sso/providers') as unknown as Promise<SsoProviderBrief[]>,

  ldapLogin: (provider_id: number, username: string, password: string) =>
    http.post<any, any>('/sso/ldap/login', { provider_id, username, password }) as unknown as Promise<any>,

  oidcAuthorize: (id: number) =>
    http.get<any, { authorize_url: string; state: string }>(`/sso/oidc/${id}/authorize`) as unknown as Promise<{ authorize_url: string; state: string }>,

  oidcExchange: (login_code: string) =>
    http.post<any, any>('/sso/oidc/exchange', { login_code }) as unknown as Promise<any>,

  adminList: () => http.get<any, SsoProvider[]>('/sso/admin/providers') as unknown as Promise<SsoProvider[]>,

  adminCreate: (body: SsoPayload) =>
    http.post<any, SsoProvider>('/sso/admin/providers', body) as unknown as Promise<SsoProvider>,

  adminUpdate: (id: number, body: Partial<SsoPayload>) =>
    http.put<any, SsoProvider>(`/sso/admin/providers/${id}`, body) as unknown as Promise<SsoProvider>,

  adminRemove: (id: number) =>
    http.delete<any, { message: string }>(`/sso/admin/providers/${id}`) as unknown as Promise<{ message: string }>,
}

export const tokenApi = {
  list: () => http.get<any, ApiTokenInfo[]>('/users/me/tokens') as unknown as Promise<ApiTokenInfo[]>,

  create: (body: { name: string; scopes?: any; expires_days?: number | null }) =>
    http.post<any, CreatedToken>('/users/me/tokens', body) as unknown as Promise<CreatedToken>,

  revoke: (id: number) =>
    http.delete<any, { message: string }>(`/users/me/tokens/${id}`) as unknown as Promise<{ message: string }>,
}
