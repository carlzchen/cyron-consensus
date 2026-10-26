<script setup lang="ts">
// Consensus history: mean line plus the high/low range from the API snapshots.
import { computed } from 'vue'
import { use } from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, LegendComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import VChart from 'vue-echarts'
import type { Schemas } from '@/api/client'

use([LineChart, GridComponent, TooltipComponent, LegendComponent, CanvasRenderer])

const props = defineProps<{ points: Schemas['ConsensusPoint'][] }>()

const option = computed(() => ({
  tooltip: { trigger: 'axis' },
  legend: { data: ['均值', '最高', '最低'] },
  grid: { left: 56, right: 24, top: 44, bottom: 36 },
  xAxis: { type: 'category', boundaryGap: false, data: props.points.map((p) => p.asof_date) },
  yAxis: { type: 'value', scale: true },
  series: [
    {
      name: '均值',
      type: 'line',
      smooth: true,
      showSymbol: false,
      data: props.points.map((p) => Number(p.mean)),
    },
    {
      name: '最高',
      type: 'line',
      smooth: true,
      showSymbol: false,
      lineStyle: { type: 'dashed' },
      data: props.points.map((p) => Number(p.high)),
    },
    {
      name: '最低',
      type: 'line',
      smooth: true,
      showSymbol: false,
      lineStyle: { type: 'dashed' },
      data: props.points.map((p) => Number(p.low)),
    },
  ],
}))
</script>

<template>
  <v-chart class="history-chart" :option="option" autoresize />
</template>

<style scoped>
.history-chart {
  width: 100%;
  height: 320px;
}
</style>
