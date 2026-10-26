<script setup lang="ts">
// 管理页：用户 / 任务与进度 / 流水线 / 存储 / 待补充评级 / 健康。
// 契约：contracts/openapi.yaml（/users、/jobs、/pipeline/status、/admin/*、/healthz），
// createJob 的 kind 只列 contracts/tasks.yaml 里 admin_startable 的 7 个。
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, ApiError, openEventSource, type Schemas } from '@/api/client'
import { useAuth } from '@/stores/auth'
import { dt, errorMessage } from '@/components/shared/format'

type User = Schemas['User']
type Job = Schemas['Job']
type JobKind = Schemas['JobKind']
type Role = Schemas['Role']
type HealthKey = keyof Schemas['HealthComponents']

const auth = useAuth()

// ---------------------------------------------------------------- 权限
const checking = ref(auth.me === null && !!auth.token)

// ---------------------------------------------------------------- 用户
const users = ref<User[]>([])
const usersLoading = ref(false)
const usersError = ref('')
const newUser = ref<{ username: string; display_name: string; password: string; role: Role }>({
  username: '',
  display_name: '',
  password: '',
  role: 'analyst',
})

async function loadUsers() {
  usersLoading.value = true
  usersError.value = ''
  try {
    const page = await api.get<Schemas['UserPage']>('/users', { size: 100 })
    users.value = page.items
  } catch (e) {
    usersError.value = errorMessage(e)
  } finally {
    usersLoading.value = false
  }
}

function replaceUser(updated: User) {
  const idx = users.value.findIndex((u) => u.id === updated.id)
  if (idx >= 0) users.value.splice(idx, 1, updated)
  else users.value.unshift(updated)
}

/** AC1: 解锁 = PATCH /users/{id} 且 body 恰为 {unlock:true}。 */
async function unlockUser(u: User) {
  usersError.value = ''
  try {
    replaceUser(await api.patch<User>(`/users/${u.id}`, { unlock: true }))
  } catch (e) {
    usersError.value = errorMessage(e)
  }
}

async function toggleActive(u: User) {
  usersError.value = ''
  try {
    replaceUser(await api.patch<User>(`/users/${u.id}`, { is_active: !u.is_active }))
  } catch (e) {
    usersError.value = errorMessage(e)
  }
}

async function createUser() {
  usersError.value = ''
  try {
    const created = await api.post<User>('/users', { ...newUser.value })
    replaceUser(created)
    newUser.value = { username: '', display_name: '', password: '', role: 'analyst' }
  } catch (e) {
    usersError.value = errorMessage(e)
  }
}

// ---------------------------------------------------------------- 任务
/** contracts/tasks.yaml job_kinds 里 admin_startable: true 的 7 个（顺序同契约）。 */
const ADMIN_KINDS: { value: JobKind; label: string }[] = [
  { value: 'ingest_universe', label: '股票池同步 ingest_universe' },
  { value: 'ingest_backfill', label: '研报回填 ingest_backfill' },
  { value: 'ingest_incremental', label: '增量同步 ingest_incremental' },
  { value: 'prices_sync', label: '行情同步 prices_sync' },
  { value: 'analytics_recompute', label: '指标重算 analytics_recompute' },
  { value: 'pipeline_sweep', label: '流水线清扫 pipeline_sweep' },
  { value: 'graph_rebuild', label: '图谱重建 graph_rebuild' },
]

interface ParamField {
  key: string
  label: string
  type: 'text' | 'number'
}

const PARAM_FIELDS: Partial<Record<JobKind, ParamField[]>> = {
  ingest_backfill: [
    { key: 'start', label: '开始日期 YYYY-MM-DD（可空）', type: 'text' },
    { key: 'stock_codes', label: '股票代码，逗号分隔（可空）', type: 'text' },
  ],
  ingest_incremental: [{ key: 'days', label: '天数 1–60', type: 'number' }],
  prices_sync: [{ key: 'start', label: '开始日期 YYYY-MM-DD（可空）', type: 'text' }],
  analytics_recompute: [{ key: 'start', label: '开始日期 YYYY-MM-DD（可空）', type: 'text' }],
}

const jobs = ref<Job[]>([])
const jobsLoading = ref(false)
const jobsError = ref('')
const newKind = ref<JobKind>('ingest_universe')
const paramValues = ref<Record<string, string | number>>({})
const creating = ref(false)

const paramFields = computed<ParamField[]>(() => PARAM_FIELDS[newKind.value] ?? [])

watch(newKind, () => {
  paramValues.value = {}
})

async function loadJobs() {
  jobsLoading.value = true
  jobsError.value = ''
  try {
    const page = await api.get<Schemas['JobPage']>('/jobs', { size: 50 })
    jobs.value = page.items
  } catch (e) {
    jobsError.value = errorMessage(e)
  } finally {
    jobsLoading.value = false
  }
}

function buildParams(): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const f of paramFields.value) {
    const raw = String(paramValues.value[f.key] ?? '').trim()
    if (!raw) continue
    if (f.key === 'days') {
      if (!/^\d+$/.test(raw) || Number(raw) < 1 || Number(raw) > 60) throw new Error('天数需为 1–60 的整数')
      out.days = Number(raw)
    } else if (f.key === 'stock_codes') {
      const codes = raw.split(/[,，\s]+/).filter(Boolean)
      const bad = codes.find((c) => !/^\d{6}$/.test(c))
      if (bad) throw new Error(`股票代码格式不正确：${bad}`)
      out.stock_codes = codes
    } else if (f.key === 'start') {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(raw)) throw new Error('日期格式应为 YYYY-MM-DD')
      out.start = raw
    }
  }
  return out
}

async function submitJob() {
  jobsError.value = ''
  let params: Record<string, unknown>
  try {
    params = buildParams()
  } catch (e) {
    jobsError.value = (e as Error).message
    return
  }
  creating.value = true
  try {
    const job = await api.post<Job>('/jobs', { kind: newKind.value, params })
    jobs.value = [job, ...jobs.value.filter((j) => j.id !== job.id)]
  } catch (e) {
    jobsError.value = errorMessage(e)
  } finally {
    creating.value = false
  }
}

function replaceJob(updated: Job) {
  const idx = jobs.value.findIndex((j) => j.id === updated.id)
  if (idx >= 0) jobs.value.splice(idx, 1, updated)
  else jobs.value.unshift(updated)
}

async function retryJob(job: Job) {
  jobsError.value = ''
  try {
    replaceJob(await api.post<Job>(`/jobs/${job.id}/retry`))
  } catch (e) {
    // 409 JOB_NOT_RETRYABLE 等：显示后端提示，不刷新列表
    jobsError.value = errorMessage(e)
  }
}

async function cancelJob(job: Job) {
  jobsError.value = ''
  try {
    replaceJob(await api.post<Job>(`/jobs/${job.id}/cancel`))
  } catch (e) {
    jobsError.value = errorMessage(e)
  }
}

// ---------------------------------------------------------------- 任务进度（SSE）
const progressJobId = ref<number | null>(null)
const progress = ref(0)
const progressMessage = ref('')
const progressStatus = ref<Schemas['JobStatus'] | null>(null)
let source: EventSource | null = null

function closeProgressSource() {
  if (source) {
    source.close()
    source = null
  }
}

/** AC2: openEventSource(`/jobs/{id}/events`)，progress 事件驱动进度条，终态关闭。 */
function openProgress(job: Job) {
  closeProgressSource()
  progressJobId.value = job.id
  progress.value = job.progress
  progressMessage.value = job.message ?? ''
  progressStatus.value = job.status
  const es = openEventSource(`/jobs/${job.id}/events`)
  source = es
  es.addEventListener('progress', (ev: Event) => {
    const data = JSON.parse((ev as MessageEvent).data) as Schemas['JobProgress']
    progress.value = data.progress
    progressMessage.value = data.message
    progressStatus.value = data.status
    if (data.status === 'succeeded' || data.status === 'failed' || data.status === 'cancelled') {
      closeProgressSource()
      void loadJobs()
    }
  })
}

function closeProgress() {
  closeProgressSource()
  progressJobId.value = null
}

// ---------------------------------------------------------------- 流水线
const pipeline = ref<Schemas['PipelineStatus'] | null>(null)
const pipelineError = ref('')
let poll: ReturnType<typeof setInterval> | null = null

async function loadPipeline() {
  pipelineError.value = ''
  try {
    pipeline.value = await api.get<Schemas['PipelineStatus']>('/pipeline/status')
  } catch (e) {
    pipelineError.value = errorMessage(e)
  }
}

// ---------------------------------------------------------------- 存储 / 待补充评级 / 健康
const storage = ref<Schemas['StorageUsage'] | null>(null)
const storageError = ref('')

async function loadStorage() {
  storageError.value = ''
  try {
    storage.value = await api.get<Schemas['StorageUsage']>('/admin/storage')
  } catch (e) {
    storageError.value = errorMessage(e)
  }
}

const unmapped = ref<Schemas['UnmappedRating'][]>([])
const unmappedError = ref('')

async function loadUnmapped() {
  unmappedError.value = ''
  try {
    unmapped.value = await api.get<Schemas['UnmappedRating'][]>('/admin/unmapped-ratings')
  } catch (e) {
    unmappedError.value = errorMessage(e)
  }
}

const health = ref<Schemas['Health'] | null>(null)
const healthError = ref('')
const HEALTH_KEYS: HealthKey[] = ['mysql', 'redis', 'mongo', 'minio', 'milvus', 'neo4j', 'model_server', 'llm']

async function loadHealth() {
  healthError.value = ''
  try {
    health.value = await api.get<Schemas['Health']>('/healthz')
  } catch (e) {
    // 503 时契约仍返回 Health，但 api 客户端按错误处理，这里给出明确提示。
    healthError.value =
      e instanceof ApiError && e.status === 503 ? '核心依赖不可用（MySQL / Redis）' : errorMessage(e)
  }
}

const healthEntries = computed(() =>
  HEALTH_KEYS.map((name) => ({ name, item: health.value?.components[name] ?? null })),
)

// ---------------------------------------------------------------- 启动 / 轮询
const loading = ref(true)

async function loadAll() {
  loading.value = true
  await Promise.allSettled([loadUsers(), loadJobs(), loadPipeline(), loadStorage(), loadUnmapped(), loadHealth()])
  loading.value = false
}

onMounted(async () => {
  if (auth.me === null && auth.token) {
    try {
      await auth.loadMe()
    } catch {
      // 无法确认身份 -> 按无权限处理
    }
  }
  checking.value = false
  if (!auth.isAdmin) return
  await loadAll()
  // 评审修订：流水线面板每 10 秒轮询（含 stages）
  poll = setInterval(() => {
    void loadPipeline()
  }, 10000)
})

onBeforeUnmount(() => {
  if (poll) {
    clearInterval(poll)
    poll = null
  }
  closeProgressSource()
})

function bytes(v: number): string {
  if (!Number.isFinite(v)) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let n = v
  let i = 0
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024
    i += 1
  }
  return `${n.toFixed(i === 0 ? 0 : 1)} ${units[i]}`
}
</script>

<template>
  <div class="admin">
    <h2>管理</h2>

    <div v-if="checking" class="muted" data-test="checking">检查权限…</div>
    <div v-else-if="!auth.isAdmin" class="forbidden" data-test="forbidden">
      无权限访问管理页：仅管理员可用。
    </div>

    <template v-else>
      <div v-if="loading" class="muted" data-test="loading">加载中…</div>

      <!-- ---------------------------------------------------------- 用户 -->
      <section data-test="users-section">
        <h3>用户</h3>
        <table class="table">
          <thead>
            <tr>
              <th>ID</th>
              <th>用户名</th>
              <th>姓名</th>
              <th>角色</th>
              <th>状态</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="u in users" :key="u.id" :data-test="`user-row-${u.id}`">
              <td>{{ u.id }}</td>
              <td>{{ u.username }}</td>
              <td>{{ u.display_name }}</td>
              <td>{{ u.role }}</td>
              <td :data-test="`user-status-${u.id}`" :class="{ bad: !u.is_active || !!u.locked_until }">
                <span v-if="!u.is_active">已停用</span>
                <span v-else-if="u.locked_until">已锁定至 {{ dt(u.locked_until) }}</span>
                <span v-else>正常</span>
              </td>
              <td class="actions">
                <button v-if="u.locked_until" type="button" data-test="user-unlock" @click="unlockUser(u)">
                  解锁
                </button>
                <button type="button" data-test="user-toggle" @click="toggleActive(u)">
                  {{ u.is_active ? '停用' : '启用' }}
                </button>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-if="!usersLoading && !users.length" class="muted" data-test="users-empty">暂无用户</p>
        <p v-if="usersError" class="error" data-test="users-error">{{ usersError }}</p>

        <form class="inline-form" data-test="create-user" @submit.prevent="createUser">
          <input v-model="newUser.username" placeholder="用户名" data-test="new-username" />
          <input v-model="newUser.display_name" placeholder="姓名" data-test="new-display-name" />
          <input v-model="newUser.password" type="password" placeholder="密码" data-test="new-password" />
          <select v-model="newUser.role" data-test="new-role">
            <option value="analyst">analyst</option>
            <option value="pm">pm</option>
            <option value="admin">admin</option>
          </select>
          <button type="submit">创建用户</button>
        </form>
      </section>

      <!-- ---------------------------------------------------------- 任务 -->
      <section data-test="jobs-section">
        <h3>任务</h3>

        <form class="inline-form" data-test="create-job" @submit.prevent="submitJob">
          <select v-model="newKind" data-test="job-kind">
            <option v-for="k in ADMIN_KINDS" :key="k.value" :value="k.value">{{ k.label }}</option>
          </select>
          <template v-for="f in paramFields" :key="f.key">
            <label :data-test="`param-label-${f.key}`">
              {{ f.label }}
              <input v-model="paramValues[f.key]" :type="f.type" :data-test="`param-${f.key}`" />
            </label>
          </template>
          <button type="submit" :disabled="creating" data-test="create-job-submit">创建任务</button>
        </form>
        <p v-if="jobsError" class="error" data-test="job-error">{{ jobsError }}</p>

        <table class="table">
          <thead>
            <tr>
              <th>ID</th>
              <th>类型</th>
              <th>状态</th>
              <th>进度</th>
              <th>消息</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="job in jobs" :key="job.id" :data-test="`job-row-${job.id}`">
              <td>{{ job.id }}</td>
              <td>{{ job.kind }}</td>
              <td :data-test="`job-status-${job.id}`">{{ job.status }}</td>
              <td>{{ job.progress }}%</td>
              <td class="message">{{ job.message ?? '—' }}</td>
              <td class="actions">
                <button type="button" :data-test="`job-progress-${job.id}`" @click="openProgress(job)">
                  进度
                </button>
                <button
                  v-if="job.status === 'failed'"
                  type="button"
                  :data-test="`job-retry-${job.id}`"
                  @click="retryJob(job)"
                >
                  重试
                </button>
                <button
                  v-if="job.status === 'queued' || job.status === 'running'"
                  type="button"
                  :data-test="`job-cancel-${job.id}`"
                  @click="cancelJob(job)"
                >
                  取消
                </button>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-if="!jobsLoading && !jobs.length" class="muted" data-test="jobs-empty">暂无任务</p>

        <div v-if="progressJobId !== null" class="card" data-test="progress-panel">
          <div class="progress-head">
            任务 #{{ progressJobId }}
            <span data-test="progress-status">{{ progressStatus }}</span>
          </div>
          <div
            class="bar"
            role="progressbar"
            :aria-valuenow="progress"
            aria-valuemin="0"
            aria-valuemax="100"
            data-test="progress-bar"
          >
            <div class="bar-fill" :style="{ width: `${progress}%` }" data-test="progress-fill" />
          </div>
          <div class="progress-foot">
            <span data-test="progress-percent">{{ progress }}%</span>
            <span class="muted" data-test="progress-message">{{ progressMessage }}</span>
            <button type="button" data-test="progress-close" @click="closeProgress">关闭</button>
          </div>
        </div>
      </section>

      <!-- ---------------------------------------------------------- 流水线 -->
      <section data-test="pipeline-section">
        <h3>流水线</h3>
        <div v-if="pipeline" data-test="pipeline">
          <div class="chips">
            <span v-for="(n, st) in pipeline.counts" :key="st" class="chip" :data-test="`count-${st}`">
              {{ st }}: {{ n }}
            </span>
          </div>
          <div class="chips">
            <span v-for="(n, st) in pipeline.stages" :key="st" class="chip" :data-test="`stage-${st}`">
              {{ st }}: {{ n }}
            </span>
          </div>
          <p class="muted">
            解析范围 {{ pipeline.parse_set_size }} / {{ pipeline.parse_limit }}，近 {{ pipeline.window_days }} 天
          </p>
        </div>
        <p v-if="pipelineError" class="error" data-test="pipeline-error">{{ pipelineError }}</p>
      </section>

      <!-- ---------------------------------------------------------- 存储 -->
      <section data-test="storage-section">
        <h3>存储</h3>
        <ul v-if="storage" class="stats" data-test="storage">
          <li>MinIO：{{ bytes(storage.minio_bytes) }} / {{ storage.minio_objects }} 个对象</li>
          <li>MongoDB：{{ bytes(storage.mongo_bytes) }}</li>
          <li>MySQL：{{ bytes(storage.mysql_bytes) }}</li>
          <li>磁盘剩余：{{ bytes(storage.disk_free_bytes) }}</li>
          <li>
            Milvus 行数：<span v-for="(n, c) in storage.milvus_rows" :key="c" class="chip">
              {{ c }}: {{ n }}
            </span>
          </li>
        </ul>
        <p v-if="storageError" class="error" data-test="storage-error">{{ storageError }}</p>
      </section>

      <!-- ---------------------------------------------------------- 待补充评级 -->
      <section data-test="unmapped-section">
        <h3>待补充评级</h3>
        <table v-if="unmapped.length" class="table" data-test="unmapped">
          <thead>
            <tr>
              <th>原始评级</th>
              <th>来源</th>
              <th>次数</th>
              <th>示例报告</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in unmapped" :key="`${r.source}-${r.raw}`">
              <td>{{ r.raw }}</td>
              <td>{{ r.source }}</td>
              <td>{{ r.count }}</td>
              <td>{{ r.example_report_id }}</td>
            </tr>
          </tbody>
        </table>
        <p v-else class="muted" data-test="unmapped-empty">暂无待补充评级</p>
        <p v-if="unmappedError" class="error" data-test="unmapped-error">{{ unmappedError }}</p>
      </section>

      <!-- ---------------------------------------------------------- 健康 -->
      <section data-test="health-section">
        <h3>系统健康</h3>
        <p v-if="health" :class="{ bad: !health.ok }" data-test="health-overall">
          总体：{{ health.ok ? '正常' : '异常' }}
        </p>
        <ul v-if="health" class="stats health-list">
          <li
            v-for="entry in healthEntries"
            :key="entry.name"
            :class="{ bad: entry.item && !entry.item.ok }"
            :data-test="`health-${entry.name}`"
          >
            {{ entry.name }}：{{ entry.item?.ok ? '正常' : '异常' }}
            <span v-if="entry.item?.detail" class="muted">（{{ entry.item.detail }}）</span>
          </li>
        </ul>
        <p v-if="healthError" class="error" data-test="health-error">{{ healthError }}</p>
      </section>
    </template>
  </div>
</template>

<style scoped>
.admin { display: flex; flex-direction: column; gap: 16px; }
section { background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; padding: 12px 16px; }
h3 { margin: 0 0 8px; font-size: 15px; }
.table { width: 100%; border-collapse: collapse; font-size: 13px; }
.table th, .table td { border-bottom: 1px solid #eef0f3; padding: 6px 8px; text-align: left; vertical-align: top; }
.table th { color: #6b7280; font-weight: 600; }
.actions { display: flex; gap: 6px; }
.message { max-width: 320px; overflow-wrap: anywhere; }
.inline-form { display: flex; align-items: flex-end; gap: 8px; flex-wrap: wrap; margin: 8px 0; font-size: 13px; }
.inline-form input { width: 160px; padding: 4px 6px; border: 1px solid #d1d5db; border-radius: 4px; }
.inline-form select { padding: 4px 6px; border: 1px solid #d1d5db; border-radius: 4px; }
.inline-form label { display: flex; flex-direction: column; gap: 2px; color: #6b7280; }
button { padding: 4px 10px; border: 1px solid #d1d5db; background: #fff; border-radius: 4px; cursor: pointer; }
button:disabled { opacity: 0.6; cursor: default; }
.card { border: 1px solid #e5e7eb; border-radius: 6px; padding: 10px; margin-top: 10px; }
.progress-head { display: flex; gap: 8px; font-weight: 600; margin-bottom: 6px; }
.bar { height: 10px; background: #eef0f3; border-radius: 5px; overflow: hidden; }
.bar-fill { height: 100%; background: #2563eb; transition: width 0.2s; }
.progress-foot { display: flex; align-items: center; gap: 10px; margin-top: 6px; font-size: 13px; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; }
.chip { background: #f3f4f6; border-radius: 4px; padding: 2px 6px; font-size: 12px; }
.stats { list-style: none; margin: 0; padding: 0; font-size: 13px; line-height: 1.9; }
.health-list { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); }
.bad { color: #d93026; font-weight: 600; }
.muted { color: #6b7280; font-size: 13px; }
.error { color: #d93026; font-size: 13px; }
.forbidden { color: #d93026; padding: 24px; background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; }
</style>
