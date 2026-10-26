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

/** User-facing text for API errors (degraded dependencies get a clear hint, spec US-13 AC2). */
export function errorMessage(e: unknown): string {
  // accepts ApiError ({code, message}), the contract Error body ({error: {code, message}}) e.g. SSE `error` events
  const inner = (e as { error?: { code?: string; message?: string } })?.error
  const code = inner?.code ?? (e as { code?: string })?.code
  const map: Record<string, string> = {
    LLM_UNAVAILABLE: '大模型服务暂不可用（检查 CC_LLM_API_KEY 或稍后重试）',
    MODEL_SERVER_UNAVAILABLE: '模型服务未启动或不可用（宿主机运行 make model-server）',
    DEPENDENCY_UNAVAILABLE: '后台依赖服务暂不可用，请稍后重试',
    RATE_LIMITED: '操作太频繁，请稍后再试',
    UNAUTHORIZED: '登录已过期，请重新登录',
    FORBIDDEN: '没有权限执行该操作',
  }
  return (code && map[code]) || inner?.message || (e as Error)?.message || '请求失败'
}
