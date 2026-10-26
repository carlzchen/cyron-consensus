import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/client', () => {
  class ApiError extends Error {
    status: number
    code: string
    details: Record<string, unknown>
    constructor(status: number, code: string, message: string, details: Record<string, unknown> = {}) {
      super(message)
      this.status = status
      this.code = code
      this.details = details
    }
  }
  return {
    api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), del: vi.fn(), text: vi.fn() },
    ApiError,
    getToken: vi.fn(() => 'test-token'),
    setToken: vi.fn(),
    setUnauthorizedHandler: vi.fn(),
    postSSE: vi.fn(),
    openEventSource: vi.fn(),
  }
})

import Dashboard from '../index.vue'
import { api, ApiError } from '@/api/client'
import type { Schemas } from '@/api/client'
import { useAuth } from '@/stores/auth'

type GetFn = (path: string, query?: Record<string, unknown>) => Promise<unknown>
type PostFn = (path: string, body?: unknown) => Promise<unknown>
type DelFn = (path: string) => Promise<unknown>

const getMock = vi.mocked(api.get as unknown as GetFn)
const postMock = vi.mocked(api.post as unknown as PostFn)
const delMock = vi.mocked(api.del as unknown as DelFn)

const myWatchlist: Schemas['Watchlist'] = {
  id: 1,
  name: '我的关注',
  is_team: false,
  owner_id: 1,
  items: [{ stock_code: '600519', name: '贵州茅台', added_at: '2026-10-20T00:00:00Z' }],
  parse_set_size: 3,
  parse_limit: 60,
}

const teamWatchlist: Schemas['Watchlist'] = {
  id: 2,
  name: '团队关注',
  is_team: true,
  owner_id: null,
  items: [{ stock_code: '000001', name: '平安银行', added_at: '2026-10-21T00:00:00Z' }],
  parse_set_size: 3,
  parse_limit: 60,
}

const pipeline: Schemas['PipelineStatus'] = {
  counts: { parsed: 5, pending: 1 },
  stages: { index_done: 5 },
  parse_set: ['600519'],
  parse_set_size: 3,
  parse_limit: 60,
  window_days: 30,
}

const upEvent: Schemas['RevisionEvent'] = {
  id: 11,
  report_id: 'RS20261020001',
  prev_report_id: 'RS20260901002',
  stock_code: '600519',
  stock_name: '贵州茅台',
  broker_id: 9,
  broker_name: '中信证券',
  event_date: '2026-10-20',
  kind: 'eps_revision',
  metric: 'eps',
  fiscal_year: 2026,
  old_value: '6.10',
  new_value: '6.40',
  change_pct: '0.0492',
  direction: 'up',
  title: '上调盈利预测',
}

const downEvent: Schemas['RevisionEvent'] = {
  id: 12,
  report_id: 'RS20261019003',
  prev_report_id: null,
  stock_code: '000001',
  stock_name: '平安银行',
  broker_id: 7,
  broker_name: '华泰证券',
  event_date: '2026-10-19',
  kind: 'tp_change',
  metric: '',
  fiscal_year: 0,
  old_value: '12.00',
  new_value: '11.40',
  change_pct: '-0.05',
  direction: 'down',
  title: '下调目标价',
}

const revisionPage: Schemas['RevisionPage'] = { items: [upEvent, downEvent], total: 2, page: 1, size: 20 }

interface ApiOptions {
  mine?: Schemas['Watchlist']
  team?: Schemas['Watchlist']
  pipeline?: Schemas['PipelineStatus']
  revisions?: Schemas['RevisionPage']
}

function setupApi(opts: ApiOptions = {}) {
  getMock.mockImplementation((path) => {
    if (path === '/watchlists/me') return Promise.resolve(opts.mine ?? myWatchlist)
    if (path === '/watchlists/team') return Promise.resolve(opts.team ?? teamWatchlist)
    if (path === '/pipeline/status') return Promise.resolve(opts.pipeline ?? pipeline)
    if (path === '/revisions') return Promise.resolve(opts.revisions ?? revisionPage)
    return Promise.reject(new Error(`unexpected GET ${path}`))
  })
}

/** Replaces the shared StockSearch autocomplete with a single button that selects 600519. */
const StockSearchStub = defineComponent({
  name: 'StockSearch',
  emits: ['select'],
  setup(_, { emit }) {
    return () => h('button', { class: 'stock-search-stub', onClick: () => emit('select', '600519') }, '选股')
  },
})

const EmptyRoute = { template: '<div />' }

function createTestRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: EmptyRoute },
      { path: '/stocks/:code', component: EmptyRoute },
      { path: '/reports/:id', component: EmptyRoute },
    ],
  })
}

async function mountDashboard(role: Schemas['Role'] = 'pm') {
  const pinia = createPinia()
  setActivePinia(pinia)
  useAuth().me = { id: 1, username: 'tester', display_name: 'Tester', role }
  const router = createTestRouter()
  await router.push('/')
  await router.isReady()
  const wrapper = mount(Dashboard, {
    global: { plugins: [pinia, ElementPlus, router], stubs: { StockSearch: StockSearchStub } },
  })
  await flushPromises()
  return wrapper
}

function revisionCalls(): Record<string, unknown>[] {
  return getMock.mock.calls
    .filter(([path]) => path === '/revisions')
    .map(([, query]) => (query ?? {}) as Record<string, unknown>)
}

function lastRevisionQuery(): Record<string, unknown> {
  const calls = revisionCalls()
  return calls[calls.length - 1]
}

beforeEach(() => {
  vi.clearAllMocks()
  setupApi()
})

describe('dashboard view', () => {
  it('shows a loading state while watchlists load', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    useAuth().me = { id: 1, username: 'tester', display_name: 'Tester', role: 'pm' }
    const router = createTestRouter()
    await router.push('/')
    await router.isReady()
    const wrapper = mount(Dashboard, {
      global: { plugins: [pinia, ElementPlus, router], stubs: { StockSearch: StockSearchStub } },
    })

    expect(wrapper.text()).toContain('加载中')

    await flushPromises()
    expect(wrapper.text()).not.toContain('加载中')
  })

  it('renders watchlists, parse counts and the revision feed with coloured directions (AC3)', async () => {
    const wrapper = await mountDashboard('pm')

    expect(wrapper.find('.my-panel').text()).toContain('我的关注')
    expect(wrapper.find('.my-panel').text()).toContain('600519')
    expect(wrapper.find('.my-panel').text()).toContain('3 / 60')
    expect(wrapper.find('.team-panel').text()).toContain('团队关注')
    expect(wrapper.find('.team-panel').text()).toContain('000001')

    const rows = wrapper.findAll('.revision-row')
    expect(rows).toHaveLength(2)
    expect(rows[0].classes()).toContain('up')
    expect(rows[1].classes()).toContain('down')
    expect(wrapper.find('a[href="/stocks/600519"]').exists()).toBe(true)
    expect(wrapper.find('a[href="/reports/RS20261020001"]').exists()).toBe(true)
    expect(wrapper.find('.not-ready').exists()).toBe(false)
  })

  it('requests /revisions with scope and kind when filters change (AC3)', async () => {
    const wrapper = await mountDashboard('pm')

    expect(revisionCalls()[0]).toMatchObject({ scope: 'me', page: 1 })

    await wrapper.find('[data-testid="scope-team"] input').setValue()
    await flushPromises()
    expect(lastRevisionQuery()).toMatchObject({ scope: 'team' })
    expect(lastRevisionQuery()).not.toHaveProperty('kind')
    expect(lastRevisionQuery()).not.toHaveProperty('direction')

    await wrapper.find('[data-testid="kind-eps_revision"] input').setValue()
    await flushPromises()
    expect(lastRevisionQuery()).toMatchObject({ scope: 'team', kind: 'eps_revision' })
  })

  it('passes the direction filter to /revisions', async () => {
    const wrapper = await mountDashboard('pm')

    await wrapper.find('[data-testid="direction-down"] input').setValue()
    await flushPromises()

    expect(lastRevisionQuery()).toMatchObject({ scope: 'me', direction: 'down' })
  })

  it('shows the empty state when the revision feed has no rows (edge case)', async () => {
    setupApi({ revisions: { items: [], total: 0, page: 1, size: 20 } })
    const wrapper = await mountDashboard('pm')

    expect(wrapper.find('.empty').text()).toContain('暂无修正记录')
    expect(wrapper.findAll('.revision-row')).toHaveLength(0)
  })

  it('shows the parse-limit hint on 409 WATCHLIST_PARSE_LIMIT (AC4)', async () => {
    const wrapper = await mountDashboard('pm')
    postMock.mockRejectedValueOnce(
      new ApiError(409, 'WATCHLIST_PARSE_LIMIT', 'parse limit reached', { parse_set_size: 60, parse_limit: 60 }),
    )

    await wrapper.find('.my-panel .stock-search-stub').trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledWith('/watchlists/1/items', { stock_code: '600519' })
    const alert = wrapper.find('.limit-error')
    expect(alert.exists()).toBe(true)
    expect(alert.text()).toContain('上限')
    expect(alert.text()).toContain('60/60')
  })

  it('hides team add/remove controls for analysts (edge case)', async () => {
    const wrapper = await mountDashboard('analyst')

    expect(wrapper.find('.my-panel .stock-search-stub').exists()).toBe(true)
    expect(wrapper.findAll('.my-panel .remove-btn')).toHaveLength(1)
    expect(wrapper.find('.team-panel .stock-search-stub').exists()).toBe(false)
    expect(wrapper.findAll('.team-panel .remove-btn')).toHaveLength(0)
  })

  it('shows team add/remove controls for pm (edge case counterpart)', async () => {
    const wrapper = await mountDashboard('pm')

    expect(wrapper.find('.team-panel .stock-search-stub').exists()).toBe(true)
    expect(wrapper.findAll('.team-panel .remove-btn')).toHaveLength(1)
  })

  it('adds a stock to the personal watchlist and refreshes parse counts', async () => {
    const wrapper = await mountDashboard('pm')
    const updated: Schemas['Watchlist'] = {
      ...myWatchlist,
      items: [...myWatchlist.items, { stock_code: '601318', name: '中国平安', added_at: '2026-10-22T00:00:00Z' }],
      parse_set_size: 4,
    }
    postMock.mockResolvedValueOnce(updated)

    await wrapper.find('.my-panel .stock-search-stub').trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledWith('/watchlists/1/items', { stock_code: '600519' })
    expect(wrapper.find('.my-panel').text()).toContain('601318')
    expect(wrapper.find('.my-panel').text()).toContain('4 / 60')
  })

  it('removes a stock through DELETE /watchlists/{id}/items/{code}', async () => {
    const wrapper = await mountDashboard('pm')
    delMock.mockResolvedValueOnce(undefined)

    await wrapper.find('.my-panel .remove-btn').trigger('click')
    await flushPromises()

    expect(delMock).toHaveBeenCalledWith('/watchlists/1/items/600519')
  })

  it('shows the data-not-ready banner when every pipeline count is zero', async () => {
    setupApi({ pipeline: { ...pipeline, counts: { parsed: 0, pending: 0 } } })
    const wrapper = await mountDashboard('pm')

    const banner = wrapper.find('.not-ready')
    expect(banner.exists()).toBe(true)
    expect(banner.text()).toContain('数据尚未就绪')
    expect(banner.text()).toContain('股票池同步 → 研报回填 → 行情同步')
  })
})
