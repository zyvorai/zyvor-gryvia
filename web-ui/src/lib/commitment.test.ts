// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { describe, expect, it } from 'vitest'
import { buildCommitment, commitmentErrors, commitmentToForm } from '@/lib/cloud'

describe('billing commitment form', () => {
  it('starts from an existing commitment', () => {
    const f = commitmentToForm({ monthlyMinimum: 600, currency: 'EUR', startPeriod: '2026-06', endPeriod: null })
    expect(f).toEqual({ monthlyMinimum: '600', currency: 'EUR', startPeriod: '2026-06', endPeriod: '' })
  })
  it('accepts a valid form and builds the API body', () => {
    const f = { monthlyMinimum: '500', currency: 'USD', startPeriod: '2026-01', endPeriod: '' }
    expect(commitmentErrors(f)).toEqual({})
    expect(buildCommitment(f)).toEqual({ monthlyMinimum: 500, currency: 'USD', startPeriod: '2026-01', endPeriod: null })
  })
  it('rejects what the gateway would reject', () => {
    const bad = { monthlyMinimum: '0', currency: 'usd', startPeriod: '2026-13', endPeriod: '2025-01' }
    const e = commitmentErrors(bad)
    expect(Object.keys(e).sort()).toEqual(['currency', 'monthlyMinimum', 'startPeriod'])
    expect(commitmentErrors({ monthlyMinimum: '5', currency: 'USD', startPeriod: '2026-06', endPeriod: '2026-01' }).endPeriod).toMatch(/before/)
  })
})
