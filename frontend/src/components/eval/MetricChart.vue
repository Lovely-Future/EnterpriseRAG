<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { init, use, type EChartsType } from 'echarts/core'
import { BarChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, AriaComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { strategies, type Metric } from '../../api/evaluation'
import { theme, ink } from '../../stores/theme'

use([BarChart, GridComponent, TooltipComponent, AriaComponent, CanvasRenderer])

const props = defineProps<{
  metric: Metric
  values: (number | null)[]
  zoomed?: boolean
}>()

const host = ref<HTMLElement>()
let chart: EChartsType, observer: ResizeObserver

const axisRange = computed(() => {
  const valid = props.values.filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
  const isPct = props.metric.unit === '%'
  const isMrr = props.metric.key === 'mrr'
  const lowerBetter = ['p95_latency_ms', 'acl_leak_rate', 'total_tokens'].includes(props.metric.key)

  if (!valid.length || (!isPct && !isMrr) || lowerBetter || !props.zoomed) {
    return {
      min: 0,
      max: isPct ? 100 : isMrr ? 1 : undefined,
      focused: false,
    }
  }
  const minVal = Math.min(...valid)
  const maxVal = Math.max(...valid)
  if (isPct) {
    if (minVal < 35 || maxVal - minVal < 0.05) {
      return { min: 0, max: 100, focused: false }
    }
    const floor = Math.max(0, Math.floor((minVal - 6) / 10) * 10)
    return { min: floor, max: 100, focused: floor > 0 }
  }
  // MRR in [0, 1]
  if (minVal < 0.35 || maxVal - minVal < 0.002) {
    return { min: 0, max: 1, focused: false }
  }
  const floor = Math.max(0, Math.floor((minVal - 0.06) * 10) / 10)
  return { min: floor, max: 1, focused: floor > 0 }
})

function formatBarLabel(v: number | null, idx: number): string {
  if (v === null) return '—'
  const base = props.values[0]
  const unit = props.metric.unit
  const main =
    unit === '%'
      ? v.toFixed(2) + '%'
      : unit === ''
        ? v.toFixed(3)
        : unit === 'ms'
          ? Math.round(v).toLocaleString('zh-CN') + ' ms'
          : Math.round(v).toLocaleString('zh-CN')

  if (idx === 0 || base === null || !Number.isFinite(base)) return main
  const diff = v - base
  if (Math.abs(diff) < 1e-4) return main
  if (unit === '%') {
    return `${main}  (${diff > 0 ? '+' : ''}${diff.toFixed(2)}pp)`
  }
  if (unit === '') {
    return `${main}  (${diff > 0 ? '+' : ''}${diff.toFixed(3)})`
  }
  return main
}

function draw() {
  const { min, max } = axisRange.value
  chart?.setOption(
    {
      animation: false,
      textStyle: { color: ink('secondary') },
      aria: { enabled: true },
      grid: { left: 6, right: 118, top: 10, bottom: 8, containLabel: true },
      tooltip: { trigger: 'axis', renderMode: 'richText' },
      xAxis: {
        type: 'value',
        axisLabel: {
          color: ink('muted'),
          formatter: (val: number) => (props.metric.unit === '%' ? `${val}%` : String(val)),
        },
        splitLine: { lineStyle: { color: ink('line') } },
        min,
        max,
      },
      yAxis: {
        type: 'category',
        inverse: true,
        axisLabel: { color: ink('secondary'), fontWeight: 550 },
        data: strategies.map((s) => s.label),
        axisTick: { show: false },
        axisLine: { show: false },
      },
      series: [
        {
          type: 'bar',
          barMaxWidth: 22,
          itemStyle: { borderRadius: [0, 5, 5, 0] },
          label: {
            show: true,
            position: 'right',
            distance: 8,
            fontSize: 12,
            fontWeight: 600,
            color: ink('ink'),
            formatter: (params: { dataIndex: number; value: number | null }) =>
              formatBarLabel(
                typeof params.value === 'number' ? params.value : null,
                params.dataIndex,
              ),
          },
          data: props.values.map((v, i) => ({
            value: v,
            itemStyle: { color: ['muted', 'accent', 'emerald', 'indigo'].map(ink)[i] },
          })),
        },
      ],
    },
    true,
  )
}

onMounted(() => {
  chart = init(host.value!)
  draw()
  observer = new ResizeObserver(() => chart.resize())
  observer.observe(host.value!)
})

watch(() => [props.metric, props.values, props.zoomed, theme.value], draw, { flush: 'post' })

onBeforeUnmount(() => {
  observer?.disconnect()
  chart?.dispose()
})
</script>
<template>
  <div class="chart-wrap">
    <div ref="host" class="eval-chart" :aria-label="metric.label + '四档策略对比'"></div>
    <p v-if="axisRange.focused" class="axis-note">
      已启用局部聚焦刻度（{{
        metric.unit === '%' ? `${axisRange.min}% – 100%` : `${axisRange.min} – 1.0`
      }}），放大高分段策略差异，括号内为相比向量检索基线的差值。
    </p>
  </div>
</template>
<style scoped>
.chart-wrap {
  display: grid;
  gap: 6px;
}
.axis-note {
  font-size: 11.5px;
  color: var(--muted);
  text-align: right;
}
</style>
