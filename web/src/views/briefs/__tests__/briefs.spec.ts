import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import type { Mock } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia, type Pinia } from 'pinia'
import { createMemoryHistory, createRouter, type Router } from 'vue-router'
import { nextTick } from 'vue'
import ElementPlus from 'element-plus'

vi.mock('@/api/client', () => {
  class ApiError extends Error {
    constructor(
      public status: number,
      public code: string,
      message: string,
      public details: Record<string, unknown> = {},
    ) {
      super(message)
    }
  }
  return {
    ApiError,
    api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), del: vi.fn(), text: vi.fn() },
    getToken: () => 'test-token',
    setToken: vi.fn(),
    setUnauthorizedHandler: vi.fn(),
    postSSE: vi.fn(),
    openEventSource: vi.fn(),
  }
})

import BriefIndex from '../index.vue'
import BriefDetail from '../detail.vue'
import { api, ApiError, type Schemas } from '@/api/client'
import { useAuth } from '@/stores/auth'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock
const textMock = api.text as unknown as Mock

let pinia: Pinia
let router: Router

const eventE2: Schemas['BriefEvent'] = {
  event_id: 'e2',
  stock_code: '600519',
  stock_name: '贵州茅台',
  kind: 'tp_change',
  score: 92,
  report_id: 'RS20261025001',
  page: 12,
  facts: { tp_new: '12.50', broker: '中金公司' },
}

const auditEntries: Schemas['BriefAuditEntry'][] = [
  {
    id: 1,
    actor_username: null,
    action: 'generate',
    comment: null,
    occurred_at: '2026-10-26T23:30:00+00:00',
    before_md: null,
    after_md: '# 晨报',
  },
  {
    id: 2,
    actor_username: 'alice',
    action: 'edit',
    comment: '修正数字',
    occurred_at: '2026-10-26T23:40:00+00:00',
    before_md: '# 晨报',
    after_md: '# 晨报（修订）',
  },
]

function makeBrief(overrides: Partial<Schemas['BriefDetail']> = {}): Schemas['BriefDetail'] {
  return {
    id: 5,
    user_id: 1,
    username: 'alice',
    status: 'pending_review',
    window_start: '2026-10-25T00:00:00+00:00',
    window_end: '2026-10-26T00:00:00+00:00',
    created_at: '2026-10-26T23:30:00+00:00',
    reviewed_at: null,
    reviewer_username: null,
    used_fallback: false,
    draft_md: '# 晨报\n\n今日要点见 [e2]。',
    final_md: null,
    events: [eventE2],
    verification: { ok: true, unverified_numbers: [], bad_citations: [], attempts: 1 },
    error: null,
    ...overrides,
  }
}

function makePage(items: Schemas['BriefSummary'][] = []): Schemas['BriefPage'] {
  return { items, total: items.length, page: 1, size: 20 }
}

function makeSummary(overrides: Partial<Schemas['BriefSummary']> = {}): Schemas['BriefSummary'] {
  return {
    id: 5,
    user_id: 1,
    username: 'alice',
    status: 'pending_review',
    window_start: '2026-10-25T00:00:00+00:00',
    window_end: '2026-10-26T00:00:00+00:00',
    created_at: '2026-10-26T23:30:00+00:00',
    reviewed_at: null,
    reviewer_username: null,
    used_fallback: false,
    ...overrides,
  }
}

function mountOptions() {
  return {
    global: {
      plugins: [pinia, ElementPlus, router],
      stubs: { CitationLink: true },
    },
  }
}

function mountDetail(brief: Schemas['BriefDetail'], audit = auditEntries) {
  getMock.mockImplementation((path: string) => {
    if (path === `/briefs/${brief.id}`) return Promise.resolve(brief)
    if (path === `/briefs/${brief.id}/audit`) return Promise.resolve(audit)
    return Promise.reject(new Error(`unexpected GET ${path}`))
  })
  return mount(BriefDetail, { props: { id: String(brief.id) }, ...mountOptions() })
}

function mountIndex(page: Schemas['BriefPage']) {
  getMock.mockResolvedValue(page)
  return mount(BriefIndex, mountOptions())
}

async function clickButton(wrapper: VueWrapper, label: string) {
  const button = wrapper.findAll('button').find((b) => b.text().includes(label))
  expect(button, `button "${label}" should exist`).toBeTruthy()
  await button!.trigger('click')
  await flushPromises()
}

beforeEach(() => {
  vi.clearAllMocks()
  pinia = createPinia()
  setActivePinia(pinia)
  const auth = useAuth()
  auth.token = 'test-token'
  auth.me = { id: 1, username: 'alice', display_name: 'Alice', role: 'analyst' }
  router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'briefs', component: { template: '<div />' } },
      { path: '/briefs/:id', name: 'brief', component: { template: '<div />' } },
    ],
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('brief list', () => {
  it('AC4: shows a clear notice when generate returns 409 BRIEF_IN_PROGRESS', async () => {
    postMock.mockRejectedValueOnce(
      new ApiError(409, 'BRIEF_IN_PROGRESS', 'a brief is already running'),
    )
    const wrapper = mountIndex(makePage())
    await flushPromises()

    await clickButton(wrapper, '生成晨报')

    expect(postMock).toHaveBeenCalledWith('/briefs')
    expect(wrapper.find('.brief-notice').text()).toContain('已有进行中的晨报')
  })

  it('AC5: pm sees the review tab (scope=review) and expired briefs read as 已过期', async () => {
    useAuth().me = { id: 9, username: 'pmuser', display_name: 'PM', role: 'pm' }
    const wrapper = mountIndex(
      makePage([makeSummary({ id: 7, status: 'expired', username: 'bob' })]),
    )
    await flushPromises()

    expect(wrapper.text()).toContain('待我复核')
    expect(wrapper.text()).toContain('已过期')

    const reviewTab = wrapper
      .findAll('.el-tabs__item')
      .find((tab) => tab.text().includes('待我复核'))
    expect(reviewTab).toBeTruthy()
    await reviewTab!.trigger('click')
    await flushPromises()

    expect(getMock).toHaveBeenCalledWith('/briefs', expect.objectContaining({ scope: 'review' }))
  })

  it('hides the review tab for analysts and lists team published briefs', async () => {
    const wrapper = mountIndex(
      makePage([makeSummary({ id: 8, status: 'published', username: 'bob' })]),
    )
    await flushPromises()

    expect(wrapper.text()).not.toContain('待我复核')
    expect(wrapper.text()).toContain('已发布')

    const teamTab = wrapper
      .findAll('.el-tabs__item')
      .find((tab) => tab.text().includes('团队已发布'))
    await teamTab!.trigger('click')
    await flushPromises()

    expect(getMock).toHaveBeenCalledWith('/briefs', expect.objectContaining({ scope: 'team' }))
  })

  it('shows the empty state when there are no briefs', async () => {
    const wrapper = mountIndex(makePage())
    await flushPromises()

    expect(wrapper.text()).toContain('暂无晨报')
  })

  it('shows a loading indicator while the list request is pending', async () => {
    let resolvePage!: (page: Schemas['BriefPage']) => void
    getMock.mockImplementation(
      () => new Promise<Schemas['BriefPage']>((resolve) => (resolvePage = resolve)),
    )
    const wrapper = mount(BriefIndex, mountOptions())
    await nextTick()

    expect(wrapper.find('.el-loading-mask').exists()).toBe(true)

    resolvePage(makePage())
    await flushPromises()
    expect(getMock).toHaveBeenCalledTimes(1)
  })
})

describe('brief detail', () => {
  it('AC1: pending_review shows approve / edit-approve / reject', async () => {
    const wrapper = mountDetail(makeBrief())
    await flushPromises()

    const labels = wrapper.findAll('button').map((b) => b.text())
    expect(labels).toContain('批准')
    expect(labels).toContain('编辑后批准')
    expect(labels).toContain('驳回')
  })

  it('AC2: 422 BRIEF_NUMBER_MISMATCH warns and highlights the offending number', async () => {
    const wrapper = mountDetail(makeBrief({ draft_md: '# 草稿\n\n目标价 7.77' }))
    await flushPromises()

    await clickButton(wrapper, '编辑后批准')
    expect(wrapper.find('.brief-editor textarea').exists()).toBe(true)
    await wrapper.find('.brief-editor textarea').setValue('# 修改\n\n目标价 7.77')

    postMock.mockRejectedValueOnce(
      new ApiError(422, 'BRIEF_NUMBER_MISMATCH', 'number mismatch', { numbers: ['7.77'] }),
    )
    await clickButton(wrapper, '提交')

    expect(postMock).toHaveBeenCalledWith('/briefs/5/review', {
      action: 'edit_approve',
      final_md: '# 修改\n\n目标价 7.77',
    })
    const highlighted = wrapper.findAll('mark.bad-number')
    expect(highlighted).toHaveLength(1)
    expect(highlighted[0].text()).toBe('7.77')
    expect(wrapper.find('.action-error').text()).toContain('7.77')
  })

  it('AC3: [e2] renders as a clickable reference that reveals the event facts', async () => {
    const wrapper = mountDetail(makeBrief({ draft_md: '今日要点见 [e2]。' }))
    await flushPromises()

    const anchor = wrapper.find('a.event-ref[data-event-id="e2"]')
    expect(anchor.exists()).toBe(true)
    expect(anchor.text()).toBe('[e2]')

    await anchor.trigger('click')

    const facts = wrapper.find('.event-facts')
    expect(facts.exists()).toBe(true)
    expect(facts.text()).toContain('贵州茅台')
    expect(facts.text()).toContain('12.50')
  })

  it('approves a pending brief through POST /briefs/{id}/review', async () => {
    const pending = makeBrief()
    const published = makeBrief({
      status: 'published',
      final_md: '# 终稿',
      reviewed_at: '2026-10-27T01:00:00+00:00',
      reviewer_username: 'alice',
    })
    postMock.mockResolvedValueOnce(published)
    const wrapper = mountDetail(pending)
    await flushPromises()

    await clickButton(wrapper, '批准')

    expect(postMock).toHaveBeenCalledWith('/briefs/5/review', { action: 'approve' })
    expect(wrapper.find('.review-panel').exists()).toBe(false)
    expect(wrapper.text()).toContain('已发布')
  })

  it('sends the review comment when rejecting', async () => {
    const wrapper = mountDetail(makeBrief())
    await flushPromises()
    await wrapper.find('.review-comment input').setValue('数据依据不足')

    postMock.mockResolvedValueOnce(
      makeBrief({ status: 'rejected', reviewed_at: '2026-10-27T01:00:00+00:00' }),
    )
    await clickButton(wrapper, '驳回')

    expect(postMock).toHaveBeenCalledWith('/briefs/5/review', {
      action: 'reject',
      comment: '数据依据不足',
    })
  })

  it('exports a published brief through GET /briefs/{id}/export.md', async () => {
    textMock.mockResolvedValue('# 终稿')
    const createObjectURL = vi.fn(() => 'blob:brief')
    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      writable: true,
      value: createObjectURL,
    })
    Object.defineProperty(URL, 'revokeObjectURL', {
      configurable: true,
      writable: true,
      value: vi.fn(),
    })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    const wrapper = mountDetail(makeBrief({ status: 'published', final_md: '# 终稿' }))
    await flushPromises()
    await clickButton(wrapper, '导出 Markdown')

    expect(textMock).toHaveBeenCalledWith('/briefs/5/export.md')
    expect(createObjectURL).toHaveBeenCalled()
    expect(click).toHaveBeenCalled()
  })

  it('edge case: published briefs are read-only (final markdown, no review controls)', async () => {
    const wrapper = mountDetail(
      makeBrief({
        status: 'published',
        draft_md: '# 草稿内容',
        final_md: '# 已发布\n\n终稿内容',
        reviewed_at: '2026-10-27T01:00:00+00:00',
        reviewer_username: 'pmuser',
      }),
    )
    await flushPromises()

    expect(wrapper.text()).toContain('终稿内容')
    expect(wrapper.text()).not.toContain('草稿内容')
    expect(wrapper.text()).toContain('只读')
    expect(wrapper.find('.review-panel').exists()).toBe(false)
    const labels = wrapper.findAll('button').map((b) => b.text())
    expect(labels).not.toContain('批准')
    expect(labels).not.toContain('驳回')
    expect(labels).toContain('导出 Markdown')
  })

  it('edge case: DOMPurify strips <script> from markdown', async () => {
    const wrapper = mountDetail(
      makeBrief({ draft_md: '# 安全\n\n<script>window.__pwned = 1</script>\n\n正文内容' }),
    )
    await flushPromises()

    const body = wrapper.find('.markdown-body')
    expect(body.html()).not.toContain('<script')
    expect(body.findAll('script')).toHaveLength(0)
    expect(body.text()).toContain('正文内容')
  })

  it('edge case: DOMPurify removes img, iframe and style from markdown', async () => {
    const wrapper = mountDetail(
      makeBrief({
        draft_md:
          '# 安全\n\n<img src="http://evil.example/x.png">\n\n<iframe src="http://evil.example/"></iframe>\n\n<style>body{display:none}</style>\n\n正文内容',
      }),
    )
    await flushPromises()

    const body = wrapper.find('.markdown-body')
    expect(body.find('img').exists()).toBe(false)
    expect(body.find('iframe').exists()).toBe(false)
    expect(body.find('style').exists()).toBe(false)
    expect(body.html()).not.toContain('evil.example')
    expect(body.text()).toContain('正文内容')
  })

  it('renders the audit timeline', async () => {
    const wrapper = mountDetail(makeBrief())
    await flushPromises()

    const audit = wrapper.find('.audit-panel')
    expect(audit.text()).toContain('生成')
    expect(audit.text()).toContain('修正数字')
    expect(audit.text()).toContain('alice')
  })

  it('shows the load error when the brief cannot be fetched', async () => {
    getMock.mockRejectedValue(new ApiError(404, 'BRIEF_NOT_FOUND', 'brief not found'))
    const wrapper = mount(BriefDetail, { props: { id: '99' }, ...mountOptions() })
    await flushPromises()

    expect(wrapper.find('.load-error').text()).toContain('brief not found')
  })
})
