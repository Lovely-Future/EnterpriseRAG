import { useAuth } from '../stores/auth'
import type { components } from '../types/api'

type S = components['schemas']
export type Library = S['KBInfo']
export type Role = Library['my_role']
export const roles: Record<Role, string> = {
  owner: '所有者',
  admin: '管理员',
  editor: '编辑者',
  viewer: '查看者',
}
export const canManage = (role: Role) => role === 'owner' || role === 'admin'

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) {
    super(message)
  }
}

export async function request<T>(
  path: string,
  method = 'GET',
  body?: unknown,
  authenticated = true,
): Promise<T> {
  const auth = useAuth()
  const token = authenticated ? auth.session?.access_token : undefined
  const headers = new Headers()
  if (token) headers.set('Authorization', 'Bearer ' + token)
  const form = body instanceof FormData
  if (body !== undefined && !form) headers.set('Content-Type', 'application/json')
  const response = await fetch('/api/v1' + path, {
    method,
    headers,
    cache: 'no-store',
    body: form ? body : JSON.stringify(body),
  })
  if (!response.ok) {
    if (response.status === 401 && token && auth.session?.access_token === token) auth.set(null)
    const error = await response.json().catch(() => ({}))
    throw new ApiError(response.status, error.code || '', error.message || '请求失败（' + response.status + '）')
  }
  return response.json()
}
export const login = (body: S['Login']) => request<S['Token']>('/auth/login', 'POST', body, false)
export const register = (body: S['Register']) =>
  request<S['Token']>('/auth/register', 'POST', body, false)
export async function libraries() {
  const result: Library[] = []
  for (let page = 1; ; page++) {
    const data = await request<S['Page_KBInfo_']>('/kbs?page_size=100&page=' + page)
    result.push(...data.items)
    if (!data.items.length || result.length >= data.total) return result
  }
}
const kb = (id: string) => '/kbs/' + encodeURIComponent(id)
const doc = (id: string) => '/documents/' + encodeURIComponent(id)
export const createLibrary = (body: S['KBCreate']) => request<Library>('/kbs', 'POST', body)
export const editLibrary = (id: string, body: S['KBUpdate']) => request<Library>(kb(id), 'PATCH', body)
export const members = (id: string, page: number) =>
  request<S['Page_MemberInfo_']>(kb(id) + '/members?page=' + page)
export const setMember = (id: string, body: S['MemberWrite']) =>
  request<S['Page_MemberInfo_']>(kb(id) + '/members', 'POST', body)
export const removeMember = (id: string, email: string) =>
  request<S['Page_MemberInfo_']>(kb(id) + '/members', 'DELETE', { email })
export const documents = (id: string, page: number) =>
  request<S['Page_DocumentInfo_']>(kb(id) + '/documents?include_meta=true&page=' + page)
export async function allDocuments(id: string) {
  const items: S['DocumentInfo'][] = []
  for (let page = 1; ; page++) {
    const data = await request<S['Page_DocumentInfo_']>(
      kb(id) + '/documents?include_meta=true&page_size=100&page=' + page,
    )
    items.push(...data.items)
    if (!data.items.length || items.length >= data.total) return items
  }
}
export function upload(id: string, file: File, replace = false) {
  const body = new FormData()
  body.append('file', file)
  return request<S['DocumentReady']>(
    replace ? doc(id) : kb(id) + '/documents',
    replace ? 'PUT' : 'POST',
    body,
  )
}
export const move = (id: string, target: string) =>
  request<S['ChangeResult']>(doc(id) + '/move', 'POST', { target_kb_pid: target })
export const remove = (id: string) => request<S['ChangeResult']>(doc(id), 'DELETE')
export const errorMessage = (error: unknown) =>
  error instanceof Error ? error.message : '请求失败，请重试'
