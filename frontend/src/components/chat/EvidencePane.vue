<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, reactive, ref, shallowRef, watch } from 'vue'
import {
  ChevronLeftIcon,
  CloseIcon,
  FileIcon,
  FullscreenIcon,
  LayersIcon,
  SearchIcon,
} from 'tdesign-icons-vue-next'
import {
  api,
  ChatHttpError,
  formatChunkLocation,
  hasMarkdownTable,
  liveTrace,
  modeName,
  renderChunkHtml,
  type Answer,
  type Chunk,
  type Citation,
} from './chat'

const PdfPage = defineAsyncComponent(() => import('../pdf/PdfPage.vue'))

const props = defineProps<{
  question?: string
  answers: Answer[]
  answerIndex: number
  docTotal: number
  activeCite?: { traceId: string; refNo: number }
  inlineSource?: { answer: Answer; citation: Citation }
  closable?: boolean
}>()

const emit = defineEmits<{
  'update:answerIndex': [index: number]
  openSource: [payload: { answer: Answer; citation: Citation }]
  expandSource: [payload: { answer: Answer; citation: Citation }]
  clearSource: []
  invalid: [payload: { traceId: string; message: string }]
  close: []
}>()

const expandedMap = reactive<Record<string, boolean>>({})
const checkingKey = ref('')
const listEl = ref<HTMLElement>()
let expandController: AbortController | undefined
let sourceController: AbortController | undefined

const sourceLoading = ref(false)
const sourceError = ref('')
const confirmedSource = ref<Citation>()
const pdfBytes = shallowRef<Uint8Array<ArrayBuffer>>()

onBeforeUnmount(() => {
  expandController?.abort()
  sourceController?.abort()
})

const current = computed(() => props.answers[props.answerIndex] ?? props.answers[0])
const viewingSource = computed(() => !!props.inlineSource)

const statusLabel = computed(() => {
  if (viewingSource.value) return '原文定位'
  if (!current.value) return '待检索'
  if (!current.value.complete) return '检索中'
  if (current.value.refused) return '已拒答'
  return `命中 ${current.value.chunks.length} 条`
})

interface EvidenceItem {
  chunk: Chunk
  citation?: Citation
  ext: string
  locLabel: string
  scoreLabel: string
  isTable: boolean
  html: string
}

function formatScore(score: number): string {
  if (!score || score <= 0) return ''
  if (score >= 0.1 && score <= 1) return `${Math.round(score * 100)}%`
  if (score < 0.1) return `RRF ${score.toFixed(3)}`
  return score.toFixed(2)
}

const items = computed<EvidenceItem[]>(() => {
  const ans = current.value
  if (!ans?.chunks.length) return []
  const citeByChunk = new Map<number, Citation>()
  for (const c of ans.citations) {
    if (!citeByChunk.has(c.chunk_id)) citeByChunk.set(c.chunk_id, c)
  }
  const mapped = ans.chunks.map((chunk) => {
    const loc = formatChunkLocation(chunk.loc_meta as Record<string, unknown>)
    return {
      chunk,
      citation: citeByChunk.get(chunk.chunk_id),
      ext: loc.ext,
      locLabel: loc.label,
      scoreLabel: formatScore(chunk.score),
      isTable: hasMarkdownTable(chunk.content),
      html: renderChunkHtml(chunk.content),
    }
  })
  return mapped.sort((a, b) => Number(!!b.citation) - Number(!!a.citation))
})

const sourceChunk = computed(() => {
  const s = props.inlineSource
  if (!s) return undefined
  return s.answer.chunks.find((c) => c.chunk_id === s.citation.chunk_id)
})

const sourceMeta = computed(() => {
  const loc = (confirmedSource.value?.loc_meta ?? props.inlineSource?.citation.loc_meta) as
    | Record<string, unknown>
    | undefined
  return formatChunkLocation(loc)
})

const sourceHtml = computed(() => renderChunkHtml(sourceChunk.value?.content || ''))

async function loadInlineSource(target?: { answer: Answer; citation: Citation }) {
  sourceController?.abort()
  confirmedSource.value = undefined
  pdfBytes.value = undefined
  sourceError.value = ''
  if (!target) {
    sourceLoading.value = false
    return
  }
  const ctrl = new AbortController()
  sourceController = ctrl
  sourceLoading.value = true
  try {
    const resolve = async () => {
      const trace = await liveTrace(target.answer.trace_id, ctrl.signal)
      const match = trace.citations_json.find(
        (r) =>
          r.ref_no === target.citation.ref_no &&
          r.chunk_id === target.citation.chunk_id &&
          r.doc_public_id === target.citation.doc_public_id,
      )
      if (!match) throw new Error('引用已失效，请重新提问')
      return match
    }
    const confirmed = await resolve()
    if (confirmed.loc_meta.type === 'pdf') {
      const res = await api(
        '/documents/' + encodeURIComponent(confirmed.doc_public_id) + '/file',
        ctrl.signal,
      )
      if (!res.headers.get('content-type')?.includes('application/pdf'))
        throw new Error('当前文档已不是 PDF')
      const data = new Uint8Array(await res.arrayBuffer())
      const fresh = await resolve()
      if (JSON.stringify(fresh.loc_meta) !== JSON.stringify(confirmed.loc_meta))
        throw new Error('读取期间原文位置发生变化，请重新打开引用')
      if (!ctrl.signal.aborted) pdfBytes.value = data
    }
    if (!ctrl.signal.aborted) confirmedSource.value = confirmed
  } catch (e) {
    if (ctrl.signal.aborted) return
    pdfBytes.value = undefined
    const msg = e instanceof Error ? e.message : '原文无法读取'
    sourceError.value = msg
    if (e instanceof ChatHttpError && [401, 403, 404, 410].includes(e.status)) {
      emit('invalid', { traceId: target.answer.trace_id, message: msg })
    }
  } finally {
    if (!ctrl.signal.aborted) sourceLoading.value = false
  }
}

watch(
  () =>
    props.inlineSource
      ? `${props.inlineSource.answer.trace_id}:${props.inlineSource.citation.ref_no}:${props.inlineSource.citation.chunk_id}`
      : '',
  () => {
    void loadInlineSource(props.inlineSource)
  },
  { immediate: true },
)

watch(
  () => [props.activeCite?.traceId, props.activeCite?.refNo, current.value?.trace_id] as const,
  ([traceId, refNo, curTrace]) => {
    if (!refNo || !traceId || traceId !== curTrace || !listEl.value || viewingSource.value) return
    const card = listEl.value.querySelector(`[data-cite-ref="${refNo}"]`) as HTMLElement | null
    card?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  },
)

function itemKey(chunkId: number): string {
  return `${current.value?.trace_id || 'live'}:${chunkId}`
}

function canExpandSnippet(content: string): boolean {
  return content.length > 90 || content.split(/\r?\n/).length > 3
}

async function toggleExpand(chunkId: number) {
  const key = itemKey(chunkId)
  if (expandedMap[key]) {
    expandedMap[key] = false
    return
  }
  const ans = current.value
  if (ans?.complete && ans.trace_id) {
    expandController?.abort()
    const ctrl = new AbortController()
    expandController = ctrl
    checkingKey.value = key
    try {
      await liveTrace(ans.trace_id, ctrl.signal)
      if (!ctrl.signal.aborted) expandedMap[key] = true
    } catch (e) {
      if (ctrl.signal.aborted) return
      if (e instanceof ChatHttpError && [401, 403, 404, 410].includes(e.status)) {
        emit('invalid', { traceId: ans.trace_id, message: '引用源文档已变更或权限已调整，历史回答已清除' })
      }
    } finally {
      if (checkingKey.value === key) checkingKey.value = ''
    }
    return
  }
  expandedMap[key] = true
}
</script>
<template>
  <aside class="evidence-pane" :class="{ 'source-mode': viewingSource }" aria-label="证据工作区">
    <header class="evidence-head">
      <div class="evidence-title-row">
        <div>
          <h2>{{ viewingSource ? '原文坐标定位' : '证据工作区' }}</h2>
          <small v-if="viewingSource && sourceChunk" :title="sourceChunk.doc_title">
            [{{ inlineSource?.citation.ref_no }}] {{ sourceChunk.doc_title }}
          </small>
          <small v-else-if="question" :title="question">{{ question }}</small>
          <small v-else>水合原文与句级溯源核验</small>
        </div>
        <div class="head-right">
          <span
            class="status-chip"
            :class="{
              live: !viewingSource && current && !current.complete,
              ready: viewingSource || (current?.complete && !current?.refused),
              refused: !viewingSource && current?.complete && current?.refused,
            }"
          >
            {{ statusLabel }}
          </span>
          <button
            v-if="closable"
            type="button"
            class="close-btn"
            aria-label="关闭证据工作区"
            @click="emit('close')"
          >
            <CloseIcon />
          </button>
        </div>
      </div>

      <div v-if="viewingSource && inlineSource" class="source-bar">
        <button type="button" class="source-back" @click="emit('clearSource')">
          <ChevronLeftIcon />返回切片列表
        </button>
        <span class="ext-badge" :class="'ext-' + sourceMeta.ext.toLowerCase()">
          {{ sourceMeta.ext }}
        </span>
        <span class="source-loc-pill">{{ sourceMeta.label }}</span>
        <button
          type="button"
          class="source-expand"
          aria-label="在宽抽屉中放大查看"
          @click="emit('expandSource', inlineSource)"
        >
          <FullscreenIcon />大屏
        </button>
      </div>

      <template v-else>
        <div v-if="answers.length > 1" class="mode-tabs" role="tablist" aria-label="切换回答证据源">
          <button
            v-for="(ans, idx) in answers"
            :key="ans.mode"
            type="button"
            role="tab"
            :aria-selected="answerIndex === idx"
            :class="{ active: answerIndex === idx }"
            @click="emit('update:answerIndex', idx)"
          >
            {{ modeName(ans.mode) }}
            <span>{{ ans.chunks.length }}</span>
          </button>
        </div>
        <div class="evidence-funnel">
          <div>
            <span>范围文档</span>
            <strong>{{ docTotal }}<small> 篇</small></strong>
          </div>
          <div>
            <span>水合切片</span>
            <strong>{{ current?.chunks.length ?? 0 }}<small> 条</small></strong>
          </div>
          <div>
            <span>有效引用</span>
            <strong>{{ current?.citations.length ?? 0 }}<small> 处</small></strong>
          </div>
        </div>
      </template>
    </header>

    <div v-if="viewingSource" class="inline-source-body">
      <p v-if="sourceError" class="source-alert" role="alert">{{ sourceError }}</p>
      <p v-else-if="sourceLoading || !confirmedSource" class="source-status" role="status">
        正在核对活体权限并定位原文坐标…
      </p>
      <template v-else>
        <div class="source-caption">
          <span class="cite-badge">引用 [{{ confirmedSource.ref_no }}]</span>
          <strong>{{ sourceChunk?.doc_title || '原始文档' }}</strong>
          <small v-if="sourceChunk?.heading_path">{{ sourceChunk.heading_path }}</small>
        </div>
        <PdfPage
          v-if="confirmedSource.loc_meta.type === 'pdf' && pdfBytes"
          :bytes="pdfBytes"
          :location="confirmedSource.loc_meta"
        />
        <div v-else class="source-md-card" v-html="sourceHtml"></div>
      </template>
    </div>

    <div v-else ref="listEl" class="evidence-list">
      <div v-if="!current" class="evidence-empty">
        <span class="empty-ring"><SearchIcon /></span>
        <strong>等待一次知识检索</strong>
        <p>提问或点击左侧示例问题后，这里将实时展示召回的水合原文切片、相关度得分与页行定位。</p>
      </div>
      <div v-else-if="!items.length" class="evidence-empty">
        <span class="empty-ring" :class="{ refused: current.refused }"><LayersIcon /></span>
        <strong>
          {{
            current.complete
              ? '本次未检索到可引用证据'
              : '正在召回与水合原文…'
          }}
        </strong>
        <p>
          {{
            current.complete
              ? '当前授权范围内的知识库中没有满足阈值的活跃原文切片，系统已按有界策略拒答。'
              : '正在执行权限门禁校验、多路召回与原始切片水合。'
          }}
        </p>
      </div>
      <template v-else>
        <article
          v-for="item in items"
          :key="item.chunk.chunk_id"
          class="evidence-card"
          :class="{
            cited: !!item.citation,
            highlighted:
              !!item.citation &&
              activeCite?.traceId === current.trace_id &&
              activeCite?.refNo === item.citation.ref_no,
          }"
          :data-cite-ref="item.citation?.ref_no || undefined"
        >
          <div class="card-top">
            <span v-if="item.citation" class="cite-badge">
              引用 [{{ item.citation.ref_no }}]
            </span>
            <span v-else class="candidate-badge">
              候选 #{{ item.chunk.ref_no }}
            </span>
            <span class="ext-badge" :class="'ext-' + item.ext.toLowerCase()">
              {{ item.ext }}
            </span>
            <span v-if="item.scoreLabel" class="score-label">{{ item.scoreLabel }}</span>
          </div>
          <h3 class="doc-title" :title="item.chunk.doc_title">
            <FileIcon />
            <span>{{ item.chunk.doc_title }}</span>
          </h3>
          <p class="doc-loc">
            {{ item.locLabel }}{{ item.chunk.heading_path ? ' · ' + item.chunk.heading_path : '' }}
          </p>
          <div
            class="snippet-md"
            :class="{
              expanded: expandedMap[itemKey(item.chunk.chunk_id)],
              tabular: item.isTable,
            }"
            v-html="item.html"
          ></div>
          <footer class="card-actions">
            <button
              v-if="canExpandSnippet(item.chunk.content)"
              type="button"
              class="text-btn"
              :disabled="checkingKey === itemKey(item.chunk.chunk_id)"
              @click="toggleExpand(item.chunk.chunk_id)"
            >
              {{
                checkingKey === itemKey(item.chunk.chunk_id)
                  ? '核验中…'
                  : expandedMap[itemKey(item.chunk.chunk_id)]
                    ? '收起摘录'
                    : '展开全文'
              }}
            </button>
            <button
              v-if="item.citation && current.complete"
              type="button"
              class="verify-btn"
              @click="emit('openSource', { answer: current, citation: item.citation })"
            >
              {{ item.ext === 'PDF' ? '定位 PDF 高亮 ↗' : '核对原文 ↗' }}
            </button>
          </footer>
        </article>
      </template>
    </div>
  </aside>
</template>
<style scoped>
.evidence-pane {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  background: var(--rail);
  border-left: 1px solid var(--line);
}
.evidence-head {
  padding: 14px 16px 12px;
  border-bottom: 1px solid var(--line);
  background: var(--surface);
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
  gap: 10px;
  flex-shrink: 0;
}
.evidence-title-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}
.evidence-title-row > div:first-child {
  min-width: 0;
  flex: 1;
}
.evidence-title-row h2 {
  font-size: 14px;
  font-weight: 650;
  color: var(--ink);
}
.evidence-title-row small {
  display: block;
  margin-top: 2px;
  font-size: 11.5px;
  color: var(--muted);
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.head-right {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: none;
}
.status-chip {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--raised);
  border: 1px solid var(--line);
  color: var(--secondary);
}
.status-chip.ready {
  background: var(--emerald-soft);
  border-color: color-mix(in srgb, var(--emerald) 38%, transparent);
  color: var(--emerald);
}
.status-chip.live,
.status-chip.refused {
  background: var(--amber-soft);
  border-color: color-mix(in srgb, var(--amber) 38%, transparent);
  color: var(--amber);
}
.close-btn {
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--secondary);
}
.close-btn:hover {
  background: var(--raised);
  color: var(--ink);
}
.source-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.source-back,
.source-expand {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 3px 8px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--quiet);
  color: var(--ink);
  font-size: 12px;
  font-weight: 550;
  cursor: pointer;
}
.source-back:hover,
.source-expand:hover {
  border-color: var(--emerald);
  color: var(--emerald);
}
.source-expand {
  margin-left: auto;
}
.source-loc-pill {
  font-size: 11.5px;
  color: var(--secondary);
  font-weight: 550;
}
.inline-source-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px 14px 20px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.source-caption {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--surface);
  border: 1px solid var(--line);
}
.source-caption strong {
  font-size: 13px;
  font-weight: 650;
  color: var(--ink);
}
.source-caption small {
  width: 100%;
  font-size: 11.5px;
  color: var(--muted);
}
.source-status {
  padding: 18px 12px;
  font-size: 12.5px;
  color: var(--secondary);
  text-align: center;
}
.source-alert {
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--rose-soft);
  color: var(--rose);
  font-size: 12.5px;
}
.source-md-card {
  padding: 14px;
  border-radius: 10px;
  background: var(--quiet);
  border: 1px solid var(--line);
  font-size: 13px;
  line-height: 1.7;
  color: var(--ink);
  overflow-x: auto;
}
.mode-tabs {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 4px;
  padding: 3px;
  border-radius: 8px;
  background: var(--raised);
}
.mode-tabs button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  padding: 5px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--secondary);
  font-size: 11.5px;
  font-weight: 550;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.mode-tabs button.active {
  background: var(--surface);
  color: var(--ink);
  font-weight: 650;
  box-shadow: var(--shadow-xs);
}
.mode-tabs button span {
  font-size: 10.5px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--quiet);
  color: var(--muted);
}
.evidence-funnel {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
}
.evidence-funnel > div {
  padding: 7px 9px;
  border-radius: 8px;
  background: var(--quiet);
  border: 1px solid var(--line-subtle);
}
.evidence-funnel span {
  display: block;
  font-size: 11px;
  color: var(--muted);
}
.evidence-funnel strong {
  display: block;
  margin-top: 2px;
  font-size: 15px;
  font-weight: 650;
  color: var(--ink);
}
.evidence-funnel small {
  font-size: 11px;
  font-weight: 500;
  color: var(--muted);
}
.evidence-list {
  flex: 1;
  min-height: 0;
  min-width: 0;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 12px 14px 20px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.evidence-empty {
  margin: auto 0;
  padding: 28px 14px;
  text-align: center;
  display: grid;
  justify-items: center;
  gap: 8px;
}
.empty-ring {
  width: 42px;
  height: 42px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--emerald);
  font-size: 18px;
}
.empty-ring.refused {
  color: var(--amber);
  border-color: color-mix(in srgb, var(--amber) 45%, var(--line));
  background: var(--amber-soft);
}
.evidence-empty strong {
  font-size: 13.5px;
  color: var(--ink);
}
.evidence-empty p {
  font-size: 12px;
  line-height: 1.6;
  color: var(--muted);
  max-width: 245px;
}
.evidence-card {
  padding: 12px 13px;
  border-radius: 10px;
  background: var(--surface);
  border: 1px solid var(--line);
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
  gap: 6px;
  transition: border-color 0.16s, background 0.16s;
}
.evidence-card.cited {
  border-color: color-mix(in srgb, var(--emerald) 30%, var(--line));
}
.evidence-card.highlighted {
  border-color: var(--emerald);
  background: color-mix(in srgb, var(--emerald) 7%, var(--surface));
}
.card-top {
  display: flex;
  align-items: center;
  gap: 6px;
}
.cite-badge,
.candidate-badge,
.ext-badge {
  font-size: 10.5px;
  font-weight: 650;
  padding: 1px 6px;
  border-radius: 5px;
}
.cite-badge {
  background: var(--emerald-soft);
  color: var(--emerald);
  border: 1px solid color-mix(in srgb, var(--emerald) 38%, transparent);
}
.candidate-badge {
  background: var(--raised);
  color: var(--secondary);
  border: 1px solid var(--line);
}
.ext-badge {
  background: var(--accent-soft);
  color: var(--accent);
}
.ext-badge.ext-pdf {
  background: var(--rose-soft);
  color: var(--rose);
}
.ext-badge.ext-md {
  background: var(--emerald-soft);
  color: var(--emerald);
}
.score-label {
  margin-left: auto;
  font-size: 11px;
  font-weight: 600;
  color: var(--muted);
}
.doc-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 620;
  color: var(--ink);
  min-width: 0;
}
.doc-title svg {
  flex: none;
  color: var(--muted);
  font-size: 14px;
}
.doc-title span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.doc-loc {
  font-size: 11.5px;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.snippet-md {
  font-size: 12.2px;
  line-height: 1.6;
  color: var(--secondary);
  max-height: 5.4em;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  position: relative;
  overflow-wrap: anywhere;
}
.snippet-md.tabular {
  max-height: 8.6em;
  overflow-x: auto;
  overflow-y: hidden;
}
.snippet-md.expanded {
  max-height: none;
  overflow: visible;
  overflow-x: auto;
}
.snippet-md :deep(p),
.source-md-card :deep(p) {
  margin: 0 0 6px;
}
.snippet-md :deep(p:last-child),
.source-md-card :deep(p:last-child) {
  margin-bottom: 0;
}
.snippet-md :deep(table),
.source-md-card :deep(table) {
  width: 100%;
  border-collapse: collapse;
  font-size: 11.5px;
  margin: 2px 0;
  background: var(--quiet);
  border-radius: 6px;
  overflow: hidden;
}
.snippet-md :deep(th),
.snippet-md :deep(td),
.source-md-card :deep(th),
.source-md-card :deep(td) {
  padding: 4px 7px;
  border: 1px solid var(--line);
  text-align: left;
  vertical-align: top;
}
.snippet-md :deep(th),
.source-md-card :deep(th) {
  background: var(--raised);
  color: var(--ink);
  font-weight: 620;
  white-space: nowrap;
}
.snippet-md :deep(code),
.source-md-card :deep(code) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11.5px;
  padding: 0 4px;
  border-radius: 4px;
  background: var(--raised);
  color: var(--ink);
}
.card-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 4px;
}
.text-btn,
.verify-btn {
  border: 0;
  background: transparent;
  padding: 0;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.text-btn {
  color: var(--secondary);
}
.text-btn:hover {
  color: var(--ink);
}
.verify-btn {
  margin-left: auto;
  color: var(--emerald);
}
.verify-btn:hover {
  text-decoration: underline;
}
</style>
