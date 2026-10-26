<script setup lang="ts">
// 评测页：按 suite 分页签列历史运行，admin 可发起新运行，选中后通过 getEvalRun 渲染对应 metrics。
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { api, type Schemas } from '@/api/client'
import { dt, errorMessage } from '@/components/shared/format'
import { useAuth } from '@/stores/auth'
import MetricsPanel from './MetricsPanel.vue'

type EvalSuite = Schemas['EvalSuite']
type EvalRun = Schemas['EvalRun']

const SUITES: { value: EvalSuite; label: string; desc: string }[] = [
  { value: 'extraction_eps', label: 'EPS 抽取', desc: 'PDF 抽取的 EPS 与东财字段对比（完全一致率、误差 < 1% 率、按券商分组）' },
  { value: 'rating_norm', label: '评级标准化', desc: 'PDF 原文评级标准化后与东财评级的等级一致率与混淆矩阵' },
  { value: 'retrieval', label: '检索评测', desc: '人工标注题的 Hit@1/3/5 与 MRR，按检索方案对比' },
  { value: 'argument_change', label: '观点变化', desc: '人工标注论点对与 argument_changes 的准确率与混淆矩阵' },
  { value: 'parser_compare', label: '解析对比', desc: 'MinerU 与 Docling 的盈利预测表识别率和 EPS 一致率' },
]

const auth = useAuth()
const suite = ref<EvalSuite>('extraction_eps')
const runs = ref<EvalRun[]>([])
const selected = ref<EvalRun | null>(null)
const loading = ref(false)
const starting = ref(false)
const error = ref('')

let loadSeq = 0
let detailSeq = 0

const currentSuite = computed(() => SUITES.find((s) => s.value === suite.value) ?? SUITES[0])

async function loadRuns() {
  const seq = ++loadSeq
  loading.value = true
  error.value = ''
  selected.value = null
  try {
    const page = await api.get<Schemas['EvalRunPage']>('/evals/runs', { suite: suite.value, size: 20 })
    if (seq !== loadSeq) return
    runs.value = page.items
    if (page.items.length) await selectRun(page.items[0].id)
  } catch (e) {
    if (seq !== loadSeq) return
    error.value = errorMessage(e)
    runs.value = []
    selected.value = null
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

async function selectRun(id: number) {
  const seq = ++detailSeq
  try {
    const run = await api.get<EvalRun>(`/evals/runs/${id}`)
    if (seq === detailSeq) selected.value = run
  } catch (e) {
    if (seq === detailSeq) error.value = errorMessage(e)
  }
}

async function start() {
  starting.value = true
  try {
    const job = await api.post<Schemas['Job']>('/evals/runs', { suite: suite.value })
    ElMessage.success(`已提交任务 #${job.id}，完成后刷新列表`)
    await loadRuns()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    starting.value = false
  }
}

function paramsText(params: Record<string, unknown>): string {
  const entries = Object.entries(params ?? {}).filter(([, v]) => v !== null && v !== undefined && v !== '')
  return entries.length ? entries.map(([k, v]) => `${k}=${String(v)}`).join(' ') : '—'
}

watch(suite, loadRuns)
onMounted(loadRuns)
</script>

<template>
  <div class="evals-page">
    <el-card shadow="never">
      <template #header>
        <div class="page-head">
          <div>
            <strong>评测面板</strong>
            <span class="muted">每次评测结果入库，可看历史</span>
          </div>
          <el-button v-if="auth.isAdmin" type="primary" :loading="starting" @click="start">运行评测</el-button>
        </div>
      </template>

      <el-tabs v-model="suite">
        <el-tab-pane v-for="s in SUITES" :key="s.value" :label="s.label" :name="s.value" />
      </el-tabs>
      <p class="muted suite-desc">{{ currentSuite.desc }}</p>

      <div v-if="loading" class="loading">加载中…</div>
      <el-alert v-else-if="error" :title="error" type="error" :closable="false" show-icon />
      <template v-else>
        <el-empty v-if="!runs.length" description="暂无评测记录" />
        <template v-else>
          <table class="run-table">
            <thead>
              <tr>
                <th>#</th>
                <th>时间</th>
                <th>参数</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="run in runs" :key="run.id" :class="{ active: selected?.id === run.id }">
                <td>{{ run.id }}</td>
                <td>{{ dt(run.created_at) }}</td>
                <td>{{ paramsText(run.params) }}</td>
                <td class="actions">
                  <el-button link type="primary" @click="selectRun(run.id)">查看</el-button>
                </td>
              </tr>
            </tbody>
          </table>

          <MetricsPanel v-if="selected" :suite="selected.suite" :metrics="selected.metrics" />
        </template>
      </template>
    </el-card>
  </div>
</template>

<style scoped>
.page-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.muted {
  color: #6b7280;
  font-size: 13px;
  margin-left: 8px;
}
.suite-desc {
  margin: 4px 0 16px;
}
.loading {
  padding: 24px;
  color: #6b7280;
}
.run-table {
  width: 100%;
  border-collapse: collapse;
  margin-bottom: 20px;
  font-size: 13px;
}
.run-table th,
.run-table td {
  border-bottom: 1px solid #e5e7eb;
  padding: 8px 10px;
  text-align: left;
}
.run-table tbody tr.active {
  background: #ecf5ff;
}
.run-table .actions {
  text-align: right;
}
</style>
