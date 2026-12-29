// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

// Types and wording of POST /api/estimate (cost before submit). null means "not known", never 0.
import { formatRate } from '@/lib/cloud'
import { formatNumber } from '@/lib/format'

export interface EstimateBudget {
  name: string
  kind: string
  period: string
  unit: 'USD' | 'GPU-h'
  limit: number
  spent: number | null
  remaining: number | null
  remainingAfter: number | null
  exceeds: boolean | null
  hard: boolean
}

export interface EstimateQuota {
  name: string
  kind: string
  limitGpus: number
  inUseGpus: number | null
  headroomGpus: number | null
  exceeds: boolean | null
}

export interface CostEstimate {
  namespace: string
  price: { status: 'priced' | 'no-price' | 'unavailable'; reason?: string; sku?: string; hourlyRate?: number; currency?: string }
  billing: { gpus: number; billedGpus: number; basis: 'share' | 'vram' | 'max'; vramGiB: number | null }
  timeoutSeconds: number | null
  perHour: number | null
  total: number | null
  budgets: EstimateBudget[]
  budgetsAvailable: boolean
  quotas: EstimateQuota[]
  quotasAvailable: boolean
  notes: string[]
}

export interface EstimateRequest {
  kind: 'job' | 'workspace'
  spec: {
    gpus: number
    gpuType: string
    timeout?: string
    type?: string
    distributed?: { enabled: boolean; nodes: number; gpusPerNode: number }
  }
  annotations?: Record<string, string>
}

export function priceLine(e: CostEstimate): string {
  const { price, billing } = e
  if (price.status === 'unavailable') return `Price unavailable: ${price.reason ?? 'the catalog cannot be read'}.`
  if (price.status !== 'priced' || e.perHour === null) return `No price: ${price.reason ?? 'none is configured'}.`
  const basis = billing.basis === 'share' ? '' : `, ${billing.basis === 'vram' ? 'VRAM' : 'larger of share and VRAM'} basis`
  return `${formatRate(e.perHour, price.currency)} per hour (${formatNumber(billing.billedGpus)} billed GPU x ${formatRate(price.hourlyRate, price.currency)}${basis}, SKU ${price.sku})`
}

export function totalLine(e: CostEstimate): string | null {
  if (e.total === null || e.timeoutSeconds === null) return null
  return `${formatRate(e.total, e.price.currency)} if it runs for the whole ${formatNumber(e.timeoutSeconds / 3600)} h timeout.`
}

const amount = (n: number, unit: EstimateBudget['unit']) => (unit === 'USD' ? formatRate(n, 'USD') : `${formatNumber(n)} GPU-h`)
const PERIOD: Record<string, string> = { daily: 'today', weekly: 'this week', monthly: 'this month', quarterly: 'this quarter', annual: 'this year', yearly: 'this year', custom: 'in this period' }

export function budgetLine(b: EstimateBudget): string {
  const head = `${b.hard ? 'Hard' : 'Soft'} budget ${b.name}: `
  if (b.spent === null || b.remaining === null) return `${head}${amount(b.limit, b.unit)} limit; spend not reported yet.`
  const after = b.remainingAfter === null ? '' : ` ${amount(b.remainingAfter, b.unit)} would remain after this job.`
  return `${head}${amount(b.spent, b.unit)} of ${amount(b.limit, b.unit)} spent ${PERIOD[b.period] ?? 'in this period'}, ${amount(b.remaining, b.unit)} left.${after}`
}

export function quotaLine(q: EstimateQuota): string {
  const who = `${q.kind === 'GryviaTenant' ? 'Tenant' : 'Quota'} ${q.name}: `
  if (q.inUseGpus === null) return `${who}limit ${q.limitGpus} GPUs; current use unknown.`
  return `${who}${q.inUseGpus} of ${q.limitGpus} GPUs in use, ${q.headroomGpus} free.`
}
