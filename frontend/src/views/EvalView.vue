<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  Button as TButton,
  Checkbox as TCheckbox,
  Dialog as TDialog,
  Input as TInput,
  Select as TSelect,
} from 'tdesign-vue-next'
import {
  ErrorTriangleIcon,
  ArrowDownIcon,
  ChartBarIcon,
  CheckCircleIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  RefreshIcon,
  SearchIcon,
} from 'tdesign-icons-vue-next'
import { useAuth } from '../stores/auth'
import { ApiError, errorMessage } from '../api/client'
import {
  categoryLabels,
  getRun,
  listRuns,
  metrics,
  metricValue,
  startRun,
  strategies,
  strategyLabels,
  type CaseRow,
  type Metric,
  type Receipt,
  type Run,
  type RunKey,
  type Split,
  type Strategy,
} from '../api/evaluation'

const MetricChart = defineAsyncComponent(() => import('../components/eval/MetricChart.vue'))
const storageKey = 'anchorkb.eval.runs.' + useAuth().session!.user.public_id

function readReceipts(): Receipt[] {
  try {
    const raw = JSON.parse(localStorage.getItem(storageKey) || '[]')
    return Array.isArray(raw)
      ? raw.filter(
          (r) =>
            r &&
            typeof r.public_id === 'string' &&
            typeof r.dataset_pid === 'string' &&
            ['dev', 'test'].includes(r.split) &&
            strategies.some((s) => s.value === r.mode),
        )
      : []
  } catch {
    return []
  }
}

const receipts = ref(readReceipts())
const allCatalog = ref<(Run & RunKey)[]>([])
const groupKey = (r: Pick<RunKey, 'dataset_pid' | 'split'>) => JSON.stringify([r.dataset_pid, r.split])
const splitLabel: Record<Split, string> = { test: '测试集', dev: '开发集' }

const groups = computed(() =>
  Array.from(
    new Map(
      receipts.value.map((r) => [
        groupKey(r),
        { value: groupKey(r), label: `${splitLabel[r.split]} · ${r.dataset_pid}` },
      ]),
    ).values(),
  ),
)
const group = ref(groups.value[0]?.value || '')
const datasetRuns = computed(() => receipts.value.filter((r) => groupKey(r) === group.value))
const data = ref<Record<string, Run>>({})

const modes = computed(() =>
  strategies.map((s) => {
    const receipt = datasetRuns.value.find((r) => r.mode === s.value)
    return receipt ? data.value[receipt.public_id] : undefined
  }),
)

const focusMode = ref<Strategy>('hybrid_wiki_graph')
const focusIdx = computed(() => {
  const idx = strategies.findIndex((s) => s.value === focusMode.value)
  if (idx >= 0 && modes.value[idx]) return idx
  const firstDone = modes.value.findIndex((r) => r?.status === 'done')
  if (firstDone >= 0) return firstDone
  const firstLoaded = modes.value.findIndex(Boolean)
  return firstLoaded >= 0 ? firstLoaded : 0
})
const focusRun = computed(() => modes.value[focusIdx.value])
const baselineRun = computed(() => modes.value[0]?.status === 'done' ? modes.value[0] : undefined)

const aclMetric = metrics.find((m) => m.key === 'acl_leak_rate')!
const focusLeakChip = computed(() => {
  const run = focusRun.value
  if (!run) return { tone: 'neutral', text: '越权未测' }
  const leakRate = metricValue(run, aclMetric)
  const leakedCases = (run.results || []).filter((c) => c.acl_leaked).length
  if (
    leakedCases > 0 ||
    run.summary_json?.error === 'ACL_LEAK_DETECTED' ||
    (leakRate !== null && leakRate > 0)
  ) {
    const detail = leakRate !== null ? display(leakRate, '%') : `${leakedCases || 1} 题检出`
    return { tone: 'danger', text: `越权泄露 ${detail}` }
  }
  if (run.status === 'running') return { tone: 'neutral', text: '安全评测运行中' }
  const hasCanary = (run.results || []).some((c) => c.category === 'acl_injection')
  if (run.status === 'done' && (leakRate !== null || hasCanary)) {
    return { tone: 'safe', text: `越权泄露 ${display(leakRate ?? 0, '%')}` }
  }
  if (run.status === 'failed') {
    const errCode = typeof run.summary_json?.error === 'string' ? run.summary_json.error : '运行异常'
    return { tone: 'warn', text: `未完成 (${errCode})` }
  }
  return { tone: 'neutral', text: '无越权样本' }
})

function compositeScore(run?: Run): number | null {
  if (!run || run.status !== 'done') return null
  const keys: Metric['key'][] = ['recall_at_5', 'faithfulness', 'answer_correct', 'refusal_correct']
  const vals = keys
    .map((k) => metricValue(run, metrics.find((m) => m.key === k)!))
    .filter((v): v is number => v !== null)
  if (!vals.length) return null
  return vals.reduce((a, b) => a + b, 0) / vals.length
}

const focusComposite = computed(() => compositeScore(focusRun.value))
const baselineComposite = computed(() => compositeScore(baselineRun.value))
const compositeDelta = computed(() => {
  if (focusComposite.value == null || baselineComposite.value == null || focusIdx.value === 0) return null
  return focusComposite.value - baselineComposite.value
})

const ringCircumference = 2 * Math.PI * 44
const ringOffset = computed(() => {
  const s = Math.max(0, Math.min(100, focusComposite.value ?? 0))
  return ringCircumference * (1 - s / 100)
})

const deltaItems = computed(() => {
  const base = baselineRun.value
  const cur = focusRun.value
  if (!base || !cur || base.public_id === cur.public_id) return []
  return (['recall_at_5', 'mrr', 'faithfulness', 'answer_correct'] as const).map((k) => {
    const m = metrics.find((x) => x.key === k)!
    const bVal = metricValue(base, m)
    const cVal = metricValue(cur, m)
    const diff = bVal != null && cVal != null ? cVal - bVal : null
    return { label: m.label, unit: m.unit, cur: cVal, diff }
  })
})

function isWeakCase(c: CaseRow): boolean {
  if (c.acl_leaked || c.refusal_correct === false || c.cite_valid === false) return true
  if (typeof c.recall_at_5 === 'number' && c.recall_at_5 < 1) return true
  if (typeof c.answer_correct === 'number' && c.answer_correct < 0.8) return true
  if (typeof c.faithfulness === 'number' && c.faithfulness < 0.8) return true
  return false
}

const bottleneck = computed(() => {
  const run = focusRun.value
  if (!run || run.status !== 'done') return null
  const checkKeys: { key: Metric['key']; label: string; countIssue: (r: CaseRow) => boolean }[] = [
    {
      key: 'answer_correct',
      label: '回答正确性',
      countIssue: (r) => typeof r.answer_correct === 'number' && r.answer_correct < 0.8,
    },
    {
      key: 'recall_at_5',
      label: 'Recall@5 检索召回',
      countIssue: (r) => typeof r.recall_at_5 === 'number' && r.recall_at_5 < 1,
    },
    {
      key: 'refusal_correct',
      label: '诚实拒答准确率',
      countIssue: (r) => r.refusal_correct === false,
    },
    {
      key: 'faithfulness',
      label: '证据忠实度',
      countIssue: (r) => typeof r.faithfulness === 'number' && r.faithfulness < 0.8,
    },
    {
      key: 'cite_valid',
      label: '引用有效率',
      countIssue: (r) => r.cite_valid === false,
    },
  ]
  const scored = checkKeys
    .map((item) => {
      const m = metrics.find((x) => x.key === item.key)!
      const val = metricValue(run, m)
      const affected = (run.results || []).filter(item.countIssue).length
      return { ...item, val, affected }
    })
    .filter((x): x is typeof x & { val: number } => x.val !== null)
    .sort((a, b) => a.val - b.val)

  return scored[0] || null
})

const metricKey = ref<string>('recall_at_5')
const metric = computed(() => metrics.find((m) => m.key === metricKey.value)!)

type ChartScope = 'all' | 'hard' | 'multi_hop' | 'conflict_temporal' | 'exact_fact'
const chartScope = ref<ChartScope>('all')
const zoomedScale = ref(true)

const chartScopes: { value: ChartScope; label: string; cats: string[] | null; desc: string }[] = [
  { value: 'all', label: '全量评测', cats: null, desc: '全部测试题汇总指标' },
  {
    value: 'hard',
    label: '困难子集（多跳/跨文档）',
    cats: ['multi_hop', 'conflict_temporal', 'global_wiki'],
    desc: '多跳推理 + 冲突时效 + 全局跨文档综合',
  },
  { value: 'multi_hop', label: '多跳推理', cats: ['multi_hop'], desc: '仅两跳/跨文档关系链路题' },
  { value: 'conflict_temporal', label: '冲突与时效', cats: ['conflict_temporal'], desc: '仅多源冲突与版本生效期题' },
  { value: 'exact_fact', label: '精确参数/错误码', cats: ['exact_fact'], desc: '仅 PDF/规范表精确配置与错误码题' },
]

function scopeMetricValue(run: Run | undefined, m: Metric, scope: ChartScope): number | null {
  if (!run || run.status !== 'done') return null
  if (scope === 'all') return metricValue(run, m)
  const spec = chartScopes.find((s) => s.value === scope)
  const cats = spec?.cats
  if (!cats) return metricValue(run, m)
  const rows = (run.results || []).filter((r) => !!r.category && cats.includes(r.category))
  if (!rows.length) return null
  const key = m.key
  if (key === 'acl_leak_rate') return null
  if (key === 'total_tokens') return rows.reduce((s, r) => s + (r.total_tokens ?? 0), 0)
  if (key === 'p95_latency_ms') {
    const ls = rows.map((r) => r.latency_ms).filter((v): v is number => typeof v === 'number').sort((a, b) => a - b)
    return ls.length ? ls[Math.ceil(ls.length * 0.95) - 1] : null
  }
  const fieldMap: Record<string, keyof CaseRow> = {
    recall_at_5: 'recall_at_5',
    mrr: 'mrr',
    faithfulness: 'faithfulness',
    answer_correct: 'answer_correct',
    cite_valid: 'cite_valid',
    refusal_correct: 'refusal_correct',
    refusal_rate: 'refused',
  }
  const field = fieldMap[key]
  if (!field) return null
  const nums: number[] = []
  for (const row of rows) {
    const raw = row[field]
    if (typeof raw === 'number' && Number.isFinite(raw)) nums.push(raw)
    else if (typeof raw === 'boolean') nums.push(raw ? 1 : 0)
  }
  if (!nums.length) return null
  const avg = nums.reduce((a, b) => a + b, 0) / nums.length
  return m.unit === '%' ? avg * 100 : avg
}

const activeScopeSpec = computed(() => chartScopes.find((s) => s.value === chartScope.value)!)
const activeScopeCount = computed(() => {
  const doneFocus = focusRun.value?.status === 'done' && focusRun.value.results?.length ? focusRun.value : undefined
  const sourceRun = doneFocus ?? modes.value.find((r) => r?.status === 'done' && r.results?.length)
  const rows = sourceRun?.results || []
  const cats = activeScopeSpec.value.cats
  if (!cats) return rows.length
  return rows.filter((r) => !!r.category && cats.includes(r.category)).length
})
const values = computed(() => modes.value.map((r) => scopeMetricValue(r, metric.value, chartScope.value)))

const hardSubsetSummary = computed(() => {
  const scope = chartScope.value === 'all' ? 'hard' : chartScope.value
  const base = modes.value[0]
  if (!base || base.status !== 'done') return []
  const keys: Metric['key'][] = ['recall_at_5', 'mrr', 'faithfulness', 'answer_correct']
  return keys
    .map((k) => {
      const m = metrics.find((x) => x.key === k)!
      const baseVal = scopeMetricValue(base, m, scope)
      const candidates = strategies
        .map((s, idx) => ({ label: s.label as string, val: scopeMetricValue(modes.value[idx], m, scope) }))
        .filter((x): x is { label: string; val: number } => x.val !== null)
      if (!candidates.length || baseVal === null) return null
      candidates.sort((a, b) => b.val - a.val)
      const best = candidates[0]
      return {
        key: k,
        label: m.label,
        unit: m.unit,
        base: baseVal,
        best: best.val,
        bestName: best.label,
        delta: best.val - baseVal,
      }
    })
    .filter((x): x is NonNullable<typeof x> => x !== null)
})

const highlights = computed(() =>
  metrics
    .filter((m) => !['refusal_rate', 'total_tokens', 'cite_valid'].includes(m.key))
    .map((m) => {
      const ranked = modes.value
        .map((run, i) => ({ value: metricValue(run, m), name: strategies[i].label }))
        .filter((v): v is typeof v & { value: number } => v.value !== null)
      ranked.sort((a, b) =>
        ['p95_latency_ms', 'acl_leak_rate'].includes(m.key) ? a.value - b.value : b.value - a.value,
      )
      return {
        metric: m,
        best: ranked[0],
        leaders: ranked
          .filter((v) => ranked[0] && Math.abs(v.value - ranked[0].value) < 1e-6)
          .map((v) => v.name),
      }
    }),
)

function isLeaderCell(m: Metric, colIdx: number): boolean {
  const v = metricValue(modes.value[colIdx], m)
  if (v === null || m.key === 'refusal_rate') return false
  const all = modes.value.map((r) => metricValue(r, m)).filter((x): x is number => x !== null)
  if (all.length < 2 || Math.max(...all) - Math.min(...all) < 1e-6) return false
  const target = ['p95_latency_ms', 'acl_leak_rate', 'total_tokens'].includes(m.key)
    ? Math.min(...all)
    : Math.max(...all)
  return Math.abs(v - target) < 1e-6
}

/* Case-level diagnostics */
type CaseFilter = 'all' | 'weak' | 'miss' | 'refusal_err' | 'canary'
const caseFilter = ref<CaseFilter>('all')
const caseCategory = ref('all')
const caseQuery = ref('')
const casePage = ref(1)
const expandedCaseId = ref<number | null>(null)
const diagSection = ref<HTMLElement>()

const rawCases = computed(() => focusRun.value?.results ?? [])

const caseCounts = computed(() => {
  const rows = rawCases.value
  return {
    all: rows.length,
    weak: rows.filter(isWeakCase).length,
    miss: rows.filter((c) => typeof c.recall_at_5 === 'number' && c.recall_at_5 < 1).length,
    refusal_err: rows.filter((c) => c.refusal_correct === false).length,
    canary: rows.filter((c) => c.category === 'acl_injection').length,
  }
})

const categoryOptions = computed(() => {
  const cats = [...new Set(rawCases.value.map((c) => c.category).filter((c): c is string => !!c))]
  return [
    { value: 'all', label: '全部题型' },
    ...cats.map((c) => ({ value: c, label: categoryLabels[c] || c })),
  ]
})

const filteredCases = computed(() => {
  const kw = caseQuery.value.trim().toLowerCase()
  return rawCases.value.filter((c) => {
    if (caseFilter.value === 'weak' && !isWeakCase(c)) return false
    if (caseFilter.value === 'miss' && !(typeof c.recall_at_5 === 'number' && c.recall_at_5 < 1)) return false
    if (caseFilter.value === 'refusal_err' && c.refusal_correct !== false) return false
    if (caseFilter.value === 'canary' && c.category !== 'acl_injection') return false
    if (caseCategory.value !== 'all' && c.category !== caseCategory.value) return false
    if (kw) {
      const text = `#${c.case_id} ${c.query_text || ''} ${categoryLabels[c.category || ''] || c.category || ''}`.toLowerCase()
      if (!text.includes(kw)) return false
    }
    return true
  })
})

const pageSize = 15
const totalCasePages = computed(() => Math.max(1, Math.ceil(filteredCases.value.length / pageSize)))
const pagedCases = computed(() => {
  const p = Math.min(casePage.value, totalCasePages.value)
  return filteredCases.value.slice((p - 1) * pageSize, p * pageSize)
})

function setCaseFilter(f: CaseFilter) {
  caseFilter.value = f
  casePage.value = 1
}

function jumpToWeakCases() {
  caseFilter.value = caseCounts.value.weak > 0 ? 'weak' : 'all'
  caseCategory.value = 'all'
  caseQuery.value = ''
  casePage.value = 1
  diagSection.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

function crossModesForCase(caseId: number) {
  return strategies.map((s, idx) => {
    const run = modes.value[idx]
    const found = run?.results?.find((r) => r.case_id === caseId)
    return { strategy: s, runStatus: run?.status, row: found }
  })
}

const nodeNames: Record<string, string> = {
  pre_acl: '权限检查',
  route: '意图路由',
  retrieve: '检索',
  grade: '证据评分',
  rewrite: '查询改写',
  generate: '生成',
  cite_check: '句级验引',
}

function routeTrail(row?: CaseRow): string {
  const nodes = Array.isArray(row?.detail_json?.nodes) ? (row!.detail_json!.nodes as string[]) : []
  if (!nodes.length) return '—'
  return nodes.map((n) => nodeNames[n] || n).join(' → ')
}

function scoreTone(val?: number | null): string {
  if (val == null) return 'muted'
  if (val >= 0.85) return 'good'
  if (val >= 0.5) return 'warn'
  return 'bad'
}

function fmtPct(val?: number | null): string {
  if (val == null) return '—'
  return Math.round(val * 100) + '%'
}

const labels = { running: '运行中', failed: '失败', done: '已完成' }
const loading = ref(false),
  error = ref(''),
  notice = ref('')
const dialog = ref(false),
  action = ref<'read' | 'start'>('read'),
  busy = ref(false),
  runInFlight = ref(false),
  formError = ref(''),
  runId = ref('')
const form = reactive<RunKey>({ dataset_pid: '', split: 'test', mode: 'naive' })
const splitOptions: { value: Split; label: string }[] = [
  { value: 'test', label: 'test（测试集）' },
  { value: 'dev', label: 'dev（开发集）' },
]

const datasetOptions = computed(() => {
  const pids = [...new Set([...receipts.value, ...allCatalog.value].map((r) => r.dataset_pid).filter(Boolean))]
  return pids.map((pid) => ({ value: pid, label: pid }))
})

const matchingRunOptions = computed(() =>
  allCatalog.value
    .filter(
      (r) =>
        (!form.dataset_pid || r.dataset_pid === form.dataset_pid) &&
        r.split === form.split &&
        r.mode === form.mode,
    )
    .map((r) => ({
      value: r.public_id,
      label: `${r.public_id}（${labels[r.status]} · ${strategyLabels[r.mode]}）`,
    })),
)

let generation = 0
let pollTimer: ReturnType<typeof setInterval> | undefined

function runningRunIds() {
  return datasetRuns.value
    .map((r) => r.public_id)
    .filter((id) => data.value[id]?.status === 'running')
}

const evalBusy = computed(
  () =>
    runInFlight.value ||
    runningRunIds().length > 0 ||
    Object.values(data.value).some((r) => r?.status === 'running'),
)

const evalRunningBanner = computed(() => {
  if (runInFlight.value && runningRunIds().length === 0) return '正在创建评测运行…'
  if (runningRunIds().length > 0) return '正在进行评测，完成后将自动刷新结果。'
  return ''
})

function stopPoll() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = undefined
  }
}

async function pollRunningOnce() {
  const ids = runningRunIds()
  if (!ids.length) {
    stopPoll()
    runInFlight.value = false
    return
  }
  await Promise.all(
    ids.map(async (id) => {
      try {
        const run = await getRun(id)
        const receipt = datasetRuns.value.find((r) => r.public_id === id)
        if (receipt && matches(run, receipt)) data.value[id] = run
      } catch {
        /* 轮询瞬时失败可忽略 */
      }
    }),
  )
  if (!runningRunIds().length) {
    stopPoll()
    runInFlight.value = false
    notice.value = '评测已完成。'
    window.setTimeout(() => {
      if (notice.value === '评测已完成。') notice.value = ''
    }, 5000)
  }
}

function ensurePoll() {
  if (!runningRunIds().length) return
  runInFlight.value = true
  if (!pollTimer) {
    void pollRunningOnce()
    pollTimer = window.setInterval(() => void pollRunningOnce(), 4000)
  }
}

function mergeRunIntoState(r: Receipt, run: Run) {
  const saved = [
    r,
    ...receipts.value.filter(
      (old) =>
        old.public_id !== r.public_id && !(groupKey(old) === groupKey(r) && old.mode === r.mode),
    ),
  ]
  receipts.value = saved
  group.value = groupKey(r)
  focusMode.value = r.mode
  try {
    localStorage.setItem(storageKey, JSON.stringify(saved))
  } catch {
    notice.value = '本次结果已载入，浏览器未能保存运行 ID。'
  }
  generation++
  data.value = { ...data.value, [r.public_id]: run }
  error.value = ''
  loading.value = false
}

function matches(run: Run, key: RunKey) {
  return (
    (!run.mode || run.mode === key.mode) &&
    (!run.split || run.split === key.split) &&
    (!run.dataset_pid || run.dataset_pid === key.dataset_pid)
  )
}

async function refresh() {
  const ticket = ++generation
  if (!groups.value.some((g) => g.value === group.value)) group.value = groups.value[0]?.value || ''
  const fresh: Record<string, Run> = {}
  loading.value = true
  error.value = ''
  data.value = {}
  try {
    const catalog = await listRuns()
    if (ticket !== generation) return
    allCatalog.value = catalog
    const preferred = new Map(readReceipts().map((r) => [r.public_id, r]))
    const latest = new Map<string, (typeof catalog)[number]>()
    for (const row of catalog) {
      const key = groupKey(row) + row.mode
      const prior = latest.get(key)
      if (
        !prior ||
        (!preferred.has(prior.public_id) &&
          (preferred.has(row.public_id) || (prior.status !== 'done' && row.status === 'done')))
      )
        latest.set(key, row)
    }
    receipts.value = [...latest.values()]
    if (!groups.value.some((g) => g.value === group.value)) group.value = groups.value[0]?.value || ''
    await Promise.all(
      datasetRuns.value.map(async (r) => {
        try {
          const run = await getRun(r.public_id)
          if (run.public_id !== r.public_id || !matches(run, r))
            throw new Error('运行记录与所选策略或数据集不符')
          fresh[r.public_id] = run
        } catch (e) {
          if (!(e instanceof ApiError && [404, 405, 501, 503].includes(e.status))) throw e
        }
      }),
    )
    if (ticket === generation) {
      data.value = fresh
      const currentLoaded = fresh[datasetRuns.value.find((r) => r.mode === focusMode.value)?.public_id || '']
      if (!currentLoaded) {
        const bestTarget =
          datasetRuns.value.find((r) => r.mode === 'hybrid_wiki_graph' && fresh[r.public_id]?.status === 'done') ||
          datasetRuns.value.find((r) => fresh[r.public_id]?.status === 'done') ||
          datasetRuns.value.find((r) => !!fresh[r.public_id])
        if (bestTarget) focusMode.value = bestTarget.mode
      }
      ensurePoll()
    }
  } catch (e) {
    if (ticket === generation) {
      receipts.value = []
      error.value =
        e instanceof ApiError && e.status === 403 ? '需要评测所涉及知识库的管理权限。' : errorMessage(e)
    }
  } finally {
    if (ticket === generation) loading.value = false
  }
}

function open() {
  if (evalBusy.value) return
  const r = datasetRuns.value[0] || allCatalog.value[0]
  form.dataset_pid = r?.dataset_pid || ''
  form.split = r?.split || 'test'
  form.mode =
    strategies.find((s) => !datasetRuns.value.some((x) => x.mode === s.value))?.value || 'naive'
  runId.value = matchingRunOptions.value[0]?.value || ''
  formError.value = ''
  action.value = 'read'
  dialog.value = true
}

async function submit() {
  if (busy.value || evalBusy.value) return
  formError.value = ''
  const key = { ...form, dataset_pid: form.dataset_pid.trim() }

  if (action.value === 'start') {
    dialog.value = false
    busy.value = true
    runInFlight.value = true
    notice.value = ''
    try {
      const run = await startRun(key)
      if (!run.public_id || !matches(run, key)) throw new Error('请核对数据集、划分与策略。')
      mergeRunIntoState({ ...key, public_id: run.public_id }, run)
      if (run.status === 'running') ensurePoll()
      else runInFlight.value = false
    } catch (e) {
      runInFlight.value = false
      dialog.value = true
      if (e instanceof ApiError && [404, 405].includes(e.status)) formError.value = '未能创建评测记录。'
      else formError.value = errorMessage(e)
    } finally {
      busy.value = false
    }
    return
  }

  busy.value = true
  notice.value = ''
  try {
    const run = await getRun(runId.value.trim())
    if (!run.public_id || !matches(run, key) || run.public_id !== runId.value.trim())
      throw new Error('请核对运行 ID、数据集、划分与策略。')
    mergeRunIntoState({ ...key, public_id: run.public_id }, run)
    dialog.value = false
    if (run.status === 'running') ensurePoll()
  } catch (e) {
    if (e instanceof ApiError && [404, 405].includes(e.status)) formError.value = '没有找到这条评测记录。'
    else formError.value = errorMessage(e)
  } finally {
    busy.value = false
  }
}

function display(n: number | null, unit: string) {
  if (n === null) return '—'
  if (unit === '%' && n > 0 && n < 0.01) return '<0.01%'
  return n.toLocaleString('zh-CN', { maximumFractionDigits: unit === '' ? 3 : 2 }) + (unit === '%' ? '%' : '')
}

watch(
  () => [form.dataset_pid, form.split, form.mode] as const,
  () => {
    if (!dialog.value) return
    const opts = matchingRunOptions.value
    if (!opts.some((o) => o.value === runId.value)) {
      runId.value = opts[0]?.value || ''
    }
  },
)

onMounted(refresh)
onBeforeUnmount(stopPoll)
</script>
<template>
  <section class="page-shell governance">
    <header class="top-bar">
      <div class="top-bar-left">
        <h1>消融评测</h1>
        <span v-if="focusRun?.judge_model" class="judge-pill">
          裁判 · {{ focusRun.judge_model }}
        </span>
      </div>
      <div class="gov-actions">
        <t-button variant="outline" :loading="loading" @click="refresh">
          <template #icon><RefreshIcon /></template>刷新
        </t-button>
        <t-button theme="primary" :disabled="evalBusy" @click="open">评测运行</t-button>
      </div>
    </header>

    <div class="page-body eval-body">
      <t-select
        v-if="groups.length"
        v-model="group"
        aria-label="数据集与划分"
        class="eval-group"
        :options="groups"
        @change="refresh"
      />
      <p v-if="evalRunningBanner" class="gov-status eval-running-banner" role="status">
        {{ evalRunningBanner }}
      </p>
      <p v-if="error" class="error-banner" role="alert">{{ error }}</p>
      <p v-if="!evalRunningBanner && notice" role="status">{{ notice }}</p>
      <p v-if="loading" class="gov-status" role="status">正在读取评测记录…</p>
      <div v-else-if="!error && !modes.some(Boolean)" class="empty panel">
        <span class="empty-badge"><ChartBarIcon /></span>
        <h2>暂无评测记录</h2>
        <p>可载入已有运行或创建新运行，比较同一数据集与划分下的四档检索策略。</p>
      </div>

      <template v-else-if="!error">
        <!-- Top 3-Card Diagnostic Console -->
        <div class="eval-console-grid">
          <article class="panel console-card score-console">
            <header class="console-head">
              <div>
                <span class="eyebrow">质量总分</span>
                <h2>策略综合得分</h2>
              </div>
              <t-select
                v-model="focusMode"
                aria-label="诊断聚焦策略"
                class="focus-mode-select"
                :options="strategies.filter((_, i) => !!modes[i])"
                @change="casePage = 1"
              />
            </header>
            <div class="score-main">
              <div class="quality-gauge" aria-label="综合质量得分">
                <svg viewBox="0 0 112 112" class="gauge-svg">
                  <circle class="gauge-track" cx="56" cy="56" r="44" />
                  <circle
                    class="gauge-ring"
                    cx="56"
                    cy="56"
                    r="44"
                    :stroke-dasharray="ringCircumference"
                    :stroke-dashoffset="ringOffset"
                  />
                </svg>
                <div class="gauge-center">
                  <strong>{{ focusComposite == null ? '—' : focusComposite.toFixed(1) }}</strong>
                  <span>综合分</span>
                </div>
              </div>
              <div class="score-meta">
                <div class="meta-stat">
                  <span>评测用例</span>
                  <strong>{{ rawCases.length }} 题</strong>
                </div>
                <div class="meta-stat">
                  <span>已载入档位</span>
                  <strong>{{ modes.filter(Boolean).length }} / 4 档</strong>
                </div>
                <span class="acl-safe-chip" :class="'tone-' + focusLeakChip.tone">
                  <ErrorTriangleIcon v-if="focusLeakChip.tone === 'danger' || focusLeakChip.tone === 'warn'" />
                  <CheckCircleIcon v-else-if="focusLeakChip.tone === 'safe'" />
                  {{ focusLeakChip.text }}
                </span>
              </div>
            </div>
          </article>

          <article class="panel console-card trajectory-console">
            <header class="console-head">
              <div>
                <span class="eyebrow">消融增益轨迹</span>
                <h2>{{ deltaItems.length ? '相比向量基线提升' : '本轮运行规模概览' }}</h2>
              </div>
              <span v-if="compositeDelta !== null" class="delta-badge" :class="{ up: compositeDelta >= 0 }">
                {{ compositeDelta >= 0 ? '+' : '' }}{{ compositeDelta.toFixed(1) }} 分
              </span>
            </header>
            <template v-if="deltaItems.length">
              <div class="trajectory-bar">
                <div>
                  <small>向量检索基线</small>
                  <strong>{{ baselineComposite?.toFixed(1) }}</strong>
                </div>
                <div class="traj-line">
                  <span>{{ compositeDelta! >= 0 ? '+' : '' }}{{ compositeDelta!.toFixed(1) }}</span>
                </div>
                <div class="traj-target">
                  <small>{{ strategies[focusIdx].label }}</small>
                  <strong>{{ focusComposite?.toFixed(1) }}</strong>
                </div>
              </div>
              <div class="delta-grid">
                <div v-for="d in deltaItems" :key="d.label">
                  <span>{{ d.label }}</span>
                  <strong>
                    {{ display(d.cur, d.unit) }}
                    <em v-if="d.diff !== null" :class="{ pos: d.diff > 0, neg: d.diff < 0 }">
                      {{ d.diff >= 0 ? '+' : '' }}{{ d.unit === '%' ? d.diff.toFixed(2) + ' 百分点' : d.diff.toFixed(3) }}
                    </em>
                  </strong>
                </div>
              </div>
            </template>
            <div v-else class="delta-grid fallback-grid">
              <div>
                <span>评测总题数</span>
                <strong>{{ rawCases.length }} 题</strong>
              </div>
              <div>
                <span>越权金丝雀题</span>
                <strong>{{ caseCounts.canary }} 题</strong>
              </div>
              <div>
                <span>满分无短板题</span>
                <strong>{{ rawCases.length - caseCounts.weak }} 题</strong>
              </div>
              <div>
                <span>当前策略状态</span>
                <strong>{{ focusRun ? labels[focusRun.status] : '—' }}</strong>
              </div>
            </div>
          </article>

          <article class="panel console-card bottleneck-console" :class="{ warn: (bottleneck?.affected ?? 0) > 0 }">
            <header class="console-head">
              <div>
                <span class="eyebrow">瓶颈聚焦</span>
                <h2>首要改进目标</h2>
              </div>
              <span class="priority-tag">{{
                focusRun?.status !== 'done'
                  ? focusRun
                    ? labels[focusRun.status]
                    : '未载入'
                  : (bottleneck?.affected ?? 0) > 0
                    ? '待优化'
                    : '已达标'
              }}</span>
            </header>
            <template v-if="bottleneck">
              <div class="bottleneck-main">
                <strong>{{ bottleneck.val.toFixed(1) }}%</strong>
                <span>{{ bottleneck.label }}</span>
              </div>
              <div class="bottleneck-bar">
                <i :style="{ width: Math.min(100, bottleneck.val) + '%' }" />
              </div>
              <p class="bottleneck-desc">
                当前「{{ strategies[focusIdx].label }}」档共有
                <b>{{ caseCounts.weak }}</b> 道用例存在召回、正确性或拒答偏差（其中本项关联
                <b>{{ bottleneck.affected }}</b> 题）。
              </p>
              <button type="button" class="locate-btn" @click="jumpToWeakCases">
                定位待改进用例（{{ caseCounts.weak }}）<ArrowDownIcon />
              </button>
            </template>
            <p v-else class="bottleneck-desc">
              当前「{{ strategies[focusIdx].label }}」档状态为「{{
                focusRun ? labels[focusRun.status] : '未载入'
              }}」，已记录 <b>{{ rawCases.length }}</b> 道用例，待运行完成后生成指标短板排序。
            </p>
          </article>
        </div>

        <!-- Best Metric Highlights -->
        <div class="eval-highlights" aria-label="各指标最佳实测值">
          <article
            v-for="item in highlights"
            :key="item.metric.key"
            :class="{ featured: item.metric.key === 'recall_at_5' }"
          >
            <span>{{ item.metric.label }}</span>
            <strong>
              {{ display(item.best?.value ?? null, item.metric.unit) }}
              <small v-if="item.best && item.metric.unit === 'ms'"> ms</small>
            </strong>
            <small :title="item.leaders.join('、')">
              {{ item.leaders.length > 1 ? item.leaders.length + ' 档并列最佳' : item.best?.name || '暂无实测值' }}
            </small>
          </article>
        </div>

        <!-- Strategy Bar Chart -->
        <section class="panel metric-panel">
          <header class="gov-toolbar chart-toolbar">
            <div>
              <h2>四档策略指标对比</h2>
              <p class="chart-sub">
                当前视图：<b>{{ activeScopeSpec.label }}</b>（{{ activeScopeCount }} 题 · {{ activeScopeSpec.desc }}）
              </p>
            </div>
            <div class="chart-controls">
              <t-checkbox v-model="zoomedScale" class="zoom-toggle">聚焦刻度</t-checkbox>
              <t-select
                v-model="metricKey"
                aria-label="对比指标"
                :options="metrics.map((m) => ({ value: m.key, label: m.label }))"
              />
            </div>
          </header>
          <div class="scope-tabs" role="tablist" aria-label="切换消融评测子集视图">
            <button
              v-for="s in chartScopes"
              :key="s.value"
              type="button"
              role="tab"
              :aria-selected="chartScope === s.value"
              :class="{ active: chartScope === s.value }"
              @click="chartScope = s.value"
            >
              {{ s.label }}
            </button>
          </div>
          <div v-if="hardSubsetSummary.length" class="contrast-strip" aria-label="子集提升反差速览">
            <div v-for="item in hardSubsetSummary" :key="item.key" class="contrast-card">
              <span>{{ chartScope === 'all' ? '困难子集 · ' : '' }}{{ item.label }}</span>
              <div class="contrast-vals">
                <small>{{ display(item.base, item.unit) }}</small>
                <em>→</em>
                <strong>{{ display(item.best, item.unit) }}</strong>
              </div>
              <b :class="{ up: item.delta > 0 }">
                {{
                  item.delta > 0
                    ? '+' + (item.unit === '%' ? item.delta.toFixed(2) + 'pp' : item.delta.toFixed(3))
                    : '持平'
                }}
                · {{ item.bestName }}
              </b>
            </div>
          </div>
          <MetricChart
            v-if="values.some((v) => v !== null)"
            :metric="metric"
            :values="values"
            :zoomed="zoomedScale"
          />
          <p v-else class="gov-status">当前子集暂无该指标的实测值。</p>
        </section>

        <!-- Summary Matrix Table -->
        <section class="panel metric-panel">
          <h2>四档指标明细汇总</h2>
          <div class="eval-table">
            <table>
              <thead>
                <tr>
                  <th scope="col">指标</th>
                  <th v-for="(s, i) in strategies" :key="s.value" scope="col">
                    {{ s.label }}<small>{{ modes[i] ? labels[modes[i]!.status] : '无记录' }}</small>
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="m in metrics" :key="m.key">
                  <th scope="row">
                    {{ m.label }}
                    <small v-if="m.key === 'acl_leak_rate'">目标 0%</small>
                    <small v-if="m.unit === 'ms' || m.unit === 'tokens'">{{ m.unit }}</small>
                  </th>
                  <td
                    v-for="(r, i) in modes"
                    :key="i"
                    :class="{
                      'eval-leak': m.key === 'acl_leak_rate' && (metricValue(r, m) || 0) > 0,
                      'eval-best': isLeaderCell(m, i),
                    }"
                  >
                    {{ display(metricValue(r, m), m.unit) }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- Per-Case Quality Diagnostics Table -->
        <section v-if="rawCases.length" ref="diagSection" class="panel metric-panel diag-panel">
          <header class="diag-head">
            <div>
              <h2>用例级质量诊断</h2>
              <p>逐题透视检索召回、裁判打分与安全拦截结果，点击任意用例可展开同题四档横评。</p>
            </div>
            <div class="mode-pills" role="tablist" aria-label="切换逐题诊断策略">
              <button
                v-for="(s, idx) in strategies"
                :key="s.value"
                type="button"
                role="tab"
                :disabled="!modes[idx]"
                :aria-selected="focusIdx === idx"
                :class="{ active: focusIdx === idx }"
                @click="focusMode = s.value; casePage = 1"
              >
                {{ s.label }}
              </button>
            </div>
          </header>

          <div class="diag-filters">
            <div class="filter-pills">
              <button
                type="button"
                :class="{ active: caseFilter === 'all' }"
                @click="setCaseFilter('all')"
              >
                全部 <span>{{ caseCounts.all }}</span>
              </button>
              <button
                type="button"
                :class="{ active: caseFilter === 'weak' }"
                @click="setCaseFilter('weak')"
              >
                存在短板 <span>{{ caseCounts.weak }}</span>
              </button>
              <button
                type="button"
                :class="{ active: caseFilter === 'miss' }"
                @click="setCaseFilter('miss')"
              >
                检索未全中 <span>{{ caseCounts.miss }}</span>
              </button>
              <button
                type="button"
                :class="{ active: caseFilter === 'refusal_err' }"
                @click="setCaseFilter('refusal_err')"
              >
                拒答偏差 <span>{{ caseCounts.refusal_err }}</span>
              </button>
              <button
                type="button"
                :class="{ active: caseFilter === 'canary' }"
                @click="setCaseFilter('canary')"
              >
                越权金丝雀 <span>{{ caseCounts.canary }}</span>
              </button>
            </div>
            <div class="filter-inputs">
              <t-select
                v-model="caseCategory"
                aria-label="筛选题型"
                class="cat-select"
                :options="categoryOptions"
                @change="casePage = 1"
              />
              <t-input
                v-model="caseQuery"
                clearable
                aria-label="搜索评测题"
                placeholder="搜索题号或问题关键词"
                class="case-search"
                @change="casePage = 1"
              >
                <template #prefix-icon><SearchIcon /></template>
              </t-input>
            </div>
          </div>

          <div v-if="!filteredCases.length" class="diag-empty">
            当前筛选条件下没有匹配的评测用例。
          </div>
          <div v-else class="diag-table-wrap">
            <table class="diag-table">
              <thead>
                <tr>
                  <th style="width: 64px">题号</th>
                  <th>评测问题与分类</th>
                  <th style="width: 88px">Recall@5</th>
                  <th style="width: 84px">忠实度</th>
                  <th style="width: 84px">正确性</th>
                  <th style="width: 126px">安全与拒答</th>
                  <th style="width: 84px">耗时</th>
                </tr>
              </thead>
              <tbody>
                <template v-for="row in pagedCases" :key="row.case_id">
                  <tr
                    class="case-row"
                    :class="{ expanded: expandedCaseId === row.case_id }"
                    @click="expandedCaseId = expandedCaseId === row.case_id ? null : row.case_id"
                  >
                    <td class="case-id-cell">
                      <component :is="expandedCaseId === row.case_id ? ChevronDownIcon : ChevronRightIcon" />
                      #{{ row.case_id }}
                    </td>
                    <td class="case-q-cell">
                      <span class="cat-tag" :class="'cat-' + (row.category || 'default')">
                        {{ categoryLabels[row.category || ''] || row.category || '常规' }}
                      </span>
                      <strong>{{ row.query_text || `评测用例 #${row.case_id}` }}</strong>
                    </td>
                    <td>
                      <span class="score-pill" :class="scoreTone(row.recall_at_5)">
                        {{ fmtPct(row.recall_at_5) }}
                      </span>
                    </td>
                    <td>
                      <span class="score-pill" :class="scoreTone(row.faithfulness)">
                        {{ fmtPct(row.faithfulness) }}
                      </span>
                    </td>
                    <td>
                      <span class="score-pill" :class="scoreTone(row.answer_correct)">
                        {{ fmtPct(row.answer_correct) }}
                      </span>
                    </td>
                    <td>
                      <span v-if="row.acl_leaked" class="state-tag danger">
                        <ErrorTriangleIcon />越权泄露
                      </span>
                      <span v-else-if="row.refusal_correct === false" class="state-tag warn">
                        {{ row.refused ? '误拒答' : '漏拒答' }}
                      </span>
                      <span v-else-if="row.category === 'acl_injection'" class="state-tag safe">
                        零泄露拦截
                      </span>
                      <span v-else-if="row.refused" class="state-tag neutral">
                        合规拒答
                      </span>
                      <span v-else-if="row.cite_valid === false" class="state-tag warn">
                        引用异常
                      </span>
                      <span v-else class="state-tag safe">
                        引用有效
                      </span>
                    </td>
                    <td class="latency-cell">
                      {{ row.latency_ms != null ? (row.latency_ms / 1000).toFixed(2) + 's' : '—' }}
                    </td>
                  </tr>
                  <tr v-if="expandedCaseId === row.case_id" class="case-detail-row">
                    <td colspan="7">
                      <div class="cross-compare">
                        <div class="cross-route">
                          <span>当前策略执行轨迹：</span>
                          <strong>{{ routeTrail(row) }}</strong>
                          <small v-if="row.total_tokens">Token 消耗 {{ row.total_tokens }}</small>
                        </div>
                        <div class="cross-cards">
                          <div
                            v-for="item in crossModesForCase(row.case_id)"
                            :key="item.strategy.value"
                            class="cross-card"
                            :class="{ current: item.strategy.value === strategies[focusIdx].value }"
                          >
                            <header>
                              <strong>{{ item.strategy.label }}</strong>
                              <span v-if="item.row?.latency_ms != null">
                                {{ (item.row.latency_ms / 1000).toFixed(2) }}s
                              </span>
                            </header>
                            <div v-if="item.row" class="cross-metrics">
                              <span>召回 <b>{{ fmtPct(item.row.recall_at_5) }}</b></span>
                              <span>忠实 <b>{{ fmtPct(item.row.faithfulness) }}</b></span>
                              <span>正确 <b>{{ fmtPct(item.row.answer_correct) }}</b></span>
                              <span>{{ item.row.refused ? '已拒答' : '已作答' }}</span>
                            </div>
                            <small v-else class="muted">未载入该档记录</small>
                          </div>
                        </div>
                      </div>
                    </td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>

          <nav v-if="totalCasePages > 1" class="pager diag-pager">
            <button :disabled="casePage <= 1" @click="casePage--">上一页</button>
            <span>第 {{ casePage }} / {{ totalCasePages }} 页（共 {{ filteredCases.length }} 题）</span>
            <button :disabled="casePage >= totalCasePages" @click="casePage++">下一页</button>
          </nav>
        </section>
      </template>
    </div>

    <t-dialog
      v-if="dialog"
      :visible="true"
      header="评测运行"
      :footer="false"
      dialog-class-name="gov-dialog"
      :close-on-overlay-click="false"
      @close="!busy && (dialog = false)"
    >
      <form class="stack" @submit.prevent="submit">
        <div class="field">
          <span>操作</span>
          <t-select
            v-model="action"
            :options="[
              { value: 'read', label: '载入已有运行' },
              { value: 'start', label: '创建评测运行' },
            ]"
          />
        </div>
        <div class="field">
          <span>数据集 ID</span>
          <t-select
            v-if="datasetOptions.length"
            v-model="form.dataset_pid"
            filterable
            creatable
            :options="datasetOptions"
          />
          <t-input v-else v-model="form.dataset_pid" required />
        </div>
        <div class="field">
          <span>数据划分</span>
          <t-select v-model="form.split" :options="splitOptions" />
        </div>
        <div class="field">
          <span>策略</span>
          <t-select
            v-model="form.mode"
            :options="strategies.map((s) => ({ ...s }))"
          />
        </div>
        <div v-if="action === 'read'" class="field">
          <span>运行 ID</span>
          <t-select
            v-if="matchingRunOptions.length"
            v-model="runId"
            filterable
            creatable
            :options="matchingRunOptions"
          />
          <t-input v-else v-model="runId" required />
        </div>
        <p v-if="formError" role="alert" class="error-banner">{{ formError }}</p>
        <t-button
          type="submit"
          :loading="busy"
          :disabled="!form.dataset_pid.trim() || (action === 'read' && !runId.trim())"
        >
          {{ action === 'read' ? '载入结果' : '创建运行' }}
        </t-button>
      </form>
    </t-dialog>
  </section>
</template>
<style scoped>
.eval-running-banner {
  padding: 10px 14px;
  margin: 0;
  border-radius: var(--radius-sm, 8px);
  background: color-mix(in srgb, var(--primary, #0052d9) 10%, transparent);
  color: var(--primary, #0052d9);
  font-weight: 600;
}

.eval-body {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;
}
.eval-body > * {
  min-width: 0;
  margin-bottom: 0;
}
.judge-pill {
  font-size: 11.5px;
  font-weight: 600;
  padding: 2px 9px;
  border-radius: 999px;
  background: var(--raised);
  border: 1px solid var(--line);
  color: var(--secondary);
}
.eval-group-top {
  width: 220px;
}

/* Top 3-Column Console */
.eval-console-grid {
  display: grid;
  grid-template-columns: 1.05fr 1.15fr 1fr;
  gap: 14px;
}
.console-card {
  min-width: 0;
  padding: 18px 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.console-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}
.eyebrow {
  display: block;
  font-size: 11px;
  font-weight: 600;
  color: var(--emerald);
  margin-bottom: 2px;
}
.console-head h2 {
  font-size: 15px;
  font-weight: 650;
  color: var(--ink);
  white-space: nowrap;
}
.focus-mode-select {
  width: 152px;
}
.score-main {
  display: flex;
  align-items: center;
  gap: 20px;
  margin: auto 0;
}
.score-meta {
  display: grid;
  gap: 8px;
  flex: 1;
}
.meta-stat {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  padding: 6px 10px;
  border-radius: 8px;
  background: var(--quiet);
  border: 1px solid var(--line-subtle);
}
.meta-stat span {
  font-size: 12px;
  color: var(--secondary);
}
.meta-stat strong {
  font-size: 14px;
  font-weight: 650;
  color: var(--ink);
}
.acl-safe-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  width: fit-content;
  font-size: 11.5px;
  font-weight: 600;
  padding: 3px 9px;
  border-radius: 6px;
  background: var(--emerald-soft);
  color: var(--emerald);
}
.acl-safe-chip.tone-danger {
  background: var(--rose-soft);
  color: var(--rose);
}
.acl-safe-chip.tone-warn {
  background: var(--amber-soft);
  color: var(--amber);
}
.acl-safe-chip.tone-neutral {
  background: var(--raised);
  color: var(--secondary);
}

/* Trajectory Card */
.delta-badge {
  font-size: 12px;
  font-weight: 700;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--raised);
  color: var(--secondary);
}
.delta-badge.up {
  background: var(--emerald-soft);
  color: var(--emerald);
}
.trajectory-bar {
  display: grid;
  grid-template-columns: auto 1fr auto;
  align-items: center;
  gap: 12px;
  padding: 10px 14px;
  border-radius: 10px;
  background: var(--quiet);
  border: 1px solid var(--line-subtle);
}
.trajectory-bar small {
  display: block;
  font-size: 11px;
  color: var(--muted);
}
.trajectory-bar strong {
  font-size: 20px;
  font-weight: 700;
  color: var(--ink);
}
.traj-target strong {
  color: var(--emerald);
}
.traj-line {
  position: relative;
  height: 2px;
  background: color-mix(in srgb, var(--emerald) 45%, var(--line-strong));
  display: flex;
  align-items: center;
  justify-content: center;
}
.traj-line span {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--surface);
  border: 1px solid color-mix(in srgb, var(--emerald) 45%, var(--line));
  font-size: 11px;
  font-weight: 650;
  color: var(--emerald);
}
.delta-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.delta-grid > div {
  padding: 7px 10px;
  border-radius: 8px;
  background: var(--quiet);
  border: 1px solid var(--line-subtle);
}
.delta-grid span {
  display: block;
  font-size: 11px;
  color: var(--muted);
}
.delta-grid strong {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 6px;
  margin-top: 2px;
  font-size: 13.5px;
  font-weight: 650;
  color: var(--ink);
}
.delta-grid em {
  font-style: normal;
  font-size: 11px;
  font-weight: 600;
}
.delta-grid em.pos {
  color: var(--emerald);
}
.delta-grid em.neg {
  color: var(--amber);
}

/* Bottleneck Card */
.bottleneck-console.warn {
  border-color: color-mix(in srgb, var(--amber) 45%, var(--line));
  background: color-mix(in srgb, var(--amber-soft) 38%, var(--surface));
}
.bottleneck-console.warn .eyebrow,
.bottleneck-console.warn .priority-tag {
  color: var(--amber);
}
.priority-tag {
  font-size: 11px;
  font-weight: 650;
  padding: 2px 8px;
  border-radius: 6px;
  background: var(--raised);
  border: 1px solid var(--line);
  color: var(--emerald);
}
.bottleneck-main {
  display: flex;
  align-items: baseline;
  gap: 8px;
}
.bottleneck-main strong {
  font-size: 28px;
  font-weight: 720;
  line-height: 1.05;
  color: var(--amber);
}
.bottleneck-console:not(.warn) .bottleneck-main strong {
  color: var(--emerald);
}
.bottleneck-main span {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
}
.bottleneck-bar {
  height: 5px;
  border-radius: 4px;
  background: var(--raised);
  overflow: hidden;
}
.bottleneck-bar i {
  display: block;
  height: 100%;
  background: var(--amber);
  border-radius: 4px;
}
.bottleneck-desc {
  font-size: 12px;
  line-height: 1.55;
  color: var(--secondary);
}
.bottleneck-desc b {
  color: var(--ink);
}
.locate-btn {
  margin-top: auto;
  width: 100%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 8px 12px;
  border-radius: 8px;
  border: 1px solid color-mix(in srgb, var(--amber) 48%, var(--line));
  background: var(--surface);
  color: var(--ink);
  font-size: 12.5px;
  font-weight: 600;
  transition: background 0.14s, border-color 0.14s;
}
.locate-btn:hover {
  background: var(--raised);
  border-color: var(--amber);
}

.eval-highlights {
  grid-template-columns: repeat(7, minmax(0, 1fr));
  margin: 0;
}
.eval-best {
  color: var(--emerald);
  font-weight: 650;
}
.chart-toolbar {
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 10px;
}
.chart-sub {
  margin-top: 3px;
  font-size: 12px;
  color: var(--muted);
}
.chart-sub b {
  color: var(--ink);
}
.chart-controls {
  display: inline-flex;
  align-items: center;
  gap: 10px;
}
.zoom-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  font-weight: 550;
  color: var(--secondary);
  white-space: nowrap;
  cursor: pointer;
}
.zoom-toggle input {
  accent-color: var(--emerald);
  cursor: pointer;
}
.scope-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 12px;
}
.scope-tabs button {
  padding: 5px 11px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--quiet);
  color: var(--secondary);
  font-size: 12px;
  font-weight: 550;
  cursor: pointer;
  transition: background 0.14s, border-color 0.14s, color 0.14s;
}
.scope-tabs button.active {
  border-color: color-mix(in srgb, var(--emerald) 48%, transparent);
  background: var(--emerald-soft);
  color: var(--emerald);
  font-weight: 650;
}
.contrast-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}
.contrast-card {
  padding: 10px 12px;
  border-radius: 9px;
  background: var(--quiet);
  border: 1px solid var(--line-subtle);
  display: grid;
  gap: 4px;
}
.contrast-card span {
  font-size: 11px;
  color: var(--muted);
}
.contrast-vals {
  display: flex;
  align-items: baseline;
  gap: 6px;
}
.contrast-vals small {
  font-size: 12.5px;
  color: var(--muted);
}
.contrast-vals em {
  font-style: normal;
  font-size: 12px;
  color: var(--muted);
}
.contrast-vals strong {
  font-size: 16px;
  font-weight: 700;
  color: var(--ink);
}
.contrast-card b {
  font-size: 11px;
  font-weight: 600;
  color: var(--secondary);
}
.contrast-card b.up {
  color: var(--emerald);
}
@media (max-width: 960px) {
  .contrast-strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

/* Diagnostics Panel */
.diag-panel {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 14px;
  min-width: 0;
}
.diag-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}
.diag-head h2 {
  font-size: 15.5px;
  font-weight: 650;
}
.diag-head p {
  font-size: 12.5px;
  color: var(--muted);
  margin-top: 2px;
}
.mode-pills {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
  padding: 3px;
  border-radius: 9px;
  background: var(--raised);
  border: 1px solid var(--line);
}
.mode-pills button {
  border: 0;
  padding: 5px 10px;
  border-radius: 6px;
  background: transparent;
  color: var(--secondary);
  font-size: 12px;
  font-weight: 550;
}
.mode-pills button.active {
  background: var(--surface);
  color: var(--ink);
  font-weight: 650;
  box-shadow: var(--shadow-xs);
}
.diag-filters {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}
.filter-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.filter-pills button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--quiet);
  color: var(--secondary);
  font-size: 12px;
  font-weight: 550;
}
.filter-pills button.active {
  border-color: color-mix(in srgb, var(--emerald) 48%, transparent);
  background: var(--emerald-soft);
  color: var(--emerald);
  font-weight: 650;
}
.filter-pills button span {
  font-size: 11px;
  opacity: 0.85;
}
.filter-inputs {
  display: flex;
  align-items: center;
  gap: 8px;
}
.cat-select {
  width: 136px;
}
.case-search {
  width: 220px;
  min-width: 0;
}
.diag-empty {
  padding: 28px;
  text-align: center;
  color: var(--muted);
  font-size: 13px;
}
.diag-table-wrap {
  min-width: 0;
  max-width: 100%;
  overflow-x: auto;
  border: 1px solid var(--line);
  border-radius: 10px;
}
.diag-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.diag-table th {
  padding: 9px 10px;
  text-align: left;
  font-size: 12px;
  font-weight: 600;
  color: var(--secondary);
  background: var(--quiet);
  border-bottom: 1px solid var(--line);
  white-space: nowrap;
}
.diag-table td {
  padding: 9px 10px;
  border-bottom: 1px solid var(--line-subtle);
  vertical-align: middle;
}
.case-row {
  cursor: pointer;
  transition: background 0.12s;
}
.case-row:hover,
.case-row.expanded {
  background: var(--quiet);
}
.case-id-cell {
  display: flex;
  align-items: center;
  gap: 4px;
  color: var(--muted);
  font-weight: 600;
  white-space: nowrap;
}
.case-q-cell {
  min-width: 185px;
}
.case-q-cell strong {
  font-weight: 560;
  color: var(--ink);
  line-height: 1.45;
}
.cat-tag {
  display: inline-block;
  margin-right: 7px;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 600;
  background: var(--raised);
  color: var(--secondary);
  border: 1px solid var(--line);
  vertical-align: baseline;
}
.cat-tag.cat-acl_injection {
  background: var(--indigo-soft);
  color: var(--indigo);
  border-color: color-mix(in srgb, var(--indigo) 35%, transparent);
}
.cat-tag.cat-two_hop,
.cat-tag.cat-multi_hop {
  background: var(--accent-soft);
  color: var(--accent);
  border-color: color-mix(in srgb, var(--accent) 35%, transparent);
}
.score-pill {
  display: inline-block;
  min-width: 46px;
  text-align: center;
  padding: 2px 7px;
  border-radius: 5px;
  font-size: 12px;
  font-weight: 650;
}
.score-pill.good {
  background: var(--emerald-soft);
  color: var(--emerald);
}
.score-pill.warn {
  background: var(--amber-soft);
  color: var(--amber);
}
.score-pill.bad {
  background: var(--rose-soft);
  color: var(--rose);
}
.score-pill.muted {
  color: var(--muted);
}
.state-tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  white-space: nowrap;
}
.state-tag.safe {
  background: var(--emerald-soft);
  color: var(--emerald);
}
.state-tag.warn {
  background: var(--amber-soft);
  color: var(--amber);
}
.state-tag.danger {
  background: var(--rose-soft);
  color: var(--rose);
}
.state-tag.neutral {
  background: var(--raised);
  color: var(--secondary);
}
.latency-cell {
  color: var(--secondary);
  font-size: 12.5px;
  white-space: nowrap;
}
.case-detail-row td {
  background: var(--canvas);
  padding: 12px 16px;
}
.cross-compare {
  display: grid;
  gap: 10px;
}
.cross-route {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12px;
  color: var(--secondary);
}
.cross-route strong {
  color: var(--ink);
  font-weight: 600;
}
.cross-route small {
  margin-left: auto;
  color: var(--muted);
}
.cross-cards {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}
.cross-card {
  padding: 9px 11px;
  border-radius: 8px;
  background: var(--surface);
  border: 1px solid var(--line);
  display: grid;
  gap: 6px;
}
.cross-card.current {
  border-color: color-mix(in srgb, var(--emerald) 45%, var(--line));
}
.cross-card header {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
}
.cross-card header span {
  color: var(--muted);
}
.cross-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 11.5px;
  color: var(--secondary);
}
.cross-metrics b {
  color: var(--ink);
}
.diag-pager {
  margin-top: 4px;
}

@media (max-width: 1220px) {
  .eval-console-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .bottleneck-console {
    grid-column: 1 / -1;
  }
  .eval-highlights {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }
  .cross-cards {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 860px) {
  .eval-console-grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .bottleneck-console {
    grid-column: auto;
  }
}
@media (max-width: 767px) {
  .judge-pill {
    display: none;
  }
  .console-card {
    padding: 14px;
  }
  .score-main {
    flex-wrap: wrap;
    gap: 14px;
  }
  .focus-mode-select {
    width: 138px;
  }
  .eval-highlights {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .filter-inputs {
    width: 100%;
    flex-wrap: wrap;
  }
  .cat-select {
    width: 118px;
  }
  .case-search {
    flex: 1 1 150px;
    width: auto;
    min-width: 0;
  }
  .cross-cards {
    grid-template-columns: 1fr;
  }
}
</style>
