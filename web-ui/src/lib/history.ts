// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

// GET /api/metrics/history: what Prometheus recorded. A null value is a step without a sample, never zero.
import { formatMoney, formatNumber, formatPercent } from '@/lib/format'

export type HistoryMetric = 'utilization' | 'memory' | 'queue' | 'spend'
export const HISTORY_RANGES = ['1h', '6h', '24h', '7d', '30d'] as const
export type HistoryRange = (typeof HISTORY_RANGES)[number]

export interface MetricHistory {
  metric: HistoryMetric
  range: HistoryRange
  step: number
  unit: 'percent' | 'jobs' | 'cost'
  from: number
  to: number
  available: boolean
  reason?: string
  series: { name: string; points: { t: number; v: number | null }[] }[]
}

export interface HistoryScope {
  job?: string
  node?: string
}

/** A value in its unit; a spend series is named by its currency. */
export function historyValue(v: number, unit: MetricHistory['unit'], series: string): string {
  if (unit === 'percent') return formatPercent(v)
  if (unit === 'jobs') return formatNumber(v)
  return series === 'USD' ? formatMoney(v) : `${formatNumber(v)} ${series}`
}

/** One row per time, with a key s0, s1, ... per series; a missing sample stays null. */
export function historyRows(h: MetricHistory): ({ t: number } & Record<string, number | null>)[] {
  return (h.series[0]?.points ?? []).map((p, i) => {
    const row = { t: p.t } as { t: number } & Record<string, number | null>
    h.series.forEach((s, n) => (row[`s${n}`] = s.points[i]?.v ?? null))
    return row
  })
}

export const hasGaps = (h: MetricHistory) => h.series.some((s) => s.points.some((p) => p.v === null))

/** Axis and tooltip time: clock within a day, date beyond. */
export function historyTime(ms: number, range: HistoryRange, full = false): string {
  const d = new Date(ms)
  const time = d.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hour12: false })
  const date = d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
  if (full) return `${date} ${time}`
  return range === '7d' || range === '30d' ? date : time
}
