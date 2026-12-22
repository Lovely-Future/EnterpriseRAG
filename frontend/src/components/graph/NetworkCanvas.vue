<script lang="ts">
export const ENTITY_TONES: Record<string, string> = {
  系统服务: 'accent',
  数据存储: 'emerald',
  配置参数: 'amber',
  故障与错误码: 'rose',
  流程规范: 'indigo',
  团队与角色: 'graph-cyan',
}
</script>
<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref, watch } from 'vue'
import cytoscape from 'cytoscape'
import type { Network } from '../../api/overview'
import { ink, theme } from '../../stores/theme'

const props = defineProps<{ graph: Network; layout?: 'concentric' | 'cose'; mini?: boolean }>()
const emit = defineEmits<{ select: [id: number] }>()
const host = ref<HTMLElement>()
let cy: cytoscape.Core | undefined
let observer: ResizeObserver | undefined
let flowRaf = 0
let flowOffset = 0
let hoveredId = ''

function colors(): cytoscape.StylesheetJson {
  const isDark = theme.value === 'dark'
  return [
    {
      selector: 'node',
      style: {
        label: props.mini ? '' : 'data(caption)',
        color: ink('secondary'),
        'font-size': props.mini ? 8 : 10.5,
        'min-zoomed-font-size': props.mini ? 6 : 8,
        'text-valign': 'bottom',
        'text-margin-y': 6,
        width: 'data(size)',
        height: 'data(size)',
        'background-color': 'data(color)',
        'border-width': props.mini ? 1.5 : 2,
        'border-color': ink('surface'),
        'text-outline-color': ink('canvas'),
        'text-outline-width': 2.2,
      },
    },
    {
      selector: 'node.hub',
      style: {
        'min-zoomed-font-size': 0,
        'underlay-color': 'data(color)',
        'underlay-opacity': isDark ? 0.28 : 0.17,
        'underlay-padding': props.mini ? 4 : 8,
        'underlay-shape': 'ellipse',
        'border-width': props.mini ? 2 : 2.5,
        'border-color': isDark ? '#ffffff' : ink('surface'),
        'font-weight': 650,
        color: ink('ink'),
        'z-index': 4,
      },
    },
    {
      selector: 'node.super-hub',
      style: {
        'min-zoomed-font-size': 0,
        'underlay-color': 'data(color)',
        'underlay-opacity': isDark ? 0.42 : 0.25,
        'underlay-padding': props.mini ? 6 : 13,
        'underlay-shape': 'ellipse',
        'border-width': props.mini ? 2.2 : 3,
        'border-color': isDark ? '#f8fafc' : ink('surface'),
        'font-size': props.mini ? 8.5 : 12,
        'font-weight': 700,
        color: ink('ink'),
        'z-index': 6,
      },
    },
    {
      selector: 'edge',
      style: {
        'curve-style': 'bezier',
        width: props.mini ? 1 : 1.35,
        opacity: props.mini ? 0.45 : isDark ? 0.48 : 0.56,
        'line-color': ink('graph-edge'),
        'target-arrow-color': ink('graph-edge'),
        'target-arrow-shape': props.mini ? 'none' : 'triangle',
        'arrow-scale': 0.65,
      },
    },
    { selector: '.dim', style: { opacity: 0.1 } },
    { selector: '.hover-dim', style: { opacity: 0.16 } },
    {
      selector: 'node.focus, node.near, node.hover, node.hover-neighbor',
      style: { label: 'data(shortName)', 'min-zoomed-font-size': 0 },
    },
    {
      selector: 'node.hover',
      style: {
        'underlay-color': 'data(color)',
        'underlay-opacity': isDark ? 0.52 : 0.3,
        'underlay-padding': 14,
        'underlay-shape': 'ellipse',
        'border-width': 3.2,
        'border-color': ink('emerald'),
        color: ink('ink'),
        'font-weight': 700,
        'z-index': 9,
      },
    },
    {
      selector: 'node.hover-neighbor',
      style: {
        'underlay-color': 'data(color)',
        'underlay-opacity': isDark ? 0.28 : 0.18,
        'underlay-padding': 7,
        'underlay-shape': 'ellipse',
        color: ink('ink'),
        'z-index': 7,
      },
    },
    {
      selector: 'node.focus',
      style: {
        'border-width': 4,
        'border-color': ink('accent'),
        'underlay-color': ink('accent'),
        'underlay-opacity': isDark ? 0.45 : 0.26,
        'underlay-padding': 14,
        'underlay-shape': 'ellipse',
        color: ink('ink'),
        'font-weight': 700,
        'z-index': 8,
      },
    },
    {
      selector: 'edge.near, edge.hover-edge',
      style: {
        width: 2.4,
        opacity: 0.95,
        'line-style': 'dashed',
        'line-dash-pattern': [8, 5],
        'line-color': ink('emerald'),
        'target-arrow-color': ink('emerald'),
        'underlay-color': ink('emerald'),
        'underlay-opacity': isDark ? 0.28 : 0.15,
        'underlay-padding': 3,
        'z-index': 7,
      },
    },
    {
      selector: 'edge.hover-edge',
      style: {
        label: props.mini ? '' : 'data(relType)',
        'font-size': 9.5,
        color: ink('ink'),
        'text-background-color': ink('surface'),
        'text-background-opacity': 0.9,
        'text-background-padding': '2px',
        'text-rotation': 'autorotate',
      },
    },
  ]
}

function stopFlow() {
  if (flowRaf) {
    cancelAnimationFrame(flowRaf)
    flowRaf = 0
  }
}

function startFlow() {
  if (props.mini || flowRaf || !cy) return
  let lastTick = 0
  const tick = (now: number) => {
    if (!cy) {
      flowRaf = 0
      return
    }
    const activeEdges = cy.edges('.hover-edge, .near')
    if (!activeEdges.length) {
      flowRaf = 0
      return
    }
    if (now - lastTick >= 48) {
      lastTick = now
      flowOffset = (flowOffset - 1.6) % 26
      activeEdges.style('line-dash-offset', flowOffset)
    }
    flowRaf = requestAnimationFrame(tick)
  }
  flowRaf = requestAnimationFrame(tick)
}

function clearHover() {
  hoveredId = ''
  if (!cy) return
  cy.elements().removeClass('hover hover-neighbor hover-edge hover-dim')
  if (!cy.edges('.near').length) stopFlow()
}

function arrange() {
  if (!cy) return
  const pad = props.mini ? 21 : 48
  if (props.layout === 'cose')
    cy.layout({
      name: 'cose',
      animate: false,
      padding: pad,
      idealEdgeLength: 105,
      nodeRepulsion: () => 13500,
    }).run()
  else
    cy.layout({
      name: 'concentric',
      animate: false,
      padding: pad,
      concentric: (n) => -n.data('ring'),
      levelWidth: () => 1,
      minNodeSpacing: props.mini ? 20 : 42,
      avoidOverlap: true,
      nodeDimensionsIncludeLabels: false,
    }).run()
}

const fallbackTones = ['accent', 'emerald', 'amber', 'rose', 'indigo', 'graph-cyan']
function nodeColor(type: string, types: string[]) {
  const tone = ENTITY_TONES[type] || fallbackTones[Math.max(0, types.indexOf(type)) % fallbackTones.length]
  return ink(tone)
}

function ring(index: number) {
  let level = 0,
    capacity = 1
  while (index >= capacity) {
    index -= capacity
    capacity = 8 * ++level
  }
  return level
}

function paint() {
  if (!cy) return
  stopFlow()
  hoveredId = ''
  const nodes = props.graph.nodes
  const types = [...new Set(nodes.map((n) => n.entity_type))].sort()
  const maxDegree = Math.max(1, ...nodes.map((n) => n.degree))
  const superCut = Math.max(3, Math.ceil(maxDegree * 0.62))
  const hubCut = Math.max(2, Math.ceil(maxDegree * 0.34))

  cy.elements().remove()
  cy.add([
    ...nodes.map((n, index) => {
      const shortName = n.canonical_name.length > 24 ? n.canonical_name.slice(0, 23) + '…' : n.canonical_name
      const isSuperHub = index < 3 && n.degree >= superCut
      const isHub = !isSuperHub && (n.degree >= hubCut || (index < 8 && n.degree >= 2))
      const classes = isSuperHub ? 'super-hub' : isHub ? 'hub' : ''
      return {
        data: {
          id: 'n' + n.id,
          entityType: n.entity_type,
          shortName,
          caption: props.mini ? '' : isSuperHub || isHub || index < 18 ? shortName : '',
          ring: ring(index),
          color: nodeColor(n.entity_type, types),
          size:
            (props.mini ? 9 : isSuperHub ? 24 : isHub ? 19 : 14) +
            Math.min(n.degree, 14) * (props.mini ? 1.8 : 1.9),
        },
        classes,
      }
    }),
    ...props.graph.edges.map((e) => ({
      data: { id: 'e' + e.id, source: 'n' + e.src, target: 'n' + e.dst, relType: e.rel_type },
    })),
  ])
  cy.style(colors())
  arrange()
}

function reset() {
  clearHover()
  stopFlow()
  cy?.elements().removeClass('dim focus near')
  cy?.fit(undefined, props.mini ? 21 : 48)
}

function focus(id: number, hops: 1 | 2) {
  if (!cy) return
  clearHover()
  const node = cy.getElementById('n' + id)
  if (!node.length) return
  let visible = node.closedNeighborhood()
  if (hops === 2) visible = visible.union(visible.nodes().closedNeighborhood())
  cy.elements().removeClass('focus near').addClass('dim')
  visible.removeClass('dim').addClass('near')
  node.addClass('focus')
  cy.fit(visible, 55)
  if (cy.zoom() > 1.6) cy.zoom(1.6).center(visible)
  startFlow()
}

function filterType(entityType?: string) {
  if (!cy) return
  clearHover()
  if (!entityType) {
    reset()
    return
  }
  const matched = cy.nodes().filter((n) => n.data('entityType') === entityType)
  if (!matched.length) {
    stopFlow()
    cy.elements().removeClass('focus near').addClass('dim')
    return
  }
  const connectedEdges = matched.edgesWith(matched)
  cy.elements().removeClass('focus near').addClass('dim')
  matched.removeClass('dim').addClass('near')
  connectedEdges.removeClass('dim').addClass('near')
  cy.fit(matched, 55)
  if (cy.zoom() > 1.5) cy.zoom(1.5).center(matched)
  startFlow()
}

function zoom(factor: number) {
  if (cy) cy.zoom({ level: cy.zoom() * factor, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } })
}

defineExpose({ focus, filterType, reset, zoom })

onMounted(() => {
  cy = cytoscape({
    container: host.value,
    style: colors(),
    autoungrabify: true,
    boxSelectionEnabled: false,
    userZoomingEnabled: !props.mini,
    userPanningEnabled: !props.mini,
    minZoom: 0.05,
    maxZoom: 4,
  })
  if (!props.mini) {
    cy.on('tap', 'node', (e) => emit('select', Number(e.target.id().slice(1))))
    cy.on('mouseover', 'node', (e) => {
      if (!cy) return
      const target = e.target
      hoveredId = target.id()
      cy.elements().removeClass('hover hover-neighbor hover-edge hover-dim')
      const hood = target.closedNeighborhood()
      if (!cy.elements('.focus').length) {
        cy.elements().not(hood).addClass('hover-dim')
      }
      target.addClass('hover')
      hood.nodes().not(target).addClass('hover-neighbor')
      hood.edges().addClass('hover-edge')
      startFlow()
    })
    cy.on('mouseout', 'node', (e) => {
      if (hoveredId === e.target.id()) clearHover()
    })
  }
  paint()
  observer = new ResizeObserver(() => {
    cy?.resize()
    if (!cy?.elements('.focus').length && !cy?.elements('.near').length) cy?.fit(undefined, props.mini ? 21 : 48)
  })
  observer.observe(host.value!)
})

watch(() => props.graph, paint)
watch(() => props.layout, arrange)
watch(
  theme,
  () => {
    if (cy) {
      const types = [...new Set(props.graph.nodes.map((n) => n.entity_type))].sort()
      props.graph.nodes.forEach((n) =>
        cy?.getElementById('n' + n.id).data('color', nodeColor(n.entity_type, types)),
      )
      cy.style(colors())
    }
  },
  { flush: 'post' },
)

onBeforeUnmount(() => {
  stopFlow()
  observer?.disconnect()
  cy?.destroy()
})
</script>
<template>
  <div
    ref="host"
    class="network-canvas"
    :class="{ 'starfield-canvas': !mini }"
    :aria-label="mini ? '知识图谱预览' : '知识图谱画布'"
  ></div>
</template>
<style scoped>
.starfield-canvas {
  background:
    radial-gradient(circle at 50% 48%, color-mix(in srgb, var(--accent) 7%, transparent), transparent 62%),
    radial-gradient(circle at 78% 22%, color-mix(in srgb, var(--emerald) 6%, transparent), transparent 46%),
    radial-gradient(circle at 22% 76%, color-mix(in srgb, var(--indigo) 6%, transparent), transparent 46%);
}
</style>
