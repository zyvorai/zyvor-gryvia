// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '@/lib/api'
import type { GryviaAIJob } from '@/types'
import IdleGpu from './IdleGpu'

vi.mock('@/lib/api', () => ({ api: { keepJobRunning: vi.fn() } }))
vi.mock('@/lib/notify', () => ({ notify: { success: vi.fn(), error: vi.fn() } }))
afterEach(() => {
  cleanup()
  vi.resetAllMocks()
})

function mount(status: Partial<NonNullable<GryviaAIJob['status']>>) {
  const job: GryviaAIJob = {
    apiVersion: 'gryvia.io/v1alpha1',
    kind: 'GryviaAIJob',
    metadata: { name: 'train' },
    spec: { type: 'training', image: 'img', gpus: 4 },
    status: { phase: 'Running', ...status },
  }
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <IdleGpu job={job} />
    </QueryClientProvider>,
  )
}

const warning = { type: 'IdleGPU', status: 'True', reason: 'IdleWarning', message: 'the job is suspended soon' }

describe('IdleGpu', () => {
  it('renders nothing for a job that was never judged', () => {
    const { container } = mount({})
    expect(container).toBeEmptyDOMElement()
  })

  it('keeps a warned job running for the chosen time', async () => {
    vi.mocked(api.keepJobRunning).mockResolvedValue({ keepUntil: '2030-01-01T00:00:00Z', resumed: false })
    mount({ conditions: [warning] })
    expect(screen.getByText('the job is suspended soon')).toBeInTheDocument()
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '24' } })
    fireEvent.click(screen.getByRole('button', { name: 'Keep running' }))
    await waitFor(() => expect(api.keepJobRunning).toHaveBeenCalledWith('train', 24))
  })

  it('says why it cannot judge the job and offers no button', () => {
    mount({ conditions: [{ type: 'IdleTimeoutActive', status: 'False', reason: 'NoGPUTelemetry', message: 'Not cancelling: no samples' }] })
    expect(screen.getByText('Not cancelling: no samples')).toBeInTheDocument()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('lists the history newest first, also for a finished job', () => {
    mount({
      phase: 'Cancelled' as 'Failed',
      idleHistory: [
        { time: '2026-01-01T00:00:00Z', action: 'Kept', by: 'ana' },
        { time: '2026-01-01T05:00:00Z', action: 'Cancelled', message: 'idle' },
      ],
    })
    const rows = screen.getAllByRole('listitem').map((li) => li.textContent)
    expect(rows[0]).toContain('Cancelled')
    expect(rows[1]).toContain('Kept by ana')
    expect(screen.queryByRole('button')).toBeNull()
  })
})
