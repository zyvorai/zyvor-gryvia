// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { describe, expect, it, vi } from 'vitest'
import apiClient from './api'
import { intelligenceApi, initial, resolved, type Schema } from './intelligence'

describe('analysis forms', () => {
  it('resolves nested definitions and includes required fields without inventing optional telemetry', () => {
    const schema: Schema = {
      type: 'object',
      required: ['ranks'],
      properties: {
        ranks: { type: 'array', items: { $ref: '#/$defs/Rank' } },
        optional: { type: 'number' },
      },
      $defs: {
        Rank: {
          type: 'object',
          required: ['rank', 'observedAt'],
          properties: {
            rank: { type: 'integer', minimum: 0 },
            observedAt: { type: 'string', format: 'date-time' },
          },
        },
      },
    }
    expect(initial(schema, schema)).toEqual({ ranks: [] })
    expect(initial(schema.properties!.ranks.items!, schema)).toEqual({
      rank: 0,
      observedAt: '',
    })
  })
  it('preserves false and zero defaults and handles nullable fields', () => {
    expect(initial({ type: 'boolean', default: false }, {})).toBe(false)
    expect(initial({ type: 'integer', default: 0 }, {})).toBe(0)
    expect(
      resolved(
        { anyOf: [{ type: 'null' }, { type: 'number', minimum: 1 }] },
        {},
      ),
    ).toEqual({ type: 'number', minimum: 1 })
  })
})

describe('intelligence API paths', () => {
  it('are relative to the client baseURL (/api), never doubling the prefix', async () => {
    const ok = { data: { items: {}, actionsEnabled: false, limitations: [] } }
    const get = vi.spyOn(apiClient, 'get').mockResolvedValue(ok)
    const post = vi.spyOn(apiClient, 'post').mockResolvedValue({ data: {} })
    await intelligenceApi.schemas()
    await intelligenceApi.capabilities()
    await intelligenceApi.explain('a b')
    await intelligenceApi.economics('j')
    await intelligenceApi.actions()
    await intelligenceApi.analyze('preflight', {})
    await intelligenceApi.propose({})
    await intelligenceApi.transition('x', 'approve')
    const urls = [...get.mock.calls, ...post.mock.calls].map((c) => String(c[0]))
    expect(urls).toHaveLength(8)
    for (const u of urls) expect(u).toMatch(/^\/intelligence\//)
    expect(urls).toContain('/intelligence/jobs/a%20b/explain')
  })
})
