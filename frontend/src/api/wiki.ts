import type { components } from '../types/api'
import { request } from './client'

type Schema = components['schemas']
export const pageKinds = { entity: '实体页', auto_topic: '自动专题', manual_topic: '手动专题' } as const
export interface WikiEntry {
  public_id: string
  page_type: keyof typeof pageKinds
  title: string
  revision_no: number
}
export interface WikiPage extends WikiEntry {
  linked_entity_id: number | null
  current_revision_id: number
  blocks: { block_id: string; body_md: string; citations: number[] }[]
  revisions: { id: number; revision_no: number }[]
}
export type WikiSource = Schema['WikiSource']
export interface Proposal {
  public_id: string
  wiki_public_id: string
  base_revision_id: number
  diff_md: string
  status: 'pending' | 'approved' | 'rejected' | 'stale'
}
async function allPages<T>(path: string) {
  const items: T[] = []
  for (let page = 1; ; page++) {
    const data = await request<{ items: T[]; total: number }>(path + '?page_size=100&page=' + page)
    items.push(...data.items)
    if (!data.items.length || items.length >= data.total) return items
  }
}
const kb = (id: string) => '/kbs/' + encodeURIComponent(id)
const wiki = (id: string) => '/wiki/' + encodeURIComponent(id)
export const wikiIndex = (id: string) => allPages<WikiEntry>(kb(id) + '/wiki')
export const proposals = (id: string) => allPages<Proposal>(kb(id) + '/proposals')
export const wikiPage = (id: string) => request<WikiPage>(wiki(id))
export const wikiSource = (id: string, block: string, chunk: number) =>
  request<WikiSource>(wiki(id) + '/citations/' + chunk + '?block_id=' + encodeURIComponent(block))
export const createTopic = (id: string, form: Schema['ManualTopic']) =>
  request<WikiPage>(kb(id) + '/wiki/manual-topic', 'POST', form)
export const rollback = (id: string, rev: number, baseRevisionId?: number) =>
  request<WikiPage>(
    wiki(id) + '/rollback/' + rev,
    'POST',
    baseRevisionId != null ? { base_revision_id: baseRevisionId } : undefined,
  )
export const reviewProposal = (id: string, action: 'approve' | 'reject', data: Schema['Review']) =>
  request<{ status: string }>('/proposals/' + encodeURIComponent(id) + '/' + action, 'POST', data)
export const subgraph = (id: string, entity: number, hops: 1 | 2) =>
  request<Schema['Subgraph']>(kb(id) + '/graph/subgraph?entity_id=' + entity + '&hops=' + hops)
