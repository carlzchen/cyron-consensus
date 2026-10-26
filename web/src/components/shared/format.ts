// Planner-owned formatting helpers (Decimal strings from the API stay strings until display).
export function num(v: string | number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || v === '') return '—'
  const n = typeof v === 'number' ? v : Number(v)
  return Number.isFinite(n) ? n.toFixed(digits) : String(v)
}
export function pct(v: string | number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || v === '') return '—'
  const n = (typeof v === 'number' ? v : Number(v)) * 100
  return `${n > 0 ? '+' : ''}${n.toFixed(digits)}%`
}
export function dirClass(v: string | number | null | undefined): string {
  const n = Number(v)
  return !Number.isFinite(n) || n === 0 ? '' : n > 0 ? 'up' : 'down'
}
export function dt(v: string | null | undefined): string {
  return v ? new Date(v).toLocaleString('zh-CN', { hour12: false }) : '—'
}
