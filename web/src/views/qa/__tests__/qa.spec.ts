import { flushPromises, mount } from '@vue/test-utils'
import { ElSelect } from 'element-plus'
import ElementPlus from 'element-plus'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import { api, postSSE, type Schemas, type SSEHandlers } from '@/api/client'
import QaPage from '../index.vue'

vi.mock('@/api/client', () => ({
  ApiError: class ApiError extends Error {
    status: number
    code: string
    details: Record<string, unknown>

    constructor(status: number, code: string, message: string, details: Record<string, unknown> = {}) {
      super(message)
      this.status = status
      this.code = code
      this.details = details
    }
  },
  api: { get: vi.fn() },
  postSSE: vi.fn(),
}))

// CitationLink opens PDFs through the router; the QA page itself does not route.
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

const citation: Schemas['Citation'] = {
  n: 1,
  report_id: 'AA202601010001',
  page: 3,
  stock_code: '000333',
  broker_name: '中信证券',
  report_date: '2026-01-01',
  title: '美的集团：海外业务持续改善',
  snippet: '海外毛利率同比提升 1.2pct。',
}

const result: Schemas['QAResult'] = {
  answer: '海外毛利率持续提升[1]。',
  citations: [citation],
  verified: true,
  issues: [],
  fallback: false,
}

const postSSEMock = vi.mocked(postSSE)
const apiGetMock = vi.mocked(api.get)

function mountPage() {
  return mount(QaPage, { global: { plugins: [ElementPlus] } })
}

async function setQuestion(wrapper: ReturnType<typeof mountPage>, text: string): Promise<void> {
  await wrapper.find('textarea').setValue(text)
}

async function clickAsk(wrapper: ReturnType<typeof mountPage>): Promise<void> {
  await wrapper.find('[data-testid="ask"]').trigger('click')
}

/** Drive the SSE handlers by hand so the test can assert each intermediate render. */
function manualStream() {
  let handlers: SSEHandlers | null = null
  let finish: (() => void) | null = null
  postSSEMock.mockImplementation((_path, _body, h) => {
    handlers = h
    return new Promise<void>((resolve) => {
      finish = resolve
    })
  })
  return {
    get handlers(): SSEHandlers | null {
      return handlers
    },
    resolve(): void {
      finish?.()
    },
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  apiGetMock.mockResolvedValue({ items: [], total: 0, page: 1, size: 100 })
  postSSEMock.mockResolvedValue(undefined)
})

describe('qa page', () => {
  it('AC1: renders evidence first, streams the answer and shows verified after done', async () => {
    const stream = manualStream()
    const wrapper = mountPage()
    await setQuestion(wrapper, '近三个月券商怎么看美的的海外业务')

    await clickAsk(wrapper)
    expect(postSSEMock).toHaveBeenCalledTimes(1)
    expect(postSSEMock.mock.calls[0][0]).toBe('/qa')
    expect((postSSEMock.mock.calls[0][1] as Schemas['QARequest']).question).toBe('近三个月券商怎么看美的的海外业务')

    stream.handlers?.evidence({ citations: [citation] })
    await nextTick()
    expect(wrapper.findAll('[data-testid="evidence-card"]')).toHaveLength(1)
    expect(wrapper.find('#evidence-1').exists()).toBe(true)
    expect(wrapper.find('#evidence-1').text()).toContain('中信证券')
    expect(wrapper.find('[data-testid="answer"]').exists()).toBe(false)

    stream.handlers?.token({ text: '海外' })
    await nextTick()
    expect(wrapper.find('[data-testid="answer"]').text()).toBe('海外')

    stream.handlers?.token({ text: '毛利率' })
    await nextTick()
    stream.handlers?.token({ text: '持续提升' })
    await nextTick()
    expect(wrapper.find('[data-testid="answer"]').text()).toBe('海外毛利率持续提升')
    expect(wrapper.find('[data-testid="verified"]').exists()).toBe(false)

    stream.handlers?.done(result)
    await nextTick()
    expect(wrapper.find('[data-testid="verified"]').text()).toBe('已校验')
    expect(wrapper.find('a[href="#evidence-1"]').exists()).toBe(true)

    stream.resolve()
    await flushPromises()
    expect(wrapper.find('[data-testid="streaming"]').exists()).toBe(false)
  })

  it('AC2: fallback answer shows the warning and the evidence list', async () => {
    const stream = manualStream()
    const wrapper = mountPage()
    await setQuestion(wrapper, '公司未来三年的指引是多少')
    await clickAsk(wrapper)

    stream.handlers?.evidence({ citations: [citation] })
    await nextTick()
    stream.handlers?.done({
      answer: '提供的证据不足以回答该问题。',
      citations: [citation],
      verified: false,
      issues: ['第 1 句引用无法校验'],
      fallback: true,
    })
    await nextTick()

    expect(wrapper.find('[data-testid="fallback"]').text()).toBe('无法生成可靠回答')
    expect(wrapper.findAll('[data-testid="evidence-card"]')).toHaveLength(1)
    expect(wrapper.find('[data-testid="verified"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="issues"]').text()).toContain('第 1 句引用无法校验')
  })

  it('AC3: sanitizes onerror out of answer markdown', async () => {
    const stream = manualStream()
    const wrapper = mountPage()
    await setQuestion(wrapper, '恶意内容测试问题')
    await clickAsk(wrapper)

    stream.handlers?.token({ text: '恶意正文<img src=x onerror=alert(1)>' })
    await nextTick()

    const answer = wrapper.find('[data-testid="answer"]')
    expect(answer.html()).not.toMatch(/onerror/i)
    expect(answer.find('img').exists()).toBe(false)
    expect(answer.text()).toContain('恶意正文')
  })

  it('AC5: removes img, iframe and style tags from answer markdown', async () => {
    const stream = manualStream()
    const wrapper = mountPage()
    await setQuestion(wrapper, 'Markdown 安全测试问题')
    await clickAsk(wrapper)

    stream.handlers?.token({
      text: '<img src="http://evil.example/x.png">\n\n<iframe src="http://evil.example/"></iframe>\n\n<style>body{display:none}</style>\n\n正文保留',
    })
    await nextTick()

    const answer = wrapper.find('[data-testid="answer"]')
    expect(answer.find('img').exists()).toBe(false)
    expect(answer.find('iframe').exists()).toBe(false)
    expect(answer.find('style').exists()).toBe(false)
    expect(answer.html()).not.toContain('evil.example')
    expect(answer.text()).toContain('正文保留')
  })

  it('AC4: sends selected broker ids in the request body', async () => {
    apiGetMock.mockResolvedValue({
      items: [
        {
          report_id: 'AA202601010001',
          stock_code: '000333',
          stock_name: '美的集团',
          broker_id: 7,
          broker_name: '中信证券',
          title: '美的集团：海外业务持续改善',
          report_date: '2026-01-01',
          rating_norm: null,
          rating_raw: null,
          target_price: null,
          status: 'indexed',
          has_pdf: true,
        },
      ],
      total: 1,
      page: 1,
      size: 100,
    })
    const wrapper = mountPage()
    await flushPromises()

    const select = wrapper.findComponent(ElSelect)
    expect(select.exists()).toBe(true)
    select.vm.$emit('update:modelValue', [7])
    await nextTick()

    await setQuestion(wrapper, '美的海外业务怎么看')
    await clickAsk(wrapper)

    const body = postSSEMock.mock.calls[0][1] as Schemas['QARequest']
    expect(body.broker_ids).toEqual([7])
  })

  it('disables submit until the trimmed question has at least 3 characters', async () => {
    const wrapper = mountPage()
    const button = () => wrapper.find('[data-testid="ask"]')

    expect(button().attributes('disabled')).toBeDefined()
    await setQuestion(wrapper, '美的')
    expect(button().attributes('disabled')).toBeDefined()
    await setQuestion(wrapper, '  a  ')
    expect(button().attributes('disabled')).toBeDefined()
    await setQuestion(wrapper, '美的呢')
    expect(button().attributes('disabled')).toBeUndefined()
  })

  it('aborts the previous stream when asking again', async () => {
    const signals: AbortSignal[] = []
    postSSEMock.mockImplementation((_path, _body, _handlers, signal) => {
      if (signal) signals.push(signal)
      return new Promise<void>(() => {})
    })
    const wrapper = mountPage()

    await setQuestion(wrapper, '第一个问题')
    await clickAsk(wrapper)
    await setQuestion(wrapper, '第二个问题')
    await clickAsk(wrapper)

    expect(postSSEMock).toHaveBeenCalledTimes(2)
    expect(signals).toHaveLength(2)
    expect(signals[0].aborted).toBe(true)
    expect(signals[1].aborted).toBe(false)
  })

  it('shows the error event message and stops streaming', async () => {
    const stream = manualStream()
    const wrapper = mountPage()
    await setQuestion(wrapper, '模型服务停掉后提问')
    await clickAsk(wrapper)

    stream.handlers?.error({
      error: { code: 'MODEL_SERVER_UNAVAILABLE', message: 'model server down', details: {} },
    })
    await nextTick()

    expect(wrapper.find('[data-testid="qa-error"]').text()).toContain('模型服务未启动或不可用')
    expect(wrapper.find('[data-testid="streaming"]').exists()).toBe(false)
  })

  it('unwraps a wrapped contract error and surfaces its inner message', async () => {
    const stream = manualStream()
    const wrapper = mountPage()
    await setQuestion(wrapper, '内部错误测试问题')
    await clickAsk(wrapper)

    stream.handlers?.error({
      error: { code: 'INTERNAL_ERROR', message: '服务内部错误', details: { trace: 'abc' } },
    })
    await nextTick()

    expect(wrapper.find('[data-testid="qa-error"]').text()).toContain('服务内部错误')
    expect(wrapper.find('[data-testid="streaming"]').exists()).toBe(false)
  })

  it('styles streamed tokens as a draft and replaces them with the sanitized done.answer', async () => {
    const stream = manualStream()
    const wrapper = mountPage()
    await setQuestion(wrapper, '美的海外业务怎么看')
    await clickAsk(wrapper)

    stream.handlers?.token({ text: '草稿内容[1]' })
    await nextTick()
    expect(wrapper.find('[data-testid="draft-label"]').text()).toBe('草稿·校验中')
    expect(wrapper.find('[data-testid="answer"]').classes()).toContain('qa-answer--draft')
    expect(wrapper.find('[data-testid="answer"]').text()).toContain('草稿内容')

    stream.handlers?.done({
      answer: '最终答案[1]<img src=x onerror=alert(1)>',
      citations: [citation],
      verified: true,
      issues: [],
      fallback: false,
    })
    await nextTick()

    const answer = wrapper.find('[data-testid="answer"]')
    expect(wrapper.find('[data-testid="draft-label"]').exists()).toBe(false)
    expect(answer.classes()).not.toContain('qa-answer--draft')
    expect(answer.text()).toContain('最终答案')
    expect(answer.text()).not.toContain('草稿内容')
    expect(answer.html()).not.toMatch(/onerror/i)
    expect(wrapper.find('[data-testid="verified"]').text()).toBe('已校验')
  })

  it('shows the empty state and the retrieval/generation loading labels', async () => {
    const stream = manualStream()
    const wrapper = mountPage()
    expect(wrapper.find('.qa-empty-state').text()).toContain('输入问题')

    await setQuestion(wrapper, '美的海外业务怎么看')
    await clickAsk(wrapper)
    expect(wrapper.find('[data-testid="streaming"]').text()).toContain('正在检索证据')

    stream.handlers?.evidence({ citations: [citation] })
    await nextTick()
    expect(wrapper.find('[data-testid="streaming"]').text()).toContain('正在生成答案')
    expect(wrapper.find('.qa-empty-state').exists()).toBe(false)
  })
})
