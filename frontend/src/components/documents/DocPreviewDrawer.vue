<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { Button as TButton, Drawer as TDrawer } from 'tdesign-vue-next'
import { DownloadIcon, FileIcon } from 'tdesign-icons-vue-next'
import MarkdownIt from 'markdown-it'
import { api } from '../chat/chat'
import type { components } from '../../types/api'

type Doc = components['schemas']['DocumentInfo']
const PdfPage = defineAsyncComponent(() => import('../pdf/PdfPage.vue'))
const md = new MarkdownIt({ html: false, linkify: false, breaks: true }).disable('image')

const props = defineProps<{ doc: Doc }>()
const emit = defineEmits<{ close: [] }>()

const request = new AbortController()
const loading = ref(true),
  error = ref(''),
  rawMode = ref(false),
  fileSize = ref(0)
const pdfBytes = shallowRef<Uint8Array<ArrayBuffer>>(),
  mdText = ref(''),
  blobRef = shallowRef<Blob>()

const ext = computed(() => props.doc.file_ext.toLowerCase())
const renderedHtml = computed(() => (mdText.value ? md.render(mdText.value) : ''))
const downloadName = computed(() => {
  const suffix = '.' + ext.value
  return props.doc.title.toLowerCase().endsWith(suffix) ? props.doc.title : props.doc.title + suffix
})

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function downloadFile() {
  if (!blobRef.value) return
  const url = URL.createObjectURL(blobRef.value)
  const link = document.createElement('a')
  link.href = url
  link.download = downloadName.value
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

onMounted(async () => {
  try {
    const res = await api('/documents/' + encodeURIComponent(props.doc.public_id) + '/file', request.signal)
    const buffer = await res.arrayBuffer()
    if (request.signal.aborted) return
    fileSize.value = buffer.byteLength
    const mime = res.headers.get('content-type') || 'application/octet-stream'
    blobRef.value = new Blob([buffer], { type: mime })
    if (ext.value === 'pdf') {
      pdfBytes.value = new Uint8Array(buffer)
    } else if (ext.value === 'md') {
      mdText.value = new TextDecoder('utf-8').decode(buffer)
    }
  } catch (e) {
    if (!request.signal.aborted) error.value = e instanceof Error ? e.message : '文档读取失败'
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
})

onBeforeUnmount(() => request.abort())
</script>
<template>
  <t-drawer
    :visible="true"
    :close-btn="true"
    placement="right"
    size="680px"
    :footer="false"
    header="文档预览"
    @close="emit('close')"
  >
    <div class="preview-head">
      <div class="preview-title-wrap">
        <span class="file-type" :class="ext">{{ ext.toUpperCase() }}</span>
        <div class="preview-meta">
          <h2 :title="doc.title">{{ doc.title }}</h2>
          <span class="preview-sub">v{{ doc.version_no }}<template v-if="fileSize"> · {{ formatSize(fileSize) }}</template></span>
        </div>
      </div>
      <div class="preview-actions">
        <t-button
          v-if="ext === 'md' && !loading && !error"
          variant="outline"
          theme="default"
          size="small"
          @click="rawMode = !rawMode"
        >
          {{ rawMode ? '排版视图' : '查看源码' }}
        </t-button>
        <t-button
          v-if="blobRef"
          variant="outline"
          theme="default"
          size="small"
          @click="downloadFile"
        >
          <template #icon><DownloadIcon /></template>
          下载原文件
        </t-button>
      </div>
    </div>

    <p v-if="error" class="error-banner" role="alert">{{ error }}</p>
    <p v-else-if="loading" class="muted" role="status">正在读取文档原件…</p>

    <template v-else>
      <PdfPage v-if="ext === 'pdf' && pdfBytes" :bytes="pdfBytes" :location="{}" />
      <pre v-else-if="ext === 'md' && rawMode" class="md-raw">{{ mdText }}</pre>
      <article v-else-if="ext === 'md'" class="md-preview" v-html="renderedHtml"></article>
      <div v-else class="binary-fallback">
        <span class="fallback-icon"><FileIcon /></span>
        <h3>{{ downloadName }}</h3>
        <p>浏览器暂不支持直接在线渲染 {{ ext.toUpperCase() }} 文档，可下载原文件到本地查看。</p>
        <t-button theme="primary" @click="downloadFile">
          <template #icon><DownloadIcon /></template>
          下载原文件（{{ formatSize(fileSize) }}）
        </t-button>
      </div>
    </template>
  </t-drawer>
</template>
<style scoped>
.preview-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 14px;
  margin-bottom: 16px;
  border-bottom: 1px solid var(--line);
  flex-wrap: wrap;
}
.preview-title-wrap {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex: 1;
}
.preview-meta {
  min-width: 0;
}
.preview-meta h2 {
  margin: 0;
  font-size: 16px;
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.preview-sub {
  font-size: 12px;
  color: var(--secondary);
}
.preview-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}
.md-raw {
  margin: 0;
  padding: 16px;
  background: var(--surface-subtle);
  border: 1px solid var(--line);
  border-radius: 10px;
  font: 13px/1.7 var(--mono);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.md-preview {
  color: var(--ink);
  font-size: 14px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}
.md-preview :deep(h1),
.md-preview :deep(h2),
.md-preview :deep(h3) {
  margin: 18px 0 8px;
  line-height: 1.4;
}
.md-preview :deep(h1) {
  font-size: 20px;
}
.md-preview :deep(h2) {
  font-size: 17px;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--line);
}
.md-preview :deep(h3) {
  font-size: 15px;
}
.md-preview :deep(p),
.md-preview :deep(ul),
.md-preview :deep(ol) {
  margin: 8px 0;
}
.md-preview :deep(ul),
.md-preview :deep(ol) {
  padding-left: 20px;
}
.md-preview :deep(code) {
  font-family: var(--mono);
  font-size: 0.9em;
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--surface-subtle);
}
.md-preview :deep(pre) {
  padding: 12px 14px;
  border-radius: 8px;
  background: #0f172a;
  color: #e2e8f0;
  overflow: auto;
}
.md-preview :deep(pre code) {
  background: transparent;
  color: inherit;
  padding: 0;
}
.md-preview :deep(table) {
  width: 100%;
  border-collapse: collapse;
  margin: 12px 0;
  font-size: 13px;
}
.md-preview :deep(th),
.md-preview :deep(td) {
  border: 1px solid var(--line);
  padding: 7px 10px;
  text-align: left;
}
.md-preview :deep(th) {
  background: var(--surface-subtle);
}
.md-preview :deep(blockquote) {
  margin: 12px 0;
  padding: 10px 14px;
  border-left: 3px solid var(--accent);
  background: var(--accent-soft);
}
.binary-fallback {
  display: grid;
  justify-items: center;
  gap: 10px;
  padding: 36px 20px;
  max-width: 100%;
  box-sizing: border-box;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface-subtle);
  text-align: center;
}
.binary-fallback h3,
.binary-fallback p {
  max-width: 100%;
  overflow-wrap: anywhere;
}
.fallback-icon {
  display: grid;
  place-items: center;
  width: 44px;
  height: 44px;
  border-radius: 10px;
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--accent);
  font-size: 20px;
}
.binary-fallback h3 {
  margin: 0;
  font-size: 15px;
}
.binary-fallback p {
  margin: 0 0 6px;
  font-size: 13px;
  color: var(--secondary);
}
</style>
