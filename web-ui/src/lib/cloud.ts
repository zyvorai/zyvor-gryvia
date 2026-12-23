// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

// Pure helpers for the GPU-as-a-Service pages (catalog, usage, tenants).
import { nameError, parseIntStrict } from './forms'

export interface Sku {
  metadata: { name: string; creationTimestamp?: string }
  spec: {
    gpuType: string
    gpusPerUnit?: number
    hourlyRate: number
    currency?: string
    spotDiscount?: number
    description?: string
    enabled?: boolean
    memoryGiB?: number
    billingBasis?: BillingBasis
    /** Derived by the gateway: hourlyRate / memoryGiB. */
    vramGiBHourlyRate?: number
    /** Region and tier prices; the gateway sends them to admins only. */
    prices?: SkuPrice[]
    /** The price for the caller's tenant (or the region and tier asked for). */
    effectivePrice?: { hourlyRate: number; currency: string; region?: string; tier?: string }
  }
}

export interface SkuPrice {
  region?: string
  tier?: string
  hourlyRate: number
  currency?: string
}

export type BillingBasis = 'share' | 'vram' | 'max'
export const BILLING_BASES: { value: BillingBasis; label: string }[] = [
  { value: 'share', label: 'Compute share' },
  { value: 'vram', label: 'VRAM' },
  { value: 'max', label: 'Larger of the two' },
]

export interface SkuBody {
  memoryGiB: number | null
  billingBasis: BillingBasis
  gpuType: string
  gpusPerUnit: number
  hourlyRate: number
  currency: string
  spotDiscount: number
  description: string
  enabled: boolean
  prices: SkuPrice[]
}

export interface TenantResource {
  metadata: { name: string; creationTimestamp?: string }
  spec?: {
    displayName?: string
    allowedSkus?: string[]
    namespace?: string
    quotas?: { maxGPUs?: number } & Record<string, unknown>
    networkPolicy?: { isolated?: boolean } & Record<string, unknown>
    billing?: { commitment?: TenantCommitment } & Record<string, unknown>
    /** Price region and tier (spec.billing). */
    region?: string
    tier?: string
  }
  status?: { health?: string; memberCount?: number; namespacesManaged?: number; currentUsage?: Record<string, unknown> }
}

/** A monthly minimum spend: the invoice is topped up to it when usage falls short. Periods are YYYY-MM. */
export interface TenantCommitment {
  monthlyMinimum: number
  currency: string
  startPeriod: string
  endPeriod?: string | null
}

export interface CommitmentForm {
  monthlyMinimum: string
  currency: string
  startPeriod: string
  endPeriod: string
}

export function commitmentToForm(c?: TenantCommitment): CommitmentForm {
  const now = new Date().toISOString().slice(0, 7)
  return { monthlyMinimum: c ? String(c.monthlyMinimum) : '', currency: c?.currency ?? 'USD', startPeriod: c?.startPeriod ?? now, endPeriod: c?.endPeriod ?? '' }
}

const PERIOD = /^[0-9]{4}-(0[1-9]|1[0-2])$/

export function commitmentErrors(f: CommitmentForm): Partial<Record<keyof CommitmentForm, string>> {
  const e: Partial<Record<keyof CommitmentForm, string>> = {}
  const n = Number(f.monthlyMinimum)
  if (!f.monthlyMinimum.trim() || !Number.isFinite(n) || n <= 0) e.monthlyMinimum = 'Enter an amount greater than zero.'
  if (!/^[A-Z]{3}$/.test(f.currency)) e.currency = 'Use a three-letter code such as USD.'
  if (!PERIOD.test(f.startPeriod)) e.startPeriod = 'Use YYYY-MM.'
  if (f.endPeriod && !PERIOD.test(f.endPeriod)) e.endPeriod = 'Use YYYY-MM.'
  else if (f.endPeriod && PERIOD.test(f.startPeriod) && f.endPeriod < f.startPeriod) e.endPeriod = 'End is before the start.'
  return e
}

export function buildCommitment(f: CommitmentForm): TenantCommitment {
  return { monthlyMinimum: Number(f.monthlyMinimum), currency: f.currency, startPeriod: f.startPeriod, endPeriod: f.endPeriod || null }
}

export interface CreateTenantBody {
  name: string
  displayName?: string
  allowedSkus?: string[]
  maxGPUs?: number
  isolated: boolean
}

export type UsageGroupBy = 'tenant' | 'sku' | 'day'
export const USAGE_GROUPS: { value: UsageGroupBy; label: string }[] = [
  { value: 'tenant', label: 'Tenant' },
  { value: 'sku', label: 'SKU' },
  { value: 'day', label: 'Day' },
]

export interface UsageRow { key: string; gpuHours: number; cost: number; currency?: string; jobs: number }
export interface FairshareRow {
  tenant: string
  weight: number
  gpuHours: number
  shareTarget: number
  shareActual: number
  recommendedWeight: number
  delta: number
}
export interface FairshareReport {
  lookbackDays: number
  totalGpuHours: number
  applyEnabled: boolean
  items: FairshareRow[]
}
export interface UsageReport {
  groupBy: UsageGroupBy
  items: UsageRow[]
  totals: { gpuHours: number; cost: number; currency?: string; jobs: number }
}

export function parseGroupBy(raw: string | null | undefined, fallback: UsageGroupBy = 'sku'): UsageGroupBy {
  return raw === 'tenant' || raw === 'sku' || raw === 'day' ? raw : fallback
}

/** "$2.50" for USD, "2.5 XYZ" when the currency code is not one Intl knows. */
export function formatRate(rate?: number | null, currency = 'USD'): string {
  if (rate === undefined || rate === null || !Number.isFinite(rate)) return '—'
  try {
    return new Intl.NumberFormat('en-US', { style: 'currency', currency, minimumFractionDigits: 2, maximumFractionDigits: 4 }).format(rate)
  } catch {
    return `${rate} ${currency}`
  }
}

/** Hourly rate after the spot discount (percent 0-100). */
export function spotRate(rate: number, discountPercent?: number): number {
  const d = Math.min(100, Math.max(0, discountPercent ?? 0))
  return Number(((rate * (100 - d)) / 100).toFixed(6))
}

/** Tenants only see SKUs an admin has enabled; admins see all of them. */
export function visibleSkus(skus: Sku[], admin: boolean): Sku[] {
  return admin ? skus : skus.filter((s) => s.spec.enabled !== false)
}

export interface SkuForm {
  name: string
  gpuType: string
  gpusPerUnit: string
  hourlyRate: string
  currency: string
  spotDiscount: string
  description: string
  enabled: boolean
  memoryGiB: string
  billingBasis: BillingBasis
  /** One price per line: "region", "region/tier" or "/tier", then the rate and optionally a currency. */
  prices: string
}

export const EMPTY_SKU_FORM: SkuForm = { name: '', gpuType: '', gpusPerUnit: '1', hourlyRate: '', currency: 'USD', spotDiscount: '0', description: '', enabled: true, memoryGiB: '', billingBasis: 'share', prices: '' }

const PRICE_LABEL = /^[A-Za-z0-9]([-A-Za-z0-9._]{0,61}[A-Za-z0-9])?$/

/** Parse the price lines of the SKU form. Returns the prices, or the message for the first bad line. */
export function parsePrices(text: string): { prices: SkuPrice[]; error?: string } {
  const prices: SkuPrice[] = []
  const seen = new Set<string>()
  const lines = text.split('\n').map((l) => l.trim()).filter(Boolean)
  for (const [i, line] of lines.entries()) {
    const bad = (why: string) => ({ prices: [], error: `Price line ${i + 1}: ${why}` })
    const parts = line.split(/\s+/)
    if (parts.length < 2 || parts.length > 3) return bad('write "region/tier rate currency", for example "eu-west/premium 5.50 EUR".')
    const [key, rawRate, cur] = parts
    const [region = '', tier = '', ...extra] = key.split('/')
    if (extra.length || (!region && !tier)) return bad('name a region, a tier or both ("eu-west", "eu-west/premium", "/premium").')
    if ((region && !PRICE_LABEL.test(region)) || (tier && !PRICE_LABEL.test(tier))) return bad('region and tier use letters, digits, ".", "_" and "-".')
    const rate = parseRate(rawRate)
    if (rate === null) return bad('the rate must be a number, for example 2.50.')
    if (cur !== undefined && !/^[A-Za-z]{3}$/.test(cur)) return bad('the currency is a 3-letter code.')
    const id = `${region.toLowerCase()}/${tier.toLowerCase()}`
    if (seen.has(id)) return bad('the same region and tier appear twice.')
    seen.add(id)
    prices.push({ ...(region && { region }), ...(tier && { tier }), hourlyRate: rate, ...(cur && { currency: cur.toUpperCase() }) })
  }
  return { prices }
}

export function pricesToText(prices?: SkuPrice[]): string {
  return (prices ?? []).map((p) => [`${p.region ?? ''}${p.tier ? `/${p.tier}` : ''}`, p.hourlyRate, p.currency].filter((x) => x !== undefined && x !== '').join(' ')).join('\n')
}

export function skuToForm(s: Sku): SkuForm {
  return {
    name: s.metadata.name,
    gpuType: s.spec.gpuType,
    gpusPerUnit: String(s.spec.gpusPerUnit ?? 1),
    hourlyRate: String(s.spec.hourlyRate),
    currency: s.spec.currency ?? 'USD',
    spotDiscount: String(s.spec.spotDiscount ?? 0),
    description: s.spec.description ?? '',
    enabled: s.spec.enabled !== false,
    memoryGiB: s.spec.memoryGiB ? String(s.spec.memoryGiB) : '',
    billingBasis: s.spec.billingBasis ?? 'share',
    prices: pricesToText(s.spec.prices),
  }
}

/** Strict non-negative decimal ("2.5", "10"); null when blank or junk. */
export function parseRate(raw: string): number | null {
  const t = raw.trim()
  return /^\d+(\.\d+)?$/.test(t) ? Number(t) : null
}

export type SkuErrors = Partial<Record<'name' | 'gpuType' | 'gpusPerUnit' | 'hourlyRate' | 'currency' | 'spotDiscount' | 'memoryGiB' | 'prices', string>>

export function skuErrors(f: SkuForm, editing: boolean): SkuErrors {
  const e: SkuErrors = {}
  if (!editing) {
    const n = nameError(f.name)
    if (n) e.name = n
  }
  if (f.gpuType.trim() === '') e.gpuType = 'Enter the GPU type, for example A100-80G.'
  const g = parseIntStrict(f.gpusPerUnit)
  if (g === null || g < 1 || g > 64) e.gpusPerUnit = 'Enter a whole number from 1 to 64.'
  if (parseRate(f.hourlyRate) === null) e.hourlyRate = 'Enter the hourly rate as a number, for example 2.50.'
  if (!/^[A-Za-z]{3}$/.test(f.currency.trim())) e.currency = 'Use a 3-letter currency code, for example USD.'
  const d = parseIntStrict(f.spotDiscount)
  if (d === null || d < 0 || d > 100) e.spotDiscount = 'Enter a whole percent from 0 to 100.'
  if (f.memoryGiB.trim() === '') {
    if (f.billingBasis !== 'share') e.memoryGiB = 'Billing by VRAM needs the memory of one GPU.'
  } else {
    const m = parseIntStrict(f.memoryGiB)
    if (m === null || m < 1 || m > 4096) e.memoryGiB = 'Enter whole GiB from 1 to 4096.'
  }
  const p = parsePrices(f.prices)
  if (p.error) e.prices = p.error
  return e
}

/** The request body for POST (with name) and PUT (the caller drops name). Only call when skuErrors is empty. */
export function buildSkuBody(f: SkuForm): SkuBody & { name: string } {
  return {
    name: f.name.trim(),
    gpuType: f.gpuType.trim(),
    gpusPerUnit: parseIntStrict(f.gpusPerUnit) ?? 1,
    hourlyRate: parseRate(f.hourlyRate) ?? 0,
    currency: f.currency.trim().toUpperCase(),
    spotDiscount: parseIntStrict(f.spotDiscount) ?? 0,
    memoryGiB: parseIntStrict(f.memoryGiB),
    billingBasis: f.billingBasis,
    description: f.description.trim(),
    enabled: f.enabled,
    prices: parsePrices(f.prices).prices,
  }
}

export interface TenantForm { name: string; displayName: string; allowedSkus: string[]; maxGPUs: string; isolated: boolean }
export const EMPTY_TENANT_FORM: TenantForm = { name: '', displayName: '', allowedSkus: [], maxGPUs: '', isolated: true }

export function tenantErrors(f: TenantForm): Partial<Record<'name' | 'maxGPUs', string>> {
  const e: Partial<Record<'name' | 'maxGPUs', string>> = {}
  const n = nameError(f.name)
  if (n) e.name = n
  if (f.maxGPUs.trim() !== '') {
    const m = parseIntStrict(f.maxGPUs)
    if (m === null || m < 0 || m > 100000) e.maxGPUs = 'Enter a whole number from 0 to 100000, or leave blank.'
  }
  return e
}

/** Blank optional fields are left out so the gateway applies its defaults. */
export function buildTenantBody(f: TenantForm): CreateTenantBody {
  const body: CreateTenantBody = { name: f.name.trim(), isolated: f.isolated }
  if (f.displayName.trim()) body.displayName = f.displayName.trim()
  if (f.allowedSkus.length) body.allowedSkus = [...f.allowedSkus]
  const max = parseIntStrict(f.maxGPUs)
  if (f.maxGPUs.trim() !== '' && max !== null) body.maxGPUs = max
  return body
}

export function toggleValue(list: string[], value: string): string[] {
  return list.includes(value) ? list.filter((v) => v !== value) : [...list, value]
}

const pad = (n: number) => String(n).padStart(2, '0')
export const isoDate = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`

/** The last `days` days up to and including today, as YYYY-MM-DD in local time. */
export function defaultUsageRange(now: Date = new Date(), days = 30): { from: string; to: string } {
  const from = new Date(now.getFullYear(), now.getMonth(), now.getDate() - (days - 1))
  return { from: isoDate(from), to: isoDate(now) }
}

export function rangeError(from: string, to: string): string | null {
  if (from && to && from > to) return 'The start date is after the end date.'
  return null
}

export type UsageKind = "all" | "gpu" | "tokens"
export interface UsageFilters { from?: string; to?: string; groupBy: UsageGroupBy; tenant?: string; kind?: UsageKind }

/** Query params for /usage and /usage/export; blank values are dropped. */
export function usageParams(f: UsageFilters, extra: Record<string, string> = {}): Record<string, string> {
  const out: Record<string, string> = { ...extra }
  if (f.tenant) out.tenant = f.tenant
  if (f.from) out.from = f.from
  if (f.to) out.to = f.to
  if (f.kind && f.kind !== 'all') out.kind = f.kind
  return out
}

export function exportFilename(format: 'csv' | 'json', f: { from?: string; to?: string; tenant?: string }): string {
  const parts = ['gryvia-usage', f.tenant, f.from, f.to].filter((p): p is string => !!p)
  return `${parts.join('-')}.${format}`
}

/** Header labels for the usage key column. */
export function keyHeader(groupBy: UsageGroupBy): string {
  return groupBy === 'tenant' ? 'Tenant' : groupBy === 'sku' ? 'SKU' : 'Day'
}
