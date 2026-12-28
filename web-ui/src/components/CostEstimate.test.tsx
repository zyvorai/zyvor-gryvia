// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '@/lib/api'
import type { CostEstimate as Estimate } from '@/lib/estimate'
import CostEstimate from './CostEstimate'

afterEach(() => { cleanup(); vi.restoreAllMocks() })

const base: Estimate = {
  namespace: 'tenant-a',
  price: { status: 'priced', sku: 'h100', hourlyRate: 2, currency: 'USD' },
  billing: { gpus: 2, billedGpus: 2, basis: 'share', vramGiB: null },
  timeoutSeconds: 7200, perHour: 4, total: 8,
  budgets: [], budgetsAvailable: true, quotas: [], quotasAvailable: true, notes: [],
}

function mount(e: Estimate) {
  vi.spyOn(api, 'estimate').mockResolvedValue(e)
  render(<QueryClientProvider client={new QueryClient()}><CostEstimate request={{ kind: 'job', spec: { gpus: 2, gpuType: 'H100' } }} /></QueryClientProvider>)
}

it('shows the total and the budget it would exceed', async () => {
  mount({ ...base, budgets: [{ name: 'team', kind: 'GryviaBudget', period: 'monthly', unit: 'USD', limit: 10, spent: 5, remaining: 5, remainingAfter: -3, exceeds: true, hard: true }] })
  expect(await screen.findByText(/\$8\.00 if it runs for the whole 2 h timeout/)).toBeInTheDocument()
  expect(screen.getByText(/Hard budget team.*This would exceed it/)).toBeInTheDocument()
})

it('says no price instead of zero, and unreported spend is not zero', async () => {
  mount({ ...base, price: { status: 'no-price', reason: 'no price is configured for GPU type H100' }, perHour: null, total: null,
    budgets: [{ name: 'team', kind: 'GryviaBudget', period: 'monthly', unit: 'USD', limit: 10, spent: null, remaining: null, remainingAfter: null, exceeds: null, hard: false }] })
  expect(await screen.findByText(/No price: no price is configured/)).toBeInTheDocument()
  expect(screen.getByText(/spend not reported yet/)).toBeInTheDocument()
  expect(screen.queryByText(/\$0\.00/)).not.toBeInTheDocument()
})
