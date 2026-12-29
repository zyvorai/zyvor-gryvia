// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { describe, expect, it } from 'vitest'
import { jobCommands, workspaceCommands } from './connect'

const commands = (list: { command: string }[]) => list.map((c) => c.command)

describe('connect commands', () => {
  it('builds job commands for one pod', () => {
    expect(commands(jobCommands({ name: 'train', namespace: 'team-a', pod: 'train-0', container: 'trainer', port: 8000 }))).toEqual([
      'gryvia -n team-a logs train --follow',
      'gryvia -n team-a status train',
      'kubectl exec -it -n team-a train-0 -c trainer -- sh',
      'kubectl port-forward -n team-a pod/train-0 8000:8000',
    ])
  })

  it('does not port-forward the main page of a proxied notebook', () => {
    const got = commands(workspaceCommands({ name: 'nb', namespace: 'team-a', type: 'jupyter', proxied: true }))
    expect(got).toContain('gryvia workspace open nb')
    expect(got).toContain('gryvia -n team-a workspace ssh nb')
    expect(got).toContain('gryvia -n team-a workspace sync nb --path ./src')
    expect(got.some((c) => c.includes('port-forward'))).toBe(false)
  })

  it('port-forwards an unproxied VS Code workspace and offers no gateway command', () => {
    const got = commands(workspaceCommands({ name: 'ide', type: 'vscode', proxied: false }))
    expect(got).toContain('kubectl port-forward pod/ide-workspace 8080:8080')
    expect(got.some((c) => c.includes('workspace open'))).toBe(false)
  })

  it('uses sh and the declared ports for an app', () => {
    const got = commands(
      workspaceCommands({ name: 'chat', namespace: 'n', type: 'app', proxied: true, ports: [{ name: 'web', port: 3000, primary: true }, { name: 'api', port: 11434 }] }),
    )
    expect(got).toContain('gryvia -n n workspace ssh chat sh')
    expect(got).toContain('kubectl port-forward -n n pod/chat-workspace 3000:3000')
    expect(got).toContain('kubectl port-forward -n n pod/chat-workspace 11434:11434')
    expect(got.some((c) => c.includes('sync'))).toBe(false)
  })
})
