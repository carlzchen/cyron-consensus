<script setup lang="ts">
// 信号研究页：列出 signal runs、pm/admin 可发起新检验，IC 类画 IC / 累计 IC / 五分组，upgrade_event 画 CAR。
// 页面明确标注"只做统计检验"，caveats 固定显示。
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api, type Schemas } from '@/api/client'
import { dt, errorMessage, num } from '@/components/shared/format'
import { useAuth } from '@/stores/auth'
import EChart from './EChart.vue'
import { carOption, cumulativeIcOption, icBarOption, quintileOption } from './chartOptions'

type SignalRun = Schemas['SignalRun']
type SignalKind = Schemas['SignalKind']

const KINDS: { value: SignalKind; label: string }[] = [
  { value: 'rev_mom_ic', label: '修正动量 IC' },
  { value: 'breadth_ic', label: '修正广度 IC' },
  { value: 'upgrade_event', label: '评级上调事件' },
]
const KIND_LABELS = Object.fromEntries(KINDS.map((k) => [k.value, k.label])) as Record<SignalKind, string>

const auth = useAuth()
const runs = ref<SignalRun[]>([])
const selected = ref<SignalRun | null>(null)
const loading = ref(false)
const detailLoading = ref(false)
const error = ref('')
const dialog = ref(false)
const starting = ref(false)
const form = reactive<{ kind: SignalKind; date_from: string; date_to: string }>({
  kind: 'rev_mom_ic',
  date_from: '',
  date_to: '',
})

// 同一时刻只认最后一次请求（切换 run / 重新加载时忽略旧响应）。
let detailSeq = 0

const isEvent = computed(() => selected.value?.kind === 'upgrade_event')
const months = computed(() => selected.value?.result.months ?? [])
const quintiles = computed(() => selected.value?.result.quintiles ?? [])
const car = computed(() => selected.value?.result.car ?? [])
const caveats = computed(() => selected.value?.result.caveats ?? [])

async function loadRuns() {
  loading.value = true
  error.value = ''
  try {
    const page = await api.get<Schemas['SignalRunPage']>('/signals/runs', { size: 20 })
    runs.value = page.items
    if (page.items.length) await selectRun(page.items[0].id)
    else selected.value = null
  } catch (e) {
    error.value = errorMessage(e)
    runs.value = []
    selected.value = null
  } finally {
    loading.value = false
  }
}

async function selectRun(id: number) {
  const seq = ++detailSeq
  detailLoading.value = true
  try {
    const run = await api.get<SignalRun>(`/signals/runs/${id}`)
    if (seq === detailSeq) selected.value = run
  } catch (e) {
    if (seq === detailSeq) {
      error.value = errorMessage(e)
      selected.value = null
    }
  } finally {
    if (seq === detailSeq) detailLoading.value = false
  }
}

function openDialog() {
  form.kind = 'rev_mom_ic'
  form.date_from = ''
  form.date_to = ''
  dialog.value = true
}

async function start() {
  starting.value = true
  try {
    const body: Schemas['SignalRunCreate'] = { kind: form.kind }
    if (form.date_from) body.date_from = form.date_from
    if (form.date_to) body.date_to = form.date_to
    const job = await api.post<Schemas['Job']>('/signals/runs', body)
    ElMessage.success(`已提交任务 #${job.id}，完成后刷新列表`)
    dialog.value = false
    await loadRuns()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    starting.value = false
  }
}

onMounted(loadRuns)
</script>

<template>
  <div class="signals-page">
    <el-card shadow="never">
      <template #header>
        <div class="page-head">
          <div>
            <strong>信号研究</strong>
            <span class="muted">只做统计检验，不构成投资建议或交易信号</span>
          </div>
          <el-button v-if="auth.isPm" type="primary" @click="openDialog">运行</el-button>
        </div>
      </template>

      <div v-if="loading" class="loading">加载中…</div>
      <el-alert v-else-if="error" :title="error" type="error" :closable="false" show-icon />
      <el-empty v-else-if="!runs.length" description="暂无信号运行记录" />

      <el-row v-else :gutter="16">
        <el-col :span="7">
          <h4>运行记录</h4>
          <ul class="run-list">
            <li
              v-for="run in runs"
              :key="run.id"
              :class="['run-item', { active: selected?.id === run.id }]"
            >
              <button type="button" @click="selectRun(run.id)">
                <span class="run-kind">{{ KIND_LABELS[run.kind] }}</span>
                <span class="run-meta">#{{ run.id }} · {{ dt(run.created_at) }}</span>
              </button>
            </li>
          </ul>
        </el-col>

        <el-col :span="17">
          <div v-if="detailLoading" class="loading">加载中…</div>
          <el-card v-else-if="selected" shadow="never" class="detail">
            <template #header>
              <div class="detail-head">
                <strong>{{ KIND_LABELS[selected.kind] }} · #{{ selected.id }}</strong>
                <span class="muted">{{ dt(selected.created_at) }}</span>
              </div>
            </template>

            <el-descriptions v-if="!isEvent" :column="5" border size="small">
              <el-descriptions-item label="IC 均值">{{ num(selected.result.ic_mean, 4) }}</el-descriptions-item>
              <el-descriptions-item label="IC 标准差">{{ num(selected.result.ic_std, 4) }}</el-descriptions-item>
              <el-descriptions-item label="ICIR">{{ num(selected.result.icir, 3) }}</el-descriptions-item>
              <el-descriptions-item label="t 值">{{ num(selected.result.t_stat, 2) }}</el-descriptions-item>
              <el-descriptions-item label="月份数">{{ months.length }}</el-descriptions-item>
            </el-descriptions>
            <el-descriptions v-else :column="3" border size="small">
              <el-descriptions-item label="事件数">{{ selected.result.n_events ?? '—' }}</el-descriptions-item>
              <el-descriptions-item label="CAR20 均值">{{ num(selected.result.car20_mean, 4) }}</el-descriptions-item>
              <el-descriptions-item label="CAR20 t 值">{{ num(selected.result.car20_t, 2) }}</el-descriptions-item>
            </el-descriptions>

            <template v-if="isEvent">
              <h4>CAR 曲线</h4>
              <EChart data-chart="car" :option="carOption(car)" />
            </template>
            <template v-else>
              <h4>月度 RankIC</h4>
              <EChart data-chart="ic" :option="icBarOption(months)" />
              <h4>累计 IC</h4>
              <EChart data-chart="cumulative-ic" :option="cumulativeIcOption(months)" />
              <h4>五分组平均下月收益</h4>
              <EChart data-chart="quintiles" :option="quintileOption(quintiles)" />
            </template>

            <section class="caveats">
              <h4>局限性说明</h4>
              <el-alert
                v-for="(caveat, i) in caveats"
                :key="i"
                :title="caveat"
                type="warning"
                :closable="false"
                show-icon
                class="caveat"
              />
              <p v-if="!caveats.length" class="muted">（后端未返回局限性说明）</p>
            </section>
          </el-card>
        </el-col>
      </el-row>
    </el-card>

    <el-dialog v-model="dialog" title="运行信号检验" width="440px">
      <el-form label-width="90px">
        <el-form-item label="检验类型">
          <el-select v-model="form.kind" class="kind-select">
            <el-option v-for="k in KINDS" :key="k.value" :label="k.label" :value="k.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="起始日期">
          <el-date-picker v-model="form.date_from" type="date" value-format="YYYY-MM-DD" placeholder="可选" />
        </el-form-item>
        <el-form-item label="结束日期">
          <el-date-picker v-model="form.date_to" type="date" value-format="YYYY-MM-DD" placeholder="可选" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialog = false">取消</el-button>
        <el-button type="primary" :loading="starting" @click="start">开始</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.page-head,
.detail-head {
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
.loading {
  padding: 24px;
  color: #6b7280;
}
.run-list {
  list-style: none;
  margin: 0;
  padding: 0;
}
.run-item {
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  margin-bottom: 8px;
  background: #fff;
}
.run-item.active {
  border-color: #409eff;
  background: #ecf5ff;
}
.run-item button {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  padding: 10px 12px;
  border: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
}
.run-kind {
  font-weight: 600;
  color: #1f2937;
}
.run-meta {
  font-size: 12px;
  color: #6b7280;
}
.caveats {
  margin-top: 20px;
}
.caveat {
  margin-bottom: 8px;
}
</style>
