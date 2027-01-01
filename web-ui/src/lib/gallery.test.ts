// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { describe, expect, it } from 'vitest'
import { TEMPLATES, jobTemplate, templatePath, workspaceTemplate } from './gallery'
import { EMPTY_FORM, gpuShareError, splitCommand, timeoutError } from './jobs'

describe('launch gallery', () => {
  it('has unique ids and a path for every template', () => {
    expect(new Set(TEMPLATES.map((t) => t.id)).size).toBe(TEMPLATES.length)
    expect(templatePath(TEMPLATES.find((t) => t.id === 'notebook')!)).toBe('/workspaces?template=notebook')
    expect(templatePath(TEMPLATES.find((t) => t.id === 'gpu-check')!)).toBe('/jobs/new?template=gpu-check')
  })

  it('gives every job template a form that passes validation', () => {
    for (const t of TEMPLATES) {
      if (t.kind !== 'job') continue
      const form = { ...EMPTY_FORM, ...t.job }
      expect(splitCommand(form.command).length, t.id).toBeGreaterThan(0)
      expect(timeoutError(form.timeout), t.id).toBeUndefined()
      expect(gpuShareError(form), t.id).toBeUndefined()
    }
  })

  it('keeps the torchrun variables as single arguments', () => {
    const argv = splitCommand(jobTemplate('distributed-training')!.job.command!)
    expect(argv).toContain('--node_rank=$(NODE_RANK)')
  })

  it('looks templates up by kind', () => {
    expect(jobTemplate('notebook')).toBeUndefined()
    expect(workspaceTemplate('vscode')?.workspaceType).toBe('vscode')
    expect(jobTemplate(null)).toBeUndefined()
  })
})
