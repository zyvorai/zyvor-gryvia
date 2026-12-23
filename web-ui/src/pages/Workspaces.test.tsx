// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '@/lib/api'
import Workspaces from './Workspaces'

vi.mock('@/lib/api', () => ({
  api: { getWorkspaces: vi.fn(), openWorkspacePort: vi.fn(), getWorkspaceLogs: vi.fn() },
}))
afterEach(() => {
  cleanup()
  vi.resetAllMocks()
})

function mount() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <Workspaces />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const running = {
  metadata: { name: 'chat' },
  spec: { type: 'app', gpuCount: 0 },
  status: {
    phase: 'Running',
    url: 'https://g.example/ws/ns/chat/',
    ports: [
      { name: 'web', port: 3000, primary: true, url: 'https://g.example/ws/ns/chat/' },
      { name: 'api', port: 11434, url: 'https://g.example/wsp/ns/chat/11434/' },
    ],
  },
}

describe('Workspaces page', () => {
  it('lists the extra ports of an app and opens one through the gateway', async () => {
    vi.mocked(api.getWorkspaces).mockResolvedValue([running])
    mount()
    expect(await screen.findByText('chat')).toBeInTheDocument()
    expect(screen.getByText('api :11434')).toBeInTheDocument()
    expect(screen.queryByText('web :3000')).toBeNull() // the main port is the card's own Open button
    vi.mocked(api.openWorkspacePort).mockResolvedValue({ url: 'https://g.example/wsp/ns/chat/11434/?gryvia_launch=t', expiresIn: 120 })
    window.open = vi.fn().mockReturnValue({ location: { href: '' }, close: vi.fn() } as unknown as Window)
    fireEvent.click(screen.getByRole('button', { name: /port 11434 of chat/ }))
    await vi.waitFor(() => expect(api.openWorkspacePort).toHaveBeenCalledWith('chat', 11434))
  })

  it('shows recent logs', async () => {
    vi.mocked(api.getWorkspaces).mockResolvedValue([running])
    vi.mocked(api.getWorkspaceLogs).mockResolvedValue({ pod: 'chat-workspace', container: 'workspace', lines: ['started', 'listening on 3000'], truncated: false })
    mount()
    fireEvent.click(await screen.findByRole('button', { name: 'Logs' }))
    expect(await screen.findByText(/listening on 3000/)).toBeInTheDocument()
    expect(api.getWorkspaceLogs).toHaveBeenCalledWith('chat', 200)
  })
})
