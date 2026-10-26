import { mount, flushPromises } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api, type Schemas } from '@/api/client'
import { useAuth } from '@/stores/auth'
import SignalsPage from '../index.vue'
import { carOption, cumulativeIcOption, icBarOption, quintileOption } from '../chartOptions'

vi.mock('vue-echarts', () => ({
  default: { name: 'VChart', props: ['option', 'autoresize'], template: '<div class="vchart" />' },
}))

vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>()
  return { ...actual, api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), del: vi.fn(), text: vi.fn() } }
})

// jsdom in this Node version exposes no localStorage; the real client reads it for the token.
function ensureLocalStorage() {
  if (globalThis.localStorage) return
  const store = new Map<string, string>()
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => void store.set(k, v),
      removeItem: (k: string) => void store.delete(k),
      clear: () => store.clear(),
    },
  })
}

ensureLocalStorage()

type SignalRun = Schemas['SignalRun']

const IC_RUN: SignalRun = {
  id: 3,
  kind: 'rev_mom_ic',
  params: { date_from: '2025-01-01' },
  result: {
    months: [
      { month: '2025-01', ic: 0.05, n: 120 },
      { month: '2025-02', ic: -0.02, n: 118 },
    ],
    ic_mean: 0.015,
    ic_std: 0.035,
    icir: 0.43,
    t_stat: 2.11,
    quintiles: [
      { q: 1, mean_ret: -0.01 },
      { q: 2, mean_ret: 0.002 },
      { q: 3, mean_ret: 0.006 },
      { q: 4, mean_ret: 0.011 },
      { q: 5, mean_ret: 0.021 },
    ],
    caveats: ['样本期 2 个月', '当前成分股幸存者偏差', '未扣交易成本', '不是策略业绩'],
  },
  created_at: '2026-10-20T08:00:00Z',
}

const EVENT_RUN: SignalRun = {
  id: 4,
  kind: 'upgrade_event',
  params: {},
  result: {
    n_events: 87,
    car: [
      { day: 0, mean: 0.001, t: 0.4 },
      { day: 1, mean: 0.003, t: 0.9 },
      { day: 20, mean: 0.012, t: 2.2 },
    ],
    car20_mean: 0.012,
    car20_t: 2.2,
    caveats: ['事件 87 个', '不是策略业绩'],
  },
  created_at: '2026-10-21T08:00:00Z',
}

const getMock = vi.spyOn(api, 'get')

function routeGet(runs: SignalRun[]) {
  getMock.mockImplementation(((path: string) => {
    if (path === '/signals/runs') {
      return Promise.resolve({ items: runs, total: runs.length, page: 1, size: 20 })
    }
    const match = /^\/signals\/runs\/(\d+)$/.exec(path)
    if (match) {
      const run = runs.find((r) => r.id === Number(match[1]))
      return run
        ? Promise.resolve(run)
        : Promise.reject(Object.assign(new Error('missing'), { code: 'SIGNAL_RUN_NOT_FOUND' }))
    }
    return Promise.reject(new Error(`unexpected path ${path}`))
  }) as never)
  return getMock
}

async function mountPage(runs: SignalRun[], role: Schemas['Role'] = 'pm') {
  const pinia = createPinia()
  setActivePinia(pinia)
  useAuth().me = { id: 1, username: 'tester', display_name: '测试', role }
  routeGet(runs)
  const wrapper = mount(SignalsPage, { global: { plugins: [pinia, ElementPlus] } })
  await flushPromises()
  await flushPromises()
  return wrapper
}

function findButton(wrapper: ReturnType<typeof mount>, label: string) {
  return wrapper.findAll('button').find((b) => b.text() === label)
}

beforeEach(() => {
  getMock.mockReset()
})

describe('signals page', () => {
  it('AC1: renders IC bar, quintile chart and caveats for an IC run', async () => {
    const wrapper = await mountPage([IC_RUN])

    expect(wrapper.find('[data-chart="ic"]').exists()).toBe(true)
    expect(wrapper.find('[data-chart="cumulative-ic"]').exists()).toBe(true)
    expect(wrapper.find('[data-chart="quintiles"]').exists()).toBe(true)

    const text = wrapper.text()
    expect(text).toContain('样本期 2 个月')
    expect(text).toContain('当前成分股幸存者偏差')
    expect(text).toContain('未扣交易成本')
    expect(text).toContain('不是策略业绩')

    // 详情通过 getSignalRun 拉取（契约 operationId）。
    expect(getMock).toHaveBeenCalledWith('/signals/runs/3')
  })

  it('AC2: analyst does not see the run button, pm does', async () => {
    const asAnalyst = await mountPage([IC_RUN], 'analyst')
    expect(findButton(asAnalyst, '运行')).toBeUndefined()

    const asPm = await mountPage([IC_RUN], 'pm')
    expect(findButton(asPm, '运行')).toBeDefined()
  })

  it('edge: shows an empty state when there are no runs', async () => {
    const wrapper = await mountPage([])

    expect(wrapper.text()).toContain('暂无信号运行记录')
    expect(wrapper.find('[data-chart="ic"]').exists()).toBe(false)
    expect(getMock).toHaveBeenCalledTimes(1)
    expect(getMock).toHaveBeenCalledWith('/signals/runs', { size: 20 })
  })

  it('edge: upgrade_event renders the CAR curve instead of IC charts', async () => {
    const wrapper = await mountPage([EVENT_RUN])

    expect(wrapper.find('[data-chart="car"]').exists()).toBe(true)
    expect(wrapper.find('[data-chart="ic"]').exists()).toBe(false)
    expect(wrapper.find('[data-chart="cumulative-ic"]').exists()).toBe(false)
    expect(wrapper.find('[data-chart="quintiles"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('事件数')
    expect(wrapper.text()).toContain('87')
  })

  it('shows a loading state while the run list is in flight', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    useAuth().me = { id: 1, username: 'tester', display_name: '测试', role: 'pm' }
    let resolveList: (v: unknown) => void = () => {}
    getMock.mockImplementation(
      (() => new Promise((resolve) => {
        resolveList = resolve
      })) as never,
    )
    const wrapper = mount(SignalsPage, { global: { plugins: [pinia, ElementPlus] } })
    await flushPromises()
    expect(wrapper.text()).toContain('加载中')

    resolveList({ items: [], total: 0, page: 1, size: 20 })
    await flushPromises()
    expect(wrapper.text()).toContain('暂无信号运行记录')
  })

  it('renders the API error message when the list request fails', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    useAuth().me = { id: 1, username: 'tester', display_name: '测试', role: 'analyst' }
    getMock.mockRejectedValue(Object.assign(new Error('denied'), { code: 'FORBIDDEN' }))
    const wrapper = mount(SignalsPage, { global: { plugins: [pinia, ElementPlus] } })
    await flushPromises()

    expect(wrapper.text()).toContain('没有权限执行该操作')
  })
})

describe('signal chart options', () => {
  it('builds a bar series for monthly IC', () => {
    const option = icBarOption(IC_RUN.result.months ?? [])
    expect(option.xAxis).toMatchObject({ data: ['2025-01', '2025-02'] })
    expect(option.series).toMatchObject([{ type: 'bar', data: [0.05, -0.02] }])
  })

  it('accumulates monthly IC', () => {
    const option = cumulativeIcOption(IC_RUN.result.months ?? [])
    expect(option.series).toMatchObject([{ type: 'line', data: [0.05, 0.03] }])
  })

  it('orders quintiles and builds bar data', () => {
    const option = quintileOption([...(IC_RUN.result.quintiles ?? [])].reverse())
    expect(option.xAxis).toMatchObject({ data: ['Q1', 'Q2', 'Q3', 'Q4', 'Q5'] })
    expect(option.series).toMatchObject([
      { type: 'bar', data: [-0.01, 0.002, 0.006, 0.011, 0.021] },
    ])
  })

  it('builds a CAR line sorted by day', () => {
    const option = carOption([...(EVENT_RUN.result.car ?? [])].reverse())
    expect(option.xAxis).toMatchObject({ data: ['T+0', 'T+1', 'T+20'] })
    expect(option.series).toMatchObject([{ type: 'line', data: [0.001, 0.003, 0.012] }])
  })
})
