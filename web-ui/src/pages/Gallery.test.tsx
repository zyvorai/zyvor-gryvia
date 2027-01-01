// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '@/lib/api'
import type { GryviaGpuNode } from '@/types'
import JobConnect from '@/components/ConnectPanel'
import Gallery from './Gallery'
import SubmitJob from './SubmitJob'
import Workspaces from './Workspaces'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

function mount(path: string) {
  vi.spyOn(api, 'getJobs').mockResolvedValue([])
  vi.spyOn(api, 'getNodes').mockResolvedValue([{ metadata: { name: 'node-1' }, spec: { gpuType: 'L40' } } as unknown as GryviaGpuNode])
  vi.spyOn(api, 'getQuotas').mockResolvedValue([])
  vi.spyOn(api, 'getClusterStats').mockResolvedValue({} as Awaited<ReturnType<typeof api.getClusterStats>>)
  vi.spyOn(api, 'estimate').mockRejectedValue(new Error('no estimate'))
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/gallery" element={<Gallery />} />
          <Route path="/jobs/new" element={<SubmitJob />} />
          <Route path="/workspaces" element={<Workspaces />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

it('opens a prefilled job form with the cluster GPU type', async () => {
  mount('/gallery')
  fireEvent.click(screen.getByRole('link', { name: 'Use the Inference server (vLLM) template' }))
  expect(await screen.findByDisplayValue('vllm/vllm-openai:v0.6.3')).toBeInTheDocument()
  expect(screen.getByText(/Filled in from the Inference server/)).toBeInTheDocument()
  expect(await screen.findByDisplayValue('L40')).toBeInTheDocument()
})

it('opens the workspace dialog for a workspace template', async () => {
  vi.spyOn(api, 'getWorkspaces').mockResolvedValue([])
  mount('/workspaces?template=vscode')
  expect(await screen.findByRole('dialog', { name: 'Create workspace' })).toBeInTheDocument()
  expect(screen.getByDisplayValue('VS Code')).toBeInTheDocument()
})

it('shows Connect on a running workspace only', async () => {
  vi.spyOn(api, 'getWorkspaces').mockResolvedValue([
    { metadata: { name: 'nb', namespace: 'team-a' }, spec: { type: 'jupyter' }, status: { phase: 'Running' } },
    { metadata: { name: 'off', namespace: 'team-a' }, spec: { type: 'jupyter' }, status: { phase: 'Paused' } },
  ])
  mount('/workspaces')
  fireEvent.click(await screen.findByRole('button', { name: 'Connect to nb' }))
  expect(screen.getByText('gryvia -n team-a workspace ssh nb')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Connect to off' })).toBeNull()
})

it('shows job commands only when a pod is running', () => {
  const pod = { name: 'train-0', phase: 'Pending', restarts: 0, containers: [] }
  const { container, rerender } = render(<JobConnect name="train" pods={[pod]} />)
  expect(container).toBeEmptyDOMElement()
  rerender(<JobConnect name="train" namespace="team-a" pods={[{ ...pod, phase: 'Running' }]} />)
  expect(screen.getByText('kubectl exec -it -n team-a train-0 -c trainer -- sh')).toBeInTheDocument()
})
