// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { afterEach, describe, expect, it, vi } from 'vitest'
import { readStoredTheme } from './theme'

afterEach(() => {
  localStorage.clear()
  vi.unstubAllGlobals()
})

describe('readStoredTheme', () => {
  it('is dark with nothing saved, even when the OS prefers light', () => {
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: !q.includes('dark'), media: q }))
    expect(readStoredTheme()).toBe('dark')
  })
  it('keeps a saved choice', () => {
    localStorage.setItem('gryvia-theme', 'light')
    expect(readStoredTheme()).toBe('light')
    localStorage.setItem('gryvia-theme', 'dark')
    expect(readStoredTheme()).toBe('dark')
  })
  it('ignores a junk value', () => {
    localStorage.setItem('gryvia-theme', 'sepia')
    expect(readStoredTheme()).toBe('dark')
  })
})
