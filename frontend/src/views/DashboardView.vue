<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { Button as TButton, Select as TSelect } from 'tdesign-vue-next'
import {
  RefreshIcon,
  ChartBarIcon,
  FolderOpenIcon,
  RelationIcon,
  FileIcon,
  ChatIcon,
  CheckCircleIcon,
  ChevronRightIcon,
  LayersIcon,
  ControlPlatformIcon,
  SecuredIcon,
  TimeIcon,
  SearchIcon,
  FilterIcon,
  BookOpenIcon,
  ErrorCircleIcon,
} from 'tdesign-icons-vue-next'
import { libraries, errorMessage, type Library } from '../api/client'
import { dashboard, graphOverview, type Network, type Overview } from '../api/overview'
import { strategies } from '../api/evaluation'
import MiniGraph from '../components/graph/NetworkCanvas.vue'

const data = ref<Overview>()
const network = ref<Network>()
const base = ref<Library>()
const loading = ref(true)
const graphLoading = ref(false)
const error = ref('')
const graphError = ref('')
const mode = ref('agentic')

const telemetry = computed(() => data.value?.telemetry)

const modeLabels: Record<string, string> = {
  naive: '纯向量检索',
  hybrid: '混合检索',
  hybrid_wiki_graph: '图谱增强',
  agentic: '智能体检索',
}

const intentLabels: Record<string, string> = {
  simple_fact: '精确事实与参数',
  global_wiki: '全局 Wiki 归纳',
  multi_hop: '跨文档多跳排障',
  general: '综合问答',
}

const stageMeta: Record<string, { label: string; sub: string; tone: string; icon: unknown }> = {
  pre_acl: { label: '权限门禁', sub: 'SQL 隔离', tone: 'blue', icon: SecuredIcon },
  route: { label: '意图路由', sub: '策略分流', tone: 'cyan', icon: FilterIcon },
  retrieve: { label: '混合检索', sub: '向量+全文+图谱', tone: 'indigo', icon: SearchIcon },
  grade: { label: '证据评分', sub: '充分性核验', tone: 'amber', icon: ChartBarIcon },
  generate: { label: '引用生成', sub: '绑定出处', tone: 'violet', icon: BookOpenIcon },
  cite_check: { label: '句级核引', sub: '防幻觉兜底', tone: 'emerald', icon: CheckCircleIcon },
}

const pipelineNodes = computed(() => {
  const list = telemetry.value?.stages ?? []
  return list.map((s) => {
    const meta = stageMeta[s.node] ?? { label: s.node, sub: '', tone: 'blue', icon: LayersIcon }
    return { ...s, ...meta }
  })
})

const modeRows = computed(() => {
  const stats = telemetry.value?.mode_stats ?? []
  const evals = data.value?.evaluations ?? []
  return stats.map((m) => {
    const ev = evals.find((e) => e.mode === m.mode)
    return {
      ...m,
      label: modeLabels[m.mode] || m.mode,
      recall: ev?.recall_at_5 ?? null,
      mrr: ev?.mrr ?? null,
    }
  })
})

const intentRows = computed(() => {
  const list = telemetry.value?.intents ?? []
  const sum = list.reduce((a, b) => a + b.count, 0) || 1
  return list.map((i) => ({
    ...i,
    label: intentLabels[i.intent] || i.intent,
    pct: Math.round((i.count / sum) * 1000) / 10,
  }))
})

const quality = computed(() => data.value?.evaluations.find((e) => e.mode === mode.value))
const qualityScore = computed(() => {
  if (!quality.value) return null
  const vals = [
    quality.value.recall_at_5,
    quality.value.mrr,
    quality.value.faithfulness,
    quality.value.refusal_accuracy,
  ].filter((v): v is number => typeof v === 'number')
  if (!vals.length) return null
  return (vals.reduce((a, b) => a + b, 0) / vals.length) * 100
})

const ringCircumference = 2 * Math.PI * 42
const ringOffset = computed(() => {
  const s = Math.max(0, Math.min(100, qualityScore.value ?? 0))
  return ringCircumference * (1 - s / 100)
})

const indicators = computed(() => [
  { label: 'Recall@5', value: quality.value?.recall_at_5, tone: 'emerald' },
  { label: 'MRR', value: quality.value?.mrr, tone: 'accent' },
  { label: '忠实度', value: quality.value?.faithfulness, tone: 'cyan' },
  { label: '拒答准确', value: quality.value?.refusal_accuracy, tone: 'amber' },
])

const answerRatePct = computed(() => {
  const t = telemetry.value
  if (!t || !t.total_queries) return 0
  return (t.answered_queries / t.total_queries) * 100
})

const answerRate = computed(() => {
  const t = telemetry.value
  if (!t || !t.total_queries) return '—'
  return answerRatePct.value.toFixed(1) + '%'
})

const aclAlert = computed(
  () => Boolean(data.value?.latest_acl_alert) || (quality.value?.acl_leak_rate ?? 0) > 0,
)

const aclLeakLabel = computed(() => {
  const rate = quality.value?.acl_leak_rate
  if (aclAlert.value) return rate != null && rate > 0 ? pct(rate) : '检测到泄露'
  if (rate == null) return '—'
  return '0%'
})

const aclSubLabel = computed(() => {
  if (aclAlert.value) return '最新越权评测存在告警 · 请排查'
  const rate = quality.value?.acl_leak_rate
  if (rate == null) return 'SQL 层行级门禁 · 暂无完整评测快照'
  const cases = quality.value?.acl_cases
  return cases != null ? `SQL 层行级门禁 · ${cases} 题实测 0 泄露` : 'SQL 层行级门禁 · 实测 0 泄露'
})

const aclTileTone = computed(() => {
  if (aclAlert.value) return 'kpi-rose'
  return quality.value?.acl_leak_rate == null ? 'kpi-muted' : 'kpi-emerald'
})

const aclBarWidth = computed(() => {
  if (aclAlert.value) return '100%'
  return quality.value?.acl_leak_rate == null ? '0%' : '100%'
})

function sparklinePoints(series: number[] | undefined, w = 160, h = 28) {
  const arr = series && series.length >= 2 ? series : [1, 1]
  const min = Math.min(...arr)
  const max = Math.max(...arr)
  const span = max - min || 1
  return arr
    .map((v, i) => {
      const x = (i / (arr.length - 1)) * w
      const y = h - 3 - ((v - min) / span) * (h - 6)
      return `${x.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')
}

function sparklineArea(series: number[] | undefined, w = 160, h = 28) {
  return `0,${h} ${sparklinePoints(series, w, h)} ${w},${h}`
}

function fmtTokens(n: number | undefined) {
  if (!n) return '0'
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(2) + 'M'
  if (n >= 1_000) return (n / 1_000).toFixed(1) + 'K'
  return String(n)
}

function fmtSec(ms: number | null | undefined) {
  if (ms == null) return '—'
  return (ms / 1000).toFixed(2) + 's'
}

let seq = 0
let timer: ReturnType<typeof setTimeout> | undefined
function schedulePoll(result: Overview) {
  clearTimeout(timer)
  if (result.pipeline.queued || result.pipeline.compiling || result.pipeline.parse_status_counts.pending)
    timer = setTimeout(() => load(true), 5000)
}

async function preview(ticket: number) {
  graphError.value = ''
  graphLoading.value = true
  try {
    const k = (await libraries()).find((k) => k.enable_graph)
    if (seq !== ticket) return
    if (k?.public_id !== base.value?.public_id || !k) network.value = undefined
    base.value = k
    if (k) {
      const result = await graphOverview(k.public_id, 24)
      if (seq === ticket) network.value = result
    }
  } catch (e) {
    if (seq === ticket) {
      network.value = undefined
      graphError.value = errorMessage(e)
    }
  } finally {
    if (seq === ticket) graphLoading.value = false
  }
}

async function load(quiet = false) {
  clearTimeout(timer)
  const ticket = ++seq
  loading.value = !quiet
  error.value = ''
  if (!quiet) {
    data.value = undefined
    network.value = undefined
    base.value = undefined
  }
  try {
    const result = await dashboard()
    if (ticket !== seq) return
    data.value = result
    if (!result.evaluations.some((e) => e.mode === mode.value))
      mode.value = result.evaluations.at(-1)?.mode || 'hybrid'
    schedulePoll(result)
    void preview(ticket)
  } catch (e) {
    if (ticket === seq) {
      error.value = errorMessage(e)
      data.value = undefined
    }
  } finally {
    if (ticket === seq) loading.value = false
  }
}

const reviewLink = computed(() => ({
  path: '/wiki',
  query: { kb: data.value?.review_kb_public_id || undefined, tab: 'reviews' },
}))

function pct(v: number) {
  return v > 0 && v < 0.001 ? '<0.1%' : (v * 100).toLocaleString('zh-CN', { maximumFractionDigits: 2 }) + '%'
}

function status(d: Overview['recent_documents'][number]) {
  if (d.parse_status === 'failed' || d.compile_status === 'failed') return '失败'
  if (!d.compile_status) return d.parse_status === 'pending' ? '待解析' : '待编译'
  return (
    ({ done: '已编译', pending: '排队中', running: '编译中', skipped: '已解析' } as Record<string, string>)[
      d.compile_status
    ] || d.compile_status
  )
}

onMounted(() => load())
onBeforeUnmount(() => {
  seq++
  clearTimeout(timer)
})
</script>

<template>
  <section class="page-shell overview-page">
    <header class="top-bar">
      <div class="top-bar-left">
        <h1>工作台总览</h1>
        <span class="top-subtitle">单 PostgreSQL 实时遥测 · 检索管道与知识资产监控</span>
      </div>
      <div class="top-bar-right">
        <span class="health-pill"><i />单库 PostgreSQL 运行中</span>
        <span v-if="data" class="context-count"
          ><FolderOpenIcon /> {{ data.assets.knowledge_bases }} 个知识库</span
        >
        <t-button variant="outline" :loading="loading" @click="load()">
          <template #icon><RefreshIcon /></template>刷新
        </t-button>
      </div>
    </header>

    <div class="overview-body">
      <div v-if="!data" class="observ-empty">
        <ControlPlatformIcon /><strong>{{ error ? '工作台读取失败' : '正在汇总系统遥测与知识资产…' }}</strong>
        <span v-if="error">{{ error }}</span>
        <button v-if="error" class="link" @click="load()">重新加载</button>
      </div>

      <div v-else class="dash-grid">
        <!-- Row 1: 5 Real Telemetry KPI Strip -->
        <section class="kpi-strip" aria-label="系统核心运行指标">
          <article class="kpi-tile kpi-blue">
            <div class="kpi-head">
              <span class="kpi-icon"><ChatIcon /></span>
              <div>
                <small>累计问答与评测</small>
                <strong>{{ (telemetry?.total_queries ?? 0).toLocaleString() }}</strong>
              </div>
            </div>
            <div class="kpi-sub">回答率 {{ answerRate }} · 安全拒答 {{ telemetry?.refused_queries ?? 0 }} 次</div>
            <div class="kpi-bar"><i :style="{ width: answerRatePct.toFixed(1) + '%' }" /></div>
          </article>

          <article class="kpi-tile kpi-violet">
            <div class="kpi-head">
              <span class="kpi-icon"><TimeIcon /></span>
              <div>
                <small>端到端平均耗时</small>
                <strong>{{ fmtSec(telemetry?.avg_latency_ms) }}</strong>
              </div>
            </div>
            <div class="kpi-sub">P95 {{ fmtSec(telemetry?.p95_latency_ms) }} · 含多跳核引</div>
            <svg viewBox="0 0 160 28" class="spark" preserveAspectRatio="none" aria-hidden="true">
              <polygon class="spark-area" :points="sparklineArea(telemetry?.latency_series)" />
              <polyline class="spark-line" :points="sparklinePoints(telemetry?.latency_series)" />
            </svg>
          </article>

          <article class="kpi-tile kpi-amber">
            <div class="kpi-head">
              <span class="kpi-icon"><BookOpenIcon /></span>
              <div>
                <small>累计 Token 消耗</small>
                <strong>{{ fmtTokens(telemetry?.total_tokens) }}</strong>
              </div>
            </div>
            <div class="kpi-sub">问答链路模型统计（不含嵌入与重排）</div>
            <svg viewBox="0 0 160 28" class="spark" preserveAspectRatio="none" aria-hidden="true">
              <polygon class="spark-area" :points="sparklineArea(telemetry?.token_series)" />
              <polyline class="spark-line" :points="sparklinePoints(telemetry?.token_series)" />
            </svg>
          </article>

          <article class="kpi-tile" :class="aclTileTone">
            <div class="kpi-head">
              <span class="kpi-icon"><SecuredIcon /></span>
              <div>
                <small>越权泄露实测</small>
                <strong>{{ aclLeakLabel }}</strong>
              </div>
            </div>
            <div class="kpi-sub">{{ aclSubLabel }}</div>
            <div class="kpi-bar"><i :style="{ width: aclBarWidth }" /></div>
          </article>

          <article class="kpi-tile kpi-cyan">
            <div class="kpi-head">
              <span class="kpi-icon"><LayersIcon /></span>
              <div>
                <small>已编译知识资产</small>
                <strong>{{ data.assets.documents }} 份</strong>
              </div>
            </div>
            <div class="kpi-sub">
              {{ data.assets.live_chunks.toLocaleString() }} 切片 · {{ data.assets.entities }} 实体 ·
              {{ data.assets.relations }} 关系
            </div>
            <div class="kpi-bar">
              <i :style="{ width: (data.assets.documents ? (data.pipeline.compiled / data.assets.documents) * 100 : 0) + '%' }" />
            </div>
          </article>
        </section>

        <!-- Row 2: RAG Pipeline Telemetry (4 cols) + Quality & Intents (2 cols) -->
        <article class="observ-card dash-pipeline">
          <header>
            <h2><ControlPlatformIcon />RAG 推理管道与四档策略实测</h2>
            <span class="pipeline-status">
              编译覆盖 {{ data.pipeline.compiled }}/{{ data.assets.documents }} · 6 节点全链路追踪
            </span>
          </header>

          <ol class="trace-flow" aria-label="RAG 六阶段执行节点">
            <li v-for="node in pipelineNodes" :key="node.node" :class="'node-' + node.tone">
              <div class="node-box">
                <span class="node-ic"><component :is="node.icon" /></span>
                <b>{{ node.label }}</b>
                <strong>{{ node.runs }}</strong>
                <small>{{ node.sub }}</small>
              </div>
            </li>
          </ol>

          <div class="mode-table">
            <div class="mode-head">
              <span>检索策略档位</span>
              <span>Recall@5 召回率</span>
              <span>运行次数</span>
              <span>平均耗时</span>
              <span>P95 耗时</span>
            </div>
            <div v-for="m in modeRows" :key="m.mode" class="mode-row" :class="{ highlight: m.mode === 'agentic' }">
              <span class="mode-name">{{ m.label }}</span>
              <span class="mode-bar-cell">
                <span class="mode-bar"><i :style="{ width: ((m.recall ?? 0) * 100).toFixed(1) + '%' }" /></span>
                <b>{{ m.recall == null ? '—' : pct(m.recall) }}</b>
              </span>
              <span class="mono">{{ m.runs }}</span>
              <span class="mono">{{ fmtSec(m.avg_latency_ms) }}</span>
              <span class="mono">{{ fmtSec(m.p95_latency_ms) }}</span>
            </div>
          </div>

          <div class="card-foot">
            <span>数据全部实时聚合自 PostgreSQL 查询轨迹与消融评测表</span>
            <RouterLink to="/eval">查看消融评测 ›</RouterLink>
          </div>
        </article>

        <article class="observ-card dash-quality">
          <header>
            <h2><ChartBarIcon />检索质量与意图</h2>
            <t-select
              v-if="quality"
              v-model="mode"
              size="small"
              class="quality-select"
              aria-label="评测策略"
              :options="strategies.filter((s) => data?.evaluations.some((e) => e.mode === s.value))"
            />
          </header>

          <div v-if="quality" class="quality-compact">
            <div class="quality-gauge" aria-label="综合质量分">
              <svg viewBox="0 0 104 104" class="gauge-svg">
                <circle class="gauge-track" cx="52" cy="52" r="42" />
                <circle
                  class="gauge-ring"
                  cx="52"
                  cy="52"
                  r="42"
                  :stroke-dasharray="ringCircumference"
                  :stroke-dashoffset="ringOffset"
                />
              </svg>
              <div class="gauge-center">
                <strong>{{ qualityScore == null ? '—' : qualityScore.toFixed(1) }}</strong>
                <span>综合分</span>
              </div>
            </div>
            <div class="quality-meters">
              <div v-for="i in indicators" :key="i.label" :class="'tone-' + i.tone">
                <div>
                  <span>{{ i.label }}</span>
                  <strong>{{ i.value == null ? '—' : i.label === 'MRR' ? i.value.toFixed(3) : pct(i.value) }}</strong>
                </div>
                <div class="meter"><i :style="{ width: (i.value ?? 0) * 100 + '%' }" /></div>
              </div>
            </div>
          </div>

          <div class="intent-block">
            <div class="sub-head">
              <span>真实提问意图分布</span>
              <small>{{ telemetry?.total_queries ?? 0 }} 次追踪</small>
            </div>
            <div v-for="it in intentRows" :key="it.intent" class="intent-row">
              <div class="intent-meta">
                <span>{{ it.label }}</span>
                <b>{{ it.count }} 次 ({{ it.pct }}%)</b>
              </div>
              <div class="intent-bar"><i :style="{ width: it.pct + '%' }" /></div>
            </div>
          </div>
        </article>

        <!-- Row 3: Audit Traces (2 cols) + Mini Graph (2 cols) + Recent Docs & Review (2 cols) -->
        <article class="observ-card dash-traces">
          <header>
            <h2><SecuredIcon />近期问答与拒答审计</h2>
            <RouterLink to="/chat" class="panel-action-link">前往问答 <ChevronRightIcon /></RouterLink>
          </header>
          <div class="trace-list">
            <div v-for="tr in telemetry?.recent_traces ?? []" :key="tr.public_id" class="trace-item">
              <span class="trace-badge" :class="tr.refused ? 'is-refused' : 'is-ok'">
                <ErrorCircleIcon v-if="tr.refused" />
                <CheckCircleIcon v-else />
              </span>
              <div class="trace-main">
                <b :title="tr.query_text">{{ tr.query_text }}</b>
                <small>
                  {{ modeLabels[tr.mode] || tr.mode }} · {{ fmtSec(tr.latency_ms) }} ·
                  {{ tr.refused ? '证据不足 / 越权拒答' : `${tr.citation_count} 处原文引用` }}
                </small>
              </div>
              <em :class="tr.refused ? 'tag-warn' : 'tag-ok'">{{ tr.refused ? '已拒答' : '已核引' }}</em>
            </div>
          </div>
        </article>

        <article class="observ-card dash-graph">
          <header>
            <h2><RelationIcon />单库知识图谱预览</h2>
            <RouterLink :to="{ path: '/graph', query: { kb: base?.public_id } }" class="panel-action-link">
              全屏图谱 <ChevronRightIcon />
            </RouterLink>
          </header>
          <RouterLink
            v-if="network?.nodes.length"
            class="mini-stage"
            :to="{ path: '/graph', query: { kb: base?.public_id } }"
            :aria-label="'打开' + base?.name + '知识图谱'"
            ><MiniGraph :graph="network" mini
          /></RouterLink>
          <div v-else class="observ-empty">
            <RelationIcon /><strong>{{ graphLoading ? '正在读取关系…' : graphError ? '图谱读取失败' : '暂无可见关系' }}</strong>
            <button v-if="graphError" class="link" @click="preview(seq)">重试</button>
          </div>
          <div v-if="base" class="card-foot">
            <span>{{ base.name }}</span>
            <span v-if="network">预览 {{ network.nodes.length }} 节点 · {{ network.edges.length }} 条边</span>
          </div>
        </article>

        <article class="observ-card dash-docs">
          <header>
            <h2><FileIcon />文档编译与待审批</h2>
            <RouterLink class="review-chip" :to="reviewLink">
              待审批 {{ data.assets.pending_proposals }} 项 <ChevronRightIcon />
            </RouterLink>
          </header>
          <div v-if="!data.recent_documents.length" class="observ-empty">
            <FileIcon /><strong>暂无文档</strong>
            <RouterLink class="link" to="/kbs">前往知识库上传文档</RouterLink>
          </div>
          <RouterLink
            v-for="doc in data.recent_documents.slice(0, 5)"
            :key="doc.public_id"
            class="recent-row"
            :to="'/kbs/' + doc.kb_public_id + '/documents'"
          >
            <i :class="'ext-' + doc.file_ext.toLowerCase()">{{ doc.file_ext.toUpperCase() }}</i>
            <span><b :title="doc.title">{{ doc.title }}</b><small>{{ doc.kb_name }}</small></span>
            <em>{{ status(doc) }}</em>
          </RouterLink>
        </article>
      </div>
    </div>
  </section>
</template>
