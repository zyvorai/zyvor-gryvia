// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '@/lib/api'
import type { NotificationList } from '@/lib/notifications'
import Notifications from './Notifications'

function show(data: NotificationList) {
  vi.spyOn(api, 'getNotifications').mockResolvedValue(data)
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <Notifications />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('Notifications', () => {
  afterEach(() => vi.restoreAllMocks())

  it('says when the feature is off', async () => {
    show({ enabled: false, items: [] })
    expect(await screen.findByText('Notifications are off.')).toBeTruthy()
  })

  it('links each event to its object', async () => {
    show({ enabled: true, items: [{ id: '1', type: 'job.failed', severity: 'error', kind: 'GryviaAIJob', namespace: 'default', name: 'train', message: 'Job default/train failed', time: '2026-02-01T11:00:00Z' }] })
    const link = await screen.findByRole('link', { name: 'Job default/train failed' })
    expect(link.getAttribute('href')).toBe('/jobs/train')
  })
})
