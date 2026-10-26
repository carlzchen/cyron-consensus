import { describe, expect, it } from 'vitest'
import { dirClass, errorMessage, num, pct } from '../format'

describe('format', () => {
  it('formats decimals and percents', () => {
    expect(num('6.183')).toBe('6.18')
    expect(num(null)).toBe('—')
    expect(pct('0.052')).toBe('+5.2%')
    expect(pct('-0.01')).toBe('-1.0%')
    expect(dirClass('-0.1')).toBe('down')
  })
})

describe('errorMessage', () => {
  it('handles flat ApiError and wrapped contract errors', () => {
    expect(errorMessage({ code: 'RATE_LIMITED' })).toContain('频繁')
    expect(errorMessage({ error: { code: 'MODEL_SERVER_UNAVAILABLE', message: 'x' } })).toContain('模型服务')
    expect(errorMessage({ error: { code: 'OTHER', message: '具体原因' } })).toBe('具体原因')
  })
})
