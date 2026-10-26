<script setup lang="ts">
// Thin wrapper around vue-echarts so every chart on the page gets the same sizing/resize behaviour.
import type { EChartsOption } from 'echarts'
import { use } from 'echarts/core'
import { BarChart, LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import VChart from 'vue-echarts'

use([BarChart, LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

defineProps<{ option: EChartsOption }>()
</script>

<template>
  <div class="echart">
    <v-chart :option="option" autoresize />
  </div>
</template>

<style scoped>
.echart {
  width: 100%;
  height: 320px;
}
</style>
