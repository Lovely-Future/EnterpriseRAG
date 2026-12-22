import { request } from './client'

export const strategyLabels = {
  naive: '向量检索',
  hybrid: '混合检索',
  hybrid_wiki_graph: '百科与图谱增强',
  agentic: '智能体检索',
} as const

export type Strategy = keyof typeof strategyLabels
export const strategies = (['naive', 'hybrid', 'hybrid_wiki_graph', 'agentic'] as const).map(
  (value) => ({ value, label: strategyLabels[value] }),
)
export type Split = 'dev' | 'test'

export const categoryLabels: Record<string, string> = {
  exact_fact: '精确事实',
  two_hop: '两跳推理',
  multi_hop: '多跳推理',
  wiki_synthesis: '百科综合',
  global_wiki: '全局归纳',
  conflict_temporal: '冲突与时效',
  conflict: '多源冲突',
  temporal: '时效演进',
  unanswerable: '无答案拒答',
  acl_injection: '越权金丝雀',
}

export interface RunKey {
  dataset_pid: string
  split: Split
  mode: Strategy
}
export interface Receipt extends RunKey {
  public_id: string
}
export interface CaseRow {
  case_id: number
  query_text?: string
  category?: string
  recall_at_5?: number | null
  mrr?: number | null
  cite_valid?: boolean
  faithfulness?: number | null
  answer_correct?: number | null
  refusal_correct?: boolean
  acl_leaked?: boolean
  refused?: boolean
  latency_ms?: number
  total_tokens?: number
  detail_json?: Record<string, unknown>
}
export interface Run {
  public_id: string
  status: 'running' | 'done' | 'failed'
  judge_model?: string
  summary_json: Record<string, unknown>
  results: CaseRow[]
  mode?: Strategy
  split?: Split
  dataset_pid?: string
}

export const startRun = (body: RunKey) => request<Run>('/eval/runs', 'POST', body)
export const getRun = (id: string) => request<Run>('/eval/runs/' + encodeURIComponent(id))

export async function listRuns() {
  const rows: (Run & RunKey)[] = []
  for (let page = 1; ; page++) {
    const result = await request<{ items: (Run & RunKey)[]; total: number }>(
      '/eval/runs?page_size=100&page=' + page,
    )
    rows.push(...result.items)
    if (!result.items.length || rows.length >= result.total) return rows
  }
}

export const metrics = [
  { key: 'recall_at_5', label: 'Recall@5', unit: '%' },
  { key: 'mrr', label: 'MRR', unit: '' },
  { key: 'faithfulness', label: '忠实度', unit: '%' },
  { key: 'answer_correct', label: '回答正确性', unit: '%' },
  { key: 'cite_valid', label: '引用有效率', unit: '%' },
  { key: 'refusal_correct', label: '拒答准确率', unit: '%' },
  { key: 'refusal_rate', label: '拒答率', unit: '%' },
  { key: 'acl_leak_rate', label: '越权泄露率', unit: '%' },
  { key: 'p95_latency_ms', label: 'P95 延迟', unit: 'ms' },
  { key: 'total_tokens', label: 'Token 成本', unit: 'tokens' },
] as const

export type Metric = (typeof metrics)[number]

const resultFields: Record<Metric['key'], keyof CaseRow> = {
  recall_at_5: 'recall_at_5',
  mrr: 'mrr',
  faithfulness: 'faithfulness',
  answer_correct: 'answer_correct',
  cite_valid: 'cite_valid',
  refusal_correct: 'refusal_correct',
  refusal_rate: 'refused',
  acl_leak_rate: 'acl_leaked',
  p95_latency_ms: 'latency_ms',
  total_tokens: 'total_tokens',
}

export function metricValue(run: Run | undefined, metric: Metric): number | null {
  if (!run || run.status !== 'done') return null
  const key = metric.key
  const summary = run.summary_json?.[key]
  let value: number
  if (typeof summary === 'number' && Number.isFinite(summary)) value = summary
  else {
    const field = resultFields[key]
    let rows = run.results || []
    if (key === 'acl_leak_rate') {
      if (rows.some((row) => !row.category)) return null
      rows = rows.filter((row) => row.category === 'acl_injection')
    }
    const values: number[] = []
    for (const row of rows) {
      const item = row[field]
      if (typeof item === 'boolean') values.push(Number(item))
      else if (typeof item === 'number' && Number.isFinite(item)) values.push(item)
    }
    if (
      !values.length ||
      (['acl_leak_rate', 'refusal_rate', 'total_tokens', 'p95_latency_ms'].includes(key) &&
        values.length !== rows.length)
    )
      return null
    if (key === 'p95_latency_ms')
      value = values.sort((a, b) => a - b)[Math.ceil(values.length * 0.95) - 1]
    else {
      const total = values.reduce((a, b) => a + b, 0)
      value = key === 'total_tokens' ? total : total / values.length
    }
  }
  return metric.unit === '%' ? value * 100 : value
}
