// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { api } from '@/lib/api'
import type { GryviaAIJob } from '@/types'
import Dashboard from './Dashboard'
import Efficiency from './Efficiency'
import Jobs from './Jobs'

vi.mock('@/components/GPUChart', () => ({ default: () => null }))
afterEach(() => { cleanup(); vi.restoreAllMocks() })

const mount = (page: ReactNode) =>
  render(<MemoryRouter><QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{page}</QueryClientProvider></MemoryRouter>)

it('Dashboard: failed nodes are not healthy or available, and no samples is not 0%', async () => {
  vi.spyOn(api, 'getClusterStats').mockResolvedValue({ totalGPUs: 12, availableGPUs: 0, unavailableGPUs: 12, allocatedGPUs: 0, utilizationPercent: null, totalJobs: 0, runningJobs: 0, pendingJobs: 0, completedJobs: 0, failedJobs: 0, totalNodes: 2, readyNodes: 0 })
  vi.spyOn(api, 'getJobs').mockResolvedValue([])
  vi.spyOn(api, 'getNodes').mockResolvedValue([])
  vi.spyOn(api, 'getGPUMetrics').mockResolvedValue({ timeRange: '1h', metrics: [] })
  mount(<Dashboard />)
  expect(await screen.findByText('0 of 2 ready')).toBeInTheDocument()
  expect(screen.getByText('GPUs · 0 available · 12 unavailable')).toBeInTheDocument()
  expect(screen.getByText('No telemetry')).toBeInTheDocument()
  expect(screen.getByText('no telemetry')).toBeInTheDocument()
  expect(screen.queryByText('0%')).not.toBeInTheDocument()
})

it('Efficiency: nothing measured is not "nothing oversized" or 0 hours saved', async () => {
  vi.spyOn(api, 'getWaste').mockResolvedValue({ days: 7, lowUtilizationPct: 30, telemetry: false, items: [], totals: { gpuHours: 0, cost: 0, currency: 'USD', measuredGpuHours: 0, utilizationPct: null, wastedGpuHours: null, wastedCost: null } })
  vi.spyOn(api, 'getRightsizing').mockResolvedValue({ targetUtilPct: 70, jobsWithTelemetry: 0, oversized: 0, savedGpuHours: 0, byTenant: [], items: [] })
  mount(<Efficiency />)
  expect(await screen.findByText('No usage records')).toBeInTheDocument()
  expect(screen.getAllByText('No telemetry')).toHaveLength(3)
  expect(screen.getByText('No telemetry.')).toBeInTheDocument()
  expect(screen.queryByText('Nothing oversized.')).not.toBeInTheDocument()
})

it('Jobs: does not claim "none failed" for jobs with no status', async () => {
  vi.spyOn(api, 'getJobs').mockResolvedValue([{ metadata: { name: 'a' }, spec: { gpus: 1 } } as unknown as GryviaAIJob])
  mount(<Jobs />)
  expect(await screen.findByText('1 job; 1 with no status reported yet.')).toBeInTheDocument()
})
