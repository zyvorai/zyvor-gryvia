// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

// Types and helpers for the Efficiency and Queue pages (GET /api/waste, /api/rightsizing, /api/queue, /api/queue/stats).

export interface WasteRow {
  tenant: string
  gpuHours: number
  cost: number
  currency: string
  utilizationPct: number | null
  effectiveGpuHours: number | null
  wastedGpuHours: number | null
  wastedCost: number | null
  verdict: 'ok' | 'underused' | 'noTelemetry'
}

export interface WasteReport {
  days: number
  lowUtilizationPct: number
  telemetry: boolean
  items: WasteRow[]
  totals: { gpuHours: number; cost: number; currency: string; measuredGpuHours: number; utilizationPct: number | null; wastedGpuHours: number | null; wastedCost: number | null }
}

export interface RightsizingItem {
  name: string
  namespace: string
  tenant: string
  queue: string
  phase: string
  gpus: number
  nodes: number
  utilizationPct: number
  hours: number
  recommendation: { gpus: number; gpuShare: number | null; freedGpus: number }
  savedGpuHours: number
}

export interface RightsizingReport {
  targetUtilPct: number
  jobsWithTelemetry: number
  oversized: number
  savedGpuHours: number
  byTenant: { tenant: string; savedGpuHours: number }[]
  items: RightsizingItem[]
}

export interface QueueRow {
  name: string
  namespace: string
  tenant: string
  queue: string
  phase: string
  priority: number
  gpus: number
  position: number
  positionInQueue: number
  positionInTenant: number
  gpusAhead: number
  reason: string | null
  waitingSeconds: number | null
}

export interface QueueReport {
  waiting: number
  items: QueueRow[]
  truncated: boolean
  gpusWaiting: number
  oldestWaitSeconds: number | null
}

export interface WaitSummary {
  started: number
  p50Seconds: number | null
  p90Seconds: number | null
  maxSeconds: number | null
  meanSeconds: number | null
}

export interface QueueStats {
  days: number
  overall: WaitSummary
  byTenant: (WaitSummary & { tenant: string })[]
  byQueue: (WaitSummary & { queue: string })[]
}

/** What a right-sizing recommendation asks for: a share of one GPU, or a smaller count. */
export function recommendationLabel(r: RightsizingItem): string {
  const rec = r.recommendation
  if (rec.gpuShare) return `${Math.round(rec.gpuShare * 100)}% of one GPU`
  return `${rec.gpus} GPU${rec.gpus === 1 ? '' : 's'}`
}

export function verdictTone(v: WasteRow['verdict']): 'ok' | 'warn' | '' {
  return v === 'ok' ? 'ok' : v === 'underused' ? 'warn' : ''
}

/** Seconds as a duration for the queue views; "—" when unknown. */
export function secondsLabel(s: number | null | undefined): string {
  if (s === null || s === undefined || !Number.isFinite(s) || s < 0) return '—'
  if (s < 60) return `${Math.round(s)}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  return h < 24 ? `${h}h ${m % 60}m`.replace(/ 0m$/, '') : `${Math.floor(h / 24)}d ${h % 24}h`.replace(/ 0h$/, '')
}
