import { describe, expect, it } from 'vitest'
import { dirClass, num, pct } from '../format'

describe('format', () => {
  it('formats decimals and percents', () => {
    expect(num('6.183')).toBe('6.18')
    expect(num(null)).toBe('—')
    expect(pct('0.052')).toBe('+5.2%')
    expect(pct('-0.01')).toBe('-1.0%')
    expect(dirClass('-0.1')).toBe('down')
  })
})
