// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { burnRows, type Burndown } from '@/lib/burndown'
import { BurndownView } from './BudgetBurndown'

afterEach(cleanup)

const data: Burndown = {
  name: 'team', available: true, unit: 'USD', limit: 100, spent: 60,
  points: [{ time: '2026-09-01T00:00:00Z', spent: 0, remaining: 100 }, { time: '2026-09-11T00:00:00Z', spent: 60, remaining: 40 }],
  forecast: { method: 'average spend', projected: 180, exhaustedAt: '2026-09-17T16:00:00Z', points: [{ time: '2026-09-11T00:00:00Z', remaining: 40 }, { time: '2026-10-01T00:00:00Z', remaining: -80 }] },
}

it('keeps the forecast apart from the actual line', () => {
  expect(burnRows(data).map((r) => [r.actual, r.forecast])).toEqual([[100, undefined], [40, 40], [undefined, -80]])
  render(<BurndownView data={data} />)
  expect(screen.getByText(/^Forecast \(average spend\).*run out around Sep 17/)).toBeInTheDocument()
  expect(screen.getByText(/Jobs already running are not stopped/)).toBeInTheDocument()
})

it('says why there is no chart instead of drawing zeros', () => {
  render(<BurndownView data={{ ...data, available: false, points: [], forecast: null, reason: 'the quota operator has not reported usage for this budget' }} />)
  expect(screen.getByText(/No burn-down: the quota operator has not reported usage/)).toBeInTheDocument()
})
