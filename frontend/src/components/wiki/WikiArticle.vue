<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref } from 'vue'
import { Button as TButton, Dialog as TDialog } from 'tdesign-vue-next'
import { FileIcon } from 'tdesign-icons-vue-next'
import MarkdownIt from 'markdown-it'
import { errorMessage, type Library } from '../../api/client'
import {
  pageKinds,
  rollback,
  wikiPage,
  wikiSource,
  type WikiPage,
  type WikiSource,
} from '../../api/wiki'

const props = defineProps<{ id: string; library: Library }>()
const emit = defineEmits<{ open: [id: string]; refresh: [] }>()
const EntityGraph = defineAsyncComponent(() => import('../graph/EntityGraph.vue'))
const md = new MarkdownIt({ html: false, linkify: false, breaks: true }).disable('image')

const page = ref<WikiPage>(),
  error = ref(''),
  busy = ref(false),
  loading = ref(true)
const dialog = ref<'' | 'graph' | 'history' | 'source'>(''),
  dialogError = ref('')
const source = ref<WikiSource>(),
  reading = ref(false)
const evidenceCards = ref<(WikiSource & { blockId: string })[]>([])
let sourceRequest = 0,
  pageSeq = 0

const headings: Record<string, string> = {
  overview: '别名与类型',
  claim: '核心属性与规范',
  rel: '关联关系',
  topic: '规范对比',
  manual: '相关原文',
}

const blocks = computed(() => {
  let previous = ''
  return (page.value?.blocks || []).map((b) => {
    const section = headings[b.block_id.split(':')[0]] || ''
    const heading = section !== previous ? section : ''
    previous = section
    return { ...b, heading, html: md.render(b.body_md) }
  })
})

const totalCitationCount = computed(() => {
  const unique = new Set<number>()
  for (const b of page.value?.blocks || []) {
    for (const id of b.citations) unique.add(id)
  }
  return unique.size
})

async function hydrateEvidenceCards(p: WikiPage, seq: number) {
  const pairs: { blockId: string; chunkId: number }[] = []
  const seen = new Set<number>()
  for (const b of p.blocks) {
    for (const cid of b.citations) {
      if (!seen.has(cid) && pairs.length < 6) {
        seen.add(cid)
        pairs.push({ blockId: b.block_id, chunkId: cid })
      }
    }
  }
  if (!pairs.length) {
    evidenceCards.value = []
    return
  }
  const loaded = await Promise.all(
    pairs.map(async ({ blockId, chunkId }) => {
      try {
        const res = await wikiSource(props.id, blockId, chunkId)
        return { ...res, blockId }
      } catch {
        return null
      }
    }),
  )
  if (seq === pageSeq) {
    evidenceCards.value = loaded.filter((x): x is WikiSource & { blockId: string } => x !== null)
  }
}

async function load() {
  const seq = ++pageSeq
  loading.value = true
  error.value = ''
  evidenceCards.value = []
  try {
    const loaded = await wikiPage(props.id)
    if (seq !== pageSeq) return
    page.value = loaded
    void hydrateEvidenceCards(loaded, seq)
  } catch (e) {
    if (seq === pageSeq) {
      page.value = undefined
      error.value = errorMessage(e)
    }
  } finally {
    if (seq === pageSeq) loading.value = false
  }
}

function open(type: 'graph' | 'history') {
  dialogError.value = ''
  dialog.value = type
}

function close() {
  if (busy.value) return
  sourceRequest++
  source.value = undefined
  dialog.value = ''
  dialogError.value = ''
}

async function readSource(blockId: string, chunkId: number) {
  const ticket = ++sourceRequest
  source.value = undefined
  reading.value = true
  dialogError.value = ''
  dialog.value = 'source'
  try {
    const original = await wikiSource(props.id, blockId, chunkId)
    if (ticket === sourceRequest) source.value = original
  } catch (e) {
    if (ticket === sourceRequest) dialogError.value = errorMessage(e)
  } finally {
    if (ticket === sourceRequest) reading.value = false
  }
}

async function restore(rev: number) {
  if (busy.value || props.library.my_role === 'viewer') return
  busy.value = true
  dialogError.value = ''
  try {
    await rollback(props.id, rev, page.value?.current_revision_id)
    dialog.value = ''
    emit('refresh')
  } catch (e) {
    dialogError.value = errorMessage(e)
  } finally {
    busy.value = false
  }
}

onMounted(load)
</script>
<template>
  <article class="panel wiki-article">
    <p v-if="loading" role="status">正在读取页面…</p>
    <p v-else-if="error" class="error-banner" role="alert">
      {{ error }} <button class="link" @click="load">重试</button>
    </p>
    <template v-else-if="page">
      <header class="wiki-title">
        <div class="wiki-badges">
          <span class="wiki-kind">{{ pageKinds[page.page_type] }}</span>
          <span class="cite-count-pill">关联 {{ totalCitationCount }} 处原文切片</span>
        </div>
        <h2>{{ page.title }}</h2>
        <div class="gov-actions">
          <button class="link" @click="open('history')">版本历史 · v{{ page.revision_no }}</button>
          <button
            v-if="page.page_type === 'entity' && library.enable_graph && page.linked_entity_id"
            class="link"
            @click="open('graph')"
          >
            查看关系图
          </button>
        </div>
      </header>

      <section v-for="block in blocks" :key="block.block_id" class="wiki-block">
        <h3 v-if="block.heading">{{ block.heading }}</h3>
        <div class="wiki-prose" v-html="block.html"></div>
        <div class="wiki-citations">
          <button
            v-for="id in block.citations"
            :key="id"
            :aria-label="'查看原文切片 ' + id"
            @click="readSource(block.block_id, id)"
          >
            原文 · {{ id }}
          </button>
        </div>
      </section>

      <section v-if="evidenceCards.length" class="source-basis-section" aria-label="来源依据">
        <header class="basis-head">
          <h3>来源依据（{{ evidenceCards.length }}）</h3>
          <small>所有百科声明均实时水合自活跃原文切片</small>
        </header>
        <div class="basis-grid">
          <button
            v-for="card in evidenceCards"
            :key="card.chunk_id"
            type="button"
            class="basis-card"
            @click="readSource(card.blockId, card.chunk_id)"
          >
            <div class="basis-top">
              <FileIcon />
              <strong :title="card.doc_title">{{ card.doc_title }}</strong>
              <span>切片 #{{ card.chunk_id }}</span>
            </div>
            <small v-if="card.heading_path" class="basis-path">{{ card.heading_path }}</small>
            <p class="basis-snippet">{{ card.content }}</p>
          </button>
        </div>
      </section>
    </template>

    <t-dialog
      v-if="dialog && page"
      :visible="true"
      :footer="false"
      dialog-class-name="gov-dialog"
      :width="dialog === 'graph' ? 'min(760px, 96vw)' : 'min(600px, 96vw)'"
      :header="
        dialog === 'graph' ? page.title + ' · 关系图' : dialog === 'history' ? '版本历史' : '引用原文'
      "
      @close="close"
    >
      <EntityGraph
        v-if="dialog === 'graph' && page.linked_entity_id"
        :kb="library.public_id"
        :entity="page.linked_entity_id"
        @open="
          (id) => {
            close()
            emit('open', id)
          }
        "
      />
      <div v-else-if="dialog === 'history'" class="gov-list">
        <div v-for="rev in page.revisions" :key="rev.id" class="gov-row">
          <strong>v{{ rev.revision_no }}</strong>
          <span v-if="rev.id === page.current_revision_id" class="wiki-kind">当前版本</span>
          <t-button
            v-else-if="library.my_role !== 'viewer'"
            variant="outline"
            :disabled="busy"
            @click="restore(rev.revision_no)"
          >
            回滚到此版
          </t-button>
        </div>
      </div>
      <template v-else-if="dialog === 'source'">
        <p v-if="reading" role="status">正在核对原文…</p>
        <div v-else-if="source" class="wiki-source">
          <h3>{{ source.doc_title }}</h3>
          <small>{{ source.heading_path }} · 切片 {{ source.chunk_id }}</small>
          <blockquote>{{ source.content }}</blockquote>
        </div>
      </template>
      <p v-if="dialogError" role="alert" class="error-banner">{{ dialogError }}</p>
    </t-dialog>
  </article>
</template>
<style scoped>
.wiki-badges {
  display: flex;
  align-items: center;
  gap: 8px;
}
.cite-count-pill {
  font-size: 11px;
  font-weight: 550;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--quiet);
  border: 1px solid var(--line);
  color: var(--secondary);
}
.source-basis-section {
  margin-top: 28px;
  padding-top: 20px;
  border-top: 1px solid var(--line);
  display: grid;
  gap: 12px;
}
.basis-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
.basis-head h3 {
  font-size: 14.5px;
  font-weight: 650;
  color: var(--ink);
}
.basis-head small {
  font-size: 11.5px;
  color: var(--muted);
}
.basis-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.basis-card {
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--quiet);
  text-align: left;
  display: grid;
  gap: 5px;
  transition: border-color 0.14s, background 0.14s;
}
.basis-card:hover {
  border-color: color-mix(in srgb, var(--emerald) 45%, var(--line-strong));
  background: var(--surface);
}
.basis-top {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.basis-top svg {
  flex: none;
  color: var(--emerald);
  font-size: 14px;
}
.basis-top strong {
  font-size: 13px;
  font-weight: 620;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.basis-top span {
  margin-left: auto;
  flex: none;
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--muted);
}
.basis-path {
  font-size: 11.5px;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.basis-snippet {
  font-size: 12px;
  line-height: 1.55;
  color: var(--secondary);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
@media (max-width: 820px) {
  .basis-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
