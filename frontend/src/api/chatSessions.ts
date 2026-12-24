import type { components } from '../types/api'
import { ChatHttpError } from '../components/chat/chat'
import { useAuth } from '../stores/auth'
import type { Answer, Mode, StoredSession, StoredTurn } from '../components/chat/chat'

type Detail = components['schemas']['ChatSessionDetail']
type Write = components['schemas']['ChatSessionWrite']
type Replace = components['schemas']['ChatSessionReplace']

const QUOTA_MESSAGE = '已超过 15 个会话上限，请先删除或清理不需要的历史会话'

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const auth = useAuth()
  const token = auth.session?.access_token
  if (!token) throw new Error('请重新登录')
  const headers = new Headers(init?.headers)
  headers.set('Authorization', 'Bearer ' + token)
  if (init?.body) headers.set('Content-Type', 'application/json')
  const res = await fetch('/api/v1' + path, { ...init, headers, cache: 'no-store' })
  if (!res.ok) {
    if (res.status === 401 && token === auth.session?.access_token) auth.set(null)
    const err = await res.json().catch(() => ({}))
    const msg =
      typeof err.message === 'string'
        ? err.message
        : err.code === 'SESSION_QUOTA_EXCEEDED'
          ? QUOTA_MESSAGE
          : '请求失败（' + res.status + '）'
    throw new ChatHttpError(res.status, msg)
  }
  if (res.status === 204) return undefined as T
  return res.json()
}

function clockFromIso(iso: string): string {
  const d = new Date(iso)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

function mapAnswer(a: components['schemas']['SessionAnswer']): Answer {
  return {
    mode: a.mode as Mode,
    answer: a.answer,
    trace_id: a.trace_id,
    intent: a.intent ?? undefined,
    chunks: (a.chunks ?? []) as Answer['chunks'],
    citations: a.citations ?? [],
    refused: a.refused ?? undefined,
    latency_ms: a.latency_ms ?? undefined,
    prompt_tokens: a.prompt_tokens ?? undefined,
    completion_tokens: a.completion_tokens ?? undefined,
    route_path: (a.route_path ?? []) as Answer['route_path'],
    sources: a.sources ?? [],
    complete: a.complete,
  }
}

export function mapDetailToStored(d: Detail): StoredSession {
  return {
    id: d.public_id,
    title: d.title,
    kbPids: [...d.kb_pids],
    mode: d.mode as Mode,
    paired: d.paired,
    otherMode: d.other_mode as Mode,
    updatedAt: clockFromIso(d.updated_at),
    revision: d.revision,
    serverBacked: true,
    turns: d.turns.map(
      (t): StoredTurn => ({
        id: t.id,
        question: t.question,
        error: t.error,
        answers: (t.answers ?? []).map((a) => mapAnswer(a)),
      }),
    ),
  }
}

export function buildSyncBody(session: StoredSession): Write | null {
  const turns = session.turns
    .filter((t) => t.answers.every((a) => a.complete) || !!t.error)
    .map((t) => ({
      id: t.id,
      question: t.question,
      error: t.error,
      answers: t.answers.map((a) => ({
        mode: a.mode,
        answer: a.answer,
        trace_id: a.trace_id,
        intent: a.intent,
        chunks: a.chunks,
        citations: a.citations,
        refused: a.refused,
        latency_ms: a.latency_ms,
        prompt_tokens: a.prompt_tokens,
        completion_tokens: a.completion_tokens,
        route_path: a.route_path,
        sources: a.sources,
        complete: a.complete,
      })),
    }))
  if (!turns.length) return null
  return {
    title: session.title,
    kb_pids: [...session.kbPids],
    mode: session.mode,
    paired: session.paired,
    other_mode: session.otherMode,
    turns,
  }
}

export function quotaMessage(e: unknown): string | undefined {
  if (!(e instanceof ChatHttpError)) return undefined
  if (e.message.includes('15') || e.message.includes('上限')) return e.message
  return undefined
}

export async function listChatSessions(includePayload = true) {
  const q = includePayload ? '?include_payload=true&limit=15' : '?limit=15'
  return request<{ items: Detail[]; total: number }>('/chat/sessions' + q)
}

export async function getChatSession(id: string) {
  return request<Detail>('/chat/sessions/' + encodeURIComponent(id))
}

export async function createChatSession(body: Write) {
  return request<Detail>('/chat/sessions', { method: 'POST', body: JSON.stringify(body) })
}

export async function putChatSession(id: string, body: Replace) {
  return request<Detail>('/chat/sessions/' + encodeURIComponent(id), {
    method: 'PUT',
    body: JSON.stringify(body),
  })
}

export async function deleteChatSession(id: string) {
  await request<void>('/chat/sessions/' + encodeURIComponent(id), { method: 'DELETE' })
}

export { QUOTA_MESSAGE }