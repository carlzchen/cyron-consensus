import { mount, flushPromises } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api, type Schemas } from '@/api/client'
import { useAuth } from '@/stores/auth'
import EvalsPage from '../index.vue'

vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>()
  return { ...actual, api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), del: vi.fn(), text: vi.fn() } }
})

type EvalRun = Schemas['EvalRun']
type EvalSuite = Schemas['EvalSuite']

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

const RETRIEVAL_RUN: EvalRun = {
  id: 11,
  suite: 'retrieval',
  params: { limit: 60 },
  metrics: {
    n: 60,
    modes: {
      dense: { hit1: '0.500', hit3: '0.700', hit5: '0.800', mrr: '0.601' },
      sparse: { hit1: 0.45, hit3: 0.65, hit5: 0.75, mrr: 0.55 },
      bm25: { hit1: 0.4, hit3: 0.6, hit5: 0.72, mrr: 0.5 },
      hybrid: { hit1: 0.58, hit3: 0.8, hit5: 0.88, mrr: 0.64 },
      hybrid_rerank: { hit1: 0.625, hit3: 0.85, hit5: '0.9167', mrr: 0.712 },
    },
  },
  created_at: '2026-10-22T08:00:00Z',
}

const EXTRACTION_RUN: EvalRun = {
  id: 12,
  suite: 'extraction_eps',
  params: { limit: 200 },
  metrics: {
    n: 210,
    exact_rate: '0.824',
    within_1pct_rate: '0.933',
    by_broker: [
      { broker: '中金公司', n: 40, exact_rate: '0.850' },
      { broker: '国泰君安', n: 35, exact_rate: '0.800' },
    ],
    worst: [{ report_id: 'CJ20250101', fy: '2025', em: '1.23', pdf: '1.20' }],
  },
  created_at: '2026-10-23T08:00:00Z',
}

const getMock = vi.spyOn(api, 'get')
const postMock = vi.spyOn(api, 'post')

function routeGet(bySuite: Partial<Record<EvalSuite, EvalRun[]>>) {
  getMock.mockImplementation(((path: string, query?: Record<string, unknown>) => {
    if (path === '/evals/runs') {
      const suite = (query?.suite as EvalSuite | undefined) ?? 'extraction_eps'
      const items = bySuite[suite] ?? []
      return Promise.resolve({ items, total: items.length, page: 1, size: 20 })
    }
    const match = /^\/evals\/runs\/(\d+)$/.exec(path)
    if (match) {
      const all = Object.values(bySuite).flat()
      const run = all.find((r) => r.id === Number(match[1]))
      return run
        ? Promise.resolve(run)
        : Promise.reject(Object.assign(new Error('missing'), { code: 'EVAL_RUN_NOT_FOUND' }))
    }
    return Promise.reject(new Error(`unexpected path ${path}`))
  }) as never)
}

async function mountPage(bySuite: Partial<Record<EvalSuite, EvalRun[]>>, role: Schemas['Role'] = 'admin') {
  const pinia = createPinia()
  setActivePinia(pinia)
  useAuth().me = { id: 1, username: 'tester', display_name: '测试', role }
  routeGet(bySuite)
  const wrapper = mount(EvalsPage, { global: { plugins: [pinia, ElementPlus] } })
  await flushPromises()
  await flushPromises()
  return wrapper
}

async function selectSuite(wrapper: ReturnType<typeof mount>, suite: EvalSuite) {
  const tabs = wrapper.findComponent({ name: 'ElTabs' })
  tabs.vm.$emit('update:modelValue', suite)
  await flushPromises()
  await flushPromises()
}

beforeEach(() => {
  getMock.mockReset()
  postMock.mockReset()
})

describe('evals page', () => {
  it('AC3: renders Hit@1/3/5 and MRR for all 5 retrieval modes', async () => {
    const wrapper = await mountPage({ extraction_eps: [], retrieval: [RETRIEVAL_RUN] })
    await selectSuite(wrapper, 'retrieval')

    expect(getMock).toHaveBeenCalledWith('/evals/runs', { suite: 'retrieval', size: 20 })
    expect(getMock).toHaveBeenCalledWith('/evals/runs/11')

    const text = wrapper.text()
    expect(text).toContain('Hit@1')
    expect(text).toContain('Hit@3')
    expect(text).toContain('Hit@5')
    expect(text).toContain('MRR')

    const rows = wrapper.findAll('.retrieval-table tbody tr')
    expect(rows).toHaveLength(5)
    expect(rows[0].text()).toContain('稠密')
    expect(rows[1].text()).toContain('稀疏')
    expect(rows[2].text()).toContain('BM25')
    expect(rows[3].text()).toContain('三路融合')
    expect(rows[4].text()).toContain('三路 + 重排')

    // 小数可能是字符串（constitution §7）。
    expect(rows[0].text()).toContain('50.0%')
    expect(rows[0].text()).toContain('0.601')
    expect(rows[4].text()).toContain('91.7%')
  })

  it('edge: shows an empty state when the suite has no runs', async () => {
    const wrapper = await mountPage({ extraction_eps: [] })
    await selectSuite(wrapper, 'retrieval')

    expect(wrapper.text()).toContain('暂无评测记录')
    expect(wrapper.find('.retrieval-table').exists()).toBe(false)
  })

  it('renders extraction metrics (rates, per-broker rows, worst samples)', async () => {
    const wrapper = await mountPage({ extraction_eps: [EXTRACTION_RUN] })

    expect(getMock).toHaveBeenCalledWith('/evals/runs', { suite: 'extraction_eps', size: 20 })
    const text = wrapper.text()
    expect(text).toContain('完全一致率')
    expect(text).toContain('82.40%')
    expect(text).toContain('93.30%')
    expect(text).toContain('中金公司')
    expect(text).toContain('CJ20250101')
  })

  it('switches suites through tabs and reloads the list per suite', async () => {
    const wrapper = await mountPage({ extraction_eps: [EXTRACTION_RUN], retrieval: [RETRIEVAL_RUN] })

    expect(wrapper.findAll('.el-tabs__item').map((t) => t.text())).toEqual([
      'EPS 抽取',
      '评级标准化',
      '检索评测',
      '观点变化',
      '解析对比',
    ])

    await selectSuite(wrapper, 'retrieval')
    expect(getMock).toHaveBeenCalledWith('/evals/runs', { suite: 'retrieval', size: 20 })
    expect(wrapper.findAll('.retrieval-table tbody tr')).toHaveLength(5)
  })

  it('only admins can start an eval run', async () => {
    const asAnalyst = await mountPage({ extraction_eps: [] }, 'analyst')
    expect(asAnalyst.findAll('button').some((b) => b.text() === '运行评测')).toBe(false)

    postMock.mockResolvedValue({ id: 99 } as never)
    const asAdmin = await mountPage({ extraction_eps: [EXTRACTION_RUN] }, 'admin')
    const button = asAdmin.findAll('button').find((b) => b.text() === '运行评测')
    expect(button).toBeDefined()
    await button?.trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledWith('/evals/runs', { suite: 'extraction_eps' })
  })

  it('shows a loading state while the run list is in flight', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    useAuth().me = { id: 1, username: 'tester', display_name: '测试', role: 'admin' }
    let resolveList: (v: unknown) => void = () => {}
    getMock.mockImplementation(
      (() => new Promise((resolve) => {
        resolveList = resolve
      })) as never,
    )
    const wrapper = mount(EvalsPage, { global: { plugins: [pinia, ElementPlus] } })
    await flushPromises()
    expect(wrapper.text()).toContain('加载中')

    resolveList({ items: [], total: 0, page: 1, size: 20 })
    await flushPromises()
    expect(wrapper.text()).toContain('暂无评测记录')
  })

  it('renders the API error message when the list request fails', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    useAuth().me = { id: 1, username: 'tester', display_name: '测试', role: 'analyst' }
    getMock.mockRejectedValue(Object.assign(new Error('denied'), { code: 'FORBIDDEN' }))
    const wrapper = mount(EvalsPage, { global: { plugins: [pinia, ElementPlus] } })
    await flushPromises()

    expect(wrapper.text()).toContain('没有权限执行该操作')
  })
})
