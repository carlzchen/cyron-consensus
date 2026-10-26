// Pure ECharts option builders for the signals page (kept out of the component so they are unit-testable).
import type { EChartsOption } from 'echarts'
import type { Schemas } from '@/api/client'

type SignalMonth = Schemas['SignalMonth']
type SignalQuintile = Schemas['SignalQuintile']
type SignalCarPoint = Schemas['SignalCarPoint']

const GRID = { left: 56, right: 24, top: 32, bottom: 56 }

export function icBarOption(months: SignalMonth[]): EChartsOption {
  return {
    tooltip: { trigger: 'axis' },
    grid: { ...GRID },
    xAxis: { type: 'category', data: months.map((m) => m.month), axisLabel: { rotate: 45 } },
    yAxis: { type: 'value', name: 'RankIC' },
    series: [{ name: '月度 IC', type: 'bar', data: months.map((m) => m.ic) }],
  }
}

export function cumulativeIcOption(months: SignalMonth[]): EChartsOption {
  let sum = 0
  const data = months.map((m) => {
    sum += Number(m.ic)
    return Number(sum.toFixed(6))
  })
  return {
    tooltip: { trigger: 'axis' },
    grid: { ...GRID },
    xAxis: { type: 'category', data: months.map((m) => m.month), axisLabel: { rotate: 45 } },
    yAxis: { type: 'value', name: '累计 IC' },
    series: [{ name: '累计 IC', type: 'line', data, smooth: true, areaStyle: {} }],
  }
}

export function quintileOption(quintiles: SignalQuintile[]): EChartsOption {
  const sorted = [...quintiles].sort((a, b) => a.q - b.q)
  return {
    tooltip: { trigger: 'axis' },
    grid: { ...GRID },
    xAxis: { type: 'category', data: sorted.map((q) => `Q${q.q}`) },
    yAxis: { type: 'value', name: '平均下月收益' },
    series: [{ name: '平均下月收益', type: 'bar', data: sorted.map((q) => q.mean_ret) }],
  }
}

export function carOption(car: SignalCarPoint[]): EChartsOption {
  const sorted = [...car].sort((a, b) => a.day - b.day)
  return {
    tooltip: { trigger: 'axis' },
    grid: { ...GRID },
    xAxis: { type: 'category', data: sorted.map((p) => `T+${p.day}`) },
    yAxis: { type: 'value', name: 'CAR' },
    series: [{ name: 'CAR', type: 'line', data: sorted.map((p) => p.mean), smooth: true }],
  }
}
