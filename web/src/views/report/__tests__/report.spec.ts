import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { useRoute, useRouter } from 'vue-router'
import { ApiError, type Schemas } from '@/api/client'
import ReportPage from '../index.vue'

type ReportDetail = Schemas['ReportDetail']
type PageText = Schemas['PageText']

const apiGet = vi.hoisted(() => vi.fn())

vi.mock('@/api/client', () => {
  class MockApiError extends Error {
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
    api: { get: apiGet, post: vi.fn(), patch: vi.fn(), del: vi.fn(), text: vi.fn() },
    ApiError: MockApiError,
    getToken: () => null,
    setToken: vi.fn(),
    setUnauthorizedHandler: vi.fn(),
    postSSE: vi.fn(),
    openEventSource: vi.fn(),
  }
})

// A reactive route so the page's `?page=` watcher can be exercised (back/forward).
vi.mock('vue-router', async () => {
  const { reactive } = await import('vue')
  const route = reactive({
    query: {} as Record<string, string | string[]>,
    params: {} as Record<string, string>,
  })
  const router = {
    push: vi.fn(),
    replace: vi.fn(() => Promise.resolve()),
  }
  return {
    useRoute: () => route,
    useRouter: () => router,
  }
})

interface MockRoute {
  query: Record<string, string | string[]>
  params: Record<string, string>
}
interface MockRouter {
  push: ReturnType<typeof vi.fn>
  replace: ReturnType<typeof vi.fn>
}

const REPORT_ID = 'AB2026102600001'

function makeReport(overrides: Partial<ReportDetail> = {}): ReportDetail {
  return {
    report_id: REPORT_ID,
    stock_code: '000333',
    stock_name: '美的集团',
    broker_id: 7,
    broker_name: '示例证券',
    title: '需求回暖，龙头份额提升',
    report_date: '2026-10-20',
    rating_norm: 5,
    rating_raw: '买入',
    target_price: '88.50',
    target_price_source: 'pdf',
    broker_rating_raw: '优于大市',
    status: 'extracted',
    has_pdf: true,
    industry: '家用电器',
    em_rating_raw: '买入',
    pdf_rating_raw: '买入',
    parser: 'mineru',
    page_count: 12,
    index_status: 'done',
    changes_status: 'done',
    graph_status: 'done',
    analysts: [{ name: '张三', em_author_id: 'A001', sac_no: 'S1234567890123' }],
    forecasts: [
      { metric: 'eps', fiscal_year: 2026, value: '0.50', source: 'eastmoney', method: 'eastmoney', page: null },
      { metric: 'eps', fiscal_year: 2026, value: '0.55', source: 'pdf', method: 'table', page: 6 },
      { metric: 'eps', fiscal_year: 2027, value: '0.62', source: 'eastmoney', method: 'eastmoney', page: null },
      { metric: 'eps', fiscal_year: 2027, value: '0.62', source: 'pdf', method: 'table', page: 6 },
      {
        metric: 'net_profit',
        fiscal_year: 2026,
        value: '320.10',
        source: 'eastmoney',
        method: 'eastmoney',
        page: null,
      },
      { metric: 'net_profit', fiscal_year: 2026, value: '325.00', source: 'pdf', method: 'table', page: 6 },
    ],
    em_mismatches: [{ fiscal_year: 2026, eastmoney: '0.50', pdf: '0.55' }],
    points: [
      {
        point_id: 'p-bull',
        kind: 'bull',
        text: '需求旺盛带动收入增长',
        quote: '公司订单饱满，需求旺盛。',
        page: 5,
        verified: true,
        change: {
          label: 'strengthened',
          prev_report_id: 'AB2026090100002',
          prev_point_id: 'old-bull',
          prev_text: '上一版论点：需求旺盛',
          prev_quote: '上一版原文：需求旺盛。',
          rerank_score: '0.82',
          is_unique_view: true,
          baseline: 'prev',
        },
      },
      {
        point_id: 'p-bear',
        kind: 'bear',
        text: '价格战可能拖累毛利',
        quote: '行业价格战风险仍在。',
        page: 7,
        verified: false,
        change: null,
      },
      {
        point_id: 'p-catalyst',
        kind: 'catalyst',
        text: '新品类放量在即',
        quote: '新品类预计明年放量。',
        page: 8,
        verified: true,
        change: {
          label: 'new',
          prev_report_id: null,
          prev_point_id: null,
          prev_text: null,
          prev_quote: null,
          rerank_score: null,
          is_unique_view: false,
          baseline: 'none',
        },
      },
      {
        point_id: 'p-risk',
        kind: 'risk',
        text: '原材料价格上行',
        quote: '原材料价格存在上行风险。',
        page: 9,
        verified: true,
        change: {
          label: 'same',
          prev_report_id: 'AB2026090100002',
          prev_point_id: 'old-risk',
          prev_text: '原材料价格上行',
          prev_quote: '原材料价格存在上行风险。',
          rerank_score: '0.91',
          is_unique_view: false,
          baseline: 'prev',
        },
      },
    ],
    dropped_points: [
      {
        prev_point_id: 'old-dropped',
        prev_report_id: 'AB2026090100002',
        kind: 'bull',
        text: '旧的多头论点：渠道库存高企',
        quote: '上一版认为渠道库存高企。',
        page: 3,
      },
    ],
    mentions: [
      {
        name: '美的集团',
        linked_code: '000333',
        linked_name: '美的集团',
        relation: 'customer',
        quote: '公司主要客户为美的集团。',
        page: 4,
        verified: true,
      },
      {
        name: '某供应商',
        linked_code: null,
        linked_name: null,
        relation: 'supplier',
        quote: '某供应商为公司提供零部件。',
        page: 10,
        verified: false,
      },
    ],
    themes: [{ code: 'ai_compute', name: 'AI 算力' }],
    issues: [{ field: 'target_price', issue: '数字未在原文中找到', detail: '第 2 页' }],
    ...overrides,
  }
}

function makePageText(page: number): PageText {
  return { report_id: REPORT_ID, page, page_count: 12, text: `第${page}页原文内容` }
}

const stubs = {
  'el-tooltip': { template: '<span><slot /></span>' },
  'el-tag': { template: '<span><slot /></span>', props: ['type', 'size'] },
  'el-link': { template: '<a><slot /></a>', props: ['type', 'underline'] },
}

const wrappers: VueWrapper[] = []

function mountPage() {
  const wrapper = mount(ReportPage, { props: { id: REPORT_ID }, global: { stubs } })
  wrappers.push(wrapper)
  return wrapper
}

function mockApi(detail: ReportDetail) {
  apiGet.mockImplementation(async (path: string) => {
    if (path.includes('/pages/')) return makePageText(Number(path.split('/').pop()))
    return detail
  })
}

function pagePaths(): string[] {
  return apiGet.mock.calls
    .map(([path]) => String(path))
    .filter((path) => path.includes('/pages/'))
}

beforeEach(() => {
  apiGet.mockReset()
  const route = useRoute() as unknown as MockRoute
  const router = useRouter() as unknown as MockRouter
  route.query = {}
  router.push.mockReset()
  router.replace.mockReset()
  router.replace.mockImplementation(() => Promise.resolve())
})

afterEach(() => {
  while (wrappers.length) wrappers.pop()?.unmount()
})

describe('report detail page', () => {
  it('shows the loading state, then renders report metadata', async () => {
    let resolve!: (value: ReportDetail) => void
    apiGet.mockReturnValue(new Promise<ReportDetail>((r) => (resolve = r)))

    const wrapper = mountPage()
    expect(wrapper.find('[data-test="loading"]').exists()).toBe(true)

    resolve(makeReport())
    await flushPromises()

    expect(wrapper.find('[data-test="loading"]').exists()).toBe(false)
    const header = wrapper.get('[data-test="report-header"]')
    expect(header.text()).toContain('美的集团')
    expect(header.text()).toContain('示例证券')
    expect(header.text()).toContain('优于大市')
    expect(header.text()).toContain('88.50')
    expect(header.text()).toContain('研报 PDF')
    expect(header.text()).toContain('张三')
  })

  it('groups points by kind, shows change.label badges and ⚠ for unverified points (AC1)', async () => {
    mockApi(makeReport())
    const wrapper = mountPage()
    await flushPromises()

    const groups = wrapper.findAll('[data-test^="point-group-"]')
    expect(groups.map((g) => g.attributes('data-test'))).toEqual([
      'point-group-bull',
      'point-group-bear',
      'point-group-catalyst',
      'point-group-risk',
    ])

    const bull = wrapper.get('[data-test="point-group-bull"]')
    expect(bull.text()).toContain('看多')
    expect(bull.text()).toContain('需求旺盛带动收入增长')
    expect(bull.text()).not.toContain('价格战可能拖累毛利')
    const strengthened = bull.get('[data-test="change-badge"]')
    expect(strengthened.text()).toContain('strengthened')
    expect(bull.get('[data-test="unique-view"]').text()).toBe('独家')
    expect(bull.find('[data-test="unverified"]').exists()).toBe(false)

    const bear = wrapper.get('[data-test="point-group-bear"]')
    expect(bear.text()).toContain('看空')
    expect(bear.text()).toContain('价格战可能拖累毛利')
    expect(bear.find('[data-test="change-badge"]').exists()).toBe(false)
    expect(bear.get('[data-test="unverified"]').text()).toBe('⚠')

    const catalyst = wrapper.get('[data-test="point-group-catalyst"]')
    expect(catalyst.text()).toContain('催化')
    expect(catalyst.get('[data-test="change-badge"]').text()).toContain('new')
    expect(wrapper.get('[data-test="point-group-risk"]').get('[data-test="change-badge"]').text()).toContain('same')
  })

  it('shows the previous argument text when a point is expanded', async () => {
    mockApi(makeReport())
    const wrapper = mountPage()
    await flushPromises()

    expect(wrapper.find('[data-test="point-prev"]').exists()).toBe(false)
    await wrapper.get('[data-test="point-group-bull"] [data-test="point-toggle"]').trigger('click')

    const prev = wrapper.get('[data-test="point-prev"]')
    expect(prev.text()).toContain('上次原文')
    expect(prev.text()).toContain('上一版论点：需求旺盛')
    expect(prev.text()).toContain('AB2026090100002')
  })

  it('marks the mismatching EPS fiscal year in red (AC2)', async () => {
    mockApi(makeReport())
    const wrapper = mountPage()
    await flushPromises()

    const rows = wrapper.findAll('[data-test="forecast-row"]')
    const eps2026 = rows.find(
      (r) => r.attributes('data-metric') === 'eps' && r.attributes('data-year') === '2026',
    )
    expect(eps2026).toBeDefined()
    const year2026 = eps2026!.get('[data-test="forecast-year"]')
    expect(year2026.text()).toBe('2026')
    expect(year2026.classes()).toContain('em-mismatch')
    expect(year2026.attributes('title')).toContain('0.55')

    const eps2027 = rows.find(
      (r) => r.attributes('data-metric') === 'eps' && r.attributes('data-year') === '2027',
    )
    expect(eps2027!.get('[data-test="forecast-year"]').classes()).not.toContain('em-mismatch')

    expect(wrapper.get('[data-test="mismatch-note"]').text()).toContain('FY2026 东财 0.50 / PDF 0.55')
  })

  it('loads getReportPage(page) into the right panel when a point page is clicked (AC3)', async () => {
    const router = useRouter() as unknown as MockRouter
    mockApi(makeReport())
    const wrapper = mountPage()
    await flushPromises()

    expect(wrapper.get('[data-test="page-hint"]').text()).toContain('点击论点页码查看原文')

    await wrapper.get('[data-test="point-group-bull"] [data-test="point-page"]').trigger('click')
    await flushPromises()

    expect(apiGet).toHaveBeenCalledWith(`/reports/${REPORT_ID}/pages/5`)
    expect(wrapper.get('[data-test="page-panel-title"]').text()).toContain('p.5 / 12')
    expect(wrapper.get('[data-test="page-text"]').text()).toBe('第5页原文内容')
    expect(router.replace).toHaveBeenCalledTimes(1)

    await wrapper.get('[data-test="point-group-bear"] [data-test="point-page"]').trigger('click')
    await flushPromises()

    expect(apiGet).toHaveBeenCalledWith(`/reports/${REPORT_ID}/pages/7`)
    expect(wrapper.get('[data-test="page-panel-title"]').text()).toContain('p.7 / 12')
    expect(wrapper.get('[data-test="page-text"]').text()).toBe('第7页原文内容')
  })

  it('reads the initial page panel from ?page=', async () => {
    const route = useRoute() as unknown as MockRoute
    route.query = { page: '3' }
    mockApi(makeReport())

    const wrapper = mountPage()
    await flushPromises()

    expect(apiGet).toHaveBeenCalledWith(`/reports/${REPORT_ID}/pages/3`)
    expect(wrapper.get('[data-test="page-text"]').text()).toBe('第3页原文内容')
  })

  // Review SHOULD-FIX: drive the ?page= watcher itself: navigate to ?page=3,
  // then simulate forward/back browser navigation by changing the query again.
  it('loads ?page=3 and reloads on forward/back query changes (watcher)', async () => {
    const route = useRoute() as unknown as MockRoute
    mockApi(makeReport())
    const wrapper = mountPage()
    await flushPromises()

    expect(pagePaths()).toEqual([])
    expect(wrapper.find('[data-test="page-hint"]').exists()).toBe(true)

    route.query = { page: '3' }
    await flushPromises()
    expect(apiGet).toHaveBeenCalledWith(`/reports/${REPORT_ID}/pages/3`)
    expect(pagePaths().at(-1)).toBe(`/reports/${REPORT_ID}/pages/3`)
    expect(wrapper.get('[data-test="page-text"]').text()).toBe('第3页原文内容')

    route.query = { page: '9' }
    await flushPromises()
    expect(pagePaths().at(-1)).toBe(`/reports/${REPORT_ID}/pages/9`)
    expect(wrapper.get('[data-test="page-text"]').text()).toBe('第9页原文内容')
    expect(wrapper.get('[data-test="page-panel-title"]').text()).toContain('p.9 / 12')

    route.query = { page: '3' }
    await flushPromises()
    expect(pagePaths().at(-1)).toBe(`/reports/${REPORT_ID}/pages/3`)
    expect(wrapper.get('[data-test="page-text"]').text()).toBe('第3页原文内容')
    expect(wrapper.get('[data-test="page-panel-title"]').text()).toContain('p.3 / 12')
  })

  it('shows only metadata for an unparsed report (page_count=null)', async () => {
    mockApi(makeReport({ page_count: null }))
    const wrapper = mountPage()
    await flushPromises()

    expect(wrapper.get('[data-test="report-header"]').text()).toContain('美的集团')
    expect(wrapper.get('[data-test="unparsed"]').text()).toContain('报告尚未解析')
    expect(wrapper.find('[data-test="forecast-section"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="points-section"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="dropped-section"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="mentions-section"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="themes-section"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="issues-section"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="page-panel"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('需求旺盛带动收入增长')
  })

  it('renders dropped points in their own section', async () => {
    mockApi(makeReport())
    const wrapper = mountPage()
    await flushPromises()

    const dropped = wrapper.get('[data-test="dropped-section"]')
    expect(dropped.text()).toContain('已删除论点')
    expect(dropped.text()).toContain('旧的多头论点：渠道库存高企')
    expect(wrapper.get('[data-test="points-section"]').text()).not.toContain('旧的多头论点：渠道库存高企')
  })

  it('renders empty states when the report has no extracted content', async () => {
    mockApi(
      makeReport({
        forecasts: [],
        em_mismatches: [],
        points: [],
        dropped_points: [],
        mentions: [],
        themes: [],
        issues: [],
      }),
    )
    const wrapper = mountPage()
    await flushPromises()

    expect(wrapper.get('[data-test="forecast-empty"]').text()).toBe('暂无预测数据')
    expect(wrapper.get('[data-test="points-empty"]').text()).toBe('暂无论点')
    expect(wrapper.get('[data-test="dropped-empty"]').text()).toBe('暂无已删除论点')
    expect(wrapper.get('[data-test="mentions-empty"]').text()).toBe('暂无提及')
    expect(wrapper.get('[data-test="themes-empty"]').text()).toBe('暂无主题')
    expect(wrapper.get('[data-test="issues-empty"]').text()).toBe('暂无抽取问题')
  })

  it('shows a REPORT_NOT_FOUND error branch using errorMessage()', async () => {
    apiGet.mockRejectedValue(new ApiError(404, 'REPORT_NOT_FOUND', '报告不存在'))

    const wrapper = mountPage()
    await flushPromises()

    expect(wrapper.get('[data-test="error"]').text()).toBe('报告不存在')
    expect(wrapper.find('[data-test="report-header"]').exists()).toBe(false)
  })

  it('shows PAGE_NOT_FOUND in the panel when a page cannot be loaded', async () => {
    apiGet.mockImplementation(async (path: string) => {
      if (path.includes('/pages/')) throw new ApiError(404, 'PAGE_NOT_FOUND', '页面不存在')
      return makeReport()
    })

    const wrapper = mountPage()
    await flushPromises()
    await wrapper.get('[data-test="point-group-bull"] [data-test="point-page"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-test="page-error"]').text()).toBe('页面不存在')
    expect(wrapper.find('[data-test="page-text"]').exists()).toBe(false)
  })
})
