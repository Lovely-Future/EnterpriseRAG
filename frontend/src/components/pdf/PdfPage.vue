<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { getDocument, GlobalWorkerOptions, type PDFDocumentProxy, type RenderTask } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { PdfAssets } from './assets'
GlobalWorkerOptions.workerSrc = workerUrl

interface Box {
  page: number
  x0: number
  y0: number
  x1: number
  y1: number
}
const props = defineProps<{ bytes: Uint8Array<ArrayBuffer>; location: Record<string, unknown> }>()
function isBox(raw: unknown): raw is Box {
  if (!raw || typeof raw !== 'object') return false
  const b = raw as Box
  return (
    Number.isInteger(b.page) &&
    b.page > 0 &&
    [b.x0, b.x1, b.y0, b.y1].every((n) => Number.isFinite(n) && n >= 0 && n <= 1) &&
    b.x1 > b.x0 &&
    b.y1 > b.y0
  )
}
const boxes = Array.isArray(props.location.bboxes) ? props.location.bboxes.filter(isBox) : []
const page = ref(boxes[0]?.page || 1),
  total = ref(0),
  zoom = ref(1)
const pageBoxes = computed(() => boxes.filter((b) => b.page === page.value))
const host = ref<HTMLDivElement>(),
  sheet = ref<HTMLDivElement>(),
  canvas = ref<HTMLCanvasElement>()
const ready = ref(false),
  error = ref(''),
  width = ref(0)
let doc: PDFDocumentProxy | undefined,
  rendering: RenderTask | undefined,
  sequence = 0,
  stopped = false
const loading = getDocument({
  data: props.bytes.slice(),
  BinaryDataFactory: PdfAssets,
  useWorkerFetch: false,
})
const observer = new ResizeObserver(([entry]) => {
  width.value = Math.floor(entry.contentRect.width)
})
onMounted(async () => {
  observer.observe(host.value!)
  try {
    doc = await loading.promise
    if (stopped) return
    total.value = doc.numPages
    if (page.value > total.value) throw new Error('引用页码已超出原文范围')
    await render()
  } catch (e) {
    if (!stopped) error.value = e instanceof Error ? e.message : 'PDF 加载失败'
  }
})
async function render() {
  const run = ++sequence
  rendering?.cancel()
  ready.value = false
  if (!doc || !width.value || !canvas.value) return
  error.value = ''
  try {
    const pdfPage = await doc.getPage(page.value)
    if (run !== sequence) return
    const base = pdfPage.getViewport({ scale: 1 })
    const cssWidth = width.value * zoom.value
    const scale = Math.min(
      (cssWidth / base.width) * (window.devicePixelRatio || 1),
      Math.sqrt(12000000 / (base.width * base.height)),
    )
    const viewport = pdfPage.getViewport({ scale })
    // A separate raster target keeps an obsolete async render off the visible canvas.
    const target = document.createElement('canvas')
    target.width = Math.ceil(viewport.width)
    target.height = Math.ceil(viewport.height)
    rendering = pdfPage.render({ canvas: target, viewport })
    await rendering.promise
    if (run !== sequence || !canvas.value) return
    canvas.value.width = target.width
    canvas.value.height = target.height
    canvas.value.getContext('2d')!.drawImage(target, 0, 0)
    ready.value = true
    await nextTick()
    if (run === sequence && host.value && sheet.value) {
      const first = pageBoxes.value[0]
      host.value.scrollTop = first
        ? Math.max(0, first.y0 * sheet.value.clientHeight - host.value.clientHeight / 3)
        : 0
      host.value.scrollLeft = first ? Math.max(0, first.x0 * cssWidth - cssWidth / (zoom.value * 4)) : 0
    }
  } catch {
    if (run === sequence) error.value = '此页无法渲染，请重新打开原文'
  }
}
watch([page, zoom, width], render)
onBeforeUnmount(() => {
  stopped = true
  sequence++
  observer.disconnect()
  rendering?.cancel()
  void loading.destroy()
})
</script>
<template>
  <div class="page-controls">
    <button :disabled="page <= 1" @click="page--">上一页</button>
    <span>第 {{ page }} / {{ total || '…' }} 页</span>
    <button :disabled="page >= total" @click="page++">下一页</button>
    <button v-for="n in [1, 2]" :key="n" :aria-pressed="zoom === n" @click="zoom = n">{{ n }}×</button>
  </div>
  <p v-if="error" role="alert">{{ error }}</p>
  <p v-else-if="!ready" role="status">正在渲染原文…</p>
  <div ref="host" class="pdf-scroll">
    <div
      ref="sheet"
      class="pdf-sheet"
      :style="{ width: zoom * 100 + '%', visibility: ready ? 'visible' : 'hidden' }"
    >
      <canvas ref="canvas" :aria-label="'原文第 ' + page + ' 页'"></canvas>
      <div
        v-for="(box, i) in pageBoxes"
        :key="i"
        class="bbox"
        :style="{
          left: box.x0 * 100 + '%',
          top: box.y0 * 100 + '%',
          width: (box.x1 - box.x0) * 100 + '%',
          height: (box.y1 - box.y0) * 100 + '%',
        }"
      ></div>
    </div>
  </div>
</template>
<style scoped>
.page-controls {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: 12px 0;
  color: var(--secondary);
}
button {
  background: var(--surface);
  color: var(--ink);
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 4px 10px;
  font-size: 12.5px;
  transition: background 0.14s, border-color 0.14s;
}
button:hover:not(:disabled) {
  background: var(--raised);
  border-color: var(--line-strong);
}
button:disabled {
  color: var(--muted);
  opacity: 0.55;
}
button[aria-pressed='true'] {
  color: var(--emerald);
  background: var(--emerald-soft);
  border-color: color-mix(in srgb, var(--emerald) 45%, transparent);
  font-weight: 600;
}
.pdf-scroll {
  overflow: auto;
  max-height: 72dvh;
  min-width: 0;
  background: var(--canvas);
  border: 1px solid var(--line);
  border-radius: 8px;
}
.pdf-sheet {
  position: relative;
}
.pdf-sheet canvas {
  display: block;
  width: 100%;
  height: auto;
}
.bbox {
  position: absolute;
  border: 2px solid #f59e0b;
  background: rgba(245, 158, 11, 0.18);
  box-shadow: 0 0 0 2px rgba(245, 158, 11, 0.2);
  border-radius: 3px;
  pointer-events: none;
}
</style>
