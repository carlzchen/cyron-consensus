<script setup lang="ts">
// / 看板（web/README.md dashboard 行，US-02 / US-04 AC3）。
// 左：我的关注 + 团队关注（含解析上限）；右：修正流（scope / kind / direction 过滤 + 分页）。
import { computed, onMounted, ref } from 'vue'
import { api } from '@/api/client'
import type { Schemas } from '@/api/client'
import StockSearch from '@/components/shared/StockSearch.vue'
import { errorMessage, num, pct } from '@/components/shared/format'
import { useAuth } from '@/stores/auth'

const auth = useAuth()

const PAGE_SIZE = 20

const myList = ref<Schemas['Watchlist'] | null>(null)
const teamList = ref<Schemas['Watchlist'] | null>(null)
const pipeline = ref<Schemas['PipelineStatus'] | null>(null)
const revisions = ref<Schemas['RevisionPage'] | null>(null)

const loading = ref(true)
const revLoading = ref(false)
const watchlistError = ref('')
const revError = ref('')
const limitError = ref('')

const scope = ref('me')
const kind = ref('all')
const direction = ref('all')
const page = ref(1)

const SCOPE_OPTIONS = [
  { value: 'me', label: '我的' },
  { value: 'team', label: '团队' },
  { value: 'all', label: '全部' },
]
const KIND_OPTIONS = [
  { value: 'all', label: '全部' },
  { value: 'rating_change', label: '评级变化' },
  { value: 'tp_change', label: '目标价变化' },
  { value: 'eps_revision', label: 'EPS 修正' },
  { value: 'initiate', label: '首次覆盖' },
]
const DIRECTION_OPTIONS = [
  { value: 'all', label: '全部' },
  { value: 'up', label: '上调' },
  { value: 'down', label: '下调' },
  { value: 'flat', label: '持平' },
]
const KIND_LABEL: Record<string, string> = {
  eps_revision: 'EPS 修正',
  rating_change: '评级变化',
  tp_change: '目标价变化',
  initiate: '首次覆盖',
}
const DIRECTION_LABEL: Record<string, string> = { up: '上调', down: '下调', flat: '持平' }

/** pm / admin may edit the team list (US-02 AC2); analysts only see it. */
const canEditTeam = computed(() => auth.isPm)

/** Review revision: empty pipeline -> tell the admin which jobs to run first. */
const dataNotReady = computed(() => {
  const counts = pipeline.value?.counts
  return !!counts && Object.values(counts).every((n) => n === 0)
})

function kindLabel(k: string): string {
  return KIND_LABEL[k] ?? k
}
function directionLabel(d: string): string {
  return DIRECTION_LABEL[d] ?? d
}
/** Up revisions red, down green (App.vue defines .up/.down). */
function directionClass(d: string): string {
  return d === 'up' ? 'up' : d === 'down' ? 'down' : ''
}
function changeText(r: Schemas['RevisionEvent']): string {
  const from = num(r.old_value)
  const to = num(r.new_value)
  const delta = r.change_pct ? `（${pct(r.change_pct)}）` : ''
  if (r.kind === 'eps_revision') return `${r.metric.toUpperCase()} FY${r.fiscal_year} ${from} → ${to}${delta}`
  return `${from} → ${to}${delta}`
}

async function loadWatchlists(): Promise<void> {
  watchlistError.value = ''
  try {
    const [mine, team] = await Promise.all([
      api.get<Schemas['Watchlist']>('/watchlists/me'),
      api.get<Schemas['Watchlist']>('/watchlists/team'),
    ])
    myList.value = mine
    teamList.value = team
  } catch (e) {
    watchlistError.value = errorMessage(e)
  }
}

async function loadPipeline(): Promise<void> {
  try {
    pipeline.value = await api.get<Schemas['PipelineStatus']>('/pipeline/status')
  } catch {
    // The banner is advisory only; ignore errors here so the rest of the dashboard still works.
    pipeline.value = null
  }
}

async function loadRevisions(): Promise<void> {
  revLoading.value = true
  revError.value = ''
  try {
    const query: Record<string, string | number> = { scope: scope.value, page: page.value, size: PAGE_SIZE }
    if (kind.value !== 'all') query.kind = kind.value
    if (direction.value !== 'all') query.direction = direction.value
    revisions.value = await api.get<Schemas['RevisionPage']>('/revisions', query)
  } catch (e) {
    revError.value = errorMessage(e)
    revisions.value = null
  } finally {
    revLoading.value = false
  }
}

function onFilterChange(): void {
  page.value = 1
  void loadRevisions()
}

function onPageChange(next: number): void {
  page.value = next
  void loadRevisions()
}

function updateList(updated: Schemas['Watchlist']): void {
  if (myList.value?.id === updated.id) myList.value = updated
  if (teamList.value?.id === updated.id) teamList.value = updated
  // parse_set_size counts distinct stocks across all lists.
  if (myList.value && updated.id !== myList.value.id) myList.value.parse_set_size = updated.parse_set_size
  if (teamList.value && updated.id !== teamList.value.id) teamList.value.parse_set_size = updated.parse_set_size
}

async function addStock(list: Schemas['Watchlist'] | null, code: string): Promise<void> {
  if (!list) return
  limitError.value = ''
  watchlistError.value = ''
  try {
    const updated = await api.post<Schemas['Watchlist']>(`/watchlists/${list.id}/items`, { stock_code: code })
    updateList(updated)
  } catch (e) {
    const err = e as { code?: string; details?: Record<string, unknown> }
    if (err?.code === 'WATCHLIST_PARSE_LIMIT') {
      const size = err.details?.parse_set_size ?? list.parse_set_size
      const limit = err.details?.parse_limit ?? list.parse_limit
      limitError.value = `已达解析上限（${size}/${limit}），无法添加新的关注股票，请先移除一些股票`
    } else {
      watchlistError.value = errorMessage(e)
    }
  }
}

async function removeStock(list: Schemas['Watchlist'] | null, code: string): Promise<void> {
  if (!list) return
  limitError.value = ''
  watchlistError.value = ''
  try {
    await api.del(`/watchlists/${list.id}/items/${code}`)
    await loadWatchlists()
  } catch (e) {
    watchlistError.value = errorMessage(e)
  }
}

function addToMine(code: string): void {
  void addStock(myList.value, code)
}
function addToTeam(code: string): void {
  void addStock(teamList.value, code)
}
function removeFromMine(code: string): void {
  void removeStock(myList.value, code)
}
function removeFromTeam(code: string): void {
  void removeStock(teamList.value, code)
}

onMounted(async () => {
  loading.value = true
  try {
    await Promise.all([loadWatchlists(), loadPipeline()])
  } finally {
    loading.value = false
  }
  await loadRevisions()
})
</script>

<template>
  <div class="dashboard">
    <el-alert
      v-if="dataNotReady"
      class="not-ready"
      type="warning"
      show-icon
      :closable="false"
      title="数据尚未就绪：管理员需先在管理页运行 股票池同步 → 研报回填 → 行情同步"
    />
    <p v-if="loading" class="loading">加载中…</p>
    <el-row :gutter="16">
      <el-col :span="8">
        <el-card class="watchlist my-panel">
          <template #header>
            <div class="panel-head">
              <span>我的关注</span>
              <span v-if="myList" class="parse-count muted">{{ myList.parse_set_size }} / {{ myList.parse_limit }}</span>
            </div>
          </template>
          <p v-if="watchlistError" class="error">{{ watchlistError }}</p>
          <StockSearch v-if="myList" class="stock-search" @select="addToMine" />
          <el-empty v-if="myList && myList.items.length === 0" description="我的关注为空" :image-size="60" />
          <ul v-else-if="myList" class="items">
            <li v-for="item in myList.items" :key="item.stock_code" class="item">
              <router-link :to="`/stocks/${item.stock_code}`" class="code">{{ item.stock_code }}</router-link>
              <span class="name">{{ item.name }}</span>
              <el-button class="remove-btn" link type="danger" size="small" @click="removeFromMine(item.stock_code)">移除</el-button>
            </li>
          </ul>
        </el-card>

        <el-card class="watchlist team-panel">
          <template #header>
            <div class="panel-head">
              <span>团队关注</span>
              <span v-if="teamList" class="parse-count muted">{{ teamList.parse_set_size }} / {{ teamList.parse_limit }}</span>
            </div>
          </template>
          <StockSearch v-if="teamList && canEditTeam" class="stock-search" @select="addToTeam" />
          <el-empty v-if="teamList && teamList.items.length === 0" description="团队关注为空" :image-size="60" />
          <ul v-else-if="teamList" class="items">
            <li v-for="item in teamList.items" :key="item.stock_code" class="item">
              <router-link :to="`/stocks/${item.stock_code}`" class="code">{{ item.stock_code }}</router-link>
              <span class="name">{{ item.name }}</span>
              <el-button
                v-if="canEditTeam"
                class="remove-btn"
                link
                type="danger"
                size="small"
                @click="removeFromTeam(item.stock_code)"
              >
                移除
              </el-button>
            </li>
          </ul>
        </el-card>

        <el-alert v-if="limitError" class="limit-error" type="error" show-icon :closable="false" :title="limitError" />
      </el-col>

      <el-col :span="16">
        <el-card class="revisions">
          <template #header>
            <div class="panel-head">
              <span>修正流</span>
              <span v-if="revisions" class="muted">共 {{ revisions.total }} 条</span>
            </div>
          </template>
          <div class="filters">
            <el-radio-group v-model="scope" class="scope-filter" size="small" @change="onFilterChange">
              <el-radio-button
                v-for="opt in SCOPE_OPTIONS"
                :key="opt.value"
                :value="opt.value"
                :data-testid="`scope-${opt.value}`"
              >
                {{ opt.label }}
              </el-radio-button>
            </el-radio-group>
            <el-radio-group v-model="kind" class="kind-filter" size="small" @change="onFilterChange">
              <el-radio-button
                v-for="opt in KIND_OPTIONS"
                :key="opt.value"
                :value="opt.value"
                :data-testid="`kind-${opt.value}`"
              >
                {{ opt.label }}
              </el-radio-button>
            </el-radio-group>
            <el-radio-group v-model="direction" class="direction-filter" size="small" @change="onFilterChange">
              <el-radio-button
                v-for="opt in DIRECTION_OPTIONS"
                :key="opt.value"
                :value="opt.value"
                :data-testid="`direction-${opt.value}`"
              >
                {{ opt.label }}
              </el-radio-button>
            </el-radio-group>
          </div>

          <p v-if="revError" class="error">{{ revError }}</p>
          <p v-if="revLoading" class="loading">加载中…</p>
          <el-empty v-else-if="revisions && revisions.items.length === 0" class="empty" description="暂无修正记录" :image-size="60" />
          <table v-else-if="revisions" class="revision-table">
            <thead>
              <tr>
                <th>日期</th>
                <th>股票</th>
                <th>券商</th>
                <th>类型</th>
                <th>变化</th>
                <th>方向</th>
                <th>标题</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="r in revisions.items"
                :key="r.id"
                class="revision-row"
                :class="directionClass(r.direction)"
              >
                <td class="date">{{ r.event_date }}</td>
                <td class="stock">
                  <router-link :to="`/stocks/${r.stock_code}`">{{ r.stock_code }} {{ r.stock_name }}</router-link>
                </td>
                <td class="broker">{{ r.broker_name }}</td>
                <td class="kind">{{ kindLabel(r.kind) }}</td>
                <td class="value">{{ changeText(r) }}</td>
                <td class="direction">{{ directionLabel(r.direction) }}</td>
                <td class="title">
                  <router-link :to="`/reports/${r.report_id}`">{{ r.title }}</router-link>
                </td>
              </tr>
            </tbody>
          </table>
          <el-pagination
            v-if="revisions && revisions.total > PAGE_SIZE"
            class="pager"
            layout="prev, pager, next"
            :total="revisions.total"
            :page-size="PAGE_SIZE"
            :current-page="page"
            @current-change="onPageChange"
          />
        </el-card>
      </el-col>
    </el-row>
  </div>
</template>

<style scoped>
.dashboard {
  padding: 4px;
}
.loading {
  color: #6b7280;
  font-size: 13px;
}
.error {
  color: #d93026;
  font-size: 13px;
}
.muted {
  color: #6b7280;
  font-size: 12px;
}
.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.watchlist {
  margin-bottom: 16px;
}
.items {
  list-style: none;
  margin: 0;
  padding: 0;
}
.item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 0;
  border-bottom: 1px solid #f0f1f3;
  font-size: 13px;
}
.item .name {
  flex: 1;
  color: #4b5563;
}
.filters {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 12px;
}
.revision-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.revision-table th,
.revision-table td {
  text-align: left;
  padding: 7px 6px;
  border-bottom: 1px solid #f0f1f3;
  vertical-align: top;
}
.revision-table th {
  color: #6b7280;
  font-weight: 500;
}
.revision-row.up .value,
.revision-row.up .direction {
  color: #d93026;
}
.revision-row.down .value,
.revision-row.down .direction {
  color: #188038;
}
.pager {
  margin-top: 12px;
}
</style>
