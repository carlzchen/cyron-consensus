import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import { ApiError, type Schemas } from '@/api/client'
import CitationLink from '@/components/shared/CitationLink.vue'
import GraphView from '../index.vue'

const mocks = vi.hoisted(() => {
  type Handler = (event: { target: { data: () => Record<string, unknown> } }) => void
  const handlers: Record<string, Handler> = {}
  const cy = {
    on: vi.fn((event: string, selector: string, handler: Handler) => {
      handlers[`${event}:${selector}`] = handler
    }),
    add: vi.fn(),
    elements: vi.fn(() => ({ remove: vi.fn() })),
    layout: vi.fn(() => ({ run: vi.fn() })),
    destroy: vi.fn(),
  }
  return {
    handlers,
    cy,
    cyFactory: vi.fn(() => cy),
    apiGet: vi.fn(),
    route: { query: { code: '000333' } as Record<string, unknown> },
    routerPush: vi.fn(),
  }
})

vi.mock('cytoscape', () => ({ default: mocks.cyFactory }))
vi.mock('vue-router', () => ({
  useRoute: () => mocks.route,
  useRouter: () => ({ push: mocks.routerPush }),
}))
vi.mock('@/api/client', () => ({
  api: { get: mocks.apiGet },
  ApiError: class ApiError extends Error {
    status: number
    code: string
    constructor(status: number, code: string, message: string) {
      super(message)
      this.status = status
      this.code = code
    }
  },
}))

const subgraph: Schemas['Subgraph'] = {
  nodes: [
    { id: 'company:000333', label: 'Company', name: '美的集团', code: '000333', in_csi300: true },
    { id: 'company:300750', label: 'Company', name: '宁德时代', code: '300750', in_csi300: true },
    { id: 'theme:ai_compute', label: 'Theme', name: 'AI 算力', code: null, in_csi300: null },
  ],
  edges: [
    {
      source: 'company:000333',
      target: 'company:300750',
      relation: 'supplier',
      evidence_count: 2,
      broker_count: 2,
      first_seen: '2026-01-01',
      last_seen: '2026-02-01',
    },
    {
      source: 'company:000333',
      target: 'theme:ai_compute',
      relation: 'in_theme',
      evidence_count: 1,
      broker_count: 0,
      first_seen: null,
      last_seen: null,
    },
  ],
}

const evidence: Schemas['Evidence'][] = [
  {
    report_id: 'RES20260101001',
    report_date: '2026-01-05',
    broker_name: '中信证券',
    relation: 'supplier',
    quote: '宁德时代为美的集团供应动力电池。',
    page: 12,
  },
]

const themes: Schemas['ThemeSummary'][] = [
  { code: 'ai_compute', name: 'AI 算力', company_count: 3, evidence_count: 9 },
]

const themeDetail: Schemas['ThemeDetail'] = {
  code: 'ai_compute',
  name: 'AI 算力',
  companies: [{ code: '300750', name: '宁德时代', evidence_count: 4, last_seen: '2026-02-01' }],
}

function mountView() {
  return mount(GraphView, { global: { plugins: [ElementPlus] } })
}

async function clickTab(wrapper: VueWrapper, label: string) {
  const tab = wrapper.findAll('[role="tab"]').find((node) => node.text().includes(label))
  expect(tab, `tab ${label}`).toBeTruthy()
  await tab!.trigger('click')
  await nextTick()
}

beforeEach(() => {
  vi.clearAllMocks()
  for (const key of Object.keys(mocks.handlers)) delete mocks.handlers[key]
  mocks.route.query = { code: '000333' }
})

describe('graph view', () => {
  it('loads getCompanyGraph for ?code and hands nodes/edges to cytoscape', async () => {
    mocks.apiGet.mockResolvedValue(subgraph)
    mountView()
    await flushPromises()

    expect(mocks.apiGet).toHaveBeenCalledWith(
      '/graph/companies/000333',
      expect.objectContaining({ hops: 1, min_evidence: 1 }),
    )
    expect(mocks.cyFactory).toHaveBeenCalledTimes(1)
    expect(mocks.cyFactory).toHaveBeenCalledWith(expect.objectContaining({ elements: [] }))

    const elements = mocks.cy.add.mock.calls.at(-1)?.[0] as Array<{ data: Record<string, unknown> }>
    expect(elements).toHaveLength(5)
    expect(elements.filter((element) => element.data.label).map((element) => element.data.id)).toEqual([
      'company:000333',
      'company:300750',
      'theme:ai_compute',
    ])
    expect(elements.filter((element) => element.data.relation)).toHaveLength(2)
  })

  it('shows a loading state while the graph request is pending', async () => {
    mocks.apiGet.mockReturnValue(new Promise(() => undefined))
    const wrapper = mountView()
    await nextTick()
    expect(wrapper.text()).toContain('加载中')
  })

  it('shows an empty state when the subgraph has no nodes', async () => {
    mocks.apiGet.mockResolvedValue({ nodes: [], edges: [] })
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.text()).toContain('图谱中暂无数据')
  })

  it('shows 图谱中暂无该公司 for a 404 GRAPH_NODE_NOT_FOUND', async () => {
    mocks.apiGet.mockRejectedValue(new ApiError(404, 'GRAPH_NODE_NOT_FOUND', 'not in graph'))
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.text()).toContain('图谱中暂无该公司')
  })

  it('opens the evidence drawer with the original quote and citation when an edge is tapped', async () => {
    mocks.apiGet.mockResolvedValueOnce(subgraph)
    const wrapper = mountView()
    await flushPromises()

    mocks.apiGet.mockResolvedValueOnce(evidence)
    mocks.handlers['tap:edge']({
      target: { data: () => ({ ...subgraph.edges[0], id: 'company:000333|company:300750|supplier' }) },
    })
    await flushPromises()
    await nextTick()

    expect(mocks.apiGet).toHaveBeenLastCalledWith('/graph/evidence', {
      from: '000333',
      to: '300750',
      relation: 'supplier',
    })
    expect(wrapper.text()).toContain('宁德时代为美的集团供应动力电池。')
    expect(wrapper.text()).toContain('中信证券')
    expect(wrapper.findComponent(CitationLink).exists()).toBe(true)
  })

  it('lists a theme’s companies after choosing the theme', async () => {
    mocks.apiGet.mockResolvedValueOnce(subgraph)
    const wrapper = mountView()
    await flushPromises()

    mocks.apiGet.mockResolvedValueOnce(themes)
    await clickTab(wrapper, '主题')
    await flushPromises()
    expect(mocks.apiGet).toHaveBeenCalledWith('/graph/themes')

    mocks.apiGet.mockResolvedValueOnce(themeDetail)
    const themeButton = wrapper.findAll('button').find((button) => button.text().includes('AI 算力'))
    expect(themeButton).toBeTruthy()
    await themeButton!.trigger('click')
    await flushPromises()

    expect(mocks.apiGet).toHaveBeenCalledWith('/graph/themes/ai_compute')
    expect(wrapper.text()).toContain('宁德时代')
    expect(wrapper.text()).toContain('300750')
  })

  it('queries related companies for the selected relation', async () => {
    mocks.apiGet.mockResolvedValueOnce(subgraph)
    const wrapper = mountView()
    await flushPromises()

    mocks.apiGet.mockResolvedValueOnce([
      {
        code: '300750',
        name: '宁德时代',
        relation: 'supplier',
        evidence_count: 2,
        broker_count: 2,
        last_seen: '2026-02-01',
      },
    ])
    await clickTab(wrapper, '相关公司')
    await flushPromises()

    expect(mocks.apiGet).toHaveBeenCalledWith('/graph/companies/000333/related', {
      relation: 'supplier',
      min_evidence: 1,
    })
    expect(wrapper.text()).toContain('宁德时代')
  })

  it('passes the selected relation to getRelatedCompanies', async () => {
    mocks.apiGet.mockResolvedValueOnce(subgraph)
    const wrapper = mountView()
    await flushPromises()

    await clickTab(wrapper, '相关公司')
    await flushPromises()

    const customer = wrapper.find('input[type="radio"][value="customer"]')
    expect(customer.exists()).toBe(true)
    await customer.setValue()

    mocks.apiGet.mockResolvedValueOnce([])
    const button = wrapper.findAll('button').find((item) => item.text().trim() === '查询')
    expect(button).toBeTruthy()
    await button!.trigger('click')
    await flushPromises()

    expect(mocks.apiGet).toHaveBeenLastCalledWith('/graph/companies/000333/related', {
      relation: 'customer',
      min_evidence: 1,
    })
  })

  it('shows 3 跳内无关系 when the path search returns no nodes', async () => {
    mocks.apiGet.mockResolvedValueOnce(subgraph)
    const wrapper = mountView()
    await flushPromises()

    await clickTab(wrapper, '路径')
    await wrapper.find('input[placeholder="终点代码"]').setValue('600519')
    mocks.apiGet.mockResolvedValueOnce({ nodes: [], edges: [] })
    const button = wrapper.findAll('button').find((item) => item.text().includes('查询路径'))
    expect(button).toBeTruthy()
    await button!.trigger('click')
    await flushPromises()

    expect(mocks.apiGet).toHaveBeenLastCalledWith('/graph/path', { from: '000333', to: '600519' })
    expect(wrapper.text()).toContain('3 跳内无关系')
  })

  it('recenters the graph when a company node is tapped', async () => {
    mocks.apiGet.mockResolvedValue(subgraph)
    mountView()
    await flushPromises()

    mocks.handlers['tap:node']({ target: { data: () => subgraph.nodes[1] } })
    await flushPromises()

    expect(mocks.routerPush).toHaveBeenCalledWith({ name: 'graph', query: { code: '300750' } })
    expect(mocks.apiGet).toHaveBeenCalledWith('/graph/companies/300750', expect.objectContaining({ hops: 1 }))
  })
})
