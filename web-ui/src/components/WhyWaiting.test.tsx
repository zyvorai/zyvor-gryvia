// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { quotaFigures, type JobWhy } from '@/lib/why'
import WhyWaiting from './WhyWaiting'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

const answer: JobWhy = {
  name: 'train',
  namespace: 'tenant-alpha',
  phase: 'Queued',
  waiting: true,
  backend: 'kueue',
  requestedGpus: 4,
  cause: { category: 'QuotaExhausted', title: 'Not enough quota in the queue', detail: 'insufficient quota', action: 'Wait for jobs to finish.' },
  also: [],
  queue: { category: 'QuotaExhausted', clusterQueue: 'gryvia-alpha', nominal: 8, inUse: 10, borrowed: 2 },
  jobsAhead: { jobs: 2, gpus: 6, queue: 'gryvia-alpha' },
  notes: [],
  observedAt: '2026-12-28T00:00:00Z',
}

function mount(data: JobWhy, always = false) {
  const spy = vi.spyOn(api, 'getJobWhy').mockResolvedValue(data)
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <WhyWaiting name={data.name} namespace={data.namespace} always={always} />
    </QueryClientProvider>,
  )
  return spy
}

describe('why a job is waiting', () => {
  it('shows the cause, action, quota and jobs ahead', async () => {
    mount(answer)
    expect(await screen.findByText('Not enough quota in the queue')).toBeTruthy()
    expect(screen.getByText('Wait for jobs to finish.')).toBeTruthy()
    expect(screen.getByRole('progressbar').getAttribute('aria-label')).toBe('10 of 8 GPUs used, 2 borrowed')
    expect(screen.getByText(/2 waiting jobs ahead \(6 GPUs\)/)).toBeTruthy()
  })

  it('says so when the cause is unknown and suggests nothing', async () => {
    mount({ ...answer, cause: { category: 'Unknown', title: 'Cause unknown', detail: null, action: null }, queue: null, jobsAhead: null })
    expect(await screen.findByText('Cause unknown')).toBeTruthy()
    expect(screen.getByText(/Nothing read from the cluster says what would unblock it/)).toBeTruthy()
    expect(screen.queryByRole('progressbar')).toBeNull()
  })

  it('renders nothing for a job that is not waiting', async () => {
    const spy = mount({ ...answer, waiting: false, cause: null })
    await vi.waitFor(() => expect(spy).toHaveBeenCalled())
    await vi.waitFor(() => expect(screen.queryByRole('region')).toBeNull())
  })

  it('draws no quota bar without quota figures', () => {
    expect(quotaFigures({ category: 'Pending' })).toBeNull()
    expect(quotaFigures({ category: 'Pending', clusterQueue: 'q', nominal: 4 })).toEqual({ used: 0, nominal: 4, borrowed: 0, max: 4 })
  })
})
