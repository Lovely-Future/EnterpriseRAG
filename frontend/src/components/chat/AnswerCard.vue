<script setup lang="ts">
import { computed, ref, onBeforeUnmount } from 'vue'
import { CheckIcon, ChevronDownIcon, ChevronRightIcon, CopyIcon, LayersIcon } from 'tdesign-icons-vue-next'
import { liveTrace, modeName, renderAnswerHtml, renderChunkHtml, type Answer, type Citation } from './chat'

const props = defineProps<{
  result: Answer
  focused?: boolean
  activeRefNo?: number
}>()
const emit = defineEmits<{
  source: [citation: Citation]
  invalid: [message: string]
  inspect: []
}>()

const expanded = ref(false),
  checked = ref(false),
  copied = ref(false)
let controller: AbortController | undefined,
  copyTimer: ReturnType<typeof setTimeout> | undefined

onBeforeUnmount(() => {
  controller?.abort()
  if (copyTimer) clearTimeout(copyTimer)
})

async function copyAnswer() {
  const text = props.result.answer.trim()
  if (!text) return
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text)
    else {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      document.body.removeChild(ta)
    }
    copied.value = true
    if (copyTimer) clearTimeout(copyTimer)
    copyTimer = setTimeout(() => {
      copied.value = false
    }, 1800)
  } catch {
    copied.value = false
  }
}

const html = computed(() =>
  renderAnswerHtml(props.result.answer, props.result.citations, props.result.complete, props.activeRefNo),
)

function onBodyClick(e: MouseEvent) {
  if (!props.result.complete) return
  const target = e.target as HTMLElement | null
  const btn = target?.closest('button.cite') as HTMLButtonElement | null
  if (!btn) return
  const refNo = Number(btn.dataset.ref)
  const citation = props.result.citations.find((c) => c.ref_no === refNo)
  if (citation) emit('source', citation)
}

const latencyLabel = computed(() => {
  const ms = props.result.latency_ms
  if (ms == null) return ''
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${ms}ms`
})

const intents: Record<string, string> = {
  simple_fact: '简单事实',
  multi_hop: '多跳关系',
  global_wiki: '综合归纳',
  out_of_scope: '超出范围',
}
const nodes: Record<string, string> = {
  pre_acl: '权限检查',
  route: '意图路由',
  retrieve: '检索',
  grade: '证据评分',
  rewrite: '查询改写',
  generate: '生成',
  cite_check: '句级验引',
}
const sourceLabels: Record<string, string> = {
  vector: '向量',
  fts: '全文',
  graph: '图谱',
  wiki: '百科',
}
const routeSources = computed(() => {
  const fromSteps = props.result.route_path
    .flatMap((s) => (Array.isArray(s.sources) ? (s.sources as string[]) : []))
  const list = fromSteps.length ? fromSteps : props.result.sources
  return [...new Set(list)].map((k) => sourceLabels[k] || k)
})
const hasGraphOrWiki = computed(() =>
  routeSources.value.includes('图谱') || routeSources.value.includes('百科'),
)

function stepTone(node: string): string {
  if (node === 'pre_acl') return 'acl'
  if (node === 'rewrite') return 'rewrite'
  if (node === 'cite_check') return 'verify'
  if (node === 'retrieve' && hasGraphOrWiki.value) return 'deep'
  return ''
}

async function toggle() {
  controller?.abort()
  expanded.value = !expanded.value
  checked.value = false
  if (!expanded.value) return
  const request = new AbortController()
  controller = request
  try {
    await liveTrace(props.result.trace_id, request.signal)
    if (!request.signal.aborted) checked.value = true
  } catch (e) {
    if (!request.signal.aborted) emit('invalid', e instanceof Error ? e.message : '轨迹不可读取')
  }
}
</script>
<template>
  <article class="answer-card" :class="{ focused }">
    <header class="answer-head">
      <span
        class="lamp"
        :class="{ waiting: !result.complete, refused: result.complete && result.refused }"
      ></span>
      <strong class="mode-title">{{ modeName(result.mode) }}</strong>
      <span v-if="result.refused" class="refusal">证据不足 · 已拒答</span>
      <div class="head-metrics">
        <span v-if="latencyLabel" class="metric-pill">{{ latencyLabel }}</span>
        <button
          v-if="result.chunks.length"
          type="button"
          class="evidence-pill"
          :class="{ active: focused }"
          @click="emit('inspect')"
        >
          <LayersIcon />
          证据 {{ result.chunks.length }} · 引用 {{ result.citations.length }}
        </button>
      </div>
      <button
        v-if="result.complete && result.answer"
        type="button"
        class="copy-btn"
        :class="{ copied }"
        :aria-label="copied ? '已复制回答' : '复制回答'"
        @click="copyAnswer"
      >
        <component :is="copied ? CheckIcon : CopyIcon" />
        {{ copied ? '已复制' : '复制' }}
      </button>
    </header>
    <div
      v-if="result.answer"
      class="answer-body"
      :data-active-ref="activeRefNo || ''"
      v-html="html"
      @click="onBodyClick"
    ></div>
    <p v-else class="pending" role="status">
      {{ result.sources.length ? '正在检索 · ' + result.sources.join(' / ') : '正在等待回答…' }}
    </p>
    <template v-if="result.complete">
      <div v-if="result.route_path.length" class="route-strip" aria-label="执行轨迹摘要">
        <div class="route-strip-meta">
          <span class="route-count">{{ result.route_path.length }} 节点轨迹</span>
          <span v-if="result.intent" class="route-intent">{{ intents[result.intent] || result.intent }}</span>
          <span v-for="src in routeSources" :key="src" class="route-src">{{ src }}</span>
        </div>
        <ol class="route-mini-path">
          <li v-for="(step, i) in result.route_path" :key="i">
            <span :class="stepTone(String(step.node))">{{ nodes[String(step.node)] || step.node }}</span>
          </li>
        </ol>
      </div>
      <button class="trace-toggle" :aria-expanded="expanded" @click="toggle">
        <component :is="expanded ? ChevronDownIcon : ChevronRightIcon" />
        检索透视
      </button>
      <section v-if="expanded" class="trace">
        <p v-if="!checked" role="status">正在读取轨迹…</p>
        <template v-else>
          <dl>
            <div>
              <dt>意图</dt>
              <dd>{{ intents[result.intent || ''] || result.intent }}</dd>
            </div>
            <div>
              <dt>耗时</dt>
              <dd>{{ result.latency_ms }} ms</dd>
            </div>
            <div>
              <dt>Token（输入 / 输出）</dt>
              <dd>{{ result.prompt_tokens }} / {{ result.completion_tokens }}</dd>
            </div>
            <div>
              <dt>回答状态</dt>
              <dd>{{ result.refused ? '已拒答' : '已回答' }}</dd>
            </div>
          </dl>
          <h3>路由路径</h3>
          <ol class="trace-path">
            <li v-for="(step, i) in result.route_path" :key="i">
              <span :class="stepTone(String(step.node))">{{ nodes[String(step.node)] || step.node }}</span>
            </li>
          </ol>
          <h3>水合片段 · {{ result.chunks.length }}</h3>
          <div v-for="chunk in result.chunks" :key="chunk.chunk_id" class="excerpt">
            <b>[{{ chunk.ref_no }}] {{ chunk.doc_title }}</b>
            <small>{{ chunk.heading_path }}</small>
            <div class="excerpt-md" v-html="renderChunkHtml(chunk.content)"></div>
          </div>
          <p v-if="!result.chunks.length">本次没有命中原文。</p>
        </template>
      </section>
    </template>
  </article>
</template>
<style scoped>
.answer-card {
  min-width: 0;
  align-self: start;
  padding: 18px 20px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 12px;
  box-shadow: var(--shadow-xs);
  transition: border-color 0.16s ease;
}
.answer-card.focused {
  border-color: color-mix(in srgb, var(--emerald) 36%, var(--line));
}
.answer-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.mode-title {
  font-size: 13.5px;
  font-weight: 650;
  color: var(--ink);
}
.head-metrics {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.metric-pill,
.evidence-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 550;
  border: 1px solid var(--line);
  background: var(--quiet);
  color: var(--secondary);
}
.evidence-pill {
  cursor: pointer;
  transition: border-color 0.14s, color 0.14s, background 0.14s;
}
.evidence-pill:hover,
.evidence-pill.active {
  border-color: color-mix(in srgb, var(--emerald) 45%, transparent);
  background: var(--emerald-soft);
  color: var(--emerald);
}
.trace-toggle,
.trace-path {
  display: flex;
  align-items: center;
  gap: 8px;
}
.lamp {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--emerald);
  flex: none;
}
.lamp.waiting,
.lamp.refused {
  background: var(--amber);
}
.refusal {
  font-size: 11.5px;
  font-weight: 550;
  color: var(--amber);
  background: var(--amber-soft);
  border: 1px solid color-mix(in srgb, var(--amber) 35%, transparent);
  border-radius: 999px;
  padding: 1px 8px;
}
.copy-btn {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--secondary);
  font-size: 12px;
  cursor: pointer;
  transition: color 0.14s, background 0.14s, border-color 0.14s;
}
.copy-btn:hover {
  color: var(--ink);
  background: var(--raised);
  border-color: var(--line);
}
.copy-btn.copied {
  color: var(--emerald);
}
.pending,
.trace small,
dt {
  color: var(--secondary);
  font-size: 12px;
}
.pending {
  margin-top: 12px;
}
.answer-body {
  margin: 12px 0 4px;
  line-height: 1.8;
  font-size: 14px;
  color: var(--ink);
  overflow-wrap: anywhere;
}
.answer-body :deep(p) {
  margin: 0 0 10px;
}
.answer-body :deep(p:last-child) {
  margin-bottom: 0;
}
.answer-body :deep(ul),
.answer-body :deep(ol) {
  margin: 6px 0 10px;
  padding-left: 20px;
}
.answer-body :deep(li) {
  margin: 4px 0;
}
.answer-body :deep(h1),
.answer-body :deep(h2),
.answer-body :deep(h3),
.answer-body :deep(h4) {
  font-size: 14.5px;
  font-weight: 650;
  margin: 12px 0 6px;
  color: var(--ink);
}
.answer-body :deep(code) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--raised);
  border: 1px solid var(--line);
}
.answer-body :deep(pre) {
  margin: 8px 0 10px;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--quiet);
  border: 1px solid var(--line);
  overflow-x: auto;
}
.answer-body :deep(pre code) {
  padding: 0;
  border: 0;
  background: transparent;
}
.answer-body :deep(table) {
  width: 100%;
  border-collapse: collapse;
  margin: 8px 0 10px;
  font-size: 13px;
}
.answer-body :deep(th),
.answer-body :deep(td) {
  padding: 6px 10px;
  border: 1px solid var(--line);
  text-align: left;
}
.answer-body :deep(th) {
  background: var(--quiet);
  font-weight: 600;
}
.answer-body :deep(.cite) {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin: 0 2px;
  padding: 0 6px;
  min-height: 19px;
  border-radius: 5px;
  border: 1px solid color-mix(in srgb, var(--emerald) 42%, transparent);
  background: var(--emerald-soft);
  color: var(--emerald);
  font-size: 11.5px;
  font-weight: 650;
  line-height: 1.35;
  vertical-align: baseline;
  cursor: pointer;
  transition: background 0.14s, border-color 0.14s, transform 0.12s;
}
.answer-body :deep(.cite:hover),
.answer-body :deep(.cite.active) {
  border-color: var(--emerald);
  background: color-mix(in srgb, var(--emerald) 24%, var(--surface));
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--emerald) 22%, transparent);
}
.answer-body :deep(.cite-plain) {
  font-size: 12px;
  color: var(--muted);
  margin: 0 1px;
}
.route-strip {
  margin-top: 12px;
  padding: 9px 11px;
  border-radius: 9px;
  background: var(--quiet);
  border: 1px solid var(--line-subtle);
  display: grid;
  gap: 7px;
}
.route-strip-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  font-size: 11px;
}
.route-count {
  font-weight: 650;
  color: var(--ink);
}
.route-intent {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}
.route-src {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--secondary);
  font-weight: 550;
}
.route-mini-path {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  list-style: none;
  margin: 0;
  padding: 0;
  font-size: 11.5px;
}
.route-mini-path li {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.route-mini-path li::after {
  content: '→';
  color: var(--muted);
  font-size: 10.5px;
}
.route-mini-path li:last-child::after {
  content: none;
}
.route-mini-path li span,
.trace-path li span {
  padding: 2px 7px;
  border-radius: 5px;
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--ink);
  font-weight: 550;
}
.route-mini-path li span.acl,
.trace-path li span.acl {
  background: var(--indigo-soft);
  border-color: color-mix(in srgb, var(--indigo) 38%, transparent);
  color: var(--indigo);
}
.route-mini-path li span.deep,
.trace-path li span.deep {
  background: var(--accent-soft);
  border-color: color-mix(in srgb, var(--accent) 38%, transparent);
  color: var(--accent);
}
.route-mini-path li span.rewrite,
.trace-path li span.rewrite {
  background: var(--amber-soft);
  border-color: color-mix(in srgb, var(--amber) 42%, transparent);
  color: var(--amber);
}
.route-mini-path li span.verify,
.trace-path li span.verify {
  background: var(--emerald-soft);
  border-color: color-mix(in srgb, var(--emerald) 42%, transparent);
  color: var(--emerald);
}
.excerpt-md {
  color: var(--secondary);
  font-size: 12.5px;
  line-height: 1.65;
  margin-top: 5px;
  overflow-x: auto;
  overflow-wrap: anywhere;
}
.excerpt-md :deep(p) {
  margin: 0 0 6px;
}
.excerpt-md :deep(p:last-child) {
  margin-bottom: 0;
}
.excerpt-md :deep(table) {
  width: 100%;
  border-collapse: collapse;
  margin: 4px 0;
  font-size: 12px;
  background: var(--surface);
}
.excerpt-md :deep(th),
.excerpt-md :deep(td) {
  padding: 5px 8px;
  border: 1px solid var(--line);
  text-align: left;
}
.excerpt-md :deep(th) {
  background: var(--quiet);
  font-weight: 600;
  color: var(--ink);
}
.trace-toggle {
  border: 0;
  background: transparent;
  border-top: 1px solid var(--line-subtle);
  padding: 10px 0 0;
  width: 100%;
  color: var(--secondary);
  margin-top: 10px;
  font-size: 12.5px;
}
.trace-toggle:hover {
  color: var(--ink);
}
.trace {
  padding: 12px 0 0;
}
.trace dl {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin: 0;
}
.trace dl > div {
  background: var(--quiet);
  border: 1px solid var(--line-subtle);
  border-radius: 8px;
  padding: 10px 12px;
  display: grid;
  gap: 4px;
}
.trace dd {
  margin: 0;
  font-size: 13.5px;
  font-weight: 650;
  color: var(--ink);
}
.trace h3 {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--secondary);
  margin: 14px 0 8px;
}
.trace-path {
  list-style: none;
  padding: 0;
  margin: 0;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
}
.trace-path li {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.trace-path li::after {
  content: '→';
  color: var(--muted);
}
.trace-path li:last-child::after {
  content: none;
}
.trace-path li span {
  padding: 2px 8px;
  border-radius: 6px;
  background: var(--quiet);
  border: 1px solid var(--line);
  color: var(--ink);
  font-weight: 500;
}
@media (max-width: 640px) {
  .trace dl {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
.excerpt {
  padding: 10px;
  background: var(--canvas);
  border-radius: 6px;
  margin-top: 6px;
}
.excerpt small {
  display: block;
}
.excerpt p {
  color: var(--secondary);
  font-size: 13px;
  margin-top: 4px;
}
</style>
