<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { Drawer as TDrawer } from 'tdesign-vue-next'
import { api, liveTrace, renderChunkHtml, type Answer, type Citation } from './chat'
const PdfPage = defineAsyncComponent(() => import('../pdf/PdfPage.vue'))
const props = defineProps<{ answer: Answer; citation: Citation }>()
const emit = defineEmits<{ close: []; invalid: [message: string] }>()
const request = new AbortController()
const bytes = shallowRef<Uint8Array<ArrayBuffer>>(),
  confirmed = ref<Citation>(),
  error = ref('')
const chunk = computed(() => props.answer.chunks.find((c) => c.chunk_id === props.citation.chunk_id))
const chunkHtml = computed(() => renderChunkHtml(chunk.value?.content || ''))
const location = computed(() => confirmed.value?.loc_meta)
const position = computed(() => {
  const loc = location.value
  if (loc?.type === 'md') return '第 ' + loc.line_start + '–' + loc.line_end + ' 行'
  if (loc?.type === 'docx') return '第 ' + loc.para_start + '–' + loc.para_end + ' 段'
  return ''
})
async function resolveCitation() {
  const c = props.citation
  const trace = await liveTrace(props.answer.trace_id, request.signal)
  const match = trace.citations_json.find(
    (r) => r.ref_no === c.ref_no && r.chunk_id === c.chunk_id && r.doc_public_id === c.doc_public_id,
  )
  if (!match) throw new Error('引用已失效，请重新提问')
  return match
}
onMounted(async () => {
  try {
    const c = await resolveCitation()
    if (c.loc_meta.type === 'pdf') {
      const res = await api(
        '/documents/' + encodeURIComponent(c.doc_public_id) + '/file',
        request.signal,
      )
      if (!res.headers.get('content-type')?.includes('application/pdf'))
        throw new Error('当前文档已不是 PDF')
      const data = new Uint8Array(await res.arrayBuffer())
      const current = await resolveCitation()
      if (JSON.stringify(current.loc_meta) !== JSON.stringify(c.loc_meta))
        throw new Error('读取期间原文位置发生变化，请重新打开引用')
      bytes.value = data
    }
    confirmed.value = c
  } catch (e) {
    if (request.signal.aborted) return
    bytes.value = undefined
    error.value = e instanceof Error ? e.message : '原文无法读取'
    emit('invalid', error.value)
  }
})
onBeforeUnmount(() => request.abort())
</script>
<template>
  <t-drawer
    :visible="true"
    :close-btn="true"
    placement="right"
    size="min(740px, 100vw)"
    :footer="false"
    header="引用原文"
    @close="emit('close')"
  >
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="!confirmed" role="status">正在核对引用并读取原文…</p>
    <section v-else>
      <h2>[{{ confirmed.ref_no }}] {{ chunk?.doc_title || '原始文档' }}</h2>
      <PdfPage v-if="location?.type === 'pdf' && bytes" :bytes="bytes" :location="confirmed.loc_meta" />
      <template v-else>
        <p class="position">{{ position }} {{ chunk?.heading_path }}</p>
        <div class="source-quote" v-html="chunkHtml"></div>
      </template>
    </section>
  </t-drawer>
</template>
<style scoped>
h2 {
  overflow-wrap: anywhere;
  font-size: 18px;
  margin-bottom: 12px;
}
.position {
  color: var(--secondary);
  font-size: 13px;
}
.source-quote {
  margin: 14px 0;
  padding: 16px;
  background: var(--accent-soft);
  border: 1px solid color-mix(in srgb, var(--accent) 26%, var(--line));
  border-radius: 8px;
  overflow-x: auto;
  overflow-wrap: anywhere;
  line-height: 1.75;
  font-size: 13.5px;
  color: var(--ink);
}
.source-quote :deep(p) {
  margin: 0 0 8px;
}
.source-quote :deep(p:last-child) {
  margin-bottom: 0;
}
.source-quote :deep(table) {
  width: 100%;
  border-collapse: collapse;
  margin: 6px 0;
  font-size: 12.5px;
  background: var(--surface);
  border-radius: 6px;
  overflow: hidden;
}
.source-quote :deep(th),
.source-quote :deep(td) {
  padding: 6px 9px;
  border: 1px solid var(--line);
  text-align: left;
}
.source-quote :deep(th) {
  background: var(--quiet);
  font-weight: 600;
}
</style>
