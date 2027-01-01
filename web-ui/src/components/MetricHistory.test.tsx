// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { historyRows, historyValue, type MetricHistory } from '@/lib/history'
import { HistoryView } from './MetricHistory'

afterEach(cleanup)

const data: MetricHistory = {
  metric: 'utilization', range: '1h', step: 60, unit: 'percent', from: 0, to: 120000, available: true,
  series: [{ name: 'All GPUs', points: [{ t: 0, v: 0 }, { t: 60000, v: null }, { t: 120000, v: 42 }] }],
}

it('keeps a missing sample apart from a real zero', () => {
  expect(historyRows(data).map((r) => r.s0)).toEqual([0, null, 42])
  render(<HistoryView data={data} />)
  expect(screen.getByText('Gaps are times without samples.')).toBeInTheDocument()
  expect(screen.getAllByRole('cell', { hidden: true }).map((c) => c.textContent).filter((t) => t === '—')).toHaveLength(1)
})

it('says why there is no chart instead of drawing zeros', () => {
  render(<HistoryView data={{ ...data, available: false, series: [], reason: 'no Prometheus is configured for the gateway' }} />)
  expect(screen.getByText('No data: no Prometheus is configured for the gateway.')).toBeInTheDocument()
  expect(screen.queryByRole('table', { hidden: true })).toBeNull()
})

it('names a spend value by its currency', () => {
  expect(historyValue(12, 'cost', 'EUR')).toBe('12 EUR')
})
