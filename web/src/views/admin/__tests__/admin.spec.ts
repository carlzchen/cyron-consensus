import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Mock } from 'vitest'
import AdminView from '../index.vue'
import { api, ApiError, openEventSource, type Schemas } from '@/api/client'
import { useAuth } from '@/stores/auth'

vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>()
  return {
    ...actual,
    api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), del: vi.fn(), text: vi.fn() },
    openEventSource: vi.fn(),
  }
})

enableAutoUnmount(afterEach)

// Node 22 的全局 localStorage 在没有 --localstorage-file 时是 undefined（jsdom 的版本不会挂到
// globalThis 上）；auth store 在创建 state 时会读它，这里给测试一个内存实现。
if (!globalThis.localStorage) {
  const mem = new Map<string, string>()
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem: (k: string) => mem.get(k) ?? null,
      setItem: (k: string, v: string) => {
        mem.set(k, v)
      },
      removeItem: (k: string) => {
        mem.delete(k)
      },
      clear: () => {
        mem.clear()
      },
      key: (i: number) => [...mem.keys()][i] ?? null,
      get length() {
        return mem.size
      },
    },
  })
}

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock
const patchMock = api.patch as unknown as Mock
const openMock = openEventSource as unknown as Mock

type Role = Schemas['Role']
type Responder = unknown | (() => Promise<unknown>)

// ------------------------------------------------------------------ fixtures
const adminUser: Schemas['User'] = {
  id: 1,
  username: 'admin',
  display_name: '管理员',
  role: 'admin',
  is_active: true,
  locked_until: null,
  created_at: '2026-01-01T00:00:00Z',
}
const lockedUser: Schemas['User'] = {
  id: 2,
  username: 'bob',
  display_name: 'Bob',
  role: 'analyst',
  is_active: true,
  locked_until: '2026-10-26T10:00:00Z',
  created_at: '2026-01-02T00:00:00Z',
}

function userPage(items: Schemas['User'][]): Schemas['UserPage'] {
  return { items, total: items.length, page: 1, size: 20 }
}

const runningJob: Schemas['Job'] = {
  id: 5,
  kind: 'ingest_backfill',
  params: {},
  status: 'running',
  progress: 10,
  message: '下载中',
  result: null,
  error: null,
  created_by: 1,
  created_at: '2026-10-26T01:00:00Z',
  started_at: '2026-10-26T01:00:01Z',
  finished_at: null,
}

const failedJob: Schemas['Job'] = {
  id: 7,
  kind: 'pipeline_sweep',
  params: {},
  status: 'failed',
  progress: 60,
  message: '出错了',
  result: null,
  error: 'boom',
  created_by: 1,
  created_at: '2026-10-26T02:00:00Z',
  started_at: '2026-10-26T02:00:01Z',
  finished_at: '2026-10-26T02:01:00Z',
}

function jobPage(items: Schemas['Job'][]): Schemas['JobPage'] {
  return { items, total: items.length, page: 1, size: 50 }
}

const pipelineStatus: Schemas['PipelineStatus'] = {
  counts: { extracted: 3, parsed: 2 },
  stages: { index_pending: 1, changes_done: 2, graph_failed: 1 },
  parse_set: ['000001'],
  parse_set_size: 1,
  parse_limit: 50,
  window_days: 90,
}

const storage: Schemas['StorageUsage'] = {
  minio_bytes: 1048576,
  minio_objects: 3,
  mongo_bytes: 2048,
  mysql_bytes: 4096,
  milvus_rows: { chunks: 100 },
  disk_free_bytes: 1073741824,
}

const unmappedRatings: Schemas['UnmappedRating'][] = [
  { raw: '买入', source: 'eastmoney', count: 4, example_report_id: 'SH600000_20261001' },
]

function components(overrides: Partial<Schemas['HealthComponents']> = {}): Schemas['HealthComponents'] {
  return {
    mysql: { ok: true, detail: null },
    redis: { ok: true, detail: null },
    mongo: { ok: true, detail: null },
    minio: { ok: true, detail: null },
    milvus: { ok: true, detail: null },
    neo4j: { ok: true, detail: null },
    model_server: { ok: true, detail: null },
    llm: { ok: true, detail: null },
    ...overrides,
  }
}

const healthOk: Schemas['Health'] = { ok: true, components: components() }

function defaultRoutes(): Record<string, Responder> {
  return {
    '/users': userPage([adminUser, lockedUser]),
    '/jobs': jobPage([runningJob, failedJob]),
    '/pipeline/status': pipelineStatus,
    '/admin/storage': storage,
    '/admin/unmapped-ratings': unmappedRatings,
    '/healthz': healthOk,
  }
}

function setGetRoutes(routes: Record<string, Responder>) {
  getMock.mockImplementation(((path: string) => {
    const r = routes[path]
    if (r === undefined) return Promise.reject(new Error(`unexpected GET ${path}`))
    return typeof r === 'function' ? (r as () => Promise<unknown>)() : Promise.resolve(r)
  }) as never)
}

async function mountAdmin(role: Role = 'admin') {
  const pinia = createPinia()
  setActivePinia(pinia)
  const auth = useAuth()
  auth.token = 'test-token'
  auth.me = { id: 9, username: 'me', display_name: 'Me', role }
  const wrapper = mount(AdminView, { global: { plugins: [pinia] } })
  await flushPromises()
  return wrapper
}

// ------------------------------------------------------------------ fake EventSource
class FakeEventSource {
  static instances: FakeEventSource[] = []
  listeners: Record<string, Array<(ev: Event) => void>> = {}
  close = vi.fn()
  url: string

  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }

  addEventListener(type: string, fn: (ev: Event) => void) {
    const list = this.listeners[type] ?? []
    list.push(fn)
    this.listeners[type] = list
  }

  emitProgress(data: Schemas['JobProgress']) {
    for (const fn of this.listeners.progress ?? []) fn({ data: JSON.stringify(data) } as MessageEvent)
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  FakeEventSource.instances = []
  setGetRoutes(defaultRoutes())
  openMock.mockImplementation(((path: string) => new FakeEventSource(path)) as never)
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('admin view', () => {
  it('加载态显示「加载中」', async () => {
    const pending = () => new Promise<unknown>(() => {})
    setGetRoutes({
      '/users': pending,
      '/jobs': pending,
      '/pipeline/status': pending,
      '/admin/storage': pending,
      '/admin/unmapped-ratings': pending,
      '/healthz': pending,
    })
    const wrapper = await mountAdmin()
    expect(wrapper.get('[data-test="loading"]').text()).toBe('加载中…')
  })

  it('空态：无用户 / 无任务 / 无待补充评级', async () => {
    setGetRoutes({
      ...defaultRoutes(),
      '/users': userPage([]),
      '/jobs': jobPage([]),
      '/admin/unmapped-ratings': [],
    })
    const wrapper = await mountAdmin()
    expect(wrapper.get('[data-test="users-empty"]').text()).toBe('暂无用户')
    expect(wrapper.get('[data-test="jobs-empty"]').text()).toBe('暂无任务')
    expect(wrapper.get('[data-test="unmapped-empty"]').text()).toBe('暂无待补充评级')
  })

  it('错误码分支：listUsers 403 显示权限提示，其他面板照常渲染', async () => {
    setGetRoutes({
      ...defaultRoutes(),
      '/users': () => Promise.reject(new ApiError(403, 'FORBIDDEN', 'forbidden')),
    })
    const wrapper = await mountAdmin()
    expect(wrapper.get('[data-test="users-error"]').text()).toBe('没有权限执行该操作')
    expect(wrapper.get('[data-test="storage"]').text()).toContain('1.0 MB')
  })

  it('AC1 解锁用户 -> PATCH {unlock:true}，状态变为正常', async () => {
    patchMock.mockImplementation((() => Promise.resolve({ ...lockedUser, locked_until: null })) as never)
    const wrapper = await mountAdmin()

    const unlockButtons = wrapper.findAll('[data-test="user-unlock"]')
    expect(unlockButtons).toHaveLength(1)
    expect(wrapper.get('[data-test="user-status-2"]').text()).toContain('已锁定至')

    await unlockButtons[0].trigger('click')
    await flushPromises()

    expect(patchMock).toHaveBeenCalledTimes(1)
    expect(patchMock).toHaveBeenCalledWith('/users/2', { unlock: true })
    expect(wrapper.get('[data-test="user-status-2"]').text()).toBe('正常')
    expect(wrapper.find('[data-test="user-unlock"]').exists()).toBe(false)
  })

  it('AC2 running job 打开进度：progress 事件更新进度条，终态关闭 EventSource', async () => {
    const wrapper = await mountAdmin()

    await wrapper.get('[data-test="job-progress-5"]').trigger('click')
    expect(openMock).toHaveBeenCalledWith('/jobs/5/events')
    const es = FakeEventSource.instances.at(-1)
    expect(es).toBeDefined()
    if (!es) return

    es.emitProgress({ job_id: 5, progress: 42, message: '解析 42/100', status: 'running' })
    await flushPromises()
    expect(wrapper.get('[data-test="progress-bar"]').attributes('aria-valuenow')).toBe('42')
    expect(wrapper.get('[data-test="progress-fill"]').attributes('style')).toContain('width: 42%')
    expect(wrapper.get('[data-test="progress-percent"]').text()).toBe('42%')
    expect(wrapper.get('[data-test="progress-message"]').text()).toBe('解析 42/100')
    expect(wrapper.get('[data-test="progress-status"]').text()).toBe('running')
    expect(es.close).not.toHaveBeenCalled()

    es.emitProgress({ job_id: 5, progress: 100, message: '完成', status: 'succeeded' })
    await flushPromises()
    expect(es.close).toHaveBeenCalledTimes(1)
    expect(wrapper.get('[data-test="progress-status"]').text()).toBe('succeeded')
  })

  it('AC3 healthz 组件 ok=false 时该组件标红', async () => {
    setGetRoutes({
      ...defaultRoutes(),
      '/healthz': {
        ok: false,
        components: components({ mongo: { ok: false, detail: 'connection refused' } }),
      },
    })
    const wrapper = await mountAdmin()

    const mongo = wrapper.get('[data-test="health-mongo"]')
    expect(mongo.classes()).toContain('bad')
    expect(mongo.text()).toContain('异常')
    expect(mongo.text()).toContain('connection refused')
    expect(wrapper.get('[data-test="health-mysql"]').classes()).not.toContain('bad')
    expect(wrapper.get('[data-test="health-overall"]').classes()).toContain('bad')
  })

  it('非 admin 访问显示无权限且不发任何请求', async () => {
    const wrapper = await mountAdmin('analyst')
    expect(wrapper.get('[data-test="forbidden"]').text()).toContain('无权限')
    expect(wrapper.find('[data-test="users-section"]').exists()).toBe(false)
    expect(getMock).not.toHaveBeenCalled()
  })

  it('healthz 返回 503 时显示核心依赖不可用提示', async () => {
    setGetRoutes({
      ...defaultRoutes(),
      '/healthz': () => Promise.reject(new ApiError(503, 'DEPENDENCY_UNAVAILABLE', 'core down')),
    })
    const wrapper = await mountAdmin()
    expect(wrapper.get('[data-test="health-error"]').text()).toBe('核心依赖不可用（MySQL / Redis）')
  })

  it('切换任务进度时关闭上一个 EventSource，卸载时也会关闭', async () => {
    const wrapper = await mountAdmin()

    await wrapper.get('[data-test="job-progress-5"]').trigger('click')
    const first = FakeEventSource.instances.at(-1)
    expect(first).toBeDefined()

    await wrapper.get('[data-test="job-progress-7"]').trigger('click')
    const second = FakeEventSource.instances.at(-1)
    expect(second).not.toBe(first)
    expect(second).toBeDefined()
    expect(first?.close).toHaveBeenCalledTimes(1)

    wrapper.unmount()
    expect(second?.close).toHaveBeenCalledTimes(1)
  })

  it('重试 409 显示提示', async () => {
    postMock.mockImplementation((() =>
      Promise.reject(new ApiError(409, 'JOB_NOT_RETRYABLE', '任务当前状态不可重试'))) as never)
    const wrapper = await mountAdmin()

    await wrapper.get('[data-test="job-retry-7"]').trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledWith('/jobs/7/retry')
    expect(wrapper.get('[data-test="job-error"]').text()).toContain('任务当前状态不可重试')
  })

  it('取消任务 -> POST /jobs/{id}/cancel 并更新状态', async () => {
    postMock.mockImplementation((() => Promise.resolve({ ...runningJob, status: 'cancelled' })) as never)
    const wrapper = await mountAdmin()

    await wrapper.get('[data-test="job-cancel-5"]').trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledWith('/jobs/5/cancel')
    expect(wrapper.get('[data-test="job-status-5"]').text()).toBe('cancelled')
    expect(wrapper.find('[data-test="job-cancel-5"]').exists()).toBe(false)
  })

  it('createJob 的 kind 下拉只含 tasks.yaml 中 admin_startable 的 7 个', async () => {
    const wrapper = await mountAdmin()
    const options = wrapper.get('[data-test="job-kind"]').findAll('option')
    const values = options.map((o) => o.attributes('value'))
    expect(values).toEqual([
      'ingest_universe',
      'ingest_backfill',
      'ingest_incremental',
      'prices_sync',
      'analytics_recompute',
      'pipeline_sweep',
      'graph_rebuild',
    ])
    expect(values).not.toContain('eval_run')
    expect(values).not.toContain('signal_run')
  })

  it('创建任务：按 kind 提交 params 并把新任务放到列表', async () => {    const created: Schemas['Job'] = { ...runningJob, id: 11, kind: 'ingest_incremental', status: 'queued' }
    postMock.mockImplementation((() => Promise.resolve(created)) as never)
    const wrapper = await mountAdmin()

    await wrapper.get('[data-test="job-kind"]').setValue('ingest_incremental')
    await wrapper.get('[data-test="param-days"]').setValue('7')
    await wrapper.get('[data-test="create-job"]').trigger('submit')
    await flushPromises()

    expect(postMock).toHaveBeenCalledWith('/jobs', { kind: 'ingest_incremental', params: { days: 7 } })
    expect(wrapper.find('[data-test="job-row-11"]').exists()).toBe(true)
  })

  it('流水线面板每 10 秒轮询 /pipeline/status（含 stages）', async () => {
    const scheduled: Array<{ fn: () => void; ms: number }> = []
    vi.spyOn(globalThis, 'setInterval').mockImplementation(((fn: () => void, ms?: number) => {
      scheduled.push({ fn, ms: ms ?? 0 })
      return 0 as unknown as ReturnType<typeof setInterval>
    }) as never)

    const wrapper = await mountAdmin()
    expect(wrapper.get('[data-test="stage-index_pending"]').text()).toBe('index_pending: 1')
    expect(wrapper.get('[data-test="count-extracted"]').text()).toBe('extracted: 3')

    const pipelineCalls = () => getMock.mock.calls.filter((c) => c[0] === '/pipeline/status').length
    expect(pipelineCalls()).toBe(1)
    expect(scheduled).toHaveLength(1)
    expect(scheduled[0].ms).toBe(10000)

    scheduled[0].fn()
    await flushPromises()
    expect(pipelineCalls()).toBe(2)
  })

  it('存储与待补充评级面板渲染契约字段', async () => {
    const wrapper = await mountAdmin()
    expect(wrapper.get('[data-test="storage"]').text()).toContain('1.0 MB')
    expect(wrapper.get('[data-test="storage"]').text()).toContain('3 个对象')
    expect(wrapper.get('[data-test="unmapped"]').text()).toContain('买入')
    expect(wrapper.get('[data-test="unmapped"]').text()).toContain('SH600000_20261001')
  })
})
