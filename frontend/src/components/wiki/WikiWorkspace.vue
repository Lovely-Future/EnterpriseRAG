<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import {
  Button as TButton,
  Dialog as TDialog,
  Input as TInput,
  Select as TSelect,
} from 'tdesign-vue-next'
import {
  AddIcon,
  ErrorTriangleIcon,
  BookOpenIcon,
  LayersIcon,
  RefreshIcon,
  RelationIcon,
  SearchIcon,
} from 'tdesign-icons-vue-next'
import { errorMessage, type Library } from '../../api/client'
import {
  createTopic,
  pageKinds,
  proposals,
  wikiIndex,
  type Proposal,
  type WikiEntry,
} from '../../api/wiki'
import WikiArticle from './WikiArticle.vue'
import ProposalList from './ProposalList.vue'

const props = defineProps<{ library: Library; initialPage?: string; reviewsFirst?: boolean }>()
const editable = computed(() => props.library.my_role !== 'viewer')
const entries = ref<WikiEntry[]>([]),
  reviews = ref<Proposal[]>([])
const selected = ref(''),
  tab = ref<'pages' | 'reviews'>(props.reviewsFirst ? 'reviews' : 'pages'),
  search = ref(''),
  kindFilter = ref<'all' | keyof typeof pageKinds>('all')

const loading = ref(true),
  error = ref(''),
  revision = ref(0)
const creating = ref(false),
  saving = ref(false),
  formError = ref('')
const form = reactive({ title: '', topic_key: '', seed_query: '' })

const pending = computed(() => reviews.value.filter((p) => p.status === 'pending').length)
const entityPageCount = computed(() => entries.value.filter((p) => p.page_type === 'entity').length)
const topicPageCount = computed(() => entries.value.filter((p) => p.page_type !== 'entity').length)

const filteredEntries = computed(() => {
  const kw = search.value.trim().toLowerCase()
  return entries.value.filter((p) => {
    if (kindFilter.value !== 'all' && p.page_type !== kindFilter.value) return false
    if (kw && !p.title.toLowerCase().includes(kw)) return false
    return true
  })
})

const groups = computed(() =>
  Object.entries(pageKinds)
    .map(([kind, label]) => ({
      kind: kind as keyof typeof pageKinds,
      label,
      pages: filteredEntries.value.filter((p) => p.page_type === kind),
    }))
    .filter((g) => g.pages.length > 0 || (kindFilter.value === 'all' && !search.value.trim())),
)

const pageSelectOptions = computed(() =>
  groups.value
    .filter((g) => g.pages.length > 0)
    .map((g) => ({
      group: g.label,
      children: g.pages.map((p) => ({ label: p.title, value: p.public_id })),
    })),
)

let generation = 0
async function load(prefer = selected.value) {
  const id = ++generation
  loading.value = true
  error.value = ''
  try {
    const [pages, changes] = await Promise.all([
      wikiIndex(props.library.public_id),
      proposals(props.library.public_id),
    ])
    if (id !== generation) return
    entries.value = pages
    reviews.value = changes
    selected.value = pages.some((p) => p.public_id === prefer) ? prefer : pages[0]?.public_id || ''
    revision.value++
  } catch (e) {
    if (id === generation) {
      entries.value = []
      reviews.value = []
      selected.value = ''
      error.value = errorMessage(e)
    }
  } finally {
    if (id === generation) loading.value = false
  }
}

function openCreate() {
  Object.assign(form, { title: '', topic_key: '', seed_query: '' })
  formError.value = ''
  creating.value = true
}

async function create() {
  if (saving.value || !editable.value) return
  saving.value = true
  formError.value = ''
  try {
    const page = await createTopic(props.library.public_id, form)
    creating.value = false
    tab.value = 'pages'
    await load(page.public_id)
  } catch (e) {
    formError.value = errorMessage(e)
  } finally {
    saving.value = false
  }
}

function openPage(id: string) {
  selected.value = id
  tab.value = 'pages'
}

onMounted(() => load(props.initialPage))
</script>
<template>
  <!-- Top 4-Card Wiki Overview Bar -->
  <div v-if="!loading && !error" class="wiki-kpi-grid" aria-label="Wiki 百科统计">
    <div class="wiki-kpi-card">
      <span class="wk-icon"><BookOpenIcon /></span>
      <div>
        <strong>{{ entries.length }}</strong>
        <span>百科总页数</span>
      </div>
    </div>
    <div class="wiki-kpi-card">
      <span class="wk-icon emerald"><RelationIcon /></span>
      <div>
        <strong>{{ entityPageCount }}</strong>
        <span>实体词条页</span>
      </div>
    </div>
    <div class="wiki-kpi-card">
      <span class="wk-icon cyan"><LayersIcon /></span>
      <div>
        <strong>{{ topicPageCount }}</strong>
        <span>专题归纳页</span>
      </div>
    </div>
    <button
      type="button"
      class="wiki-kpi-card clickable"
      :class="{ warn: pending > 0 }"
      @click="tab = 'reviews'"
    >
      <span class="wk-icon amber"><ErrorTriangleIcon /></span>
      <div>
        <strong>{{ pending }}</strong>
        <span>待审提案 ›</span>
      </div>
    </button>
  </div>

  <div class="gov-toolbar">
    <div class="gov-tabs" aria-label="Wiki 视图">
      <button :aria-pressed="tab === 'pages'" @click="tab = 'pages'">百科目录</button>
      <button :aria-pressed="tab === 'reviews'" @click="tab = 'reviews'">
        冲突提案 <span v-if="pending" class="pending-pill">{{ pending }}</span>
      </button>
    </div>
    <div class="gov-actions">
      <t-button variant="outline" aria-label="刷新百科" :disabled="loading" @click="load()">
        <RefreshIcon />
      </t-button>
      <t-button v-if="editable" theme="primary" @click="openCreate">
        <template #icon><AddIcon /></template>创建手动专题
      </t-button>
    </div>
  </div>

  <p v-if="loading" role="status" class="gov-status">正在读取百科…</p>
  <p v-else-if="error" role="alert" class="error-banner">{{ error }}</p>
  <ProposalList
    v-else-if="tab === 'reviews'"
    :items="reviews"
    :entries="entries"
    :editable="editable"
    @refresh="load()"
  />
  <div v-else-if="entries.length" class="wiki-layout">
    <div class="wiki-page-picker">
      <span>切换页面</span>
      <t-select v-model="selected" aria-label="切换页面" :options="pageSelectOptions" />
    </div>

    <div class="wiki-sidebar">
      <div class="panel wiki-filter-box">
        <t-input
          v-model="search"
          clearable
          aria-label="搜索百科页面"
          placeholder="搜索词条或专题名"
        >
          <template #prefix-icon><SearchIcon /></template>
        </t-input>
        <div class="wiki-kind-pills">
          <button
            type="button"
            :class="{ active: kindFilter === 'all' }"
            @click="kindFilter = 'all'"
          >
            全部
          </button>
          <button
            v-for="(label, kind) in pageKinds"
            :key="kind"
            type="button"
            :class="{ active: kindFilter === kind }"
            @click="kindFilter = kind"
          >
            {{ label }}
          </button>
        </div>
      </div>

      <nav class="panel wiki-tree" aria-label="百科目录">
        <p v-if="!filteredEntries.length" class="tree-empty">无匹配词条</p>
        <details v-for="group in groups" :key="group.kind" open>
          <summary>
            {{ group.label }} <small>{{ group.pages.length }}</small>
          </summary>
          <button
            v-for="p in group.pages"
            :key="p.public_id"
            :aria-current="selected === p.public_id ? 'page' : undefined"
            @click="openPage(p.public_id)"
          >
            <span class="entry-title">{{ p.title }}</span>
            <em class="rev-tag">v{{ p.revision_no }}</em>
          </button>
        </details>
      </nav>
    </div>

    <WikiArticle
      v-if="selected"
      :key="selected + ':' + revision"
      :id="selected"
      :library="library"
      @open="openPage"
      @refresh="load()"
    />
  </div>
  <div v-else class="empty panel">
    <span class="empty-badge"><BookOpenIcon /></span>
    <h2>暂无百科页面</h2>
    <p>文档编译后，实体页和自动专题会出现在这里。</p>
  </div>

  <t-dialog
    v-if="creating"
    :visible="true"
    header="创建手动专题"
    dialog-class-name="gov-dialog"
    :footer="false"
    :close-on-overlay-click="false"
    @close="!saving && (creating = false)"
  >
    <form class="stack" @submit.prevent="create">
      <div class="field">
        <span>专题名称</span>
        <t-input v-model="form.title" required :maxlength="200" />
      </div>
      <div class="field">
        <span>专题键</span>
        <t-input
          v-model="form.topic_key"
          required
          :maxlength="200"
          placeholder="同一知识库内唯一，例如 gateway-recovery"
        />
      </div>
      <div class="field">
        <span>种子查询</span>
        <t-input
          v-model="form.seed_query"
          required
          :maxlength="1000"
          placeholder="输入用于检索原文的问题或关键词"
        />
      </div>
      <p v-if="formError" role="alert" class="error-banner">{{ formError }}</p>
      <t-button
        type="submit"
        :loading="saving"
        :disabled="!form.title.trim() || !form.topic_key.trim() || !form.seed_query.trim()"
      >
        创建专题
      </t-button>
    </form>
  </t-dialog>
</template>
<style scoped>
.wiki-kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}
.wiki-kpi-card {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 13px 16px;
  border-radius: 12px;
  border: 1px solid var(--line);
  background: var(--surface);
  text-align: left;
}
.wiki-kpi-card.clickable {
  cursor: pointer;
  transition: border-color 0.14s, background 0.14s;
}
.wiki-kpi-card.clickable:hover {
  border-color: var(--line-strong);
  background: var(--quiet);
}
.wiki-kpi-card.warn {
  border-color: color-mix(in srgb, var(--amber) 45%, var(--line));
  background: color-mix(in srgb, var(--amber-soft) 35%, var(--surface));
}
.wk-icon {
  width: 36px;
  height: 36px;
  border-radius: 9px;
  display: grid;
  place-items: center;
  font-size: 17px;
  background: var(--accent-soft);
  color: var(--accent);
  flex: none;
}
.wk-icon.emerald {
  background: var(--emerald-soft);
  color: var(--emerald);
}
.wk-icon.cyan {
  background: var(--raised);
  color: var(--graph-cyan);
}
.wk-icon.amber {
  background: var(--amber-soft);
  color: var(--amber);
}
.wiki-kpi-card strong {
  display: block;
  font-size: 21px;
  font-weight: 700;
  line-height: 1.15;
  color: var(--ink);
}
.wiki-kpi-card span:not(.wk-icon) {
  display: block;
  font-size: 11.5px;
  color: var(--muted);
  margin-top: 2px;
}
.pending-pill {
  display: inline-block;
  margin-left: 4px;
  padding: 0 6px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 650;
  background: var(--amber-soft);
  color: var(--amber);
}
.wiki-sidebar {
  display: grid;
  gap: 10px;
}
.wiki-filter-box {
  padding: 10px;
  display: grid;
  gap: 8px;
}
.wiki-kind-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.wiki-kind-pills button {
  border: 1px solid var(--line);
  padding: 3px 8px;
  border-radius: 6px;
  background: var(--quiet);
  color: var(--secondary);
  font-size: 11.5px;
  font-weight: 550;
}
.wiki-kind-pills button.active {
  border-color: color-mix(in srgb, var(--emerald) 45%, transparent);
  background: var(--emerald-soft);
  color: var(--emerald);
  font-weight: 650;
}
.tree-empty {
  padding: 18px 10px;
  text-align: center;
  font-size: 12.5px;
  color: var(--muted);
}
.wiki-tree button {
  display: flex !important;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.entry-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rev-tag {
  font-style: normal;
  font-size: 10.5px;
  color: var(--muted);
  flex: none;
}
@media (max-width: 960px) {
  .wiki-kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 767px) {
  .wiki-sidebar {
    order: -1;
  }
}
</style>
