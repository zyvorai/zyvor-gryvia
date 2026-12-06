// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { render, screen, act } from '@testing-library/react'
import { describe, expect, it, vi, afterEach } from 'vitest'
import CountUp from '@/components/CountUp'

const reduced = (on: boolean) =>
  vi.stubGlobal('matchMedia', (q: string) => ({ matches: on && q.includes('reduce'), media: q, addEventListener() {}, removeEventListener() {} }))

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('CountUp', () => {
  it('shows the value at once with reduced motion', () => {
    reduced(true)
    render(<CountUp value={42} />)
    expect(screen.getByText('42')).toBeTruthy()
  })

  it('shows a dash for an unknown value', () => {
    reduced(false)
    render(<CountUp value={undefined} />)
    expect(screen.getByText('—')).toBeTruthy()
  })

  it('counts up from zero and lands exactly on the value', async () => {
    reduced(false)
    vi.useFakeTimers()
    let now = 0
    vi.spyOn(performance, 'now').mockImplementation(() => now)
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => setTimeout(() => cb(now), 16) as unknown as number)
    vi.stubGlobal('cancelAnimationFrame', (id: number) => clearTimeout(id))
    render(<CountUp value={100} format={(n) => `${n} GPUs`} />)
    expect(screen.getByText('0 GPUs')).toBeTruthy()
    await act(async () => {
      now = 200
      vi.advanceTimersByTime(20)
    })
    const mid = Number(screen.getByText(/GPUs/).textContent!.split(' ')[0])
    expect(mid).toBeGreaterThan(0)
    expect(mid).toBeLessThan(100)
    await act(async () => {
      now = 2000
      vi.advanceTimersByTime(40)
    })
    expect(screen.getByText('100 GPUs')).toBeTruthy()
  })
})
