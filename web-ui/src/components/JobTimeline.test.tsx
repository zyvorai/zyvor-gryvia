// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, type UseQueryResult } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { api, type JobPod } from '@/lib/api'
import JobTimelineCard from './JobTimeline'
import JobLogsCard from './JobLogs'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

const wrap = (node: ReactNode) =>
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{node}</QueryClientProvider>)

const pods = {
  data: [{ name: 'train-0', phase: 'Running', restarts: 1, containers: [{ name: 'main', ready: true, state: 'running', restartCount: 1 }] }],
  isLoading: false,
} as unknown as UseQueryResult<JobPod[], Error>

describe('JobTimelineCard', () => {
  it('lists the entries and says when a time was not recorded', async () => {
    vi.spyOn(api, 'getJobTimeline').mockResolvedValue({
      name: 'train',
      namespace: 'tenant-alpha',
      phase: 'Scheduling',
      waiting: true,
      observedAt: '2026-01-01T00:10:00Z',
      notes: ['Could not read Kubernetes events.'],
      items: [
        { stage: 'submitted', title: 'Submitted', time: '2026-01-01T00:00:00Z', tone: 'info', source: 'job' },
        { stage: 'waiting', title: 'Waiting: The container image cannot be pulled', time: null, tone: 'warn', source: 'status' },
      ],
    })
    wrap(<JobTimelineCard name="train" />)
    expect(await screen.findByText('Submitted')).toBeTruthy()
    expect(screen.getByText('Waiting: The container image cannot be pulled')).toBeTruthy()
    expect(screen.getByText('now')).toBeTruthy()
    expect(screen.getByText('Could not read Kubernetes events.')).toBeTruthy()
  })
})

describe('JobLogsCard', () => {
  it('switches container and downloads from the server', async () => {
    const logs = vi.spyOn(api, 'getJobLogs').mockResolvedValue({ pod: 'train-0', container: 'main', containers: ['main', 'side'], lines: ['hello'], truncated: false })
    const dl = vi.spyOn(api, 'downloadJobLogs').mockResolvedValue(new Blob(['hello']))
    URL.createObjectURL = vi.fn(() => 'blob:x')
    URL.revokeObjectURL = vi.fn()
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    wrap(<JobLogsCard name="train" pods={pods} />)
    fireEvent.change(await screen.findByLabelText('Container'), { target: { value: 'side' } })
    await waitFor(() => expect(logs).toHaveBeenLastCalledWith('train', { pod: 'train-0', container: 'side', previous: undefined, tail: 200 }))
    fireEvent.click(screen.getByLabelText('Before the last restart'))
    await waitFor(() => expect(logs).toHaveBeenLastCalledWith('train', { pod: 'train-0', container: 'side', previous: true, tail: 200 }))
    await screen.findByText('hello', { exact: false })
    fireEvent.click(screen.getByRole('button', { name: 'Download' }))
    await waitFor(() => expect(dl).toHaveBeenCalledWith('train', { pod: 'train-0', container: 'side', previous: true }))
  })
})
