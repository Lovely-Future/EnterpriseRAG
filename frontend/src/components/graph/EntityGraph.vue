<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import cytoscape from 'cytoscape'
import { ink, theme } from '../../stores/theme'
import { Select as TSelect } from 'tdesign-vue-next'
import { errorMessage } from '../../api/client'
import { subgraph } from '../../api/wiki'
const props = defineProps<{ kb: string; entity: number }>()
const emit = defineEmits<{ open: [id: string] }>()
const hops = ref<1 | 2>(1),
  canvas = ref<HTMLElement>(),
  error = ref(''),
  loading = ref(true)
const nodes = ref<Awaited<ReturnType<typeof subgraph>>['nodes']>([])
let graph: cytoscape.Core | undefined
let observer: ResizeObserver | undefined
function dispose() {
  observer?.disconnect()
  graph?.destroy()
  graph = undefined
}
watch(
  () => [props.kb, props.entity, hops.value],
  async (_, __, onCleanup) => {
    let current = true
    onCleanup(() => {
      current = false
      dispose()
    })
    loading.value = true
    error.value = ''
    nodes.value = []
    try {
      const data = await subgraph(props.kb, props.entity, hops.value)
      if (!current) return
      nodes.value = data.nodes
      loading.value = false
      await nextTick()
      if (!current || !canvas.value || !data.nodes.length) return
      graph = cytoscape({
        container: canvas.value,
        autoungrabify: true,
        boxSelectionEnabled: false,
        minZoom: 0.15,
        maxZoom: 3,
        elements: [
          ...data.nodes.map((n) => ({
            data: { id: 'n' + n.id, label: n.canonical_name, wiki: n.wiki_public_id },
            classes: n.id === props.entity ? 'origin' : '',
          })),
          ...data.edges.map((e) => ({
            data: { id: 'e' + e.id, source: 'n' + e.src, target: 'n' + e.dst, label: e.rel_type },
          })),
        ],
        layout: { name: 'breadthfirst', roots: ['n' + props.entity], padding: 36, directed: false },
        style: [
          {
            selector: 'node',
            style: {
              label: 'data(label)',
              'font-size': 12,
              color: ink('ink'),
              'background-color': ink('emerald'),
              'text-margin-y': 6,
              'text-valign': 'bottom',
              width: 24,
              height: 24,
            },
          },
          { selector: 'node.origin', style: { 'background-color': ink('accent'), width: 32, height: 32 } },
          {
            selector: 'edge',
            style: {
              label: 'data(label)',
              width: 1.5,
              'font-size': 10,
              color: ink('secondary'),
              'text-background-color': ink('surface'),
              'text-background-opacity': 1,
              'text-rotation': 'autorotate',
              'curve-style': 'bezier',
              'target-arrow-shape': 'triangle',
              'line-color': ink('graph-edge'),
              'target-arrow-color': ink('graph-edge'),
            },
          },
        ],
      })
      graph.on('tap', 'node', (e) => {
        const id = e.target.data('wiki')
        if (id) emit('open', id)
      })
      observer = new ResizeObserver(() => {
        graph?.resize()
        graph?.fit(undefined, 36)
      })
      observer.observe(canvas.value)
    } catch (e) {
      if (current) error.value = errorMessage(e)
    } finally {
      if (current) loading.value = false
    }
  },
  { immediate: true },
)
watch(theme, () => {
  graph?.style().selector('node').style({color:ink('ink'),'background-color':ink('emerald')})
    .selector('node.origin').style({'background-color':ink('accent')})
    .selector('edge').style({color:ink('secondary'),'text-background-color':ink('surface'),
      'line-color':ink('graph-edge'),'target-arrow-color':ink('graph-edge')}).update()
}, {flush:'post'})
onBeforeUnmount(dispose)
</script>
<template>
  <div class="graph-settings">
    <span>关系范围</span
    ><t-select
      v-model="hops"
      aria-label="关系范围"
      :options="[
        { value: 1, label: '1 跳' },
        { value: 2, label: '2 跳' },
      ]"
    />
  </div>
  <p v-if="loading" role="status">正在读取实体关系…</p>
  <p v-else-if="error" class="error-banner" role="alert">{{ error }}</p>
  <p v-else-if="!nodes.length">这个实体暂无可见关系。</p>
  <template v-else>
    <div ref="canvas" class="entity-canvas" aria-label="实体关系图"></div>
    <div class="graph-links">
      <button
        v-for="n in nodes.filter((n) => n.wiki_public_id)"
        :key="n.id"
        class="link"
        @click="emit('open', n.wiki_public_id!)"
      >
        {{ n.canonical_name }}
      </button>
    </div>
  </template>
</template>
