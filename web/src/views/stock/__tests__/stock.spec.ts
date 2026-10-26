import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Schemas } from '@/api/client'
import RatingTag from '@/components/shared/RatingTag.vue'
import StockView from '../index.vue'

const getMock = vi.hoisted(() => vi.fn())

vi.mock('@/api/client', () => ({
  api: { get: getMock },
}))
vi.mock('echarts/core', () => ({ use: () => undefined }))
vi.mock('echarts/charts', () => ({ LineChart: {} }))
vi.mock('echarts/components', () => ({ GridComponent: {}, TooltipComponent: {}, LegendComponent: {} }))
vi.mock('echarts/renderers', () => ({ CanvasRenderer: {} }))
vi.mock('vue-echarts', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      name: 'VChart',
      props: {
        option: { type: Object, required: true },
        autoresize: { type: Boolean, default: false },
      },
      setup(props) {
        return () =>
          h('div', {
            class: 'v-chart-stub',
            'data-series': JSON.stringify((props.option as { series?: unknown }).series ?? []),
          })
      },
    }),
  }
})

const STOCK_CODE = '600519'

const stock: Schemas['Stock'] = {
  code: STOCK_CODE,
  name: '贵州茅台',
  exchange: 'SH',
  industry: '白酒',
  in_csi300: true,
  csi300_weight: '5.12',
}

function sampleConsensus(): Schemas['StockConsensus'] {
  return {
    stock,
    metric: 'eps',
    asof_date: '2026-10-20',
    fy1: 2026,
    rows: [
      {
        fiscal_year: 2026,
        n_brokers: 12,
        mean: '68.12',
        median: '68.00',
        std: '1.20',
        high: '70.00',
        low: '66.00',
        dispersion: '0.02',
        asof_date: '2026-10-20',
      },
      {
        fiscal_year: 2027,
        n_brokers: 11,
        mean: '75.30',
        median: '75.10',
        std: '1.80',
        high: '78.00',
        low: '72.00',
        dispersion: '0.03',
        asof_date: '2026-10-20',
      },
      {
        fiscal_year: 2028,
        n_brokers: 9,
        mean: '82.40',
        median: '82.00',
        std: '2.10',
        high: '86.00',
        low: '79.00',
        dispersion: '0.04',
        asof_date: '2026-10-20',
      },
    ],
    brokers: [
      {
        broker_id: 1,
        broker_name: '中信证券',
        report_id: 'CS20261020001',
        report_date: '2026-10-20',
        title: '茅台三季报点评',
        rating_norm: 5,
        rating_raw: '买入',
        target_price: '2100.00',
        forecasts: [
          { fiscal_year: 2026, value: '68.50', source: 'pdf' },
          { fiscal_year: 2027, value: '75.80', source: 'pdf' },
        ],
      },
      {
        broker_id: 2,
        broker_name: '华泰证券',
        report_id: 'HT20261018001',
        report_date: '2026-10-18',
        title: '需求韧性仍在',
        rating_norm: 4,
        rating_raw: '增持',
        target_price: '2050.00',
        forecasts: [{ fiscal_year: 2026, value: '67.90', source: 'eastmoney' }],
      },
    ],
  }
}

function sampleHistory(): Schemas['ConsensusHistory'] {
  return {
    stock_code: STOCK_CODE,
    metric: 'eps',
    fiscal_year: 2026,
    points: [
      {
        asof_date: '2026-09-01',
        n_brokers: 10,
        mean: '68.12',
        median: '68.00',
        high: '70.00',
        low: '66.00',
        dispersion: '0.02',
      },
      {
        asof_date: '2026-09-15',
        n_brokers: 11,
        mean: '69.05',
        median: '69.00',
        high: '71.00',
        low: '67.00',
        dispersion: '0.02',
      },
      {
        asof_date: '2026-10-01',
        n_brokers: 12,
        mean: '70.2',
        median: '70.00',
        high: '72.00',
        low: '67.5',
        dispersion: '0.03',
      },
    ],
  }
}

const revisions: Schemas['RevisionEvent'][] = [
  {
    id: 1,
    report_id: 'CS20261020001',
    prev_report_id: 'CS20260810001',
    stock_code: STOCK_CODE,
    stock_name: '贵州茅台',
    broker_id: 1,
    broker_name: '中信证券',
    event_date: '2026-10-20',
    kind: 'eps_revision',
    metric: 'eps',
    fiscal_year: 2026,
    old_value: '67.00',
    new_value: '68.50',
    change_pct: '0.0224',
    direction: 'up',
    title: '上修盈利预测',
  },
]

const uniqueViews: Schemas['UniqueView'][] = [
  {
    point_id: 'p1',
    report_id: 'HT20261018001',
    broker_id: 2,
    broker_name: '华泰证券',
    report_date: '2026-10-18',
    kind: 'bull',
    text: '渠道库存低于预期',
    quote: '渠道库存低于预期',
    page: 3,
  },
]

const firstMovers: Schemas['FirstMover'][] = [
  {
    stock_code: STOCK_CODE,
    fiscal_year: 2026,
    window_start: '2026-09-01',
    window_end: '2026-10-20',
    consensus_change_pct: '0.031',
    direction: 'up',
    broker_id: 1,
    broker_name: '中信证券',
    report_id: 'CS20261020001',
    event_date: '2026-10-20',
  },
]

const reportItems: Schemas['ReportSummary'][] = [
  {
    report_id: 'CS20261020001',
    stock_code: STOCK_CODE,
    stock_name: '贵州茅台',
    broker_id: 1,
    broker_name: '中信证券',
    title: '茅台三季报点评',
    report_date: '2026-10-20',
    rating_norm: 5,
    rating_raw: '买入',
    target_price: '2100.00',
    status: 'extracted',
    has_pdf: true,
  },
]

function installMock(options: { consensus?: Schemas['StockConsensus']; history?: Schemas['ConsensusHistory'] } = {}) {
  const consensus = options.consensus ?? sampleConsensus()
  const history = options.history ?? sampleHistory()
  getMock.mockImplementation((path: string, query?: Record<string, unknown>) => {
    if (path === `/stocks/${STOCK_CODE}`) return Promise.resolve(stock)
    if (path === `/stocks/${STOCK_CODE}/consensus/history`) {
      return Promise.resolve({
        ...history,
        metric: (query?.metric as Schemas['Metric']) ?? history.metric,
        fiscal_year: Number(query?.fiscal_year ?? history.fiscal_year),
      })
    }
    if (path === `/stocks/${STOCK_CODE}/consensus`) {
      return Promise.resolve({ ...consensus, metric: (query?.metric as Schemas['Metric']) ?? consensus.metric })
    }
    if (path === '/revisions') return Promise.resolve({ items: revisions, total: revisions.length, page: 1, size: 20 })
    if (path === `/stocks/${STOCK_CODE}/unique-views`) return Promise.resolve(uniqueViews)
    if (path === `/stocks/${STOCK_CODE}/first-movers`) return Promise.resolve(firstMovers)
    if (path === '/reports') return Promise.resolve({ items: reportItems, total: reportItems.length, page: 1, size: 20 })
    return Promise.reject(new Error(`unexpected path ${path}`))
  })
}

function mountView() {
  return mount(StockView, {
    props: { code: STOCK_CODE },
    global: {
      stubs: {
        RouterLink: { props: ['to'], template: '<a :href="to"><slot /></a>' },
        ElTooltip: { props: ['content'], template: '<span><slot /></span>' },
        ElTag: { template: '<span><slot /></span>' },
      },
    },
  })
}

beforeEach(() => {
  getMock.mockReset()
})

describe('stock view', () => {
  it('renders the FY1-FY3 consensus table and broker forecasts', async () => {
    installMock()
    const wrapper = mountView()
    await flushPromises()

    const consensusRows = wrapper.findAll('[data-testid="consensus-row"]')
    expect(consensusRows).toHaveLength(3)
    expect(consensusRows[0].text()).toContain('FY1 (2026)')
    expect(consensusRows[1].text()).toContain('FY2 (2027)')
    expect(consensusRows[2].text()).toContain('FY3 (2028)')
    expect(consensusRows[0].text()).toContain('68.12')

    const brokerRows = wrapper.findAll('[data-testid="broker-row"]')
    expect(brokerRows).toHaveLength(2)
    expect(brokerRows[0].text()).toContain('中信证券')
    expect(brokerRows[0].text()).toContain('2100.00')
    expect(brokerRows[0].text()).toContain('68.50')
    expect(brokerRows[0].text()).toContain('75.80')

    const tags = brokerRows[0].findAllComponents(RatingTag)
    expect(tags).toHaveLength(1)
    expect(tags[0].props('level')).toBe(5)
    expect(brokerRows[0].text()).toContain('买入')
  })

  it('requests metric=revenue again when the metric is switched', async () => {
    installMock()
    const wrapper = mountView()
    await flushPromises()

    getMock.mockClear()
    await wrapper.find('[data-metric="revenue"]').trigger('click')
    await flushPromises()

    const consensusCalls = getMock.mock.calls.filter((call) => call[0] === `/stocks/${STOCK_CODE}/consensus`)
    expect(consensusCalls.length).toBeGreaterThan(0)
    expect(consensusCalls.at(-1)?.[1]).toMatchObject({ metric: 'revenue' })

    const historyCalls = getMock.mock.calls.filter(
      (call) => call[0] === `/stocks/${STOCK_CODE}/consensus/history`,
    )
    expect(historyCalls.length).toBeGreaterThan(0)
    expect(historyCalls.at(-1)?.[1]).toMatchObject({ metric: 'revenue', fiscal_year: 2026 })
  })

  it('passes the mean, high and low series to the history chart', async () => {
    installMock()
    const wrapper = mountView()
    await flushPromises()

    const chart = wrapper.findComponent({ name: 'VChart' })
    expect(chart.exists()).toBe(true)
    const option = chart.props('option') as {
      series: { name: string; data: number[] }[]
    }
    expect(option.series.map((series) => series.name)).toEqual(['均值', '最高', '最低'])
    expect(option.series[0].data).toEqual([68.12, 69.05, 70.2])
    expect(option.series[1].data).toEqual([70, 71, 72])
    expect(option.series[2].data).toEqual([66, 67, 67.5])
  })

  it('reloads the history chart for the selected fiscal year', async () => {
    installMock()
    const wrapper = mountView()
    await flushPromises()

    getMock.mockClear()
    await wrapper.find('[data-fiscal-year="2027"]').trigger('click')
    await flushPromises()

    const historyCalls = getMock.mock.calls.filter(
      (call) => call[0] === `/stocks/${STOCK_CODE}/consensus/history`,
    )
    expect(historyCalls).toHaveLength(1)
    expect(historyCalls[0][1]).toMatchObject({ metric: 'eps', fiscal_year: 2027 })
  })

  it('renders revisions, unique views, first movers and the report list', async () => {
    installMock()
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.findAll('[data-testid="revision-row"]')).toHaveLength(1)
    expect(wrapper.text()).toContain('上修盈利预测')

    expect(wrapper.findAll('[data-testid="unique-view-row"]')).toHaveLength(1)
    expect(wrapper.text()).toContain('渠道库存低于预期')

    expect(wrapper.find('[data-testid="first-movers-table"]').text()).toContain('中信证券')
    expect(wrapper.find('[data-testid="first-movers-table"]').text()).toContain('+3.1%')

    expect(wrapper.findAll('[data-testid="report-row"]')).toHaveLength(1)
    expect(wrapper.find('[data-testid="reports-table"]').text()).toContain('茅台三季报点评')
  })

  it('shows an empty state when there is no consensus snapshot', async () => {
    installMock({ consensus: { ...sampleConsensus(), rows: [], brokers: [] } })
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.find('[data-testid="consensus-empty"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('暂无一致预期快照')
    expect(wrapper.find('[data-testid="consensus-table"]').exists()).toBe(false)
    expect(wrapper.findComponent({ name: 'VChart' }).exists()).toBe(false)
  })

  it('shows the loading state before the data arrives', () => {
    getMock.mockImplementation(() => new Promise(() => undefined))
    const wrapper = mountView()

    expect(wrapper.find('[data-testid="loading"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('加载中')
  })

  it('shows not found for 404 STOCK_NOT_FOUND', async () => {
    getMock.mockImplementation((path: string) => {
      if (path.startsWith(`/stocks/${STOCK_CODE}`)) {
        return Promise.reject(Object.assign(new Error('股票不存在'), { code: 'STOCK_NOT_FOUND' }))
      }
      return Promise.resolve([])
    })
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.find('[data-testid="not-found"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('未找到')
    expect(wrapper.text()).toContain(STOCK_CODE)
  })
})
