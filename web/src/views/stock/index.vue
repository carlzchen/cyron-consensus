<script setup lang="ts">
// Stock page: consensus (FY1-FY3 + per-broker latest), consensus history chart,
// revisions, unique views, first movers and the report list for one stock.
import { computed, ref, watch } from 'vue'
import { api, type Schemas } from '@/api/client'
import { errorMessage, num, pct, dirClass } from '@/components/shared/format'
import RatingTag from '@/components/shared/RatingTag.vue'
import HistoryChart from './HistoryChart.vue'

const props = defineProps<{ code: string }>()

const METRICS: { value: Schemas['Metric']; label: string }[] = [
  { value: 'eps', label: 'EPS' },
  { value: 'net_profit', label: '净利润' },
  { value: 'revenue', label: '营业收入' },
]
const METRIC_LABELS: Record<string, string> = { eps: 'EPS', net_profit: '净利润', revenue: '营业收入' }

const stock = ref<Schemas['Stock'] | null>(null)
const consensus = ref<Schemas['StockConsensus'] | null>(null)
const history = ref<Schemas['ConsensusHistory'] | null>(null)
const revisions = ref<Schemas['RevisionEvent'][]>([])
const uniqueViews = ref<Schemas['UniqueView'][]>([])
const firstMovers = ref<Schemas['FirstMover'][]>([])
const reports = ref<Schemas['ReportSummary'][]>([])

const metric = ref<Schemas['Metric']>('eps')
const fiscalYear = ref(new Date().getFullYear())
const loading = ref(true)
const consensusLoading = ref(false)
const historyLoading = ref(false)
const error = ref('')
const auxError = ref('')
const notFound = ref(false)

const displayStock = computed(() => stock.value ?? consensus.value?.stock ?? null)
const rows = computed(() =>
  [...(consensus.value?.rows ?? [])].sort((a, b) => a.fiscal_year - b.fiscal_year),
)
const hasSnapshot = computed(() => rows.value.length > 0)
const forecastYears = computed(() => rows.value.map((r) => r.fiscal_year))
const metricLabel = computed(() => METRIC_LABELS[consensus.value?.metric ?? metric.value] ?? metric.value)

function yearLabel(year: number): string {
  const fy1 = consensus.value?.fy1
  if (!fy1) return String(year)
  return `FY${year - fy1 + 1} (${year})`
}

function forecastFor(broker: Schemas['BrokerLatest'], year: number): string | null {
  return broker.forecasts.find((f) => f.fiscal_year === year)?.value ?? null
}

function isStockNotFound(e: unknown): boolean {
  return (e as { code?: string })?.code === 'STOCK_NOT_FOUND'
}

function applyError(e: unknown): void {
  if (isStockNotFound(e)) {
    notFound.value = true
    error.value = ''
  } else {
    error.value = errorMessage(e)
  }
}

async function loadHistory(): Promise<void> {
  if (!hasSnapshot.value) {
    history.value = null
    return
  }
  historyLoading.value = true
  try {
    history.value = await api.get<Schemas['ConsensusHistory']>(`/stocks/${props.code}/consensus/history`, {
      metric: metric.value,
      fiscal_year: fiscalYear.value,
    })
  } catch (e) {
    history.value = null
    if (isStockNotFound(e)) notFound.value = true
  } finally {
    historyLoading.value = false
  }
}

async function loadConsensus(): Promise<void> {
  consensusLoading.value = true
  try {
    const data = await api.get<Schemas['StockConsensus']>(`/stocks/${props.code}/consensus`, {
      metric: metric.value,
    })
    consensus.value = data
    if (data.fy1 && !data.rows.some((r) => r.fiscal_year === fiscalYear.value)) {
      fiscalYear.value = data.fy1
    }
    await loadHistory()
  } catch (e) {
    consensus.value = null
    applyError(e)
  } finally {
    consensusLoading.value = false
  }
}

async function loadAuxiliary(): Promise<void> {
  const [rev, views, movers, reportPage] = await Promise.allSettled([
    api.get<Schemas['RevisionPage']>('/revisions', { stock_code: props.code, size: 20 }),
    api.get<Schemas['UniqueView'][]>(`/stocks/${props.code}/unique-views`),
    api.get<Schemas['FirstMover'][]>(`/stocks/${props.code}/first-movers`),
    api.get<Schemas['ReportPage']>('/reports', { stock_code: props.code, size: 20 }),
  ])
  if (rev.status === 'fulfilled') revisions.value = rev.value.items
  if (views.status === 'fulfilled') uniqueViews.value = views.value
  if (movers.status === 'fulfilled') firstMovers.value = movers.value
  if (reportPage.status === 'fulfilled') reports.value = reportPage.value.items
  for (const result of [rev, views, movers, reportPage]) {
    if (result.status === 'rejected') {
      auxError.value = errorMessage(result.reason)
      break
    }
  }
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  auxError.value = ''
  notFound.value = false
  stock.value = null
  consensus.value = null
  history.value = null
  revisions.value = []
  uniqueViews.value = []
  firstMovers.value = []
  reports.value = []
  try {
    const [stockData, consensusData] = await Promise.all([
      api.get<Schemas['Stock']>(`/stocks/${props.code}`),
      api.get<Schemas['StockConsensus']>(`/stocks/${props.code}/consensus`, { metric: metric.value }),
    ])
    stock.value = stockData
    consensus.value = consensusData
    if (consensusData.fy1) fiscalYear.value = consensusData.fy1
    await loadHistory()
  } catch (e) {
    applyError(e)
  } finally {
    loading.value = false
  }
  if (!notFound.value && !error.value) await loadAuxiliary()
}

function selectMetric(value: Schemas['Metric']): void {
  if (metric.value !== value) metric.value = value
}

function selectFiscalYear(value: number): void {
  if (fiscalYear.value === value) return
  fiscalYear.value = value
  void loadHistory()
}

watch(metric, () => void loadConsensus())
watch(
  () => props.code,
  (code) => {
    if (code) void load()
  },
  { immediate: true },
)
</script>

<template>
  <div class="stock-page">
    <div v-if="loading" class="state" data-testid="loading">加载中…</div>

    <div v-else-if="notFound" class="state not-found" data-testid="not-found">
      未找到该股票（{{ code }}）
    </div>

    <div v-else-if="error" class="state error" data-testid="error">{{ error }}</div>

    <template v-else>
      <header v-if="displayStock" class="stock-head">
        <h2>
          {{ displayStock.name }}
          <span class="code">{{ displayStock.code }}</span>
        </h2>
        <div class="meta">
          {{ displayStock.exchange }}
          <template v-if="displayStock.industry"> · {{ displayStock.industry }}</template>
          <template v-if="displayStock.in_csi300"> · 沪深300</template>
          <template v-if="displayStock.csi300_weight"> · 权重 {{ num(displayStock.csi300_weight) }}</template>
        </div>
      </header>

      <div v-if="auxError" class="state error small" data-testid="aux-error">{{ auxError }}</div>

      <section class="panel">
        <div class="panel-head">
          <h3>一致预期</h3>
          <div class="segmented" role="group" aria-label="指标">
            <button
              v-for="m in METRICS"
              :key="m.value"
              type="button"
              class="seg"
              :class="{ active: metric === m.value }"
              :data-metric="m.value"
              @click="selectMetric(m.value)"
            >
              {{ m.label }}
            </button>
          </div>
        </div>

        <div v-if="consensusLoading" class="state small" data-testid="consensus-loading">加载中…</div>
        <div v-else-if="!hasSnapshot" class="empty" data-testid="consensus-empty">暂无一致预期快照</div>

        <template v-else>
          <p class="asof">
            截至 {{ consensus?.asof_date }} · {{ metricLabel }} · {{ consensus?.brokers.length ?? 0 }} 家券商
          </p>

          <table class="data-table" data-testid="consensus-table">
            <thead>
              <tr>
                <th>年度</th>
                <th>券商数</th>
                <th>均值</th>
                <th>中位数</th>
                <th>最高</th>
                <th>最低</th>
                <th>标准差</th>
                <th>离散度</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in rows" :key="row.fiscal_year" data-testid="consensus-row">
                <td>{{ yearLabel(row.fiscal_year) }}</td>
                <td>{{ row.n_brokers }}</td>
                <td>{{ num(row.mean) }}</td>
                <td>{{ num(row.median) }}</td>
                <td>{{ num(row.high) }}</td>
                <td>{{ num(row.low) }}</td>
                <td>{{ num(row.std) }}</td>
                <td>{{ num(row.dispersion) }}</td>
              </tr>
            </tbody>
          </table>

          <h4>券商最新预测</h4>
          <div v-if="!consensus?.brokers.length" class="empty" data-testid="brokers-empty">
            暂无券商预测
          </div>
          <table v-else class="data-table" data-testid="broker-table">
            <thead>
              <tr>
                <th>券商</th>
                <th>报告日期</th>
                <th>评级</th>
                <th>目标价</th>
                <th v-for="year in forecastYears" :key="year">{{ yearLabel(year) }}</th>
                <th>报告</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="broker in consensus?.brokers" :key="broker.broker_id" data-testid="broker-row">
                <td>{{ broker.broker_name }}</td>
                <td>{{ broker.report_date }}</td>
                <td>
                  <RatingTag :level="broker.rating_norm" :raw="broker.rating_raw" />
                </td>
                <td>{{ num(broker.target_price) }}</td>
                <td v-for="year in forecastYears" :key="year">{{ num(forecastFor(broker, year)) }}</td>
                <td>
                  <router-link :to="`/reports/${broker.report_id}`">{{ broker.title }}</router-link>
                </td>
              </tr>
            </tbody>
          </table>
        </template>
      </section>

      <section v-if="hasSnapshot" class="panel">
        <div class="panel-head">
          <h3>一致预期历史</h3>
          <div class="segmented" role="group" aria-label="财年">
            <button
              v-for="year in forecastYears"
              :key="year"
              type="button"
              class="seg"
              :class="{ active: fiscalYear === year }"
              :data-fiscal-year="year"
              @click="selectFiscalYear(year)"
            >
              {{ yearLabel(year) }}
            </button>
          </div>
        </div>
        <div v-if="historyLoading" class="state small" data-testid="history-loading">加载中…</div>
        <HistoryChart v-else-if="history && history.points.length" :points="history.points" />
        <div v-else class="empty" data-testid="history-empty">暂无历史数据</div>
      </section>

      <section class="panel">
        <div class="panel-head"><h3>近期修正</h3></div>
        <div v-if="!revisions.length" class="empty" data-testid="revisions-empty">暂无可展示的修正</div>
        <ul v-else class="list" data-testid="revisions">
          <li v-for="item in revisions" :key="item.id" data-testid="revision-row">
            <span class="date">{{ item.event_date }}</span>
            <span class="broker">{{ item.broker_name }}</span>
            <span :class="dirClass(item.change_pct)">{{ pct(item.change_pct) }}</span>
            <router-link :to="`/reports/${item.report_id}`">{{ item.title }}</router-link>
          </li>
        </ul>
      </section>

      <section class="panel">
        <div class="panel-head"><h3>独家观点</h3></div>
        <div v-if="!uniqueViews.length" class="empty" data-testid="unique-views-empty">暂无独家观点</div>
        <ul v-else class="list" data-testid="unique-views">
          <li v-for="view in uniqueViews" :key="view.point_id" data-testid="unique-view-row">
            <span class="date">{{ view.report_date }}</span>
            <span class="broker">{{ view.broker_name }}</span>
            <span class="view-text">{{ view.text }}</span>
            <router-link :to="`/reports/${view.report_id}`">原文 p.{{ view.page }}</router-link>
          </li>
        </ul>
      </section>

      <section class="panel">
        <div class="panel-head"><h3>首个变动券商</h3></div>
        <div v-if="!firstMovers.length" class="empty" data-testid="first-movers-empty">
          暂无首个变动券商记录
        </div>
        <table v-else class="data-table" data-testid="first-movers-table">
          <thead>
            <tr>
              <th>财年</th>
              <th>窗口</th>
              <th>共识变动</th>
              <th>方向</th>
              <th>券商</th>
              <th>日期</th>
              <th>报告</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="mover in firstMovers" :key="`${mover.broker_id}-${mover.event_date}`">
              <td>{{ mover.fiscal_year }}</td>
              <td>{{ mover.window_start }} ~ {{ mover.window_end }}</td>
              <td :class="dirClass(mover.consensus_change_pct)">{{ pct(mover.consensus_change_pct) }}</td>
              <td>{{ mover.direction === 'up' ? '上调' : '下调' }}</td>
              <td>{{ mover.broker_name }}</td>
              <td>{{ mover.event_date }}</td>
              <td><router-link :to="`/reports/${mover.report_id}`">查看</router-link></td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="panel">
        <div class="panel-head"><h3>研报列表</h3></div>
        <div v-if="!reports.length" class="empty" data-testid="reports-empty">暂无研报</div>
        <table v-else class="data-table" data-testid="reports-table">
          <thead>
            <tr>
              <th>日期</th>
              <th>券商</th>
              <th>标题</th>
              <th>评级</th>
              <th>目标价</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="report in reports" :key="report.report_id" data-testid="report-row">
              <td>{{ report.report_date }}</td>
              <td>{{ report.broker_name }}</td>
              <td><router-link :to="`/reports/${report.report_id}`">{{ report.title }}</router-link></td>
              <td>
                <RatingTag :level="report.rating_norm" :raw="report.rating_raw" />
              </td>
              <td>{{ num(report.target_price) }}</td>
              <td>{{ report.status }}</td>
            </tr>
          </tbody>
        </table>
      </section>
    </template>
  </div>
</template>

<style scoped>
.stock-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.stock-head h2 {
  margin: 0;
  font-size: 22px;
}
.stock-head .code {
  margin-left: 8px;
  color: #6b7280;
  font-size: 15px;
  font-weight: 400;
}
.stock-head .meta {
  margin-top: 4px;
  color: #6b7280;
  font-size: 13px;
}
.panel {
  background: #fff;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  padding: 16px;
}
.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}
.panel h3 {
  margin: 0;
  font-size: 16px;
}
.panel h4 {
  margin: 18px 0 10px;
  font-size: 14px;
}
.segmented {
  display: inline-flex;
  border: 1px solid #d1d5db;
  border-radius: 6px;
  overflow: hidden;
}
.seg {
  border: 0;
  border-right: 1px solid #d1d5db;
  background: #fff;
  color: #374151;
  padding: 6px 12px;
  cursor: pointer;
  font-size: 13px;
}
.seg:last-child {
  border-right: 0;
}
.seg.active {
  background: #2563eb;
  color: #fff;
}
.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.data-table th,
.data-table td {
  border-bottom: 1px solid #eef0f3;
  padding: 8px 10px;
  text-align: left;
  white-space: nowrap;
}
.data-table th {
  color: #6b7280;
  font-weight: 600;
  background: #f9fafb;
}
.asof {
  margin: 0 0 10px;
  color: #6b7280;
  font-size: 13px;
}
.list {
  list-style: none;
  margin: 0;
  padding: 0;
}
.list li {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 8px 0;
  border-bottom: 1px solid #eef0f3;
  font-size: 13px;
}
.list .date {
  color: #6b7280;
  min-width: 84px;
}
.list .broker {
  min-width: 90px;
}
.list .view-text {
  flex: 1;
}
.state {
  padding: 24px;
  text-align: center;
  color: #6b7280;
}
.state.small {
  padding: 12px;
  text-align: left;
}
.state.error {
  color: #b91c1c;
}
.state.not-found {
  color: #b45309;
}
.empty {
  padding: 20px;
  text-align: center;
  color: #9ca3af;
  font-size: 13px;
}
</style>
