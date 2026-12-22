<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Button as TButton, Select as TSelect } from 'tdesign-vue-next'
import { AddIcon, CloseIcon, MinusIcon, FullscreenIcon, RelationIcon } from 'tdesign-icons-vue-next'
import { libraries, errorMessage, type Library } from '../api/client'
import { graphOverview, type Network, type GraphNode } from '../api/overview'
import NetworkCanvas, { ENTITY_TONES } from '../components/graph/NetworkCanvas.vue'

const route = useRoute()
const bases = ref<Library[]>([]),
  kb = ref(''),
  graph = ref<Network>(),
  selected = ref<GraphNode>(),
  activeType = ref('')
const layout = ref<'concentric' | 'cose'>('concentric'),
  hops = ref<1 | 2>(1),
  search = ref<number>(),
  canvas = ref<InstanceType<typeof NetworkCanvas>>()
const loading = ref(true),
  error = ref(''),
  drawer = ref(false)

const distribution = computed(() => {
  const nodes = graph.value?.nodes
  if (!nodes?.length) return []
  const counts: Record<GraphNode['entity_type'], number> = {
    系统服务: 0,
    数据存储: 0,
    配置参数: 0,
    故障与错误码: 0,
    流程规范: 0,
    团队与角色: 0,
  }
  for (const node of nodes) counts[node.entity_type]++
  return Object.entries(counts)
})

const edges = computed(
  () => graph.value?.edges.filter((e) => e.src === selected.value?.id || e.dst === selected.value?.id) || [],
)
const names = computed(() => new Map(graph.value?.nodes.map((n) => [n.id, n.canonical_name])))
let ticket = 0

async function load() {
  const seq = ++ticket
  graph.value = undefined
  selected.value = undefined
  activeType.value = ''
  search.value = undefined
  drawer.value = false
  error.value = ''
  if (!kb.value) {
    loading.value = false
    return
  }
  loading.value = true
  try {
    const data = await graphOverview(kb.value, 120)
    if (seq === ticket) graph.value = data
  } catch (e) {
    if (seq === ticket) error.value = errorMessage(e)
  } finally {
    if (seq === ticket) loading.value = false
  }
}

async function init() {
  loading.value = true
  error.value = ''
  try {
    bases.value = (await libraries()).filter((k) => k.enable_graph)
    const id =
      bases.value.find((k) => k.public_id === route.query.kb)?.public_id || bases.value[0]?.public_id || ''
    if (id === kb.value) await load()
    else kb.value = id
  } catch (e) {
    error.value = errorMessage(e)
    loading.value = false
  }
}

function choose(id: number) {
  const node = graph.value?.nodes.find((n) => n.id === id)
  if (!node) return
  activeType.value = ''
  selected.value = node
  search.value = id
  hops.value = 1
  drawer.value = true
  canvas.value?.focus(id, 1)
}

function toggleType(name: string, count: number) {
  if (!count) return
  if (activeType.value === name) {
    fit()
    return
  }
  selected.value = undefined
  search.value = undefined
  drawer.value = false
  activeType.value = name
  canvas.value?.filterType(name)
}

function fit() {
  selected.value = undefined
  activeType.value = ''
  search.value = undefined
  drawer.value = false
  canvas.value?.reset()
}

watch(kb, load)
watch(layout, fit)
watch(hops, (h) => {
  if (selected.value) canvas.value?.focus(selected.value.id, h)
})
onMounted(init)
</script>
<template>
  <section class="page-shell atlas">
    <header class="top-bar">
      <div class="top-bar-left"><h1>知识图谱</h1></div>
      <t-select
        v-if="bases.length"
        class="atlas-base"
        aria-label="选择知识库"
        v-model="kb"
        :options="bases.map((k) => ({ value: k.public_id, label: k.name }))"
      />
    </header>
    <div class="atlas-content">
      <div class="atlas-stats">
        <div>
          <span>节点数</span><strong>{{ graph?.nodes.length ?? '—' }}</strong>
        </div>
        <div>
          <span>关系数</span><strong>{{ graph?.edges.length ?? '—' }}</strong>
        </div>
        <div>
          <span>实体类型分布（点击图例筛选）</span>
          <p class="type-list">
            <span
              v-for="[name, count] in distribution"
              :key="name"
              role="button"
              :tabindex="count ? 0 : -1"
              :aria-pressed="activeType === name"
              class="type-chip"
              :class="{ active: activeType === name, empty: !count }"
              @click="toggleType(name, count)"
              @keydown.enter.prevent="toggleType(name, count)"
              @keydown.space.prevent="toggleType(name, count)"
            ><i class="type-dot" :style="{ background: 'var(--' + (ENTITY_TONES[name] || 'accent') + ')' }" />{{ name }} <b>{{ count }}</b></span><span v-if="!distribution.length">—</span>
          </p>
        </div>
        <div>
          <span>选中实体度数</span><strong>{{ selected?.degree ?? '—' }}</strong>
        </div>
      </div>

      <div class="atlas-workspace" :class="{ 'has-inspector': drawer && !!selected }">
        <section class="atlas-stage">
          <div class="atlas-tools">
            <t-select
              v-model="search"
              filterable
              clearable
              placeholder="搜索实体名称"
              aria-label="搜索实体名称"
              :disabled="!graph?.nodes.length"
              :options="graph?.nodes.map((n) => ({ value: n.id, label: n.canonical_name })) || []"
              @change="(v) => (typeof v === 'number' ? choose(v) : fit())"
            />
            <t-select
              v-model="layout"
              aria-label="图谱布局"
              :options="[
                { value: 'concentric', label: '同心辐射' },
                { value: 'cose', label: '力导向' },
              ]"
            />
            <t-button variant="outline" @click="fit" :disabled="!graph?.nodes.length">
              <template #icon><FullscreenIcon /></template>适配全图
            </t-button>
          </div>
          <div v-if="loading || error || !graph?.nodes.length" class="observ-empty">
            <RelationIcon />
            <strong>{{
              loading
                ? '正在读取图谱…'
                : error
                  ? '图谱读取失败'
                  : bases.length
                    ? '暂无活跃关系'
                    : '暂无已启用图谱的知识库'
            }}</strong>
            <span v-if="error">{{ error }}</span>
            <button v-if="error" class="link" @click="init">重试</button>
            <RouterLink v-else-if="!loading" class="link" :to="kb ? '/kbs/' + kb + '/documents' : '/kbs'">
              {{ kb ? '管理来源文档' : '前往知识库' }}
            </RouterLink>
          </div>
          <template v-else>
            <NetworkCanvas ref="canvas" :graph="graph" :layout="layout" @select="choose" />
            <div class="atlas-zoom">
              <button aria-label="放大" @click="canvas?.zoom(1.3)"><AddIcon /></button>
              <button aria-label="缩小" @click="canvas?.zoom(1 / 1.3)"><MinusIcon /></button>
            </div>
          </template>
        </section>

        <aside v-if="drawer && selected" class="atlas-inspector" aria-label="实体属性">
          <header class="inspector-head">
            <span>实体属性</span>
            <button type="button" class="inspector-close" aria-label="关闭属性面板" @click="drawer = false">
              <CloseIcon />
            </button>
          </header>
          <div class="entity-inspector">
            <h2>{{ selected.canonical_name }}</h2>
            <dl>
              <dt>实体类型</dt>
              <dd>{{ selected.entity_type }}</dd>
              <dt>别名</dt>
              <dd>{{ selected.aliases.join('、') || '暂无可见别名' }}</dd>
              <dt>关联关系数</dt>
              <dd>{{ selected.degree }}</dd>
            </dl>
            <div class="field">
              <span>聚焦范围</span>
              <t-select
                v-model="hops"
                aria-label="聚焦范围"
                :options="[
                  { value: 1, label: '1 跳邻域' },
                  { value: 2, label: '2 跳邻域' },
                ]"
              />
            </div>
            <h3>当前图中关联关系</h3>
            <ul>
              <li v-for="e in edges" :key="e.id">
                <small>{{ e.rel_type }}</small>
                <button class="link" @click="choose(e.src === selected.id ? e.dst : e.src)">
                  {{ names.get(e.src === selected.id ? e.dst : e.src) }}
                </button>
              </li>
            </ul>
            <RouterLink
              v-if="selected.wiki_public_id"
              class="detail-link"
              :to="{ path: '/wiki', query: { kb, page: selected.wiki_public_id } }"
            >
              打开实体 Wiki 页 ↗
            </RouterLink>
            <span v-else class="muted">暂无可见实体 Wiki 页</span>
          </div>
        </aside>
      </div>
    </div>
  </section>
</template>
<style scoped>
.type-chip {
  cursor: pointer;
  user-select: none;
  transition: border-color 0.14s, background 0.14s;
}
.type-chip:hover:not(.empty) {
  border-color: var(--line-strong);
}
.type-chip.active {
  border-color: var(--emerald);
  background: var(--emerald-soft);
  color: var(--ink);
}
.type-chip.empty {
  opacity: 0.55;
  cursor: default;
}
.type-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: none;
}
</style>
