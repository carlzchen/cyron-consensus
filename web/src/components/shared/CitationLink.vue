<script setup lang="ts">
// Planner-owned: "报告 p.N" link -> opens the PDF page via /reports/{id}/pdf-url (falls back to page text view).
import { ElMessage } from 'element-plus'
import { api, ApiError, type Schemas } from '@/api/client'
import { useRouter } from 'vue-router'

const props = defineProps<{ reportId: string; page: number; label?: string }>()
const router = useRouter()
async function open() {
  try {
    const r = await api.get<Schemas['PdfUrl']>(`/reports/${props.reportId}/pdf-url`, { page: props.page })
    window.open(r.url, '_blank', 'noopener')
  } catch (e) {
    if (e instanceof ApiError && e.code === 'PDF_NOT_AVAILABLE') {
      router.push({ name: 'report', params: { id: props.reportId }, query: { page: String(props.page) } })
    } else ElMessage.error((e as Error).message)
  }
}
</script>

<template>
  <el-link type="primary" :underline="false" @click="open">{{ label ?? `p.${page}` }}</el-link>
</template>
