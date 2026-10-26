// Shape helpers for eval metrics (contract leaves `metrics` free-form; shapes come from src/consensus/evals/README.md).
export type Metrics = Record<string, unknown>

/** Ratios/decimals arrive as JSON strings (constitution §7), so accept both. */
export function numOrNull(v: unknown): number | null {
  if (v === null || v === undefined || v === '') return null
  const n = typeof v === 'number' ? v : Number(v)
  return Number.isFinite(n) ? n : null
}

export function rate(v: unknown, digits = 1): string {
  const n = numOrNull(v)
  return n === null ? '—' : `${(n * 100).toFixed(digits)}%`
}

export function text(v: unknown): string {
  return v === null || v === undefined || v === '' ? '—' : String(v)
}

export function record(v: unknown): Record<string, unknown> {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {}
}

function rows(v: unknown): Record<string, unknown>[] {
  return Array.isArray(v) ? v.map(record) : []
}

// ------------------------------------------------------------------ retrieval

export const MODE_LABELS: Record<string, string> = {
  dense: '稠密',
  sparse: '稀疏',
  bm25: 'BM25',
  hybrid: '三路融合',
  hybrid_rerank: '三路 + 重排',
}
const MODE_ORDER = ['dense', 'sparse', 'bm25', 'hybrid', 'hybrid_rerank']

export interface ModeRow {
  key: string
  label: string
  hit1: number | null
  hit3: number | null
  hit5: number | null
  mrr: number | null
}

export function modeRows(metrics: Metrics): ModeRow[] {
  return Object.entries(record(metrics.modes))
    .map(([key, raw]) => {
      const m = record(raw)
      return {
        key,
        label: MODE_LABELS[key] ?? key,
        hit1: numOrNull(m.hit1),
        hit3: numOrNull(m.hit3),
        hit5: numOrNull(m.hit5),
        mrr: numOrNull(m.mrr),
      }
    })
    .sort((a, b) => {
      const ia = MODE_ORDER.indexOf(a.key)
      const ib = MODE_ORDER.indexOf(b.key)
      return (ia < 0 ? MODE_ORDER.length : ia) - (ib < 0 ? MODE_ORDER.length : ib)
    })
}

// ------------------------------------------------------------------ extraction_eps

export interface BrokerRow {
  broker: string
  n: number | null
  exact_rate: number | null
}

export function brokerRows(metrics: Metrics): BrokerRow[] {
  return rows(metrics.by_broker).map((r) => ({
    broker: text(r.broker),
    n: numOrNull(r.n),
    exact_rate: numOrNull(r.exact_rate),
  }))
}

export interface WorstRow {
  report_id: string
  fy: string
  em: string
  pdf: string
}

export function worstRows(metrics: Metrics): WorstRow[] {
  return rows(metrics.worst).map((r) => ({
    report_id: text(r.report_id),
    fy: text(r.fy),
    em: text(r.em),
    pdf: text(r.pdf),
  }))
}

// ------------------------------------------------------------------ confusion matrices

export const RATING_LABELS: Record<string, string> = {
  5: '买入',
  4: '增持',
  3: '中性',
  2: '减持',
  1: '卖出',
}

export const LABEL_LABELS: Record<string, string> = {
  new: '新增',
  same: '相同',
  strengthened: '强化',
  weakened: '弱化',
  changed: '变化',
  dropped: '消失',
}

const LABEL_ORDER = ['5', '4', '3', '2', '1', 'new', 'same', 'strengthened', 'weakened', 'changed', 'dropped']

export interface ConfusionView {
  columns: { key: string; label: string }[]
  rows: { key: string; label: string; cells: (number | null)[] }[]
}

export function confusionView(metrics: Metrics, labels: Record<string, string>): ConfusionView {
  const conf = record(metrics.confusion)
  const order = (a: string, b: string) => {
    const ia = LABEL_ORDER.indexOf(a)
    const ib = LABEL_ORDER.indexOf(b)
    return (ia < 0 ? LABEL_ORDER.length : ia) - (ib < 0 ? LABEL_ORDER.length : ib)
  }
  const keys = Object.keys(conf).sort(order)
  const inner = new Set<string>(keys)
  for (const key of keys) for (const col of Object.keys(record(conf[key]))) inner.add(col)
  const columns = [...inner].sort(order).map((key) => ({ key, label: labels[key] ?? key }))
  return {
    columns,
    rows: keys.map((key) => ({
      key,
      label: labels[key] ?? key,
      cells: columns.map((col) => numOrNull(record(conf[key])[col.key])),
    })),
  }
}

// ------------------------------------------------------------------ parser_compare

export interface ParserRow {
  key: 'mineru' | 'docling'
  label: string
  table_found_rate: number | null
  eps_exact_rate: number | null
  avg_seconds: number | null
}

export function parserRows(metrics: Metrics): ParserRow[] {
  return (['mineru', 'docling'] as const).map((key) => {
    const m = record(metrics[key])
    return {
      key,
      label: key === 'mineru' ? 'MinerU' : 'Docling',
      table_found_rate: numOrNull(m.table_found_rate),
      eps_exact_rate: numOrNull(m.eps_exact_rate),
      avg_seconds: numOrNull(m.avg_seconds),
    }
  })
}
