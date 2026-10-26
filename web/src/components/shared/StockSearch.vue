<script setup lang="ts">
// Planner-owned shared component: CSI 300 stock autocomplete. Emits `select` with the 6-digit code.
import { ref } from 'vue'
import { api, type Schemas } from '@/api/client'

const emit = defineEmits<{ select: [code: string] }>()
const value = ref('')

async function query(q: string, cb: (items: { value: string; code: string }[]) => void) {
  if (!q) return cb([])
  const page = await api.get<Schemas['StockPage']>('/stocks', { q, size: 10 })
  cb(page.items.map((s) => ({ value: `${s.code} ${s.name}`, code: s.code })))
}
function onSelect(item: Record<string, unknown>) {
  emit('select', String(item.code))
  value.value = ''
}
</script>

<template>
  <el-autocomplete v-model="value" :fetch-suggestions="query" placeholder="代码 / 名称" clearable @select="onSelect" />
</template>
