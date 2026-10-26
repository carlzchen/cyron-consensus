<script setup lang="ts">
// Planner-owned: normalized rating 1..5 -> coloured tag (5 买入 .. 1 卖出). Shows raw text on hover.
import { computed } from 'vue'

const props = defineProps<{ level: number | null | undefined; raw?: string | null }>()
const LABELS: Record<number, [string, 'danger' | 'warning' | 'info' | 'success']> = {
  5: ['买入', 'danger'], 4: ['增持', 'warning'], 3: ['中性', 'info'], 2: ['减持', 'success'], 1: ['卖出', 'success'],
}
const label = computed(() => (props.level ? LABELS[props.level] : null))
</script>

<template>
  <el-tooltip v-if="label" :content="raw ?? label[0]" placement="top">
    <el-tag :type="label[1]" size="small">{{ label[0] }}</el-tag>
  </el-tooltip>
  <el-tag v-else size="small" type="info">{{ raw || '—' }}</el-tag>
</template>
