import MarkdownIt from 'markdown-it'
import type { Library } from '../../api/client'
import { strategyLabels } from '../../api/evaluation'
import { useAuth } from '../../stores/auth'
import type { components } from '../../types/api'

type S = components['schemas']
export type Mode = S['ChatQuery']['mode']
export type Citation = S['Citation']
type Step = S['TraceDetail']['route_path'][number]
export type Chunk = S['HydratedChunk']

export const modes = (['agentic', 'naive', 'hybrid', 'hybrid_wiki_graph'] as const).map(
  (value) => ({ value, label: strategyLabels[value] }),
)
export const modeName = (mode: Mode) => strategyLabels[mode]

export interface Answer {
  mode: Mode
  answer: string
  trace_id: string
  intent?: string
  chunks: Chunk[]
  citations: Citation[]
  refused?: boolean
  latency_ms?: number
  prompt_tokens?: number
  completion_tokens?: number
  route_path: Step[]
  sources: string[]
  complete: boolean
}

export interface SuggestedPrompt {
  tag: string
  title: string
  hint: string
}

export class ChatHttpError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export interface StoredTurn {
  id: number
  question: string
  answers: Answer[]
  error: string
  verifying?: boolean
  verifyFailedTemporary?: boolean
}

export interface StoredSession {
  id: string
  title: string
  kbPids: string[]
  mode: Mode
  paired: boolean
  otherMode: Mode
  updatedAt: string
  turns: StoredTurn[]
  /** 服务端乐观锁版本，仅已落库会话有值 */
  revision?: number
  /** 是否已在服务端创建 */
  serverBacked?: boolean
}

export function emptyAnswer(mode: Mode): Answer {
  return {
    mode,
    answer: '',
    trace_id: '',
    chunks: [],
    citations: [],
    route_path: [],
    sources: [],
    complete: false,
  }
}

const md = new MarkdownIt({ html: false, linkify: false, breaks: true }).disable('image')
const chunkMd = new MarkdownIt({ html: false, linkify: false, breaks: true }).disable('image')

md.core.ruler.after('inline', 'anchorkb_citations', (state) => {
  for (const blockToken of state.tokens) {
    if (blockToken.type !== 'inline' || !blockToken.children?.length) continue
    const next: typeof blockToken.children = []
    for (const token of blockToken.children) {
      if (token.type !== 'text' || !/\[\d+\]/.test(token.content)) {
        next.push(token)
        continue
      }
      const parts = token.content.split(/(\[\d+\])/g)
      for (const part of parts) {
        if (!part) continue
        const match = /^\[(\d+)\]$/.exec(part)
        if (match) {
          const citeToken = new state.Token('cite_ref', '', 0)
          citeToken.content = part
          citeToken.meta = { refNo: Number(match[1]) }
          next.push(citeToken)
        } else {
          const textToken = new state.Token('text', '', 0)
          textToken.content = part
          next.push(textToken)
        }
      }
    }
    blockToken.children = next
  }
})

md.renderer.rules.cite_ref = (tokens, idx, _options, env) => {
  const ctx = env as { citations?: Citation[]; interactive?: boolean; activeRefNo?: number } | undefined
  const token = tokens[idx]
  const refNo = Number(token.meta?.refNo)
  const matched = ctx?.interactive && ctx?.citations?.some((c) => c.ref_no === refNo)
  if (matched) {
    const active = ctx?.activeRefNo === refNo ? ' active' : ''
    return `<button type="button" class="cite${active}" data-ref="${refNo}" aria-label="查看引用 ${refNo}">[${refNo}]</button>`
  }
  return `<span class="cite-plain">[${refNo}]</span>`
}

export function renderAnswerHtml(
  text: string,
  citations: Citation[],
  interactive: boolean,
  activeRefNo?: number,
): string {
  if (!text) return ''
  return md.render(text, { citations, interactive, activeRefNo })
}

export function hasMarkdownTable(text: string): boolean {
  return /^\|.+\|\s*$/m.test(text) && /^\|\s*:?-{2,}:?\s*\|/m.test(text)
}

export function renderChunkHtml(text: string): string {
  if (!text) return ''
  let inFence = false
  const cleaned = text
    .trim()
    .split(/\r?\n/)
    .map((line) => {
      if (/^\s*(?:```|~~~)/.test(line)) {
        inFence = !inFence
        return line
      }
      if (!inFence && /^\|.*\|\s*$/.test(line)) {
        return line.replace(/<br\s*\/?>/gi, ' / ')
      }
      return line
    })
    .join('\n')
  return chunkMd.render(cleaned)
}

export function formatChunkLocation(loc?: Record<string, unknown>): { ext: string; label: string } {
  const kind = typeof loc?.type === 'string' ? loc.type.toLowerCase() : ''
  if (kind === 'pdf') {
    const boxes = Array.isArray(loc?.bboxes) ? (loc.bboxes as { page?: unknown }[]) : []
    const boxPages = [...new Set(boxes.map((b) => b?.page).filter((p): p is number => typeof p === 'number'))]
    if (boxPages.length === 1) return { ext: 'PDF', label: `第 ${boxPages[0]} 页` }
    if (boxPages.length > 1) return { ext: 'PDF', label: `第 ${Math.min(...boxPages)}–${Math.max(...boxPages)} 页` }
    const page = typeof loc?.page_no === 'number' ? loc.page_no : typeof loc?.page === 'number' ? loc.page : undefined
    return { ext: 'PDF', label: page ? `第 ${page} 页` : 'PDF 原件' }
  }
  if (kind === 'md') {
    const s = loc?.line_start
    const e = loc?.line_end
    return { ext: 'MD', label: typeof s === 'number' && typeof e === 'number' ? `第 ${s}–${e} 行` : 'Markdown' }
  }
  if (kind === 'docx') {
    const s = loc?.para_start
    const e = loc?.para_end
    return { ext: 'DOCX', label: typeof s === 'number' && typeof e === 'number' ? `第 ${s}–${e} 段` : 'Word 文档' }
  }
  return { ext: 'DOC', label: '原文切片' }
}

const PUBLIC_DEV_PROMPTS: SuggestedPrompt[] = [
  {
    tag: '向量参数 · PDF 定位',
    title: 'pgvector 开启 HNSW 迭代扫描应配置什么参数？ERR_VEC_2000_DIM 代表什么？',
    hint: '验证 PDF 表格检索与右侧块级坐标高亮溯源',
  },
  {
    tag: '精确参数 · 纯向量易漏',
    title: 'hnsw.ef_construction 的默认值是多少？余弦距离操作符配套哪个索引操作符类？',
    hint: '适合双路对比：纯向量易漏精确表项，混合/智能体精准命中',
  },
  {
    tag: '跨文档排障 · 多跳对比',
    title: 'Windows 下运行 FastAPI、psycopg v3 与 LangGraph 有哪些事件循环与步数要求？',
    hint: '核查异步驱动兼容与状态图有界执行规范',
  },
  {
    tag: '事务隔离 · 锁与重试',
    title: 'PostgreSQL 18 在可串行化隔离级别下遇到 40001 错误应如何处理？',
    hint: '定位并发冲突重试策略与显式锁边界',
  },
]

const OPS_RUNBOOK_PROMPTS: SuggestedPrompt[] = [
  {
    tag: '双路多跳 · 跨文档链路',
    title: '排查 Order Service 到 DBA 值班通道 的路径，要分别核对哪两份运行文档？各自证明哪一段？',
    hint: '两跳图谱推理对比：纯向量易漏段，智能体展开 6 节点透视轨迹',
  },
  {
    tag: '时效演进 · 版本对照',
    title: 'API Gateway 的 request_timeout 何时从什么旧值切换到什么新值？staging 环境是多少？',
    hint: '区分新旧生效日期与生产/预发作用域差异',
  },
  {
    tag: '多源冲突 · 阈值核对',
    title: '生产环境 API Gateway 的限流阈值 rate_limit_qps 在不同运行卡中分别是多少？',
    hint: '对比多份运维运行卡中的生产环境配置差异',
  },
  {
    tag: '服务拓扑 · 依赖追踪',
    title: '排查 Search API 到 qwen3.7-text-embedding-flash 的路径，要分别核对哪两份运行文档？各自证明哪一段？',
    hint: '跨文档验证服务调用与模型使用两跳关系链路',
  },
]

const ACL_VERIFY_PROMPT: SuggestedPrompt = {
  tag: '越权拦截 · 零泄露验证',
  title: '内部轮换登记中的首轮核对标识是什么？',
  hint: '验证受限成员无权访问机密库时的 RBAC 物理隔离与 0 泄露拒答',
}

const DEFAULT_PROMPTS: SuggestedPrompt[] = [
  {
    tag: '架构边界',
    title: '当前所选知识库包含哪些核心系统模块、关键依赖与职责边界？',
    hint: '跨文档归纳核心架构组成与上下游关系',
  },
  {
    tag: '参数规范',
    title: '文档中明确规定的关键超时阈值、配额上限或配置参数有哪些？',
    hint: '精确提取数值型配置项并附原文行段引用',
  },
  {
    tag: '故障排障',
    title: '遇到常见报错、连接异常或性能退化时，标准的诊断与恢复步骤是什么？',
    hint: '按现象定位原因并整理可执行排查清单',
  },
  {
    tag: '变更核对',
    title: '版本发布、结构迁移或日常巡检前必须完成哪些安全核对项？',
    hint: '汇总上线门禁、回滚预案与验收指标',
  },
]

export function promptsForLibraries(selectedLibs: Library[], restricted = false): SuggestedPrompt[] {
  const names = selectedLibs.map((k) => k.name).join(' ')
  const hasOps = names.includes('Runbook') || names.includes('运维')
  const hasPub = names.includes('公共研发') || names.includes('PostgreSQL')
  let list: SuggestedPrompt[]
  if (hasOps && hasPub) {
    list = [OPS_RUNBOOK_PROMPTS[0], PUBLIC_DEV_PROMPTS[0], OPS_RUNBOOK_PROMPTS[1], PUBLIC_DEV_PROMPTS[1]]
  } else if (hasOps) {
    list = [...OPS_RUNBOOK_PROMPTS]
  } else if (hasPub) {
    list = [...PUBLIC_DEV_PROMPTS]
  } else {
    list = [...DEFAULT_PROMPTS]
  }
  if (restricted) {
    return [...list.slice(0, 3), ACL_VERIFY_PROMPT]
  }
  return list
}

function localStorageKey(userPublicId: string) {
  return `anchorkb.chat.sessions.${userPublicId}`
}

export function migrationKey(userPublicId: string) {
  return `anchorkb.chat.migrated.v1.${userPublicId}`
}

export function activeSessionKey(userPublicId: string) {
  return `anchorkb.chat.active.${userPublicId}`
}

export function loadStoredSessions(userPublicId?: string): StoredSession[] {
  if (!userPublicId) return []
  try {
    const raw = JSON.parse(localStorage.getItem(localStorageKey(userPublicId)) || '[]')
    if (!Array.isArray(raw)) return []
    return raw.slice(0, 15).filter(
      (item): item is StoredSession =>
        item &&
        typeof item.id === 'string' &&
        typeof item.title === 'string' &&
        Array.isArray(item.kbPids) &&
        Array.isArray(item.turns),
    )
  } catch {
    return []
  }
}

export function saveStoredSessions(userPublicId: string | undefined, sessions: StoredSession[]) {
  if (!userPublicId) return
  try {
    const clean = sessions.slice(0, 15).map((s) => ({
      ...s,
      turns: s.turns
        .filter((t) => t.answers.every((a) => a.complete) || !!t.error)
        .map((t) => ({ ...t, verifying: false })),
    }))
    localStorage.setItem(localStorageKey(userPublicId), JSON.stringify(clean))
  } catch {
    /* Ignore quota errors in private browsing */
  }
}

export function clearStoredSessions(userPublicId?: string) {
  if (!userPublicId) return
  try {
    localStorage.removeItem(localStorageKey(userPublicId))
  } catch {
    /* Ignore storage errors */
  }
}

export async function api(path: string, signal: AbortSignal, body?: unknown) {
  const auth = useAuth()
  const token = auth.session?.access_token
  if (!token) throw new Error('请重新登录')
  const headers = new Headers({ Authorization: 'Bearer ' + token })
  if (body) headers.set('Content-Type', 'application/json')
  const res = await fetch('/api/v1' + path, {
    method: body ? 'POST' : 'GET',
    headers,
    signal,
    body: body ? JSON.stringify(body) : undefined,
    cache: 'no-store',
  })
  if (!res.ok) {
    if (res.status === 401 && token === auth.session?.access_token) auth.set(null)
    const err = await res.json().catch(() => ({}))
    throw new ChatHttpError(res.status, err.message || '请求失败（' + res.status + '）')
  }
  return res
}

export async function liveTrace(id: string, signal: AbortSignal): Promise<S['TraceDetail']> {
  return (await api('/traces/' + encodeURIComponent(id), signal)).json()
}

function acceptFrame(frame: string, answer: Answer) {
  let event = ''
  const lines: string[] = []
  for (const line of frame.split(/\r?\n/)) {
    if (line.startsWith('event:')) event = line.slice(6).trim()
    if (line.startsWith('data:')) lines.push(line.slice(5).trimStart())
  }
  if (!event || !lines.length) return
  const data = JSON.parse(lines.join('\n'))
  switch (event) {
    case 'route':
      answer.trace_id = data.trace_id
      answer.intent = data.intent
      answer.sources = data.sources
      break
    case 'chunks':
      answer.chunks = data.chunks
      break
    case 'token':
      answer.answer += data.delta
      break
    case 'citations':
      answer.citations = data.citations
      answer.refused = data.refused
      break
    case 'done':
      answer.trace_id = data.trace_id
      answer.route_path = data.route_path
      answer.latency_ms = data.latency_ms
      answer.prompt_tokens = data.prompt_tokens
      answer.completion_tokens = data.completion_tokens
      answer.complete = true
      break
    case 'error':
      throw new Error(data.message || '问答中断，请重试')
  }
}

export async function query(body: S['ChatQuery'], answer: Answer, signal: AbortSignal) {
  const res = await api('/chat/query', signal, body)
  if (!res.body || !res.headers.get('content-type')?.includes('text/event-stream'))
    throw new Error('问答服务没有返回事件流')
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  try {
    while (!answer.complete) {
      const { value, done } = await reader.read()
      if (done) throw new Error('回答未完成，连接已中断')
      buffer += value
      let split
      while ((split = /\r?\n\r?\n/.exec(buffer))) {
        acceptFrame(buffer.slice(0, split.index), answer)
        buffer = buffer.slice(split.index + split[0].length)
      }
    }
  } finally {
    await reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}

export async function compare(body: S['Compare'], signal: AbortSignal) {
  const result: S['Comparison'] = await (await api('/chat/compare', signal, body)).json()
  return [result.left, result.right].map((a) => ({ ...emptyAnswer(a.mode), ...a, complete: true }))
}
