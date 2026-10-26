<script setup lang="ts">
// Report detail page: header metadata, forecast comparison, argument points & changes,
// dropped points, mentions, themes, extraction issues and the source-page panel.
// The page panel follows ?page= and every point/mention page number loads getReportPage(page).
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, type Schemas } from '@/api/client'
import { errorMessage, num } from '@/components/shared/format'
import RatingTag from '@/components/shared/RatingTag.vue'
import CitationLink from '@/components/shared/CitationLink.vue'

type ReportDetail = Schemas['ReportDetail']
type PageText = Schemas['PageText']
type Forecast = Schemas['Forecast']
type PointKind = Schemas['PointKind']
type ChangeLabel = Schemas['ChangeLabel']
type Relation = Schemas['Relation']
type Metric = Schemas['Metric']

const props = defineProps<{ id: string }>()
const route = useRoute()
const router = useRouter()

const report = ref<ReportDetail | null>(null)
const loading = ref(false)
const error = ref('')

const pageText = ref<PageText | null>(null)
const pageLoading = ref(false)
const pageError = ref('')
const activePage = ref<number | null>(null)
let pageSeq = 0

const expanded = ref<Set<string>>(new Set())

const KIND_ORDER: PointKind[] = ['bull', 'bear', 'catalyst', 'risk']
const KIND_LABELS: Record<PointKind, string> = {
  bull: '看多',
  bear: '看空',
  catalyst: '催化',
  risk: '风险',
}
const CHANGE_LABELS: Record<ChangeLabel, string> = {
  new: '新增',
  same: '维持',
  strengthened: '强化',
  weakened: '弱化',
  changed: '变化',
  dropped: '删除',
}
const METRIC_LABELS: Record<Metric, string> = {
  eps: 'EPS',
  net_profit: '净利润',
  revenue: '营业收入',
}
const METRIC_ORDER: Record<Metric, number> = { eps: 0, net_profit: 1, revenue: 2 }
const RELATION_LABELS: Record<Relation, string> = {
  customer: '客户',
  supplier: '供应商',
  competitor: '竞争对手',
  peer: '同业',
  partner: '合作伙伴',
}
const STATUS_LABELS: Record<ReportDetail['status'], string> = {
  meta_only: '仅元数据',
  pending: '待处理',
  downloading: '下载中',
  downloaded: '已下载',
  parsing: '解析中',
  parsed: '已解析',
  extracting: '抽取中',
  extracted: '已抽取',
  download_failed: '下载失败',
  parse_failed: '解析失败',
  extract_failed: '抽取失败',
}
const SOURCE_LABELS: Record<string, string> = {
  eastmoney: '东财',
  pdf: '研报 PDF',
}
const METHOD_LABELS: Record<Forecast['method'], string> = {
  eastmoney: '东财',
  table: '表格解析',
  llm: '大模型兜底',
}

interface ForecastRow {
  metric: Metric
  fiscal_year: number
  eastmoney: string | null
  pdf: string | null
  method: Forecast['method'] | null
  mismatch: boolean
  mismatchTitle: string
}

const parsed = computed(() => report.value !== null && report.value.page_count !== null)
const reportId = computed(() => report.value?.report_id ?? props.id)

const pointGroups = computed(() => {
  const points = report.value?.points ?? []
  return KIND_ORDER.map((kind) => ({
    kind,
    label: KIND_LABELS[kind],
    points: points.filter((p) => p.kind === kind),
  })).filter((g) => g.points.length > 0)
})

const forecastRows = computed<ForecastRow[]>(() => {
  const r = report.value
  if (!r) return []
  const rows = new Map<string, ForecastRow>()
  for (const f of r.forecasts) {
    const key = `${f.metric}:${f.fiscal_year}`
    let row = rows.get(key)
    if (!row) {
      row = {
        metric: f.metric,
        fiscal_year: f.fiscal_year,
        eastmoney: null,
        pdf: null,
        method: null,
        mismatch: false,
        mismatchTitle: '',
      }
      rows.set(key, row)
    }
    if (f.source === 'eastmoney') row.eastmoney = f.value
    else {
      row.pdf = f.value
      row.method = f.method
    }
  }
  const mismatches = new Map(r.em_mismatches.map((m) => [m.fiscal_year, m]))
  const result = [...rows.values()]
  for (const row of result) {
    const m = mismatches.get(row.fiscal_year)
    row.mismatch = row.metric === 'eps' && m !== undefined
    if (row.mismatch && m) {
      row.mismatchTitle = `东财 ${m.eastmoney} / 研报 PDF ${m.pdf}`
    }
  }
  return result.sort(
    (a, b) => METRIC_ORDER[a.metric] - METRIC_ORDER[b.metric] || a.fiscal_year - b.fiscal_year,
  )
})

const mismatchNotes = computed(() => report.value?.em_mismatches ?? [])

function queryPage(): number | null {
  const raw = Array.isArray(route.query.page) ? route.query.page[0] : route.query.page
  const p = Number(raw)
  return Number.isInteger(p) && p >= 1 ? p : null
}

async function loadPage(page: number): Promise<void> {
  const seq = ++pageSeq
  activePage.value = page
  pageLoading.value = true
  pageError.value = ''
  pageText.value = null
  try {
    const text = await api.get<PageText>(`/reports/${props.id}/pages/${page}`)
    if (seq === pageSeq) pageText.value = text
  } catch (e) {
    if (seq === pageSeq) pageError.value = errorMessage(e)
  } finally {
    if (seq === pageSeq) pageLoading.value = false
  }
}

function selectPage(page: number): void {
  void loadPage(page)
  if (queryPage() !== page) {
    void router
      .replace({ name: 'report', params: { id: props.id }, query: { ...route.query, page: String(page) } })
      .catch(() => undefined)
  }
}

async function loadReport(): Promise<void> {
  loading.value = true
  error.value = ''
  report.value = null
  pageSeq++
  pageText.value = null
  pageError.value = ''
  pageLoading.value = false
  activePage.value = null
  expanded.value = new Set()
  try {
    const detail = await api.get<ReportDetail>(`/reports/${props.id}`)
    report.value = detail
    if (detail.page_count !== null) {
      const page = queryPage()
      if (page !== null) await loadPage(page)
    }
  } catch (e) {
    error.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}

function toggle(pointId: string): void {
  const next = new Set(expanded.value)
  if (next.has(pointId)) next.delete(pointId)
  else next.add(pointId)
  expanded.value = next
}

function goStock(code: string | null): void {
  if (code) void router.push(`/stocks/${code}`)
}

watch(() => props.id, () => void loadReport(), { immediate: true })

// Keep the panel in sync when ?page= changes (e.g. browser back/forward, shared links).
watch(
  () => route.query.page,
  () => {
    if (!parsed.value) return
    const page = queryPage()
    if (page !== null && page !== activePage.value) void loadPage(page)
  },
)
</script>

<template>
  <div class="report-page">
    <div v-if="loading" class="state" data-test="loading">加载中…</div>
    <div v-else-if="error" class="state error" data-test="error">{{ error }}</div>
    <template v-else-if="report">
      <section class="report-header" data-test="report-header">
        <div class="headline">
          <h2 data-test="stock-name">
            {{ report.stock_name }}（{{ report.stock_code }}）· {{ report.title }}
          </h2>
          <span class="status" data-test="report-status">{{ STATUS_LABELS[report.status] ?? report.status }}</span>
        </div>
        <div class="meta">
          <span data-test="broker-name">券商：{{ report.broker_name }}</span>
          <span data-test="report-date">日期：{{ report.report_date }}</span>
          <span class="rating" data-test="rating">
            评级：<RatingTag :level="report.rating_norm" :raw="report.rating_raw" />
            <span v-if="report.broker_rating_raw" class="rating-raw" data-test="broker-rating-raw">
              {{ report.broker_rating_raw }}
            </span>
          </span>
          <span data-test="target-price">
            目标价：{{ num(report.target_price) }}
            <span v-if="report.target_price_source" class="source">
              （来源：{{ SOURCE_LABELS[report.target_price_source] ?? report.target_price_source }}）
            </span>
          </span>
          <span v-if="report.industry" data-test="industry">行业：{{ report.industry }}</span>
        </div>
        <div v-if="report.analysts.length" class="analysts" data-test="analysts">
          分析师：
          <span v-for="a in report.analysts" :key="a.em_author_id" class="analyst">
            {{ a.name }}<template v-if="a.sac_no">（{{ a.sac_no }}）</template>
          </span>
        </div>
      </section>

      <div v-if="!parsed" class="unparsed" data-test="unparsed">
        报告尚未解析，仅显示元数据。
      </div>

      <div v-else class="report-body">
        <div class="report-main">
          <section class="panel" data-test="forecast-section">
            <h3>盈利预测（东财 vs 研报 PDF）</h3>
            <div v-if="!forecastRows.length" class="empty" data-test="forecast-empty">暂无预测数据</div>
            <table v-else class="forecast-table">
              <thead>
                <tr>
                  <th>指标</th>
                  <th>年份</th>
                  <th>东财</th>
                  <th>研报 PDF</th>
                  <th>抽取方式</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="row in forecastRows"
                  :key="`${row.metric}-${row.fiscal_year}`"
                  data-test="forecast-row"
                  :data-metric="row.metric"
                  :data-year="row.fiscal_year"
                >
                  <td>{{ METRIC_LABELS[row.metric] }}</td>
                  <td
                    data-test="forecast-year"
                    :class="{ 'em-mismatch': row.mismatch }"
                    :title="row.mismatchTitle"
                  >
                    {{ row.fiscal_year }}
                  </td>
                  <td>{{ num(row.eastmoney) }}</td>
                  <td>{{ num(row.pdf) }}</td>
                  <td>{{ row.method ? METHOD_LABELS[row.method] : '—' }}</td>
                </tr>
              </tbody>
            </table>
            <div v-if="mismatchNotes.length" class="mismatch-note" data-test="mismatch-note">
              东财与研报 EPS 差异：
              <span v-for="m in mismatchNotes" :key="m.fiscal_year" class="mismatch-item">
                FY{{ m.fiscal_year }} 东财 {{ m.eastmoney }} / PDF {{ m.pdf }}
              </span>
            </div>
          </section>

          <section class="panel" data-test="points-section">
            <h3>论点</h3>
            <div v-if="!pointGroups.length" class="empty" data-test="points-empty">暂无论点</div>
            <div
              v-for="group in pointGroups"
              :key="group.kind"
              class="point-group"
              :data-test="`point-group-${group.kind}`"
            >
              <h4>{{ group.label }}（{{ group.points.length }}）</h4>
              <article
                v-for="p in group.points"
                :key="p.point_id"
                class="point"
                data-test="point"
                :data-kind="p.kind"
                :data-point-id="p.point_id"
              >
                <div class="point-head">
                  <button type="button" class="point-toggle" data-test="point-toggle" @click="toggle(p.point_id)">
                    {{ p.text }}
                  </button>
                  <span
                    v-if="p.change"
                    class="change-badge"
                    :class="`change-${p.change.label}`"
                    data-test="change-badge"
                  >{{ p.change.label }} · {{ CHANGE_LABELS[p.change.label] ?? p.change.label }}</span>
                  <span v-if="p.change?.is_unique_view" class="unique" data-test="unique-view">独家</span>
                  <span
                    v-if="!p.verified"
                    class="warn"
                    title="引用校验未通过"
                    data-test="unverified"
                  >⚠</span>
                </div>
                <div class="point-meta">
                  <button type="button" class="page-btn" data-test="point-page" @click="selectPage(p.page)">
                    p.{{ p.page }}
                  </button>
                  <CitationLink :report-id="reportId" :page="p.page" label="打开 PDF" />
                </div>
                <div v-if="expanded.has(p.point_id)" class="point-detail" data-test="point-detail">
                  <blockquote>{{ p.quote }}</blockquote>
                  <div
                    v-if="p.change && (p.change.prev_text || p.change.prev_quote)"
                    class="prev"
                    data-test="point-prev"
                  >
                    <div class="prev-label">
                      上次原文<template v-if="p.change.prev_report_id">（{{ p.change.prev_report_id }}）</template>
                    </div>
                    <div v-if="p.change.prev_text" class="prev-text">{{ p.change.prev_text }}</div>
                    <blockquote v-if="p.change.prev_quote">{{ p.change.prev_quote }}</blockquote>
                  </div>
                </div>
              </article>
            </div>
          </section>

          <section class="panel" data-test="dropped-section">
            <h3>已删除论点（{{ report.dropped_points.length }}）</h3>
            <div v-if="!report.dropped_points.length" class="empty" data-test="dropped-empty">暂无已删除论点</div>
            <article
              v-for="d in report.dropped_points"
              :key="d.prev_point_id"
              class="point dropped"
              data-test="dropped-point"
            >
              <div class="point-head">
                <span class="kind-tag">{{ KIND_LABELS[d.kind] ?? d.kind }}</span>
                <span class="point-text">{{ d.text }}</span>
              </div>
              <blockquote>{{ d.quote }}</blockquote>
              <div class="point-meta">
                <span class="prev-report">来自 {{ d.prev_report_id }}</span>
                <button type="button" class="page-btn" data-test="dropped-page" @click="selectPage(d.page)">
                  p.{{ d.page }}
                </button>
                <CitationLink :report-id="d.prev_report_id" :page="d.page" label="打开 PDF" />
              </div>
            </article>
          </section>

          <section class="panel" data-test="mentions-section">
            <h3>提及公司</h3>
            <div v-if="!report.mentions.length" class="empty" data-test="mentions-empty">暂无提及</div>
            <ul v-else class="mentions">
              <li v-for="(m, i) in report.mentions" :key="`${m.name}-${i}`" class="mention" data-test="mention">
                <span class="mention-head">
                  <span
                    v-if="m.linked_code"
                    class="stock-link"
                    data-test="mention-link"
                    @click="goStock(m.linked_code)"
                  >{{ m.linked_name || m.name }}</span>
                  <span v-else>{{ m.name }}</span>
                  <span class="kind-tag">{{ RELATION_LABELS[m.relation] ?? m.relation }}</span>
                  <button type="button" class="page-btn" data-test="mention-page" @click="selectPage(m.page)">
                    p.{{ m.page }}
                  </button>
                  <CitationLink :report-id="reportId" :page="m.page" label="打开 PDF" />
                  <span v-if="!m.verified" class="warn" title="引用校验未通过" data-test="mention-unverified">⚠</span>
                </span>
                <blockquote>{{ m.quote }}</blockquote>
              </li>
            </ul>
          </section>

          <section class="panel" data-test="themes-section">
            <h3>主题</h3>
            <div v-if="!report.themes.length" class="empty" data-test="themes-empty">暂无主题</div>
            <div v-else class="themes">
              <span v-for="t in report.themes" :key="t.code" class="theme-tag" data-test="theme">{{ t.name }}</span>
            </div>
          </section>

          <section class="panel" data-test="issues-section">
            <h3>抽取问题</h3>
            <div v-if="!report.issues.length" class="empty" data-test="issues-empty">暂无抽取问题</div>
            <ul v-else class="issues">
              <li v-for="(issue, i) in report.issues" :key="`${issue.field}-${i}`" data-test="issue">
                <span class="issue-field">{{ issue.field }}</span>
                <span class="issue-issue">{{ issue.issue }}</span>
                <span v-if="issue.detail" class="issue-detail">{{ issue.detail }}</span>
              </li>
            </ul>
          </section>
        </div>

        <aside class="page-panel" data-test="page-panel">
          <div class="page-panel-head">
            <h3 data-test="page-panel-title">
              {{ activePage ? `原文 p.${activePage} / ${report.page_count}` : '原文' }}
            </h3>
            <CitationLink
              v-if="activePage"
              :report-id="reportId"
              :page="activePage"
              label="打开 PDF"
            />
          </div>
          <div v-if="pageLoading" class="state" data-test="page-loading">原文加载中…</div>
          <div v-else-if="pageError" class="state error" data-test="page-error">{{ pageError }}</div>
          <div v-else-if="pageText" class="page-text" data-test="page-text">{{ pageText.text }}</div>
          <div v-else class="page-hint" data-test="page-hint">点击论点页码查看原文</div>
        </aside>
      </div>
    </template>
    <div v-else class="state" data-test="empty">暂无报告数据</div>
  </div>
</template>

<style scoped>
.report-page { padding: 4px; }
.state { padding: 16px; color: #6b7280; }
.state.error { color: #d93026; background: #fff1f0; border: 1px solid #ffccc7; border-radius: 6px; }
.report-header { background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; padding: 14px 16px; margin-bottom: 12px; }
.headline { display: flex; align-items: center; gap: 10px; }
.headline h2 { margin: 0; font-size: 18px; color: #1f2937; }
.status { font-size: 12px; color: #6b7280; border: 1px solid #e5e7eb; border-radius: 10px; padding: 1px 8px; }
.meta { display: flex; flex-wrap: wrap; gap: 8px 20px; margin-top: 10px; color: #374151; font-size: 13px; }
.rating-raw { color: #6b7280; margin-left: 4px; }
.source { color: #6b7280; }
.analysts { margin-top: 8px; color: #4b5563; font-size: 13px; }
.analyst + .analyst::before { content: '、'; }
.unparsed { background: #fffbe6; border: 1px solid #ffe58f; color: #8c6d1f; border-radius: 6px; padding: 12px 14px; }
.report-body { display: flex; align-items: flex-start; gap: 12px; }
.report-main { flex: 1; min-width: 0; }
.panel { background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; padding: 12px 16px; margin-bottom: 12px; }
.panel h3 { margin: 0 0 10px; font-size: 15px; color: #1f2937; }
.panel h4 { margin: 12px 0 6px; font-size: 14px; color: #374151; }
.empty { color: #9ca3af; font-size: 13px; padding: 4px 0; }
.forecast-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.forecast-table th, .forecast-table td { border-bottom: 1px solid #f0f0f0; padding: 6px 8px; text-align: left; }
.forecast-table th { color: #6b7280; font-weight: 600; }
.em-mismatch { color: #d93026; font-weight: 700; }
.mismatch-note { margin-top: 8px; color: #d93026; font-size: 12px; display: flex; flex-wrap: wrap; gap: 8px; }
.point { border-top: 1px dashed #e5e7eb; padding: 8px 0; }
.point:first-of-type { border-top: none; }
.point-head { display: flex; align-items: flex-start; gap: 8px; flex-wrap: wrap; }
.point-toggle { flex: 1; min-width: 200px; text-align: left; background: none; border: none; padding: 0; color: #1f2937; font-size: 13px; line-height: 1.5; cursor: pointer; }
.point-toggle:hover { color: #2563eb; }
.change-badge { font-size: 12px; border-radius: 10px; padding: 1px 8px; border: 1px solid #e5e7eb; color: #4b5563; white-space: nowrap; }
.change-new { color: #2563eb; border-color: #bfdbfe; background: #eff6ff; }
.change-same { color: #4b5563; border-color: #e5e7eb; background: #f9fafb; }
.change-strengthened { color: #d93026; border-color: #fecaca; background: #fff1f0; }
.change-weakened { color: #188038; border-color: #bbf7d0; background: #f0fdf4; }
.change-changed { color: #b45309; border-color: #fde68a; background: #fffbeb; }
.change-dropped { color: #6b7280; border-color: #e5e7eb; background: #f3f4f6; }
.unique { font-size: 12px; color: #7c3aed; border: 1px solid #ddd6fe; background: #f5f3ff; border-radius: 10px; padding: 1px 8px; }
.warn { color: #d97706; font-weight: 700; }
.point-meta { display: flex; align-items: center; gap: 10px; margin-top: 4px; font-size: 12px; color: #6b7280; }
.page-btn { background: none; border: none; color: #2563eb; font-size: 12px; cursor: pointer; padding: 0; }
.page-btn:hover { text-decoration: underline; }
.point-detail { margin-top: 6px; padding: 8px 10px; background: #f9fafb; border-radius: 6px; font-size: 13px; }
.point-detail blockquote { margin: 4px 0; padding-left: 10px; border-left: 3px solid #d1d5db; color: #4b5563; }
.prev { margin-top: 8px; }
.prev-label { color: #6b7280; font-size: 12px; margin-bottom: 4px; }
.prev-text { color: #4b5563; }
.dropped .point-text { flex: 1; font-size: 13px; color: #4b5563; }
.kind-tag { font-size: 12px; color: #6b7280; border: 1px solid #e5e7eb; border-radius: 10px; padding: 1px 8px; white-space: nowrap; }
.prev-report { color: #9ca3af; }
.mentions, .issues { list-style: none; margin: 0; padding: 0; }
.mention { padding: 8px 0; border-top: 1px dashed #e5e7eb; font-size: 13px; }
.mention:first-child { border-top: none; }
.mention-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.mention blockquote { margin: 4px 0 0; padding-left: 10px; border-left: 3px solid #d1d5db; color: #6b7280; font-size: 12px; }
.stock-link { color: #2563eb; cursor: pointer; font-weight: 600; }
.stock-link:hover { text-decoration: underline; }
.themes { display: flex; flex-wrap: wrap; gap: 8px; }
.theme-tag { font-size: 12px; color: #374151; background: #f3f4f6; border-radius: 10px; padding: 2px 10px; }
.issues li { display: flex; gap: 10px; padding: 4px 0; font-size: 13px; }
.issue-field { font-weight: 600; color: #374151; }
.issue-issue { color: #b45309; }
.issue-detail { color: #6b7280; }
.page-panel { width: 380px; flex: 0 0 380px; background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; padding: 12px 16px; position: sticky; top: 12px; max-height: calc(100vh - 100px); overflow: auto; }
.page-panel-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.page-panel-head h3 { margin: 0 0 8px; font-size: 15px; color: #1f2937; }
.page-hint { color: #9ca3af; font-size: 13px; }
.page-text { white-space: pre-wrap; font-size: 13px; line-height: 1.7; color: #374151; }
@media (max-width: 1100px) {
  .report-body { flex-direction: column; }
  .page-panel { width: auto; flex: none; position: static; max-height: none; }
}
</style>
