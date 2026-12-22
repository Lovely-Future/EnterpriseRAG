<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import {
  Button as TButton,
  Dialog as TDialog,
  Input as TInput,
  Select as TSelect,
  Table as TTable,
  Tag as TTag,
} from 'tdesign-vue-next'
import {
  allDocuments,
  documents,
  libraries,
  move,
  remove,
  upload,
  errorMessage,
} from '../api/client'
import type { Library } from '../api/client'
import type { components } from '../types/api'
import {
  ErrorTriangleIcon,
  CheckCircleIcon,
  ChevronLeftIcon,
  FileIcon,
  LayersIcon,
  RefreshIcon,
  SearchIcon,
  TimeIcon,
  UploadIcon,
} from 'tdesign-icons-vue-next'
import DocPreviewDrawer from '../components/documents/DocPreviewDrawer.vue'

type Doc = components['schemas']['DocumentInfo']
const props = defineProps<{ id: string }>()
const all = ref<Library[]>([]),
  rows = ref<Doc[]>([]),
  fullDocs = ref<Doc[]>([]),
  total = ref(0),
  page = ref(1)

const search = ref(''),
  statusFilter = ref<'all' | 'compiled' | 'processing' | 'indexed' | 'failed'>('all'),
  extFilter = ref<'all' | 'pdf' | 'md' | 'docx'>('all'),
  filterPage = ref(1)

const kb = computed(() => all.value.find((k) => k.public_id === props.id))
const writable = computed(() => kb.value && kb.value.my_role !== 'viewer')
const targets = computed(() =>
  all.value.filter((k) => k.public_id !== props.id && k.my_role !== 'viewer'),
)

const compileNames: Record<string, string> = {
  pending: '排队中',
  running: '编译中',
  done: '已编译',
  failed: '失败',
  skipped: '未开启',
}

function statusTheme(status: string) {
  if (status === 'failed') return 'danger'
  if (status === 'done') return 'success'
  if (status === 'running' || status === 'pending') return 'primary'
  return 'default'
}

function isFailed(d: Doc) {
  return d.parse_status === 'failed' || d.compile_status === 'failed'
}
function isProcessing(d: Doc) {
  return (
    !isFailed(d) &&
    (d.parse_status === 'pending' ||
      d.parse_status === 'running' ||
      d.compile_status === 'pending' ||
      d.compile_status === 'running')
  )
}

const kpiCards = computed(() => {
  const source = fullDocs.value.length ? fullDocs.value : rows.value
  const sum = fullDocs.value.length ? fullDocs.value.length : total.value
  const compiled = source.filter((d) => !isFailed(d) && d.compile_status === 'done').length
  const indexed = source.filter((d) => !isFailed(d) && d.parse_status === 'done' && d.compile_status === 'skipped').length
  const processing = source.filter(isProcessing).length
  const failed = source.filter(isFailed).length
  return [
    { key: 'all' as const, label: '总文档数', value: sum, tone: 'accent', icon: FileIcon },
    { key: 'compiled' as const, label: '图谱/Wiki 已编译', value: compiled, tone: 'emerald', icon: CheckCircleIcon },
    { key: 'indexed' as const, label: '仅切片索引', value: indexed, tone: 'cyan', icon: LayersIcon },
    { key: 'processing' as const, label: '排队 / 编译中', value: processing, tone: 'amber', icon: TimeIcon },
    { key: 'failed' as const, label: '解析 / 编译异常', value: failed, tone: 'rose', icon: ErrorTriangleIcon },
  ]
})

const isFiltering = computed(
  () => !!search.value.trim() || statusFilter.value !== 'all' || extFilter.value !== 'all',
)

const filteredAll = computed(() => {
  const kw = search.value.trim().toLowerCase()
  return fullDocs.value.filter((d) => {
    if (extFilter.value !== 'all' && d.file_ext.toLowerCase() !== extFilter.value) return false
    if (statusFilter.value === 'compiled' && !(!isFailed(d) && d.compile_status === 'done')) return false
    if (statusFilter.value === 'indexed' && !(!isFailed(d) && d.parse_status === 'done' && d.compile_status === 'skipped')) return false
    if (statusFilter.value === 'processing' && !isProcessing(d)) return false
    if (statusFilter.value === 'failed' && !isFailed(d)) return false
    if (kw && !`${d.title} ${d.file_ext}`.toLowerCase().includes(kw)) return false
    return true
  })
})

const activeTotal = computed(() => (isFiltering.value ? filteredAll.value.length : total.value))
const maxFilterPage = computed(() => Math.max(1, Math.ceil(filteredAll.value.length / 20)))
const activePage = computed(() =>
  isFiltering.value ? Math.min(filterPage.value, maxFilterPage.value) : page.value,
)
const displayRows = computed(() => {
  if (!isFiltering.value) return rows.value
  const start = (activePage.value - 1) * 20
  return filteredAll.value.slice(start, start + 20)
})

watch(maxFilterPage, (max) => {
  if (filterPage.value > max) filterPage.value = max
})

function setStatusFilter(val: typeof statusFilter.value) {
  statusFilter.value = val
  filterPage.value = 1
}
function setExtFilter(val: typeof extFilter.value) {
  extFilter.value = val
  filterPage.value = 1
}

const columns = computed(() => [
  { colKey: 'title', title: '文档名称', className: 'doc-name-cell' },
  { colKey: 'file_size', title: '大小', width: 92 },
  { colKey: 'version_no', title: '版本', width: 68 },
  { colKey: 'parse_status', title: '原文解析', width: 102 },
  { colKey: 'compile_status', title: '知识编译', width: 102 },
  { colKey: 'updated_at', title: '更新时间', width: 148 },
  {
    colKey: 'actions',
    title: '操作',
    width: writable.value ? 232 : 84,
    className: 'doc-action-cell',
  },
])

const busy = ref(false),
  loading = ref(true),
  error = ref(''),
  notice = ref(''),
  issue = ref('')
const action = ref<'' | 'upload' | 'replace' | 'move' | 'delete'>(''),
  selected = ref<Doc>(),
  previewDoc = ref<Doc>(),
  file = ref<File>(),
  dragging = ref(false),
  target = ref('')
const titles = { upload: '上传文档', replace: '更新版本', move: '移动文档', delete: '删除文档' }

let timer: ReturnType<typeof setTimeout>,
  sequence = 0,
  disposed = false

function stopPoll() {
  clearTimeout(timer)
  sequence++
}

async function reload(n = page.value, isPoll = false) {
  if (disposed) return
  stopPoll()
  const seq = sequence
  if (!isPoll) loading.value = true
  try {
    const [libs, data, allItems] = await Promise.all([
      isPoll && all.value.length ? Promise.resolve(all.value) : libraries(),
      documents(props.id, n),
      allDocuments(props.id).catch(() => null),
    ])
    if (seq !== sequence) return
    if (n > 1 && !data.items.length) {
      await reload(Math.max(1, Math.ceil(data.total / 20)), isPoll)
      return
    }
    const resolvedAll = allItems ?? (fullDocs.value.length ? fullDocs.value : data.items)
    all.value = libs
    rows.value = data.items
    fullDocs.value = resolvedAll
    total.value = data.total
    page.value = n
    error.value = ''
    if (resolvedAll.some((d) => ['pending', 'running'].includes(d.compile_status) || ['pending', 'running'].includes(d.parse_status)))
      timer = setTimeout(() => reload(page.value, true), 4000)
  } catch (e) {
    if (seq === sequence) {
      rows.value = []
      fullDocs.value = []
      all.value = []
      total.value = 0
      error.value = errorMessage(e)
    }
  } finally {
    if (seq === sequence) loading.value = false
  }
}

async function turnPage(next: number) {
  if (disposed) return
  stopPoll()
  const seq = sequence
  loading.value = true
  try {
    const data = await documents(props.id, next)
    if (seq !== sequence) return
    if (next > 1 && !data.items.length) {
      await turnPage(Math.max(1, Math.ceil(data.total / 20)))
      return
    }
    rows.value = data.items
    total.value = data.total
    page.value = next
    error.value = ''
    if (
      fullDocs.value.some(
        (d) =>
          ['pending', 'running'].includes(d.compile_status) ||
          ['pending', 'running'].includes(d.parse_status),
      )
    )
      timer = setTimeout(() => reload(page.value, true), 4000)
  } catch (e) {
    if (seq === sequence) error.value = errorMessage(e)
  } finally {
    if (seq === sequence) loading.value = false
  }
}

function goPage(next: number) {
  if (isFiltering.value) {
    filterPage.value = next
    return
  }
  void turnPage(next)
}

onMounted(() => reload())
onBeforeUnmount(() => {
  disposed = true
  stopPoll()
})

function open(kind: Exclude<typeof action.value, ''>, d?: Doc) {
  action.value = kind
  selected.value = d
  file.value = undefined
  dragging.value = false
  target.value = ''
  issue.value = ''
  notice.value = ''
}

function pickFile(f?: File) {
  if (!f) return
  if (!/\.(pdf|md|docx)$/i.test(f.name)) {
    issue.value = '仅支持 PDF、Markdown（.md）、DOCX 文件'
    return
  }
  issue.value = ''
  file.value = f
}

function choose(e: Event) {
  pickFile((e.target as HTMLInputElement).files?.[0])
}

function dropFile(e: DragEvent) {
  dragging.value = false
  pickFile(e.dataTransfer?.files?.[0])
}

function formatSize(bytes?: number) {
  if (!bytes || bytes <= 0) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function formatTime(iso?: string | null) {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

async function submit() {
  if (busy.value || !action.value) return
  busy.value = true
  issue.value = ''
  stopPoll()
  try {
    const id = selected.value?.public_id
    if (action.value === 'upload' || action.value === 'replace') {
      if (!file.value) throw new Error('请选择一个文件')
      await upload(id || props.id, file.value, action.value === 'replace')
    } else if (action.value === 'move') await move(id!, target.value)
    else await remove(id!)
    notice.value = titles[action.value] + '成功'
    const next = action.value === 'upload' ? 1 : page.value
    action.value = ''
    await reload(next)
  } catch (e) {
    issue.value = errorMessage(e)
    await reload()
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <section class="page-shell">
    <header class="top-bar doc-header">
      <div class="top-bar-left">
        <RouterLink to="/kbs" class="back">
          <ChevronLeftIcon />
          知识库
        </RouterLink>
        <h1 :title="kb?.name">{{ kb?.name || '文档管理' }}</h1>
      </div>
      <div v-if="kb" class="doc-capabilities">
        <span class="cap-chip" :class="{ on: kb.enable_graph }">
          <i class="cap-dot"></i>图谱 {{ kb.enable_graph ? '已开启' : '未开启' }}
        </span>
        <span class="cap-chip" :class="{ on: kb.enable_wiki }">
          <i class="cap-dot"></i>Wiki {{ kb.enable_wiki ? '已开启' : '未开启' }}
        </span>
      </div>
      <div class="top-bar-right">
        <t-button v-if="writable" theme="primary" @click="open('upload')">
          <template #icon><UploadIcon /></template>
          上传文档
        </t-button>
      </div>
    </header>

    <div class="page-body docs-body">
      <p v-if="error" class="error-banner" role="alert">{{ error }}</p>
      <p v-if="notice" class="status-banner" role="status">{{ notice }}</p>

      <!-- 5-Card Status KPI Header -->
      <div class="doc-kpi-grid" aria-label="文档处理状态统计">
        <button
          v-for="card in kpiCards"
          :key="card.key"
          type="button"
          class="doc-kpi-card"
          :class="['tone-' + card.tone, { active: statusFilter === card.key }]"
          @click="setStatusFilter(card.key)"
        >
          <span class="kpi-icon"><component :is="card.icon" /></span>
          <div class="kpi-text">
            <strong>{{ card.value }}</strong>
            <span>{{ card.label }}</span>
          </div>
        </button>
      </div>

      <div class="panel docs-panel">
        <header class="table-toolbar docs-toolbar">
          <div class="toolbar-left">
            <h2>
              库内文档
              <span class="count">{{ activeTotal }}</span>
            </h2>
            <t-input
              v-model="search"
              clearable
              aria-label="搜索文档名称"
              placeholder="搜索文档标题或后缀"
              class="doc-search-input"
              @change="filterPage = 1"
            >
              <template #prefix-icon><SearchIcon /></template>
            </t-input>
          </div>
          <div class="toolbar-filters">
            <div class="pill-group" role="group" aria-label="按格式筛选">
              <button
                v-for="ext in [
                  { k: 'all', l: '全部格式' },
                  { k: 'pdf', l: 'PDF' },
                  { k: 'md', l: 'MD' },
                  { k: 'docx', l: 'DOCX' },
                ] as const"
                :key="ext.k"
                type="button"
                :class="{ active: extFilter === ext.k }"
                @click="setExtFilter(ext.k)"
              >
                {{ ext.l }}
              </button>
            </div>
            <t-button variant="outline" theme="default" :disabled="loading || busy" @click="reload()">
              <template #icon><RefreshIcon /></template>
              刷新状态
            </t-button>
          </div>
        </header>

        <t-table
          row-key="public_id"
          :columns="columns"
          :data="displayRows"
          :loading="loading && !kb"
          table-layout="fixed"
          :empty="error ? '文档列表暂不可用' : isFiltering ? '没有符合筛选条件的文档' : '库内暂无文档'"
        >
          <template #title="{ row }">
            <div class="file-name">
              <span class="file-type" :class="row.file_ext.toLowerCase()">
                {{ row.file_ext.toUpperCase() }}
              </span>
              <button
                type="button"
                class="doc-title-btn"
                :title="row.title"
                @click="previewDoc = row"
              >
                {{ row.title }}
              </button>
            </div>
          </template>
          <template #file_size="{ row }">
            <span class="doc-label">大小</span>
            <span class="meta-cell">{{ formatSize(row.file_size) }}</span>
          </template>
          <template #version_no="{ row }">
            <span class="doc-label">版本</span>v{{ row.version_no }}
          </template>
          <template #parse_status="{ row }">
            <span class="doc-label">原文解析</span>
            <t-tag size="small" variant="light" :theme="statusTheme(row.parse_status)">
              {{
                row.parse_status === 'done'
                  ? '切片就绪'
                  : row.parse_status === 'failed'
                    ? '失败'
                    : '解析中'
              }}
            </t-tag>
          </template>
          <template #compile_status="{ row }">
            <span class="doc-label">知识编译</span>
            <t-tag size="small" variant="light" :theme="statusTheme(row.compile_status)">
              {{ compileNames[row.compile_status] || row.compile_status }}
            </t-tag>
          </template>
          <template #updated_at="{ row }">
            <span class="doc-label">更新时间</span>
            <span class="meta-cell">{{ formatTime(row.updated_at) }}</span>
          </template>
          <template #actions="{ row }">
            <div class="actions">
              <button class="link" @click="previewDoc = row">预览</button>
              <template v-if="writable">
                <button class="link" @click="open('replace', row)">更新版本</button>
                <button class="link" @click="open('move', row)">移库</button>
                <button class="link danger" @click="open('delete', row)">删除</button>
              </template>
            </div>
          </template>
        </t-table>
      </div>

      <nav v-if="activeTotal > 20" class="pager">
        <button :disabled="activePage === 1 || loading" @click="goPage(activePage - 1)">上一页</button>
        {{ activePage }} / {{ Math.ceil(activeTotal / 20) }}
        <button :disabled="activePage * 20 >= activeTotal || loading" @click="goPage(activePage + 1)">
          下一页
        </button>
      </nav>
    </div>
  </section>

  <t-dialog
    :visible="!!action"
    :header="action ? titles[action] : ''"
    :footer="false"
    :close-on-overlay-click="false"
    @close="!busy && (action = '')"
  >
    <form v-if="action" class="stack" @submit.prevent="submit">
      <p v-if="selected" class="selected">{{ selected.title }} · v{{ selected.version_no }}</p>
      <div v-if="action === 'upload' || action === 'replace'" class="upload-field">
        <span class="field-label">文件（PDF、Markdown、DOCX）</span>
        <label
          class="dropzone"
          :class="{ dragging, filled: !!file }"
          @dragover.prevent="dragging = true"
          @dragleave.prevent="dragging = false"
          @drop.prevent="dropFile"
        >
          <input :key="action" class="sr-only-input" type="file" accept=".pdf,.md,.docx" @change="choose" />
          <UploadIcon class="drop-icon" />
          <template v-if="file">
            <strong class="drop-name">{{ file.name }}</strong>
            <span class="drop-hint">{{ formatSize(file.size) }} · 点击或拖拽可更换文件</span>
          </template>
          <template v-else>
            <strong>点击选择文件，或拖拽到此处</strong>
            <span class="drop-hint">支持 .pdf / .md / .docx，单文件解析后自动切片入库</span>
          </template>
        </label>
      </div>
      <template v-if="action === 'move'">
        <div class="field">
          <span>目标知识库</span>
          <t-select
            v-model="target"
            placeholder="请选择目标库"
            :options="targets.map((k) => ({ label: k.name, value: k.public_id }))"
          />
        </div>
        <p v-if="!targets.length" class="muted">需要另一个可编辑的知识库。</p>
      </template>
      <p v-if="action === 'delete'">删除后，这份文档将从知识库和检索结果中移除。</p>
      <p v-if="issue" class="error-banner" role="alert">{{ issue }}</p>
      <t-button
        type="submit"
        :theme="action === 'delete' ? 'danger' : 'primary'"
        :loading="busy"
        :disabled="(action === 'move' && !target) || ((action === 'upload' || action === 'replace') && !file)"
      >
        {{ titles[action] }}
      </t-button>
    </form>
  </t-dialog>

  <DocPreviewDrawer
    v-if="previewDoc"
    :key="previewDoc.public_id + ':' + previewDoc.version_no"
    :doc="previewDoc"
    @close="previewDoc = undefined"
  />
</template>
<style scoped>
.docs-body {
  display: grid;
  gap: 16px;
}
.doc-kpi-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 12px;
}
.doc-kpi-card {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 13px 15px;
  border-radius: 12px;
  border: 1px solid var(--line);
  background: var(--surface);
  text-align: left;
  transition: border-color 0.15s, background 0.15s;
}
.doc-kpi-card:hover {
  border-color: var(--line-strong);
  background: var(--quiet);
}
.doc-kpi-card.active {
  border-color: color-mix(in srgb, var(--emerald) 48%, var(--line-strong));
  background: color-mix(in srgb, var(--emerald-soft) 45%, var(--surface));
}
.kpi-icon {
  width: 36px;
  height: 36px;
  border-radius: 9px;
  display: grid;
  place-items: center;
  font-size: 17px;
  flex: none;
  background: var(--accent-soft);
  color: var(--accent);
}
.tone-emerald .kpi-icon {
  background: var(--emerald-soft);
  color: var(--emerald);
}
.tone-cyan .kpi-icon {
  background: var(--raised);
  color: var(--graph-cyan);
}
.tone-amber .kpi-icon {
  background: var(--amber-soft);
  color: var(--amber);
}
.tone-rose .kpi-icon {
  background: var(--rose-soft);
  color: var(--rose);
}
.kpi-text strong {
  display: block;
  font-size: 21px;
  font-weight: 700;
  line-height: 1.15;
  color: var(--ink);
}
.kpi-text span {
  display: block;
  font-size: 11.5px;
  color: var(--muted);
  margin-top: 2px;
}

.docs-toolbar {
  flex-wrap: wrap;
  gap: 12px;
}
.toolbar-left,
.toolbar-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.doc-search-input {
  width: 230px;
}
.pill-group {
  display: inline-flex;
  gap: 4px;
  padding: 3px;
  border-radius: 8px;
  background: var(--raised);
  border: 1px solid var(--line);
}
.pill-group button {
  border: 0;
  padding: 4px 9px;
  border-radius: 5px;
  background: transparent;
  color: var(--secondary);
  font-size: 12px;
  font-weight: 550;
}
.pill-group button.active {
  background: var(--surface);
  color: var(--ink);
  font-weight: 650;
  box-shadow: var(--shadow-xs);
}
.meta-cell {
  font-size: 12.5px;
  color: var(--secondary);
  white-space: nowrap;
}
.doc-title-btn {
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--ink);
  font: inherit;
  font-weight: 600;
  text-align: left;
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
  transition: color 0.14s;
}
.doc-title-btn:hover {
  color: var(--accent);
}
.upload-field {
  display: grid;
  gap: 8px;
}
.field-label {
  font-size: 13px;
  font-weight: 500;
  color: var(--ink);
}
.dropzone {
  position: relative;
  display: grid;
  justify-items: center;
  gap: 6px;
  padding: 24px 18px;
  border: 1.5px dashed var(--line-strong, #cbd5e1);
  border-radius: 10px;
  background: var(--quiet);
  text-align: center;
  cursor: pointer;
  transition: border-color 0.16s, background 0.16s, box-shadow 0.16s;
}
.dropzone:hover,
.dropzone.dragging {
  border-color: var(--accent);
  background: var(--accent-soft);
}
.dropzone.filled {
  border-style: solid;
  border-color: var(--accent);
  background: var(--quiet);
}
.dropzone:focus-within {
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.14);
}
.sr-only-input {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  opacity: 0;
  cursor: pointer;
}
.drop-icon {
  font-size: 22px;
  color: var(--accent);
}
.drop-name {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--ink);
}
.drop-hint {
  font-size: 12px;
  color: var(--secondary);
}
@media (max-width: 1120px) {
  .doc-kpi-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
@media (max-width: 767px) {
  .doc-kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .toolbar-left,
  .doc-search-input {
    width: 100%;
  }
}
</style>
