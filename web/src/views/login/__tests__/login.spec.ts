import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { pushMock, routeMock } = vi.hoisted(() => ({
  pushMock: vi.fn(),
  routeMock: { query: {} as Record<string, string> },
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: pushMock }),
  useRoute: () => routeMock,
}))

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
    getToken: vi.fn(() => null),
    setToken: vi.fn(),
    setUnauthorizedHandler: vi.fn(),
    postSSE: vi.fn(),
    openEventSource: vi.fn(),
  }
})

import LoginView from '../index.vue'
import { ApiError } from '@/api/client'
import { dt } from '@/components/shared/format'
import { useAuth } from '@/stores/auth'

function mountLogin() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const auth = useAuth()
  const loginSpy = vi.spyOn(auth, 'login').mockResolvedValue(undefined)
  const wrapper = mount(LoginView, { global: { plugins: [pinia, ElementPlus] } })
  return { wrapper, loginSpy }
}

async function fillAndSubmit(wrapper: ReturnType<typeof mountLogin>['wrapper'], username = 'alice', password = 'secret') {
  await wrapper.find('.field-username input').setValue(username)
  await wrapper.find('.field-password input').setValue(password)
  await wrapper.find('.login-submit').trigger('click')
  await flushPromises()
}

beforeEach(() => {
  vi.clearAllMocks()
  routeMock.query = {}
})

describe('login view', () => {
  it('calls useAuth().login and navigates to ?next= (AC1)', async () => {
    routeMock.query = { next: '/stocks/600519' }
    const { wrapper, loginSpy } = mountLogin()

    await fillAndSubmit(wrapper)

    expect(loginSpy).toHaveBeenCalledWith('alice', 'secret')
    expect(pushMock).toHaveBeenCalledWith('/stocks/600519')
    expect(wrapper.find('.login-error').exists()).toBe(false)
  })

  it('falls back to / when next is absent (AC1)', async () => {
    const { wrapper, loginSpy } = mountLogin()

    await fillAndSubmit(wrapper)

    expect(loginSpy).toHaveBeenCalledTimes(1)
    expect(pushMock).toHaveBeenCalledWith('/')
  })

  it('ignores an off-site next target (AC1)', async () => {
    routeMock.query = { next: '//evil.example.com/x' }
    const { wrapper } = mountLogin()

    await fillAndSubmit(wrapper)

    expect(pushMock).toHaveBeenCalledWith('/')
  })

  it('shows the lock hint and unlock time on 423 ACCOUNT_LOCKED (AC2)', async () => {
    const lockedUntil = '2026-10-26T04:00:00Z'
    const { wrapper, loginSpy } = mountLogin()
    loginSpy.mockRejectedValueOnce(new ApiError(423, 'ACCOUNT_LOCKED', 'account locked', { locked_until: lockedUntil }))

    await fillAndSubmit(wrapper)

    const text = wrapper.find('.login-error').text()
    expect(text).toContain('账号已锁定')
    expect(text).toContain(dt(lockedUntil))
    expect(pushMock).not.toHaveBeenCalled()
  })

  it('shows a hint for INVALID_CREDENTIALS', async () => {
    const { wrapper, loginSpy } = mountLogin()
    loginSpy.mockRejectedValueOnce(new ApiError(401, 'INVALID_CREDENTIALS', 'invalid credentials'))

    await fillAndSubmit(wrapper)

    expect(wrapper.find('.login-error').text()).toContain('用户名或密码错误')
    expect(pushMock).not.toHaveBeenCalled()
  })

  it('shows a hint for ACCOUNT_DISABLED', async () => {
    const { wrapper, loginSpy } = mountLogin()
    loginSpy.mockRejectedValueOnce(new ApiError(403, 'ACCOUNT_DISABLED', 'disabled'))

    await fillAndSubmit(wrapper)

    expect(wrapper.find('.login-error').text()).toContain('账号已停用')
    expect(pushMock).not.toHaveBeenCalled()
  })

  it('shows the loading state while the request is in flight', async () => {
    const { wrapper, loginSpy } = mountLogin()
    let resolve: () => void = () => undefined
    loginSpy.mockImplementationOnce(
      () =>
        new Promise<void>((r) => {
          resolve = r
        }),
    )

    await wrapper.find('.field-username input').setValue('alice')
    await wrapper.find('.field-password input').setValue('secret')
    await wrapper.find('.login-submit').trigger('click')
    await flushPromises()

    expect(wrapper.find('.login-submit').classes()).toContain('is-loading')

    resolve()
    await flushPromises()
    expect(pushMock).toHaveBeenCalledWith('/')
  })

  it('does not call login without credentials', async () => {
    const { wrapper, loginSpy } = mountLogin()

    await wrapper.find('.login-submit').trigger('click')
    await flushPromises()

    expect(loginSpy).not.toHaveBeenCalled()
    expect(wrapper.find('.login-error').text()).toContain('请输入用户名和密码')
  })
})
