// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { describe, expect, it } from 'vitest'
import { recommendationLabel, secondsLabel, verdictTone, type RightsizingItem } from './efficiency'

const item = (rec: RightsizingItem['recommendation']): RightsizingItem => ({ name: 'j', namespace: 'n', tenant: 't', queue: 'q', phase: 'Running', gpus: 4, nodes: 1, utilizationPct: 20, hours: 3, recommendation: rec, savedGpuHours: 9 })

describe('efficiency helpers', () => {
  it('words a recommendation as a share or a count', () => {
    expect(recommendationLabel(item({ gpus: 1, gpuShare: 0.5, freedGpus: 0.5 }))).toBe('50% of one GPU')
    expect(recommendationLabel(item({ gpus: 1, gpuShare: null, freedGpus: 3 }))).toBe('1 GPU')
    expect(recommendationLabel(item({ gpus: 2, gpuShare: null, freedGpus: 2 }))).toBe('2 GPUs')
  })
  it('tones verdicts', () => {
    expect(verdictTone('ok')).toBe('ok')
    expect(verdictTone('underused')).toBe('warn')
    expect(verdictTone('noTelemetry')).toBe('')
  })
  it('formats waits', () => {
    expect(secondsLabel(null)).toBe('—')
    expect(secondsLabel(42)).toBe('42s')
    expect(secondsLabel(300)).toBe('5m')
    expect(secondsLabel(7260)).toBe('2h 1m')
    expect(secondsLabel(90000)).toBe('1d 1h')
  })
})
