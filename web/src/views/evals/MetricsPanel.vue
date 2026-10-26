<script setup lang="ts">
// Renders the per-suite metrics documented in src/consensus/evals/README.md.
import { computed } from 'vue'
import type { Schemas } from '@/api/client'
import { num } from '@/components/shared/format'
import {
  LABEL_LABELS,
  RATING_LABELS,
  brokerRows,
  confusionView,
  modeRows,
  parserRows,
  rate,
  text,
  worstRows,
  type Metrics,
} from './metrics'

const props = defineProps<{ suite: Schemas['EvalSuite']; metrics: Metrics }>()

const TITLES: Record<Schemas['EvalSuite'], string> = {
  extraction_eps: 'EPS 抽取 vs 东财',
  rating_norm: '评级标准化 vs 东财',
  retrieval: '检索评测',
  argument_change: '观点变化',
  parser_compare: '解析器对比',
}

const title = computed(() => TITLES[props.suite])
const nText = computed(() => text(props.metrics.n))
const modes = computed(() => modeRows(props.metrics))
const brokers = computed(() => brokerRows(props.metrics))
const worst = computed(() => worstRows(props.metrics))
const parser = computed(() => parserRows(props.metrics))
const ratingConfusion = computed(() => confusionView(props.metrics, RATING_LABELS))
const labelConfusion = computed(() => confusionView(props.metrics, LABEL_LABELS))
</script>

<template>
  <div class="metrics-panel">
    <div class="metrics-head">
      <strong>{{ title }}</strong>
      <span class="muted">样本数 {{ nText }}</span>
    </div>

    <template v-if="suite === 'retrieval'">
      <table class="metrics-table retrieval-table">
        <thead>
          <tr>
            <th>方案</th>
            <th>Hit@1</th>
            <th>Hit@3</th>
            <th>Hit@5</th>
            <th>MRR</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in modes" :key="row.key">
            <td>{{ row.label }}</td>
            <td>{{ rate(row.hit1) }}</td>
            <td>{{ rate(row.hit3) }}</td>
            <td>{{ rate(row.hit5) }}</td>
            <td>{{ num(row.mrr, 3) }}</td>
          </tr>
        </tbody>
      </table>
    </template>

    <template v-else-if="suite === 'extraction_eps'">
      <el-descriptions :column="2" border size="small">
        <el-descriptions-item label="完全一致率">{{ rate(metrics.exact_rate, 2) }}</el-descriptions-item>
        <el-descriptions-item label="相对误差 < 1%">{{ rate(metrics.within_1pct_rate, 2) }}</el-descriptions-item>
      </el-descriptions>

      <h5>按券商</h5>
      <table class="metrics-table broker-table">
        <thead><tr><th>券商</th><th>样本数</th><th>完全一致率</th></tr></thead>
        <tbody>
          <tr v-for="row in brokers" :key="row.broker">
            <td>{{ row.broker }}</td>
            <td>{{ text(row.n) }}</td>
            <td>{{ rate(row.exact_rate, 2) }}</td>
          </tr>
        </tbody>
      </table>

      <template v-if="worst.length">
        <h5>误差最大的样本</h5>
        <table class="metrics-table worst-table">
          <thead><tr><th>报告</th><th>财年</th><th>东财</th><th>PDF</th></tr></thead>
          <tbody>
            <tr v-for="row in worst" :key="`${row.report_id}-${row.fy}`">
              <td>{{ row.report_id }}</td>
              <td>{{ row.fy }}</td>
              <td>{{ row.em }}</td>
              <td>{{ row.pdf }}</td>
            </tr>
          </tbody>
        </table>
      </template>
    </template>

    <template v-else-if="suite === 'rating_norm'">
      <el-descriptions :column="1" border size="small">
        <el-descriptions-item label="等级一致率">{{ rate(metrics.agree_rate, 2) }}</el-descriptions-item>
      </el-descriptions>
      <h5>混淆矩阵</h5>
      <table class="metrics-table confusion-table">
        <thead>
          <tr>
            <th>东财 \ PDF</th>
            <th v-for="col in ratingConfusion.columns" :key="col.key">{{ col.label }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in ratingConfusion.rows" :key="row.key">
            <th>{{ row.label }}</th>
            <td v-for="(cell, i) in row.cells" :key="i">{{ cell ?? '—' }}</td>
          </tr>
        </tbody>
      </table>
    </template>

    <template v-else-if="suite === 'argument_change'">
      <el-descriptions :column="1" border size="small">
        <el-descriptions-item label="准确率">{{ rate(metrics.accuracy, 2) }}</el-descriptions-item>
      </el-descriptions>
      <h5>混淆矩阵</h5>
      <table class="metrics-table confusion-table">
        <thead>
          <tr>
            <th>人工 \ 系统</th>
            <th v-for="col in labelConfusion.columns" :key="col.key">{{ col.label }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in labelConfusion.rows" :key="row.key">
            <th>{{ row.label }}</th>
            <td v-for="(cell, i) in row.cells" :key="i">{{ cell ?? '—' }}</td>
          </tr>
        </tbody>
      </table>
    </template>

    <template v-else-if="suite === 'parser_compare'">
      <table class="metrics-table parser-table">
        <thead>
          <tr>
            <th>解析器</th>
            <th>表格识别率</th>
            <th>EPS 一致率</th>
            <th>平均耗时（秒）</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in parser" :key="row.key">
            <td>{{ row.label }}</td>
            <td>{{ rate(row.table_found_rate, 2) }}</td>
            <td>{{ rate(row.eps_exact_rate, 2) }}</td>
            <td>{{ num(row.avg_seconds, 1) }}</td>
          </tr>
        </tbody>
      </table>
    </template>
  </div>
</template>

<style scoped>
.metrics-head {
  display: flex;
  align-items: baseline;
  gap: 12px;
  margin-bottom: 12px;
}
.muted {
  color: #6b7280;
  font-size: 13px;
}
.metrics-table {
  border-collapse: collapse;
  margin-bottom: 16px;
  font-size: 13px;
}
.metrics-table th,
.metrics-table td {
  border: 1px solid #e5e7eb;
  padding: 6px 10px;
  text-align: right;
}
.metrics-table th:first-child,
.metrics-table td:first-child {
  text-align: left;
}
.metrics-table thead th {
  background: #f9fafb;
}
h5 {
  margin: 16px 0 8px;
}
</style>
