// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

// GET /api/budgets/{name}/burndown: what is left of a budget, day by day, and a forecast kept apart from it.
import { formatMoney, formatNumber } from '@/lib/format'

export interface Burndown {
  name: string
  available: boolean
  reason?: string
  unit: 'USD' | 'GPU-h'
  limit: number | null
  spent?: number
  periodStart?: string
  periodEnd?: string
  points: { time: string; spent: number; remaining: number }[]
  forecast: { method: string; projected: number; exhaustedAt: string | null; points: { time: string; remaining: number }[] } | null
  forecastReason?: string
}

export const burnAmount = (n: number, unit: Burndown['unit']) => (unit === 'USD' ? formatMoney(n) : `${formatNumber(n)} GPU-h`)

const day = (iso: string) => new Date(iso).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' })
export const burnDay = (ms: number) => day(new Date(ms).toISOString())

/** One row per time; a row carries the actual value, the forecast one, or both (where they meet). */
export function burnRows(b: Burndown): { t: number; actual?: number; forecast?: number }[] {
  const rows = new Map<number, { t: number; actual?: number; forecast?: number }>()
  const put = (time: string, key: 'actual' | 'forecast', value: number) => {
    const t = Date.parse(time)
    rows.set(t, { ...rows.get(t), t, [key]: value })
  }
  b.points.forEach((p) => put(p.time, 'actual', p.remaining))
  b.forecast?.points.forEach((p) => put(p.time, 'forecast', p.remaining))
  return [...rows.values()].sort((a, z) => a.t - z.t)
}

/** The forecast in a sentence, always called a forecast. */
export function forecastSentence(b: Burndown): string {
  const f = b.forecast
  if (!f || b.limit === null) return `No forecast: ${b.forecastReason ?? 'not enough data'}.`
  const head = `Forecast (${f.method}): ${burnAmount(f.projected, b.unit)} by the end of the period`
  if (f.exhaustedAt) return `${head}; the limit would run out around ${day(f.exhaustedAt)}.`
  if (b.spent !== undefined && b.spent >= b.limit) return `${head}; the limit is already used up.`
  return `${head}, within the limit.`
}
